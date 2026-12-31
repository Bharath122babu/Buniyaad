"""Typed AI functions (design v3, B7).

Each function: build a request (prompt + delimited DATA + JSON schema),
call the client with retries and a circuit breaker, parse and validate
the JSON, and on a schema failure retry once with the validator's error.
Token usage goes to an optional callback, so builds can meter each node.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any, Callable, TypeVar

from pydantic import BaseModel, ValidationError

from ..providers.llm import LLMClient, LLMRequest, Message, Tier
from . import prompts
from .schemas import (
    AskOut, AssetTextOut, CatalogOut, ExtractOut, IntentOut, JudgeOut, LedgerDraftOut, TranslateOut,
)

M = TypeVar("M", bound=BaseModel)
Usage = Callable[[int, int], None]


class AIError(Exception):
    def __init__(self, function: str, message: str):
        super().__init__(f"{function}: {message}")
        self.function = function


class CircuitOpen(AIError):
    pass


class _Breaker:
    """Open for `cooldown_s` after `threshold` failures inside `window_s` (design v3, B13)."""

    def __init__(self, threshold: int = 5, window_s: float = 60, cooldown_s: float = 300):
        self.threshold, self.window_s, self.cooldown_s = threshold, window_s, cooldown_s
        self.failures: list[float] = []
        self.open_until = 0.0
        self.lock = threading.Lock()

    def check(self, function: str) -> None:
        if time.monotonic() < self.open_until:
            raise CircuitOpen(function, "provider paused after repeated failures")

    def record(self, ok: bool) -> None:
        with self.lock:
            now = time.monotonic()
            if ok:
                self.failures.clear()
                return
            self.failures = [t for t in self.failures if now - t < self.window_s] + [now]
            if len(self.failures) >= self.threshold:
                self.open_until = now + self.cooldown_s
                self.failures.clear()


class AI:
    def __init__(self, client: LLMClient, retries: int = 3, backoff_s: float = 0.5,
                 sleep: Callable[[float], None] = time.sleep):
        self.client = client
        self.retries = retries
        self.backoff_s = backoff_s
        self.sleep = sleep
        self.breaker = _Breaker()

    # ---- core --------------------------------------------------------------

    def call(self, function: str, tier: Tier, system: str, data: dict[str, Any], model: type[M], *,
             usage: Usage | None = None, max_output_tokens: int = 1500, timeout_s: float = 30.0,
             images: list[bytes] | None = None) -> M:
        schema = model.model_json_schema()
        messages = [Message("system", system),
                    Message("user", "DATA:\n" + json.dumps(data, ensure_ascii=False, default=str))]
        last_error = ""
        for attempt in range(2):  # the first try, then one repair with the validator's error
            if attempt == 1:
                messages = messages + [Message("user", f"Your last reply was not valid: {last_error[:800]}. "
                                                       "Reply again with only the corrected JSON object.")]
            request = LLMRequest(function=function, tier=tier, messages=messages, json_schema=schema,
                                 max_output_tokens=max_output_tokens, timeout_s=timeout_s,
                                 images=images or [], context=data)
            response = self._send(request)
            if usage:
                usage(response.input_tokens, response.output_tokens)
            try:
                return model.model_validate(json.loads(response.text))
            except (json.JSONDecodeError, ValidationError) as exc:
                last_error = str(exc)
        raise AIError(function, f"output failed its schema twice: {last_error[:300]}")

    def _send(self, request: LLMRequest):
        self.breaker.check(request.function)
        error: Exception | None = None
        for attempt in range(self.retries):
            try:
                response = self.client.complete(request)
                self.breaker.record(True)
                return response
            except Exception as exc:  # provider errors of any kind are retried
                error = exc
                self.breaker.record(False)
                if attempt + 1 < self.retries:
                    self.sleep(self.backoff_s * (2 ** attempt))
        raise AIError(request.function, f"provider failed {self.retries} times: {error}")

    # ---- functions -----------------------------------------------------------

    def interviewer_extract(self, utterance: str, lang: str, focus_path: str | None, state: dict[str, Any],
                            turn_id: str, intent: str = "answer", usage: Usage | None = None) -> ExtractOut:
        data = {"utterance": utterance, "lang": lang, "focus_path": focus_path, "intent": intent,
                "turn_id": turn_id, "state": _summary(state)}
        return self.call("interviewer.extract", "strong", prompts.INTERVIEWER_EXTRACT, data, ExtractOut,
                         usage=usage, timeout_s=20)

    def interviewer_ask(self, path: str, lang: str, state: dict[str, Any], usage: Usage | None = None) -> AskOut:
        data = {"path": path, "lang": lang, "state": _summary(state)}
        return self.call("interviewer.ask", "cheap", prompts.INTERVIEWER_ASK, data, AskOut, usage=usage, timeout_s=10)

    def router_intent(self, utterance: str, lang: str, usage: Usage | None = None) -> IntentOut:
        return self.call("router.intent", "small", prompts.ROUTER_INTENT, {"utterance": utterance, "lang": lang},
                         IntentOut, usage=usage, timeout_s=5)

    def builder(self, asset: str, lang: str, inputs: dict[str, Any], placeholders: list[str],
                required_sections: list[str], facts: list[dict[str, Any]], repair_errors: list[str] | None = None,
                usage: Usage | None = None) -> AssetTextOut:
        data = {"asset": asset, "lang": lang, "inputs": inputs, "placeholders": placeholders,
                "required_sections": required_sections, "facts": facts}
        if repair_errors:
            data["repair_errors"] = repair_errors
        return self.call(f"builder.{asset}", "cheap", prompts.BUILDER, data, AssetTextOut, usage=usage,
                         timeout_s=40, max_output_tokens=2500)

    def catalog(self, lang: str, products: list[dict[str, Any]], idea: dict[str, Any],
                repair_errors: list[str] | None = None, usage: Usage | None = None) -> CatalogOut:
        data = {"asset": "catalog", "lang": lang, "products": products, "idea": idea,
                "placeholders": [f"price_{p['id']}" for p in products]}
        if repair_errors:
            data["repair_errors"] = repair_errors
        return self.call("builder.catalog", "cheap", prompts.CATALOG, data, CatalogOut, usage=usage, timeout_s=40)

    def checker_judge(self, text: str, facts: list[dict[str, Any]], usage: Usage | None = None) -> JudgeOut:
        return self.call("checker.judge", "strong", prompts.CHECKER_JUDGE, {"text": text, "facts": facts},
                         JudgeOut, usage=usage, timeout_s=20)

    def ledger_voice(self, transcript: str, products: list[dict[str, Any]], lang: str,
                     usage: Usage | None = None) -> LedgerDraftOut:
        data = {"transcript": transcript, "products": products, "lang": lang}
        return self.call("ledger.extract_voice", "cheap", prompts.LEDGER_VOICE, data, LedgerDraftOut,
                         usage=usage, timeout_s=10)

    def ledger_photo(self, image: bytes, products: list[dict[str, Any]], lang: str,
                     usage: Usage | None = None) -> LedgerDraftOut:
        data = {"products": products, "lang": lang}
        return self.call("ledger.extract_photo", "strong", prompts.LEDGER_PHOTO, data, LedgerDraftOut,
                         usage=usage, timeout_s=30, images=[image])

    def translate(self, text: str, target_lang: str, usage: Usage | None = None) -> TranslateOut:
        return self.call("translate", "cheap", prompts.TRANSLATE, {"text": text, "target_lang": target_lang},
                         TranslateOut, usage=usage, timeout_s=30, max_output_tokens=3000)


def _summary(state: dict[str, Any]) -> dict[str, Any]:
    """The parts of the state an LLM needs; no derived numbers, no identifiers."""
    keys = ("founder", "idea", "money", "products", "plan", "channels")
    return {k: state.get(k) for k in keys if k in state}

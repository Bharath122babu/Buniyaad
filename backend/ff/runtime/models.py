"""Model access for the v5 loop: tiers, retries, pictures for vision models, and record/replay cassettes.

- Tiers: small, cheap, strong (FF_AGENT_MODEL_SMALL/CHEAP/STRONG, as in v4) and vision (FF_AGENT_MODEL_VISION).
  L4 routing moves a task up one tier (small -> cheap -> strong); vision stays vision. The OpenAI-compatible
  provider always names the model it sends: a tier with no model of its own uses the nearest configured tier,
  upward first (small -> cheap -> strong), then downward; vision with no vision model uses the cheap tier's
  model (text only). The `model_called` event names the model that was sent.
- Retries (OpenCode's policy): a 429, a 5xx, a timeout or a dropped connection is retried after
  2 s * 2^n with jitter, at most 30 s, honouring Retry-After; at most MAX_ATTEMPTS attempts. A context
  overflow is never retried: the loop compacts the transcript instead.
- Vision: a screenshot goes to the model as an image content part only when the task's tier is `vision` and
  the provider sends pictures (FF_RUNTIME_VISION=1 with the OpenAI-compatible provider, native tool mode);
  otherwise the model gets the text observation (window, marks, notes) alone.
- Cassettes: FF_RUNTIME_RECORD=<dir> writes every model exchange to <dir>/<key>.json; FF_RUNTIME_REPLAY=<dir>
  answers every request from those files and fails loudly on a request it has no cassette for. The key is the
  SHA-256 of the model name, the messages and the tools, after removing what differs between two runs of the
  same work (random ids, timestamps, durations, pictures). A recorded answer that names an id from its request
  (a task id to wait for, a ref to read) gets the id that stands in the same place in this run's request.
"""
from __future__ import annotations

import hashlib
import json
from ff.agentsys import ledger
import os
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from ff.agentsys.config import AgentConfig, ConfigError
from ff.agentsys.providers import (ChatProvider, ChatResult, OpenAICompatProvider, ProviderError, ToolCall,
                                   _NoRedirect, estimate_tokens, load_provider)

from .recovery import CircuitBreaker, CircuitOpen

TIER_LADDER = ("small", "cheap", "strong")
MAX_ATTEMPTS = 5
BASE_DELAY_S = 2.0
MAX_DELAY_S = 30.0
_OVERFLOW = re.compile(r"context[_ ]length|context[_ ]window|maximum context|too many tokens|exceed_context_size|"
                       r"context size|prompt is too long", re.IGNORECASE)


class ModelError(RuntimeError):
    """The model could not give a usable answer (after retries, or a non-retryable failure)."""


class RetryableError(ModelError):
    def __init__(self, message: str, wait_s: float | None = None):
        super().__init__(message)
        self.wait_s = wait_s


class ProviderOutage(ModelError):
    """Every provider for this tier has its circuit open: the call is not made; try again after `wait_s`."""

    def __init__(self, message: str, wait_s: float):
        super().__init__(message)
        self.wait_s = wait_s


class ContextOverflow(ModelError):
    """The request is longer than the model's context window; never retried."""


@dataclass(frozen=True)
class ModelSettings:
    context_window: int = 32768
    max_tokens: int = 2048
    vision: bool = False
    vision_model: str | None = None
    concurrency: int = 4
    record_dir: Path | None = None
    replay_dir: Path | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "ModelSettings":
        e = os.environ if env is None else env

        def whole(name: str, default: int, lo: int, hi: int) -> int:
            raw = e.get(name, str(default)).strip()
            if not raw.isdigit() or not lo <= int(raw) <= hi:
                raise ConfigError(f"{name} must be a whole number from {lo} to {hi}")
            return int(raw)
        vision = e.get("FF_RUNTIME_VISION", "0").strip()
        if vision not in ("0", "1", ""):
            raise ConfigError("FF_RUNTIME_VISION must be 0 or 1")
        rec, rep = e.get("FF_RUNTIME_RECORD"), e.get("FF_RUNTIME_REPLAY")
        if rec and rep:
            raise ConfigError("set FF_RUNTIME_RECORD or FF_RUNTIME_REPLAY, not both")
        if rep and not Path(rep).is_dir():
            raise ConfigError("FF_RUNTIME_REPLAY must be an existing folder of cassettes")
        return cls(context_window=whole("FF_RUNTIME_CONTEXT_WINDOW", 32768, 2048, 2_000_000),
                   max_tokens=whole("FF_RUNTIME_MAX_TOKENS", 2048, 64, 200_000),
                   vision=vision == "1", vision_model=e.get("FF_AGENT_MODEL_VISION") or None,
                   concurrency=whole("FF_RUNTIME_MODEL_CONCURRENCY", 4, 1, 64),
                   record_dir=Path(rec) if rec else None, replay_dir=Path(rep) if rep else None)


def escalate(tier: str) -> str:
    """One tier up (small -> cheap -> strong); strong and vision stay where they are."""
    if tier in TIER_LADDER[:-1]:
        return TIER_LADDER[TIER_LADDER.index(tier) + 1]
    return tier


def image_message(png_b64: str, note: str = "The latest screenshot, with numbered marks drawn on it:") -> dict[str, Any]:
    """A user message carrying one picture as an OpenAI-style image content part."""
    return {"role": "user", "content": [{"type": "text", "text": note},
                                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{png_b64}"}}]}


def text_only(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The messages with every image part replaced by a short text, for providers that take no pictures."""
    out = []
    for m in messages:
        if isinstance(m.get("content"), list):
            texts = [p.get("text", "") if p.get("type") == "text" else "[a picture was here]" for p in m["content"]]
            out.append({**m, "content": "\n".join(t for t in texts if t)})
        else:
            out.append(m)
    return out


# ---- the OpenAI-compatible provider, one attempt per call ---------------------------------------

class V5OpenAIProvider(OpenAICompatProvider):
    """v4's OpenAI-compatible provider with v5's error handling: one attempt per call (the loop retries),
    typed errors (retryable with Retry-After, context overflow), the vision tier's model, and image parts
    passed through to servers that take them."""

    name = "openai_compat"

    def __init__(self, base_url: str, models: dict[str, str | None], allowed_hosts: tuple[str, ...],
                 tool_mode: str = "native", timeout_s: float = 120.0, *, supports_images: bool = False, key_env: str = "FF_AGENT_LLM_API_KEY"):
        super().__init__(base_url, models, allowed_hosts, tool_mode, timeout_s)
        self._key_env = key_env
        self._embed_url = base_url.rstrip("/") + "/embeddings"
        self.embed_model: str | None = None
        if not any(models.get(t) for t in TIER_LADDER):
            raise ConfigError("the OpenAI-compatible provider needs a model for at least one tier "
                              "(FF_AGENT_MODEL_SMALL, FF_AGENT_MODEL_CHEAP or FF_AGENT_MODEL_STRONG)")
        self.supports_images = supports_images and tool_mode == "native"

    def resolve(self, tier: str) -> tuple[str, str]:
        """(the tier whose model is sent, that model). A tier with no model takes the nearest configured one:
        upward first, so an escalation never goes to a weaker model while a stronger one exists, then downward.
        Vision with no vision model is the cheap tier's resolution."""
        if tier == "vision":
            if self._models.get("vision"):
                return "vision", str(self._models["vision"])
            tier = "cheap"
        if tier not in TIER_LADDER:
            tier = "cheap"
        i = TIER_LADDER.index(tier)
        for t in (*TIER_LADDER[i:], *reversed(TIER_LADDER[:i])):
            if self._models.get(t):
                return t, str(self._models[t])
        raise ModelError("no model is configured for any tier")   # __init__ refuses this; kept as a guard

    def model_for(self, tier: str) -> str:
        return self.resolve(tier)[1]

    def complete(self, *, messages: list[dict[str, Any]], tools: list[dict[str, Any]], tier: str,
                 max_tokens: int, agent: str) -> ChatResult:
        if not self.supports_images:
            messages = text_only(messages)
        used, _ = self.resolve(tier)
        return super().complete(messages=messages, tools=tools, tier=used, max_tokens=max_tokens, agent=agent)

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Embeddings from the endpoint's /embeddings (routing L1), only when FF_AGENT_MODEL_EMBED names a model."""
        if not self.embed_model:
            raise ModelError("no embedding model is configured (FF_AGENT_MODEL_EMBED)")
        out = self._post({"model": self.embed_model, "input": texts}, url=self._embed_url)
        data = out.get("data")
        if not isinstance(data, list) or len(data) != len(texts):
            raise ModelError("the embeddings answer has an unexpected shape")
        return [list(map(float, d["embedding"])) for d in sorted(data, key=lambda d: d.get("index", 0))]

    @ledger.metered
    def _post(self, body: dict[str, Any], url: str | None = None) -> dict[str, Any]:
        data = json.dumps(body, ensure_ascii=False).encode()
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        key = os.environ.get(self._key_env)
        if key:
            headers["Authorization"] = f"Bearer {key}"
        req = urllib.request.Request(url or self._url, data=data, headers=headers, method="POST")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        try:
            with opener.open(req, timeout=self._timeout) as resp:
                payload = resp.read(8_000_000)
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read(20_000).decode("utf-8", "replace")
            except Exception:  # noqa: BLE001 - the body is only for classifying the error
                pass
            if exc.code in (400, 413) and _OVERFLOW.search(detail):
                raise ContextOverflow(f"model server answered HTTP {exc.code}: the request is over the context window"
                                      ) from None
            if exc.code == 429 or exc.code >= 500:
                after = exc.headers.get("Retry-After") if exc.headers else None
                raise RetryableError(f"model server answered HTTP {exc.code}", _seconds(after)) from None
            raise ModelError(f"model server answered HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise RetryableError(f"model server unreachable: {type(reason).__name__}") from None
        try:
            out = json.loads(payload)
        except ValueError:
            raise ModelError("model server answered with something that is not JSON") from None
        if not isinstance(out, dict):
            raise ModelError("model server answered with an unexpected shape")
        return out


def _seconds(value: str | None) -> float | None:
    try:
        return max(0.0, float(value)) if value is not None else None
    except ValueError:
        return None


def build_provider(config: AgentConfig, settings: ModelSettings) -> ChatProvider:
    """The provider for v5: v5's scripted policies, the OpenAI-compatible one, or a module:factory plug-in."""
    if config.provider == "scripted":
        from .scripted import ScriptedPolicies
        return ScriptedPolicies()
    if config.provider == "openai_compat":
        if not config.llm_url:
            raise ConfigError("FF_AGENT_PROVIDER=openai_compat needs FF_AGENT_LLM_URL")
        models = dict(config.models)
        models["vision"] = settings.vision_model
        provider = V5OpenAIProvider(config.llm_url, models, config.allowed_hosts, config.tool_mode,
                                    supports_images=settings.vision)
        provider.embed_model = os.environ.get("FF_AGENT_MODEL_EMBED") or None
        return provider
    return load_provider(config)


def _has_model(provider: ChatProvider, tier: str) -> bool:
    models = getattr(provider, "_models", None)
    return bool(models.get(tier)) if isinstance(models, dict) else True


def build_recovery(config: AgentConfig, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """ModelClient keywords from the environment: `fallback` (FF_AGENT_MODEL_<TIER>_FALLBACK on the same
    endpoint), `local` (FF_LOCAL_LLM_URL + FF_LOCAL_LLM_MODEL: an OpenAI-compatible Ollama or llama.cpp server for
    the small tier), `local_first` (FF_LOCAL_SMALL_ALWAYS=1: routing, chatter and goal checks always local)."""
    e = os.environ if env is None else env
    out: dict[str, Any] = {}
    fallbacks = {t: (e.get(f"FF_AGENT_MODEL_{t.upper()}_FALLBACK") or None) for t in TIER_LADDER}
    if config.provider == "openai_compat" and config.llm_url and any(fallbacks.values()):
        out["fallback"] = V5OpenAIProvider(config.llm_url, dict(fallbacks), config.allowed_hosts, config.tool_mode)
    url, model = e.get("FF_LOCAL_LLM_URL", "").strip(), e.get("FF_LOCAL_LLM_MODEL", "").strip()
    if url and model:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        if host not in ("localhost", "127.0.0.1", "::1"):
            raise ConfigError("FF_LOCAL_LLM_URL must be on this computer (localhost, 127.0.0.1 or ::1)")
        out["local"] = V5OpenAIProvider(url, {"small": model}, (host,), config.tool_mode)
        out["local_first"] = e.get("FF_LOCAL_SMALL_ALWAYS", "0") == "1"
    out["breaker"] = CircuitBreaker(e)
    return out


def provider_sends_images(provider: ChatProvider) -> bool:
    return bool(getattr(provider, "supports_images", False))


# ---- cassettes ----------------------------------------------------------------------------------

_IDS = re.compile(r"\b(?:t|run|ap|g|call|tc|bb)_[0-9a-f]{6,}\b")
_TIMES = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?")
_DURATIONS = re.compile(r"\b\d+(?:\.\d+)?\s?(?:s|ms|seconds)\b")
_MS = re.compile(r'(\\?"(?:ms|seconds|elapsed|duration|duration_ms|took)\\?"): ?[\d.]+')
_B64 = re.compile(r"data:image/png;base64,[A-Za-z0-9+/=]+|[A-Za-z0-9+/]{400,}={0,2}")
_TMP = re.compile(r"/tmp/[^\s\"']+")
_LEFT = re.compile(r'(tokens_left|tool_calls_left)(\\?"): ?\d+')   # also inside a JSON string (escaped quotes)


def normalize(text: str) -> str:
    """Remove what differs between two runs of the same work, so cassettes match."""
    # Windows scratch folders and generated diff clocks vary between runs.
    text = re.sub(r"ff-scratch-[a-zA-Z0-9_-]+(?=\\)", "ff-scratch-<tmp>", text)
    text = re.sub(r"(diff\\+)\d{6}(?=-(?:before|after)-)", r"\1<time>", text)
    for rx, repl in ((_B64, "<image>"), (_IDS, "<id>"), (_TIMES, "<time>"), (_MS, r'\1: 0'),
                     (_LEFT, r'\1\2: 0'), (_DURATIONS, "<duration>"), (_TMP, "<tmp>")):
        text = rx.sub(repl, text)
    return text


def _request_text(model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> str:
    return json.dumps({"model": model, "messages": messages,
                       "tools": [{"name": t["name"], "input_schema": t.get("input_schema")} for t in tools]},
                      ensure_ascii=False, sort_keys=True, default=str)


def cassette_key(model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> tuple[str, str]:
    """(key, normalized request text) for a model exchange."""
    norm = normalize(_request_text(model, messages, tools))
    return hashlib.sha256(norm.encode()).hexdigest(), norm


def request_ids(model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> list[str]:
    """The run-specific ids in a request, in order: replay maps the recorded ones onto these."""
    text = _B64.sub("<image>", _request_text(model, messages, tools))
    return _IDS.findall(text)


def _remap(value: Any, mapping: dict[str, str]) -> Any:
    """`value` with every recorded id replaced by the id it stands for in this run."""
    if not mapping:
        return value
    if isinstance(value, str):
        return _IDS.sub(lambda m: mapping.get(m.group(0), m.group(0)), value)
    if isinstance(value, list):
        return [_remap(v, mapping) for v in value]
    if isinstance(value, dict):
        return {k: _remap(v, mapping) for k, v in value.items()}
    return value


class CassetteMissing(ModelError):
    """Replay found no cassette for a request (the work differs from what was recorded)."""


def _result_json(r: ChatResult) -> dict[str, Any]:
    return {"content": r.content, "tool_calls": [{"id": c.id, "name": c.name, "arguments": c.arguments}
                                                 for c in r.tool_calls],
            "tokens_in": r.tokens_in, "tokens_out": r.tokens_out, "cached_tokens": r.cached_tokens}


def _result_from(d: Mapping[str, Any]) -> ChatResult:
    return ChatResult(content=d.get("content"), tool_calls=[ToolCall(c["id"], c["name"], c.get("arguments"))
                                                            for c in d.get("tool_calls") or []],
                      tokens_in=int(d.get("tokens_in") or 0), tokens_out=int(d.get("tokens_out") or 0),
                      cached_tokens=d.get("cached_tokens"))


# ---- the client the loop uses -------------------------------------------------------------------

class ModelClient:
    """One call path for every agent: concurrency limit, retries, cassettes, usage numbers."""

    def __init__(self, provider: ChatProvider, settings: ModelSettings, *,
                 sleep: Callable[[float], None] = time.sleep, rand: Callable[[], float] = random.random,
                 on_retry: Callable[[int, float, str], None] | None = None, fallback: ChatProvider | None = None,
                 local: ChatProvider | None = None, local_first: bool = False,
                 breaker: CircuitBreaker | None = None):
        self.provider, self.settings = provider, settings
        self._sem = threading.BoundedSemaphore(settings.concurrency)
        self.sleep, self.rand = sleep, rand
        self.on_retry = on_retry
        #: Recovery (docs/V1_01_PLAN.md section 12): the same tier's fallback model, then the next tier up; a
        #: circuit per provider; the small tier on a local model when one is configured (always, with
        #: `local_first`, or while the main provider's circuit is open).
        self.fallback, self.local, self.local_first = fallback, local, local_first
        self.breaker = breaker or CircuitBreaker({})

    @property
    def sends_images(self) -> bool:
        """Does a vision-tier request carry the screenshot? In replay, as recorded (FF_RUNTIME_VISION)."""
        if self.settings.replay_dir is not None:
            return self.settings.vision
        return provider_sends_images(self.provider)

    def model_name(self, tier: str) -> str:
        fn = getattr(self.provider, "model_for", None)
        return str(fn(tier)) if callable(fn) else f"{self.provider.name}:{tier}"

    def delay(self, attempt: int, retry_after: float | None) -> float:
        """Seconds to wait before attempt `attempt + 1` (attempt counts from 0)."""
        if retry_after is not None:
            return min(MAX_DELAY_S, retry_after)
        base = min(MAX_DELAY_S, BASE_DELAY_S * (2 ** attempt))
        return min(MAX_DELAY_S, base * (0.5 + 0.5 * self.rand()))

    @staticmethod
    def provider_key(provider: ChatProvider) -> str:
        return f"{getattr(provider, 'name', 'provider')}@{getattr(provider, '_url', '') or id(provider)}"

    def _chain(self, tier: str) -> list[tuple[ChatProvider, str, str]]:
        """(provider, tier, label) in the order to try them."""
        chain: list[tuple[ChatProvider, str, str]] = []
        if tier == "small" and self.local is not None and self.local_first:
            chain.append((self.local, "small", "local_model"))
        chain.append((self.provider, tier, "primary"))
        if self.fallback is not None and _has_model(self.fallback, tier):
            chain.append((self.fallback, tier, "fallback_model"))
        up = escalate(tier)
        if up != tier:
            chain.append((self.provider, up, "next_tier"))
        if tier == "small" and self.local is not None and not self.local_first:
            chain.append((self.local, "small", "local_model"))
        return chain

    def complete(self, *, agent: str, tier: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
                 max_tokens: int, on_retry: Callable[[int, float, str], None] | None = None,
                 on_recovery: Callable[[dict[str, Any]], None] | None = None) -> ChatResult:
        """One answer: the replay cassette, else the first provider in the recovery chain that answers. A
        `recovery {kind, action}` dict goes to `on_recovery` for every step down the chain and circuit change."""
        if self.settings.replay_dir is not None:
            return self._complete_one(self.provider, agent=agent, tier=tier, messages=messages, tools=tools,
                                      max_tokens=max_tokens, on_retry=on_retry)
        tell = on_recovery or (lambda info: None)
        last: Exception | None = None
        waits: list[float] = []
        for provider, use_tier, label in self._chain(tier):
            key = self.provider_key(provider)
            try:
                self.breaker.check(key)
            except CircuitOpen as exc:
                waits.append(exc.wait_s)
                last = exc
                continue
            if label != "primary" and last is not None:
                tell({"kind": "model_failure", "action": label, "tier": use_tier, "error": str(last)[:300]})
            try:
                result = self._complete_one(provider, agent=agent, tier=use_tier, messages=messages, tools=tools,
                                            max_tokens=max_tokens, on_retry=on_retry, route_label=label)
            except (ContextOverflow, CassetteMissing):
                raise
            except ModelError as exc:
                last = exc
                if self.breaker.failure(key):
                    tell({"kind": "provider_outage", "action": "circuit_open", "provider": key.split("@")[0],
                          "open_s": self.breaker.open_s})
                continue
            self.breaker.success(key)
            return result
        if waits and isinstance(last, CircuitOpen):
            raise ProviderOutage(str(last), min(waits))
        raise ModelError(str(last) if last else "no model answered")

    def _complete_one(self, provider: ChatProvider, *, agent: str, tier: str, messages: list[dict[str, Any]],
                      tools: list[dict[str, Any]], max_tokens: int,
                      on_retry: Callable[[int, float, str], None] | None = None, route_label: str = "primary") -> ChatResult:
        fn = getattr(provider, "model_for", None)
        model = str(fn(tier)) if callable(fn) else f"{provider.name}:{tier}"
        key, norm = cassette_key(model, messages, tools)
        if self.settings.replay_dir is not None:
            path = self.settings.replay_dir / f"{key}.json"
            if not path.is_file():
                raise CassetteMissing(f"no cassette {key[:12]} for {agent}'s request; record this run again")
            tape = json.loads(path.read_text(encoding="utf-8"))
            now = request_ids(model, messages, tools)
            mapping = {old: new for old, new in zip(tape.get("ids", []), now, strict=False) if old != new}
            return _result_from(_remap(tape["response"], mapping))
        last: Exception | None = None
        for attempt in range(MAX_ATTEMPTS):
            try:
                with self._sem:
                    a = ledger.attempt_number.set(attempt)
                    r = ledger.route.set(route_label)
                    try:
                        result = provider.complete(messages=messages, tools=tools, tier=tier,
                                               max_tokens=max_tokens, agent=agent)
                    finally:
                        ledger.route.reset(r)
                        ledger.attempt_number.reset(a)
                break
            except ContextOverflow:
                raise
            except RetryableError as exc:
                last = exc
                if attempt == MAX_ATTEMPTS - 1:
                    raise ModelError(f"{exc} (gave up after {MAX_ATTEMPTS} attempts)") from None
                wait = self.delay(attempt, exc.wait_s)
                for cb in (on_retry, self.on_retry):
                    if cb is not None:
                        cb(attempt + 1, wait, str(exc))
                self.sleep(wait)
            except ProviderError as exc:   # a v4 or plug-in provider: its own retries already ran
                raise ModelError(str(exc)) from None
        else:  # pragma: no cover - the loop always breaks or raises
            raise ModelError(str(last))
        if not result.tokens_in:
            result.tokens_in = estimate_tokens(json.dumps([messages, tools], ensure_ascii=False, default=str))
        if self.settings.record_dir is not None:
            self.settings.record_dir.mkdir(parents=True, exist_ok=True)
            (self.settings.record_dir / f"{key}.json").write_text(json.dumps(
                {"agent": agent, "tier": tier, "model": model, "request": norm,
                 "ids": request_ids(model, messages, tools), "response": _result_json(result)},
                ensure_ascii=False, indent=1), encoding="utf-8")
        return result

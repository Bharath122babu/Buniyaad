"""Chat providers for the agent loop (contract: "Provider protocol").

`ScriptedProvider` is the offline default: deterministic agents (in
`scripted.py`) that read the same messages a model would and answer with
real tool calls. `OpenAICompatProvider` talks to any OpenAI-compatible
`/chat/completions` server with plain urllib.

Invariants:
- Transcripts use canonical tool names ("ledger.query"); only the wire
  format of a provider may rename them.
- `OpenAICompatProvider` refuses any host outside the allow-list when it is
  built (ConfigError at startup) and again before every call, and never puts
  the API key in an error or log.
- A 429 or 5xx answer is retried at most MAX_RETRIES times, waiting
  Retry-After (capped at MAX_RETRY_WAIT_S) or a short backoff; nothing else
  is retried.
"""
from __future__ import annotations

import importlib
import json
from ff.agentsys import ledger
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol, runtime_checkable
from urllib.parse import urlsplit

from .config import AgentConfig, ConfigError


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] | None   # None: the model sent arguments that are not a JSON object
    raw: str | None = None             # what it sent then, for the runtime's lenient repair


@dataclass
class ChatResult:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    cached_tokens: int | None = None   # prompt tokens the server read from its cache, when it says so


class ProviderError(RuntimeError):
    """The model could not be reached or answered with something unusable."""


@runtime_checkable
class ChatProvider(Protocol):
    name: str

    def complete(self, *, messages: list[dict[str, Any]], tools: list[dict[str, Any]], tier: str,
                 max_tokens: int, agent: str) -> ChatResult: ...


def estimate_tokens(text: str) -> int:
    """About four characters a token; used when a server reports no usage."""
    return max(1, len(text) // 4)


class ScriptedProvider:
    """Deterministic offline agents; the same messages always give the same answer."""

    name = "scripted"
    stub_old_results = False   # the scripted agents read their whole history; tokens cost nothing here

    def complete(self, *, messages: list[dict[str, Any]], tools: list[dict[str, Any]], tier: str,
                 max_tokens: int, agent: str) -> ChatResult:
        from .scripted import respond
        result = respond(agent, messages, {t["name"] for t in tools})
        sent = json.dumps(messages, ensure_ascii=False)
        said = (result.content or "") + json.dumps([c.arguments for c in result.tool_calls], ensure_ascii=False)
        result.tokens_in, result.tokens_out = estimate_tokens(sent), estimate_tokens(said)
        return result


# ---- OpenAI-compatible -----------------------------------------------------------

ENVELOPE = (
    "\n\n# How to act\nReply with exactly one JSON object and nothing else:\n"
    '{"action": "<tool name>", "arguments": {...}} to call a tool, or\n'
    '{"action": "finish", "arguments": <your final output object>} when done.\n'
    "Tools (name: description; JSON Schema of arguments):\n"
)


def wire_name(name: str) -> str:
    """OpenAI function names allow [a-zA-Z0-9_-]; dots become double underscores."""
    return name.replace(".", "__")


def canonical_name(name: str) -> str:
    return name.replace("__", ".")


MAX_RETRIES = 2
MAX_RETRY_WAIT_S = 10.0
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})


class _Retryable(Exception):
    def __init__(self, error: "ProviderError", wait_s: float | None):
        super().__init__(str(error))
        self.error, self.wait_s = error, wait_s


def retry_after(value: str | None) -> float | None:
    """Seconds from a Retry-After header in delta-seconds form; None when absent or a date."""
    try:
        return max(0.0, float(value)) if value is not None else None
    except ValueError:
        return None


class OpenAICompatProvider:
    name = "openai_compat"

    def __init__(self, base_url: str, models: dict[str, str | None], allowed_hosts: tuple[str, ...],
                 tool_mode: str = "native", timeout_s: float = 120.0, sleep: Callable[[float], None] = time.sleep):
        parts = urlsplit(base_url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ConfigError("FF_AGENT_LLM_URL must be an http(s) URL")
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._host = parts.hostname.lower()
        if self._host not in allowed_hosts:
            raise ConfigError(f"FF_AGENT_LLM_URL host {self._host!r} is not in FF_AGENT_ALLOWED_HOSTS")
        self._models = models
        self._allowed = allowed_hosts
        self._mode = tool_mode
        self._timeout = timeout_s
        self._sleep = sleep

    def complete(self, *, messages: list[dict[str, Any]], tools: list[dict[str, Any]], tier: str,
                 max_tokens: int, agent: str) -> ChatResult:
        if self._host not in self._allowed:
            raise ProviderError(f"host {self._host!r} is not in FF_AGENT_ALLOWED_HOSTS; refusing to call it")
        body: dict[str, Any] = {"max_tokens": max_tokens, "temperature": 0}
        if self._models.get(tier):
            body["model"] = self._models[tier]
        if self._mode == "native":
            body["messages"] = [_native_message(m) for m in messages]
            if tools:
                body["tools"] = [{"type": "function", "function": {
                    "name": wire_name(t["name"]), "description": t["description"],
                    "parameters": t["input_schema"]}} for t in tools]
                body["tool_choice"] = "auto"
        else:
            body["messages"] = _structured_messages(messages, tools)
        token = ledger.agent_name.set(agent)
        try:
            raw = self._post(body)
        finally:
            ledger.agent_name.reset(token)
        return self._parse(raw, body)

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        for attempt in range(MAX_RETRIES + 1):
            try:
                token = ledger.attempt_number.set(attempt)
                try:
                    return self._post_once(body)
                finally:
                    ledger.attempt_number.reset(token)
            except _Retryable as exc:
                if attempt == MAX_RETRIES:
                    raise exc.error from None
                wait = exc.wait_s if exc.wait_s is not None else 0.5 * 2 ** attempt
                self._sleep(min(wait, MAX_RETRY_WAIT_S))
        raise AssertionError("unreachable")

    @ledger.metered
    def _post_once(self, body: dict[str, Any]) -> dict[str, Any]:
        data = json.dumps(body, ensure_ascii=False).encode()
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        key = os.environ.get("FF_AGENT_LLM_API_KEY")
        if key:
            headers["Authorization"] = f"Bearer {key}"
        req = urllib.request.Request(self._url, data=data, headers=headers, method="POST")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        try:
            with opener.open(req, timeout=self._timeout) as resp:
                payload = resp.read(8_000_000)
        except urllib.error.HTTPError as exc:
            error = ProviderError(f"model server answered HTTP {exc.code}")
            if exc.code in RETRY_STATUSES:
                raise _Retryable(error, retry_after(exc.headers.get("Retry-After") if exc.headers else None)) from None
            raise error from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise ProviderError(f"model server unreachable: {type(reason).__name__}") from None
        try:
            out = json.loads(payload)
        except ValueError:
            raise ProviderError("model server answered with something that is not JSON") from None
        if not isinstance(out, dict):
            raise ProviderError("model server answered with an unexpected shape")
        return out

    def _parse(self, raw: dict[str, Any], body: dict[str, Any]) -> ChatResult:
        try:
            message = raw["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            raise ProviderError("model server answered without choices[0].message") from None
        content = message.get("content")
        usage = raw.get("usage") or {}
        tokens_in = int(usage.get("prompt_tokens") or estimate_tokens(json.dumps(body)))
        tokens_out = int(usage.get("completion_tokens") or estimate_tokens(json.dumps(message)))
        details = usage.get("prompt_tokens_details") or {}
        cached = details.get("cached_tokens") if isinstance(details, dict) else None
        if self._mode == "structured":
            result = parse_envelope(content or "")
        else:
            calls = []
            for i, c in enumerate(message.get("tool_calls") or []):
                fn = c.get("function") or {}
                args = _json_object(fn.get("arguments"))
                raw = fn.get("arguments") if args is None and isinstance(fn.get("arguments"), str) else None
                calls.append(ToolCall(id=str(c.get("id") or f"call_{i}"), name=canonical_name(str(fn.get("name", ""))),
                                      arguments=args, raw=raw[:20000] if raw else None))
            result = ChatResult(content=content, tool_calls=calls)
        result.tokens_in, result.tokens_out = tokens_in, tokens_out
        result.cached_tokens = int(cached) if isinstance(cached, (int, float)) and not isinstance(cached, bool) else None
        return result


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect could leave the allow-listed host, so none is followed."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401, ANN001
        raise ProviderError(f"model server redirected (HTTP {code}); redirects are not followed")


def _json_object(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value or "{}")
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _native_message(m: dict[str, Any]) -> dict[str, Any]:
    if m["role"] == "assistant" and m.get("tool_calls"):
        return {"role": "assistant", "content": m.get("content"), "tool_calls": [
            {"id": c["id"], "type": "function",
             "function": {"name": wire_name(c["name"]), "arguments": json.dumps(c["arguments"], ensure_ascii=False)}}
            for c in m["tool_calls"]]}
    if m["role"] == "tool":
        return {"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]}
    return {"role": m["role"], "content": m["content"]}


def _structured_messages(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tool calls as JSON envelopes in plain chat, for servers without native tool calling."""
    catalog = "\n".join(f"- {t['name']}: {t['description']}; {json.dumps(t['input_schema'])}" for t in tools)
    out: list[dict[str, Any]] = []
    for m in messages:
        if m["role"] == "system":
            out.append({"role": "system", "content": m["content"] + ENVELOPE + (catalog or "(no tools)")})
        elif m["role"] == "assistant" and m.get("tool_calls"):
            c = m["tool_calls"][0]
            out.append({"role": "assistant", "content": json.dumps({"action": c["name"], "arguments": c["arguments"]},
                                                                   ensure_ascii=False)})
        elif m["role"] == "tool":
            out.append({"role": "user", "content": f"<tool_result name=\"{m.get('name', '')}\">{m['content']}</tool_result>"})
        else:
            out.append({"role": m["role"], "content": m["content"]})
    return out


def parse_envelope(text: str) -> ChatResult:
    """`{"action": ..., "arguments": ...}` from a structured-mode reply; "finish" becomes final content."""
    obj = first_json_object(text)
    if obj is None or not isinstance(obj.get("action"), str):
        return ChatResult(content=text)
    args = obj.get("arguments")
    if obj["action"] == "finish":
        return ChatResult(content=json.dumps(args, ensure_ascii=False))
    return ChatResult(content=None, tool_calls=[ToolCall(id="call_0", name=obj["action"],
                                                         arguments=args if isinstance(args, dict) else None)])


def first_json_object(text: str) -> dict[str, Any] | None:
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch == "{":
            try:
                obj, _ = decoder.raw_decode(text, i)
            except ValueError:
                continue
            if isinstance(obj, dict):
                return obj
    return None


def load_provider(config: AgentConfig) -> ChatProvider:
    """The provider FF_AGENT_PROVIDER names; raises ConfigError if it cannot be built."""
    kind = config.provider
    if kind == "scripted":
        return ScriptedProvider()
    if kind == "openai_compat":
        if not config.llm_url:
            raise ConfigError("FF_AGENT_PROVIDER=openai_compat needs FF_AGENT_LLM_URL")
        return OpenAICompatProvider(config.llm_url, config.models, config.allowed_hosts, config.tool_mode)
    module_name, _, attr = kind.partition(":")
    if not attr:
        raise ConfigError("FF_AGENT_PROVIDER must be scripted, openai_compat or module:factory")
    try:
        provider = getattr(importlib.import_module(module_name), attr)()
    except (ImportError, AttributeError) as exc:
        raise ConfigError(f"cannot load provider {kind!r}: {type(exc).__name__}") from exc
    if not isinstance(provider, ChatProvider):
        raise ConfigError(f"{kind} did not return an object with name and complete()")
    return provider

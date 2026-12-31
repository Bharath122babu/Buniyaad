"""A ready-made LLM client for any HTTP endpoint that speaks the widely used
"chat completions" JSON format (many hosted providers and local servers do).
Standard library only. Configure it with environment variables you set yourself:

    FF_LLM_CLIENT=examples.chat_completions_client:make
    FF_LLM_BASE_URL=https://your-endpoint/v1     # the part before /chat/completions
    FF_LLM_API_KEY=...                           # sent as a Bearer token; leave unset for local servers
    FF_LLM_MODEL_STRONG=...  FF_LLM_MODEL_CHEAP=...  FF_LLM_MODEL_SMALL=...
    FF_LLM_JSON_MODE=json_schema | json_object | none   (default json_object)

If your provider uses another format, start from template_client.py instead.
"""
from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from typing import Any, Callable

from ff.providers.llm import LLMError, LLMRequest, LLMResponse

Transport = Callable[[urllib.request.Request, float], bytes]


def _urlopen(req: urllib.request.Request, timeout: float) -> bytes:
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (the URL is your own setting)
        return resp.read()


class ChatCompletionsLLM:
    def __init__(self, base_url: str, api_key: str | None, models: dict[str, str], json_mode: str = "json_object",
                 transport: Transport = _urlopen) -> None:
        if not base_url:
            raise ValueError("FF_LLM_BASE_URL is not set")
        missing = [tier for tier, m in models.items() if not m]
        if missing:
            raise ValueError(f"set FF_LLM_MODEL_{missing[0].upper()}")
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.api_key = api_key
        self.models = models
        self.json_mode = json_mode
        self.transport = transport

    def payload(self, request: LLMRequest) -> dict[str, Any]:
        messages: list[dict[str, Any]] = []
        for i, m in enumerate(request.messages):
            content: Any = m.content
            # The photo goes with the first user message, as an inline data URL.
            if request.images and m.role == "user" and i == 1:
                content = [{"type": "text", "text": m.content}] + [
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(img).decode()}}
                    for img in request.images
                ]
            messages.append({"role": m.role, "content": content})
        if self.json_mode != "json_schema":
            # Without schema mode, put the schema in the prompt so the model knows the shape.
            messages[0] = {"role": "system", "content": request.messages[0].content
                           + "\n\nReply with one JSON object matching this JSON Schema:\n"
                           + json.dumps(request.json_schema, ensure_ascii=False)}
        body: dict[str, Any] = {
            "model": self.models[request.tier],
            "messages": messages,
            "max_tokens": request.max_output_tokens,
            "temperature": request.temperature,
        }
        if self.json_mode == "json_object":
            body["response_format"] = {"type": "json_object"}
        elif self.json_mode == "json_schema":
            body["response_format"] = {"type": "json_schema", "json_schema": {
                "name": request.function.replace(".", "_"), "schema": request.json_schema}}
        return body

    def complete(self, request: LLMRequest) -> LLMResponse:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(self.url, data=json.dumps(self.payload(request)).encode(), headers=headers, method="POST")
        try:
            raw = self.transport(req, request.timeout_s)
        except urllib.error.HTTPError as exc:
            raise LLMError(f"HTTP {exc.code} from the LLM endpoint") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise LLMError(f"could not reach the LLM endpoint: {exc}") from exc
        try:
            data = json.loads(raw)
            text = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError("unexpected reply shape from the LLM endpoint") from exc
        usage = data.get("usage") or {}
        return LLMResponse(text=text or "", input_tokens=int(usage.get("prompt_tokens", 0)),
                           output_tokens=int(usage.get("completion_tokens", 0)), model=str(data.get("model", "")))


def make() -> ChatCompletionsLLM:
    return ChatCompletionsLLM(
        base_url=os.environ.get("FF_LLM_BASE_URL", ""),
        api_key=os.environ.get("FF_LLM_API_KEY") or None,
        models={tier: os.environ.get(f"FF_LLM_MODEL_{tier.upper()}", "") for tier in ("strong", "cheap", "small")},
        json_mode=os.environ.get("FF_LLM_JSON_MODE", "json_object"),
    )

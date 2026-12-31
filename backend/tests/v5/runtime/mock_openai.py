"""A test-only OpenAI-compatible server on 127.0.0.1 (http.server), so the OpenAI provider path is tested end to
end without a model.

`POST /v1/chat/completions` turns the wire request back into the runtime's canonical messages, asks the v5
scripted policy of the agent named in the system prompt for its answer, and returns it as real OpenAI JSON:
`choices[0].message.tool_calls[].function.{name, arguments}` with wire names (dots as `__`) and JSON-string
arguments, plus `usage`. Every request body is kept in `requests`; `fail` holds canned error answers
(status, headers, body) that are sent first, one per request.
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from ff.agentsys.providers import canonical_name, wire_name
from ff.runtime.scripted import ScriptedPolicies


def canonical_messages(wire: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for m in wire:
        if m.get("role") == "assistant" and m.get("tool_calls"):
            out.append({"role": "assistant", "content": m.get("content"), "tool_calls": [
                {"id": c["id"], "name": canonical_name(c["function"]["name"]),
                 "arguments": json.loads(c["function"]["arguments"] or "{}")} for c in m["tool_calls"]]})
        elif m.get("role") == "tool":
            out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
        else:
            out.append({"role": m["role"], "content": m.get("content")})
    return out


def agent_of(wire: list[dict[str, Any]]) -> str:
    first = wire[0].get("content") if wire else ""
    if isinstance(first, str) and first.startswith("# Agent: "):
        return first.split("\n", 1)[0][len("# Agent: "):].strip()
    return ""


class MockOpenAI:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.fail: list[tuple[int, dict[str, str], dict[str, Any]]] = []
        self.policies = ScriptedPolicies()
        self._lock = threading.Lock()
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:   # keep test output clean
                pass

            def do_POST(self) -> None:  # noqa: N802 - http.server's naming
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                status, headers, payload = mock.answer(self.path, body)
                data = json.dumps(payload).encode()
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def answer(self, path: str, body: dict[str, Any]) -> tuple[int, dict[str, str], dict[str, Any]]:
        with self._lock:
            self.requests.append(body)
            if self.fail:
                return self.fail.pop(0)
        if path != "/v1/chat/completions":
            return 404, {}, {"error": {"message": "not found"}}
        messages = canonical_messages(body["messages"])
        tools = [{"name": canonical_name(t["function"]["name"]), "description": t["function"].get("description", ""),
                  "input_schema": t["function"].get("parameters", {})} for t in body.get("tools") or []]
        result = self.policies.complete(messages=messages, tools=tools, tier="", max_tokens=body.get("max_tokens", 0),
                                        agent=agent_of(body["messages"]))
        message: dict[str, Any] = {"role": "assistant", "content": result.content}
        if result.tool_calls:
            message["tool_calls"] = [{"id": c.id, "type": "function", "function": {
                "name": wire_name(c.name), "arguments": json.dumps(c.arguments)}} for c in result.tool_calls]
        return 200, {}, {"id": "chatcmpl-mock", "object": "chat.completion", "model": body.get("model", "mock"),
                         "choices": [{"index": 0, "message": message,
                                      "finish_reason": "tool_calls" if result.tool_calls else "stop"}],
                         "usage": {"prompt_tokens": result.tokens_in, "completion_tokens": result.tokens_out,
                                   "total_tokens": result.tokens_in + result.tokens_out,
                                   "prompt_tokens_details": {"cached_tokens": 0}}}

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def __enter__(self) -> "MockOpenAI":
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()

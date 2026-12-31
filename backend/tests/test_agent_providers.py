"""Providers: scripted determinism, the OpenAI-compatible client against a local server, loading."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

from ff.agentsys.config import AgentConfig, ConfigError
from ff.agentsys.engine import context_message
from ff.agentsys.providers import (ChatResult, OpenAICompatProvider, ProviderError, ScriptedProvider, load_provider,
                                   parse_envelope)

TOOLS = [{"name": "ledger.query", "description": "Her ledger.", "input_schema": {"type": "object"}}]


def _router_messages(text: str) -> list[dict[str, Any]]:
    return [{"role": "system", "content": "rules"},
            {"role": "user", "content": context_message({"goal": text, "language": "hi", "today": "2026-12-29",
                                                         "features": {"workspace": False}})}]


def test_scripted_is_deterministic_and_counts_tokens():
    p = ScriptedProvider()
    a = p.complete(messages=_router_messages("thela lagaun?"), tools=[], tier="small", max_tokens=100, agent="Router")
    b = p.complete(messages=_router_messages("thela lagaun?"), tools=[], tier="small", max_tokens=100, agent="Router")
    assert a == b and a.tokens_in > 0 and a.tokens_out > 0
    assert json.loads(a.content)["template"] == "rent_stall"


def test_scripted_router_asks_when_unclear():
    out = ScriptedProvider().complete(messages=_router_messages("namaste"), tools=[], tier="small", max_tokens=100,
                                      agent="Router")
    assert out.content is None and out.tool_calls[0].name == "founder.ask"


class _Server:
    """A local OpenAI-compatible server that records requests and replies with a canned body."""

    def __init__(self, reply: dict[str, Any], status: int = 200):
        self.requests: list[dict[str, Any]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append({"path": self.path, "body": body, "auth": self.headers.get("Authorization")})
                data = json.dumps(reply).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_: Any) -> None:
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.httpd.shutdown()


def test_openai_native_request_and_response(monkeypatch):
    monkeypatch.setenv("FF_AGENT_LLM_API_KEY", "sk-test-123")
    server = _Server({"choices": [{"message": {"content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "ledger__query", "arguments": '{"kind": "summary"}'}}]}}],
        "usage": {"prompt_tokens": 120, "completion_tokens": 7}})
    try:
        p = OpenAICompatProvider(server.url, {"small": "tiny-model", "cheap": None, "strong": None},
                                 ("127.0.0.1",), "native")
        transcript = [{"role": "user", "content": "hi"},
                      {"role": "assistant", "content": None, "tool_calls": [
                          {"id": "c0", "name": "state.read", "arguments": {"paths": ["/money"]}}]},
                      {"role": "tool", "tool_call_id": "c0", "name": "state.read", "content": "{}"}]
        out = p.complete(messages=transcript, tools=TOOLS, tier="small", max_tokens=50, agent="Bookkeeper")
    finally:
        server.close()
    req = server.requests[0]
    assert req["path"] == "/v1/chat/completions" and req["auth"] == "Bearer sk-test-123"
    assert req["body"]["model"] == "tiny-model" and req["body"]["tools"][0]["function"]["name"] == "ledger__query"
    assert req["body"]["messages"][1]["tool_calls"][0]["function"]["name"] == "state__read"
    assert out.tool_calls[0].name == "ledger.query" and out.tool_calls[0].arguments == {"kind": "summary"}
    assert (out.tokens_in, out.tokens_out) == (120, 7)


def test_openai_structured_mode_envelope():
    server = _Server({"choices": [{"message": {"content": 'Sure. {"action": "finish", "arguments": {"x": 1}}'}}]})
    try:
        p = OpenAICompatProvider(server.url, {"small": None, "cheap": None, "strong": None}, ("127.0.0.1",), "structured")
        out = p.complete(messages=[{"role": "system", "content": "S"}, {"role": "user", "content": "U"}], tools=TOOLS,
                         tier="cheap", max_tokens=50, agent="Analyst")
    finally:
        server.close()
    body = server.requests[0]["body"]
    assert "tools" not in body and "model" not in body and server.requests[0]["auth"] is None
    assert "ledger.query" in body["messages"][0]["content"] and '"action"' in body["messages"][0]["content"]
    assert json.loads(out.content) == {"x": 1} and out.tool_calls == [] and out.tokens_in > 0


def test_envelope_tool_call_and_bad_arguments():
    call = parse_envelope('{"action": "finance.calc", "arguments": {"op": "margin"}}')
    assert call.tool_calls[0].name == "finance.calc" and call.tool_calls[0].arguments == {"op": "margin"}
    assert parse_envelope('{"action": "x", "arguments": "nope"}').tool_calls[0].arguments is None
    assert parse_envelope("no json here") == ChatResult(content="no json here")


def test_openai_refuses_hosts_outside_the_allow_list():
    with pytest.raises(ConfigError, match="not in FF_AGENT_ALLOWED_HOSTS"):   # at startup, not mid-goal
        OpenAICompatProvider("https://api.example.com/v1", {"small": None, "cheap": None, "strong": None},
                             ("127.0.0.1", "localhost"), "native")
    with pytest.raises(ConfigError):
        load_provider(AgentConfig(provider="openai_compat", llm_url="https://api.example.com/v1"))
    p = OpenAICompatProvider("http://127.0.0.1:9/v1", {"small": None, "cheap": None, "strong": None},
                             ("127.0.0.1",), "native")
    p._allowed = ("localhost",)    # the per-call check stays as a second line
    with pytest.raises(ProviderError, match="not in FF_AGENT_ALLOWED_HOSTS"):
        p.complete(messages=[], tools=[], tier="small", max_tokens=10, agent="Router")


def test_openai_http_errors_do_not_leak_the_key(monkeypatch):
    monkeypatch.setenv("FF_AGENT_LLM_API_KEY", "sk-secret-999")
    server = _Server({"error": "boom"}, status=500)
    try:
        p = OpenAICompatProvider(server.url, {"small": None, "cheap": None, "strong": None}, ("127.0.0.1",), "native")
        with pytest.raises(ProviderError) as exc:
            p.complete(messages=[], tools=[], tier="small", max_tokens=10, agent="Router")
    finally:
        server.close()
    assert "HTTP 500" in str(exc.value) and "sk-secret" not in str(exc.value)


def make_custom_provider() -> ScriptedProvider:
    """Factory used through FF_AGENT_PROVIDER=module:factory."""
    p = ScriptedProvider()
    p.name = "custom"
    return p


def test_load_provider_variants():
    assert load_provider(AgentConfig()).name == "scripted"
    assert load_provider(AgentConfig(provider="tests.test_agent_providers:make_custom_provider")).name == "custom"
    with pytest.raises(ConfigError):
        load_provider(AgentConfig(provider="openai_compat"))
    with pytest.raises(ConfigError):
        load_provider(AgentConfig(provider="no_such_module:factory"))
    with pytest.raises(ConfigError):
        load_provider(AgentConfig(provider="what"))


def test_config_from_env(tmp_path):
    c = AgentConfig.from_env({"FF_AGENT_WORKSPACE": str(tmp_path), "FF_AGENT_TOOL_MODE": "structured",
                              "FF_AGENT_TERMINAL_ALLOW": "pytest, make test", "FF_AGENT_ALLOWED_HOSTS": "[::1],Box"})
    assert c.workspace == tmp_path.resolve() and c.tool_mode == "structured"
    assert c.terminal_allow == (("pytest",), ("make", "test")) and c.allowed_hosts == ("::1", "box")
    assert not AgentConfig.from_env({}).workspace_enabled
    with pytest.raises(ConfigError):
        AgentConfig.from_env({"FF_AGENT_TOOL_MODE": "magic"})
    with pytest.raises(ConfigError):
        AgentConfig.from_env({"FF_AGENT_WORKSPACE": str(tmp_path / "missing")})

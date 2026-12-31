"""The OpenAI-compatible provider path end to end: real tool-call JSON over HTTP from the mock server, through
the loop and real tools; vision on and off; retries and context overflow; record then replay."""
from __future__ import annotations

import json
import os

import pytest

from ff.agentsys import AgentConfig
from ff.agentsys.config import ConfigError
from ff.runtime.models import ModelSettings, V5OpenAIProvider

from .harness import manual_task, runtime, wait_task
from .helpers import client, decide, events, make_app, pending, session, start, wait, workspace
from .mock_openai import MockOpenAI

MODELS = {"small": "small-model", "cheap": "cheap-model", "strong": "strong-model"}


def _config(tmp_path, url: str) -> AgentConfig:
    return AgentConfig(provider="openai_compat", llm_url=url, models=dict(MODELS), workspace=workspace(tmp_path),
                       operators=("*",))


def _code_run(c, auth):
    rid = start(c, auth, "/code fix the bug in calc.py")
    assert wait(c, auth, rid)["status"] == "input_required"
    [a] = pending(c, auth, rid)
    decide(c, auth, a)
    return wait(c, auth, rid, until=("completed", "failed", "canceled"))


def test_code_task_through_the_openai_compatible_provider(tmp_path):
    with MockOpenAI() as mock:
        mock.fail.append((429, {"Retry-After": "0"}, {"error": {"message": "slow down"}}))
        app = make_app(tmp_path, config=_config(tmp_path, mock.url))
        c = client(app)
        auth = session(c)
        v = _code_run(c, auth)
        assert v["status"] == "completed", v
        assert "1 passed" in v["answer"]
        assert (tmp_path / "ws" / "calc.py").read_text() == "def add(a, b):\n    return a + b\n"
        bodies = mock.requests[1:]
        assert all(b["tools"] for b in bodies if "Backend Builder" in b["messages"][0]["content"].split("\n", 1)[0])
        coder = [b for b in bodies if b["messages"][0]["content"].startswith("# Agent: Backend Builder")]
        assert coder and coder[0]["model"] == "cheap-model" and coder[0]["tool_choice"] == "auto"
        assert {t["function"]["name"] for t in coder[0]["tools"]} >= {"fs__read", "fs__edit", "terminal__run"}
        later = coder[-1]["messages"]
        assert any(m["role"] == "tool" and m["tool_call_id"] for m in later)
        assert any(m["role"] == "assistant" and m.get("tool_calls") and
                   json.loads(m["tool_calls"][0]["function"]["arguments"]) for m in later)
        retry = [e for e in events(c, auth, v["run_id"]) if e["kind"] == "model_retry"]
        assert retry and retry[0]["data"]["reason"] == "model server answered HTTP 429"


def _desktop(tmp_path, mock, *, vision: bool):
    env = {"FF_DESKTOP_ALLOWED_APPS": "xterm", "FF_DESKTOP_ALLOW_TERMINALS": "1",
           "FF_RUNTIME_VISION": "1" if vision else "0"}
    if vision:
        env["FF_AGENT_MODEL_VISION"] = "vision-model"
    app = make_app(tmp_path, config=_config(tmp_path, mock.url), env=env, settings=ModelSettings.from_env(env))
    c = client(app)
    auth = session(c)
    rid = start(c, auth, "/computer open a terminal and type hello")
    assert wait(c, auth, rid)["status"] == "input_required"   # Return in the terminal: her yes on "hello"
    [a] = pending(c, auth, rid)
    assert a["kind"] == "terminal_command"
    decide(c, auth, a)
    v = wait(c, auth, rid, until=("completed", "failed", "canceled"))
    assert v["status"] == "completed", v
    return [b for b in mock.requests if b["messages"][0]["content"].startswith("# Agent: QA Tester")]


def _images(body) -> int:
    return sum(1 for m in body["messages"] if isinstance(m.get("content"), list)
               for p in m["content"] if p.get("type") == "image_url")


def test_desktop_task_with_vision_sends_the_screenshot_as_an_image(tmp_path):
    with MockOpenAI() as mock:
        reqs = _desktop(tmp_path, mock, vision=True)
    assert reqs and all(b["model"] == "vision-model" for b in reqs)
    assert _images(reqs[0]) == 0 and all(_images(b) == 1 for b in reqs[1:])
    part = next(p for m in reqs[1]["messages"] if isinstance(m.get("content"), list) for p in m["content"]
                if p.get("type") == "image_url")
    assert part["image_url"]["url"].startswith("data:image/png;base64,iVBOR")
    text = json.dumps(reqs[1]["messages"])
    assert "<observation>" in text and "mode=dry_run" in text


def test_desktop_task_without_vision_gets_the_text_observation_only(tmp_path):
    with MockOpenAI() as mock:
        reqs = _desktop(tmp_path, mock, vision=False)
    assert reqs and all(_images(b) == 0 for b in reqs)
    assert all(b["model"] == "cheap-model" for b in reqs)   # no vision model: the cheap one, text only
    assert "active window" in json.dumps(reqs[-1]["messages"]) and "iVBOR" not in json.dumps(reqs[-1]["messages"])


def test_context_overflow_from_the_server_is_not_retried(tmp_path):
    with MockOpenAI() as mock:
        mock.fail.append((400, {}, {"error": {"message": "This model's maximum context length is 4096 tokens"}}))
        provider = V5OpenAIProvider(mock.url, dict(MODELS), ("127.0.0.1",))
        rt = runtime(tmp_path, provider=provider)
        rt.models.sleep = lambda s: (_ for _ in ()).throw(AssertionError("must not retry"))
        t = wait_task(rt, manual_task(rt, "Backend Builder"))
        assert t.state == "failed" and "context window" in t.state_reason
        assert len(mock.requests) == 1


def test_record_then_replay_gives_the_same_run(tmp_path):
    cassettes = tmp_path / "cassettes"
    with MockOpenAI() as mock:
        app = make_app(tmp_path, config=_config(tmp_path, mock.url), env={"FF_RUNTIME_RECORD": str(cassettes)},
                       settings=ModelSettings.from_env({"FF_RUNTIME_RECORD": str(cassettes)}))
        c = client(app)
        # fs.glob orders by mtime. Preserve both timestamps across workspace seeding.
        times = {f: f.stat().st_mtime_ns for f in (tmp_path / "ws").glob("*.py")}
        first = _code_run(c, session(c))
        recorded = len(mock.requests)
        url = mock.url
    assert first["status"] == "completed" and len(list(cassettes.glob("*.json"))) == recorded
    cassette = json.loads(next(cassettes.glob("*.json")).read_text())
    assert set(cassette) == {"agent", "tier", "model", "request", "ids", "response"}
    # replay: the model server is gone; every answer comes from the cassettes
    (tmp_path / "ws").joinpath("calc.py").write_text("def add(a, b):\n    return a - b\n")
    env = {"FF_RUNTIME_REPLAY": str(cassettes)}
    app2 = make_app(tmp_path, config=_config(tmp_path, url), env=env, settings=ModelSettings.from_env(env))
    for f, stamp in times.items():
        os.utime(f, ns=(stamp, stamp))
    c2 = client(app2)
    second = _code_run(c2, session(c2))
    assert second["status"] == "completed" and second["answer"] == first["answer"]
    assert [t["agent"] for t in second["tasks"]] == [t["agent"] for t in first["tasks"]]
    assert [t["result"] for t in second["tasks"]][2:] == [t["result"] for t in first["tasks"]][2:]


def test_replay_fails_loudly_on_a_request_it_has_no_cassette_for(tmp_path):
    empty = tmp_path / "none"
    empty.mkdir()
    env = {"FF_RUNTIME_REPLAY": str(empty)}
    rt = runtime(tmp_path, provider=V5OpenAIProvider("http://127.0.0.1:9/v1", dict(MODELS), ("127.0.0.1",)),
                 settings=ModelSettings.from_env(env))
    t = wait_task(rt, manual_task(rt, "Backend Builder"))
    assert t.state == "failed" and "no cassette" in t.state_reason


def test_settings_are_checked():
    from ff.agentsys.config import ConfigError
    with pytest.raises(ConfigError, match="FF_RUNTIME_CONTEXT_WINDOW"):
        ModelSettings.from_env({"FF_RUNTIME_CONTEXT_WINDOW": "lots"})
    with pytest.raises(ConfigError, match="not both"):
        ModelSettings.from_env({"FF_RUNTIME_RECORD": "/tmp/a", "FF_RUNTIME_REPLAY": "/tmp"})


def test_an_unconfigured_tier_uses_the_nearest_configured_model_and_the_event_names_it(tmp_path):
    """Finding 8: escalating to a tier with no model of its own used to leave `model` out of the request (the
    server's default) while the event named another model. Now the nearest configured tier is used, upward
    first, the request always names it, and model_called records what was sent."""
    p = V5OpenAIProvider("http://127.0.0.1:9/v1", {"small": "s", "cheap": None, "strong": "big"}, ("127.0.0.1",))
    assert p.resolve("small") == ("small", "s") and p.resolve("cheap") == ("strong", "big")   # upward first
    assert p.resolve("strong") == ("strong", "big")
    q = V5OpenAIProvider("http://127.0.0.1:9/v1", {"small": "s", "cheap": "c", "strong": None}, ("127.0.0.1",))
    assert q.resolve("strong") == ("cheap", "c")   # nothing above: the nearest below
    assert q.resolve("vision") == ("cheap", "c")   # no vision model: the cheap tier's, text only
    with pytest.raises(ConfigError):
        V5OpenAIProvider("http://127.0.0.1:9/v1", {"small": None, "cheap": None, "strong": None}, ("127.0.0.1",))
    with MockOpenAI() as mock:
        provider = V5OpenAIProvider(mock.url, {"small": "small-model", "cheap": "cheap-model", "strong": None},
                                    ("127.0.0.1",))
        rt = runtime(tmp_path, provider=provider)
        t = wait_task(rt, manual_task(rt, "Security Reviewer", tier="strong"))   # an escalated task
        assert t.terminal
        assert mock.requests and all(b.get("model") == "cheap-model" for b in mock.requests)
        called = [e for e in rt.kernel.events.read(t.run_id, 0, 1000) if e.kind == "model_called" and e.data.get("ok")]
        assert called and all(e.data["model"] == "cheap-model" and e.data["tier"] == "strong" for e in called)

"""A runtime without the conductor, for testing one agent's loop with a scripted fake model.

`manual_task(rt, agent, brief)` makes a run whose root sits in a phase the conductor ignores, spawns one task of
`agent` under it, and returns its id; `wait_task` waits for it to finish. `FakeModel` answers each agent from a
list of callables (messages -> ChatResult), in order, and records every request.
"""
from __future__ import annotations

import json
import time
from typing import Any, Callable

from ff.agentsys import AgentConfig
from ff.agentsys.orchestrator import Orchestrator
from ff.agentsys.providers import ChatResult, ToolCall
from ff.runtime import Runtime
from ff.runtime.devices import DeviceHub
from ff.runtime.models import ModelSettings
from ff.runtime.store import LoopRow
from ff.service import make_services

Reply = Callable[[list[dict[str, Any]]], ChatResult]


def call(name: str, args: dict[str, Any] | None, cid: str = "c1") -> ChatResult:
    return ChatResult(content=None, tool_calls=[ToolCall(cid, name, args)], tokens_in=10, tokens_out=5)


def calls(*items: tuple[str, dict[str, Any]]) -> ChatResult:
    return ChatResult(content=None, tool_calls=[ToolCall(f"c{i}", n, a) for i, (n, a) in enumerate(items)],
                      tokens_in=10, tokens_out=5)


def done(obj: dict[str, Any] | None = None, text: str | None = None) -> ChatResult:
    return ChatResult(content=text if text is not None else json.dumps(obj or {"status": "done", "summary": "ok"}),
                      tokens_in=10, tokens_out=5)


class FakeModel:
    name = "fake"
    supports_images = False

    def __init__(self, script: dict[str, list[Any]], *, images: bool = False):
        self.script = {k: list(v) for k, v in script.items()}
        self.requests: list[dict[str, Any]] = []
        self.supports_images = images

    def model_for(self, tier: str) -> str:
        return f"fake:{tier}"

    def complete(self, *, messages, tools, tier, max_tokens, agent):  # noqa: ANN001
        self.requests.append({"agent": agent, "tier": tier, "messages": messages, "tools": [t["name"] for t in tools],
                              "max_tokens": max_tokens})
        queue = self.script.get(agent)
        if not queue:
            return done({"status": "done", "summary": f"{agent} has no more script"})
        item = queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item(messages) if callable(item) else item


def runtime(tmp_path, script: dict[str, list[Any]] | None = None, *, provider: Any = None,
            env: dict[str, str] | None = None, settings: ModelSettings | None = None, operators=("*",),
            workspace: bool = True, **kw: Any) -> Runtime:
    svc = make_services("sqlite://")
    ws = None
    if workspace:
        ws = tmp_path / "ws"
        ws.mkdir(exist_ok=True)
        (ws / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    config = AgentConfig(workspace=ws, operators=operators)
    agents = Orchestrator(svc, config)
    env = {"FF_BROWSER_BACKEND": "off", **(env or {})}
    rt = Runtime(agents, hub=DeviceHub(config, env=env), provider=provider or FakeModel(script or {}),
                 settings=settings or ModelSettings(), env=env, **kw)
    rt._founder = svc.store.create_founder()[0]   # type: ignore[attr-defined]
    return rt


def manual_task(rt: Runtime, agent: str, brief: dict[str, Any] | None = None, *, share: float = 0.5,
                tier: str | None = None, founder: str | None = None, business_id: str | None = None,
                grant: tuple[str, ...] = ()) -> str:
    founder_id = founder or rt._founder   # type: ignore[attr-defined]
    run_id = rt.kernel.open_run()
    root = rt.kernel.tasks.create_root(run_id, "Router", "manual")
    rt.kernel.tasks.transition(root.id, "working")
    rt.store.create_run(run_id, founder_id, business_id, "manual", None, root.id)
    rt.store.update_run(run_id, phase={"stage": "manual"})
    rt.store.create_loop(LoopRow(root.id, run_id, "Router", "small", [], {"request": "manual"}))
    brief = brief or {"objective": "test", "output_format": "json", "boundaries": "none", "done_when": "done"}
    return rt._spawn(root.id, agent, brief, share, tier=tier, grant=grant).id


def wait_task(rt: Runtime, task_id: str, timeout: float = 20.0, until: tuple[str, ...] | None = None) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        t = rt.kernel.tasks.get(task_id)
        if (until and t.state in until) or (not until and t.terminal):
            return t
        if time.monotonic() > deadline:
            raise AssertionError(f"task {task_id} is still {t.state}")
        time.sleep(0.02)


def kinds(rt: Runtime, run_id: str) -> list[str]:
    return [e.kind for e in rt.kernel.events.read(run_id, 0, 1000)]


def evs(rt: Runtime, run_id: str, kind: str) -> list[Any]:
    return [e for e in rt.kernel.events.read(run_id, 0, 1000) if e.kind == kind]

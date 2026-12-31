"""The per-step loop: ledger-first tool events, finish guard, caps, budgets, approvals, cancel."""
from __future__ import annotations

import dataclasses
import json
import threading
from typing import Any

import pytest
from sqlalchemy import select

from ff.agentsys.config import AgentConfig
from ff.agentsys.engine import Engine, StepRun, context_message
from ff.agentsys.profiles import PROFILES
from ff.agentsys.providers import ChatResult, ToolCall
from ff.agentsys.store import AgentStore, EventRow
from ff.agentsys.tools import Registry, ToolContext, ToolDef, ToolResult, obj
from ff.agentsys.tools import messages
from ff.service import make_services

FINISH = json.dumps({"summary": "done", "data": {"n": 1}, "status": "complete"})


class Seq:
    """A provider that replays a list of results (the last one repeats) and records what it was offered."""

    name = "seq"

    def __init__(self, *results: ChatResult):
        self.results, self.offered = list(results), []

    def complete(self, *, messages, tools, tier, max_tokens, agent) -> ChatResult:  # noqa: ANN001
        self.offered.append([t["name"] for t in tools])
        r = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        return dataclasses.replace(r, tokens_in=r.tokens_in or 10, tokens_out=r.tokens_out or 5)


def tool(name: str, **args: Any) -> ChatResult:
    return ChatResult(content=None, tool_calls=[ToolCall("x", name, args)])


def done(content: str = FINISH) -> ChatResult:
    return ChatResult(content=content)


@pytest.fixture
def world():
    svc = make_services("sqlite://")
    store = AgentStore(svc.sessions)
    founder_id, _ = svc.store.create_founder()
    bid, _ = svc.store.create_business(founder_id)
    goal_id = store.create_goal(bid, founder_id, "test goal")
    seen: list[list[str]] = []

    def probe(ctx, args):  # noqa: ANN001
        with svc.sessions() as s:
            seen.append([e.kind for e in s.scalars(select(EventRow).where(EventRow.goal_id == goal_id)
                                                   .order_by(EventRow.seq))])
        return ToolResult({"echo": args["n"]})

    registry = Registry([ToolDef("probe.check", "test", "T1", "Echo n.", obj({"n": {"type": "integer"}}, ["n"]),
                                 probe, ("Analyst",)), *messages.TOOLS])
    return {"svc": svc, "store": store, "goal_id": goal_id, "bid": bid, "founder_id": founder_id,
            "registry": registry, "seen": seen}


def run_with(world, provider, config=None, **overrides):  # noqa: ANN001
    profile = dataclasses.replace(PROFILES["Analyst"], **{k: overrides.pop(k) for k in ("max_tool_calls", "token_budget")
                                                           if k in overrides})
    cancel = overrides.pop("cancel", None) or threading.Event()
    engine = Engine(world["svc"], config or AgentConfig(), world["store"], world["registry"], provider, None, None)
    world["store"].add_step(world["goal_id"], "s1", "work", "Analyst")
    run = StepRun(world["goal_id"], world["bid"], world["founder_id"], "s1", profile,
                  overrides.pop("tools", ["probe.check", "message.draft", "message.send"]),
                  context_message({"goal": "x"}), "x", profile.max_tool_calls, profile.token_budget, **overrides)
    return engine.run(run, cancel), world["store"].events(world["goal_id"])


def test_tool_started_is_committed_before_the_tool_runs(world):
    out, evs = run_with(world, Seq(tool("probe.check", n=7), done()))
    assert out.status == "finished" and out.output["data"] == {"n": 1}
    assert world["seen"] == [["model_called", "tool_started"]]
    assert [e["kind"] for e in evs] == ["model_called", "tool_started", "tool_finished", "model_called"]
    started, finished = evs[1]["data"], evs[2]["data"]
    assert started["call_id"] == finished["call_id"] and finished["ok"] and finished["result"] == {"echo": 7}
    assert world["store"].goal(world["goal_id"]).tool_calls == 1


def test_invalid_arguments_are_refused_and_told_to_the_model(world):
    out, evs = run_with(world, Seq(tool("probe.check", n="seven"), tool("ledger.query", kind="summary"), done()))
    assert out.status == "finished"
    refused = [e["data"] for e in evs if e["kind"] == "tool_refused"]
    assert "invalid" in refused[0]["reason"] and "unknown tool" in refused[1]["reason"]
    assert world["seen"] == []


def test_finish_guard_refuses_bad_outputs_until_fixed(world):
    calls = iter([["data.n is wrong"], []])
    out, evs = run_with(world, Seq(done('{"summary": "x"}'), done(), done()), guard=lambda o: next(calls))
    assert out.status == "finished"
    guard_events = [e["data"] for e in evs if e["kind"] == "verification"]
    assert len(guard_events) == 2 and all(e["stage"] == "finish_guard" for e in guard_events)
    assert "required" in guard_events[0]["problems"][0] and guard_events[1]["problems"] == ["data.n is wrong"]


def test_finish_guard_gives_up(world):
    out, _ = run_with(world, Seq(done("nope")))
    assert out.status == "failed" and "output refused: reply with one JSON object" in out.error


def test_tool_call_cap(world):
    provider = Seq(tool("probe.check", n=1))
    out, evs = run_with(world, provider, max_tool_calls=2)
    assert out.status == "failed" and "turns" in out.error
    assert sum(e["kind"] == "tool_finished" for e in evs) == 2
    # the same tools on every turn (a cacheable prefix); a call past the cap is refused, not hidden
    assert provider.offered[0] and all(o == provider.offered[0] for o in provider.offered)
    assert any("limit" in e["data"]["reason"] for e in evs if e["kind"] == "tool_refused")


def test_step_token_budget(world):
    out, _ = run_with(world, Seq(tool("probe.check", n=1)), token_budget=12)
    assert out.status == "failed" and "token budget" in out.error


def test_daily_budget_stop(world):
    out, evs = run_with(world, Seq(done()), config=AgentConfig(daily_tokens=0))
    assert out.status == "failed" and "daily token budget" in out.error
    assert [e["kind"] for e in evs] == ["budget_stop"]


def test_t2_waits_for_approval_and_one_approval_at_a_time(world):
    store = world["store"]
    ctx = ToolContext(svc=world["svc"], config=AgentConfig(), store=store, business_id=world["bid"],
                      founder_id=world["founder_id"], goal_id=world["goal_id"])
    draft = world["registry"].execute(ctx, world["registry"].get("message.draft"),
                                      {"channel": "whatsapp", "to_name": "Asha", "text": "Kal milte hain"}).data
    both = ChatResult(content=None, tool_calls=[ToolCall("a", "message.send", {"draft_id": draft["draft_id"]}),
                                                ToolCall("b", "message.send", {"draft_id": draft["draft_id"]})])
    out, evs = run_with(world, Seq(both))
    assert out.status == "waiting" and out.approval_id
    assert [e["kind"] for e in evs][-2:] == ["approval_requested", "tool_refused"]
    assert not any(e["kind"] == "tool_started" for e in evs)          # T2 never ran
    a = store.approval(out.approval_id)
    assert a.kind == "send_message" and "Kal milte hain" in a.detail and a.status == "pending"
    step = store.step(world["goal_id"], "s1")
    assert step.pending_call["approval_id"] == out.approval_id


def test_cancel_stops_the_loop(world):
    cancel = threading.Event()
    cancel.set()
    out, evs = run_with(world, Seq(done()), cancel=cancel)
    assert out.status == "cancelled" and evs == []

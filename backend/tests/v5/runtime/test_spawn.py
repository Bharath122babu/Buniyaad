"""Sub-agents: task.spawn only to agents in can_spawn, the kernel's delegation laws, narrowed tools, parking
while children run, and results that come back as references."""
from __future__ import annotations

import json
import time

from ff.agentsys.providers import ChatResult
from ff.runtime.scripted import _body

from .harness import FakeModel, call, done, manual_task, runtime, wait_task

BRIEF = {"objective": "read calc.py", "output_format": "json", "boundaries": "read only", "done_when": "read"}


def _tool_bodies(req):
    return [_body(m["content"]) for m in req["messages"] if m["role"] == "tool"]


def test_spawn_wait_and_results_as_references(tmp_path):
    def slow_child(messages):
        time.sleep(0.3)
        return ChatResult(content=json.dumps({"status": "done", "summary": "calc.py adds wrongly", "lines": 2}),
                          tokens_in=10, tokens_out=5)
    model = FakeModel({
        "Engineering Lead": [call("task.spawn", {"agent": "Backend Builder", "brief": {**BRIEF, "tools": ["fs.read"]}, "budget_share": 0.4}),
                      lambda m: call("task.wait", {"task_ids": [_tool_bodies(model.requests[-1])[0]["result"]["task_id"]]}, "c2"),
                      lambda m: call("board.read", {"ref": _tool_bodies(model.requests[-1])[1]["result"]["results"][0]["ref"]}, "c3"),
                      done({"status": "done", "summary": "delegated"})],
        "Backend Builder": [slow_child]})
    rt = runtime(tmp_path, provider=model)
    lead = manual_task(rt, "Engineering Lead")
    time.sleep(0.15)
    t = wait_task(rt, lead)
    assert t.state == "completed"
    [child] = rt.kernel.tasks.children(lead)
    assert child.agent == "Backend Builder" and child.state == "completed"
    assert rt.store.loop(child.id).tools == ["fs.read"]                       # narrowed by the brief
    assert child.limit.tokens <= rt.defs["Backend Builder"].token_budget
    bodies = _tool_bodies(model.requests[-1])
    waited = bodies[1]["result"]["results"][0]
    assert waited["ref"] == f"bb:result/{child.id}@1" and waited["summary"] == "calc.py adds wrongly"
    assert bodies[2]["result"]["value"] == {"status": "done", "summary": "calc.py adds wrongly", "lines": 2}
    events = [e.kind for e in rt.kernel.events.read(t.run_id, 0, 1000)]
    assert "delegated" in events
    waits = [e for e in rt.kernel.events.read(t.run_id, 0, 1000)
             if e.kind == "tool_finished" and e.data["tool"] == "task.wait"]
    assert waits[0].data["status"] == "waiting_for_children"   # the lead parked while the Coder worked


def test_only_agents_in_can_spawn(tmp_path):
    model = FakeModel({"Engineering Lead": [call("task.spawn", {"agent": "Operations Manager", "brief": BRIEF}), done()]})
    rt = runtime(tmp_path, provider=model)
    wait_task(rt, manual_task(rt, "Engineering Lead"))
    [body] = _tool_bodies(model.requests[1])
    assert body["ok"] is False and "may not spawn Operations Manager" in body["error"]


def test_narrowing_to_tools_the_child_lacks_is_refused(tmp_path):
    model = FakeModel({"Engineering Lead": [call("task.spawn", {"agent": "Test Engineer", "brief": {**BRIEF, "tools": ["deploy.compose_up"]}}),
                                     done()]})
    rt = runtime(tmp_path, provider=model)
    wait_task(rt, manual_task(rt, "Engineering Lead"))
    assert "does not have deploy.compose_up" in _tool_bodies(model.requests[1])[0]["error"]


def test_fan_out_law_refuses_the_ninth_child(tmp_path):
    spawns = [call("task.spawn", {"agent": "Test Engineer", "brief": {**BRIEF, "objective": f"run test {i}"},
                                  "budget_share": 0.05}, f"c{i}") for i in range(9)]
    model = FakeModel({"Engineering Lead": [*spawns, done()]})
    rt = runtime(tmp_path, provider=model)
    lead = manual_task(rt, "Engineering Lead")
    wait_task(rt, lead)
    last = _tool_bodies(model.requests[-1])[-1]
    assert last["ok"] is False and "fan_out" in last["error"]
    assert len(rt.kernel.tasks.children(lead)) == 8


def test_depth_law_and_no_agent_twice_on_a_chain(tmp_path):
    rt = runtime(tmp_path)
    from ff.kernel import DelegationRefused
    import pytest
    root = rt.kernel.tasks.create_root(rt.kernel.open_run(), "Router", "x")
    rt.kernel.tasks.transition(root.id, "working")
    a = rt.kernel.tasks.spawn(root.id, "Orchestrator", "x")
    rt.kernel.tasks.transition(a.id, "working")
    with pytest.raises(DelegationRefused) as err:
        rt.kernel.tasks.spawn(a.id, "Router", "x")
    assert err.value.reason == "cycle"
    b = rt.kernel.tasks.spawn(a.id, "Engineering Lead", "x")
    rt.kernel.tasks.transition(b.id, "working")
    c = rt.kernel.tasks.spawn(b.id, "Market Researcher", "x")
    rt.kernel.tasks.transition(c.id, "working")
    # v1.01: the company is four levels deep (Orchestrator -> lead -> worker -> Reader); the fifth is refused
    assert rt.kernel.laws.max_depth == 4
    d = rt.kernel.tasks.spawn(c.id, "Reader", "x")
    rt.kernel.tasks.transition(d.id, "working")
    with pytest.raises(DelegationRefused) as err:
        rt.kernel.tasks.spawn(d.id, "Test Engineer", "x")
    assert err.value.reason == "depth"


def test_the_finish_guard_waits_for_running_children(tmp_path):
    def slow(messages):
        time.sleep(0.4)
        return done()

    def wait_for_it(messages):
        spawned = _tool_bodies({"messages": messages})[0]["result"]["task_id"]
        return call("task.wait", {"task_ids": [spawned]}, "c2")
    model = FakeModel({"Engineering Lead": [call("task.spawn", {"agent": "Test Engineer", "brief": BRIEF}), done(), wait_for_it,
                                     done()],
                       "Test Engineer": [slow]})
    rt = runtime(tmp_path, provider=model)
    t = wait_task(rt, manual_task(rt, "Engineering Lead"))
    lead_reqs = [r for r in model.requests if r["agent"] == "Engineering Lead"]
    notes = [m["content"] for m in lead_reqs[2]["messages"] if m["role"] == "user" and "not accepted" in str(m["content"])]
    assert notes and "call task.wait first" in notes[0]
    assert t.state == "completed"

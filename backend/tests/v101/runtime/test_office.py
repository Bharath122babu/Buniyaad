"""Copies, the per-role queue, dynamic spawning and retiring, pins, the live view and availability."""
from __future__ import annotations

import time

from tests.v5.runtime.harness import FakeModel, done, evs, manual_task, runtime, wait_task


def _slow(seconds):
    def reply(messages):
        time.sleep(seconds)
        return done({"status": "done", "summary": "done slowly"})
    return reply


def test_a_long_queue_spawns_a_temp_copy_up_to_max_copies_and_it_retires_when_idle(tmp_path):
    model = FakeModel({"Backend Builder": [_slow(0.6), _slow(0.6), done()]})
    rt = runtime(tmp_path, provider=model, env={"FF_SPAWN_IDLE_S": "0.3"})
    a = manual_task(rt, "Backend Builder")
    wait_task(rt, a, until=("working",))
    b = manual_task(rt, "Backend Builder")
    wait_task(rt, b, until=("working",))
    c = manual_task(rt, "Backend Builder")       # max_copies 2: the third waits in the queue
    time.sleep(0.15)
    assert rt.kernel.tasks.get(c).state == "submitted" and rt.office.queued("Backend Builder") == [c]
    live = [r for r in rt.controls.live(rt._founder) if r["agent"] == "Backend Builder"]
    assert sorted(r["copy"] for r in live) == [0, 1] and any(r["temp"] for r in live)
    assert rt.office.availability("Backend Builder") == {"available": False, "status": live[0]["status"],
                                                         "reason": "busy"}
    for t in (a, b, c):
        assert wait_task(rt, t).state == "completed"
    run_b = rt.kernel.tasks.get(b).run_id
    [spawned] = evs(rt, run_b, "agent_spawned")
    assert spawned.data["agent"] == "Backend Builder" and spawned.data["copy"] == 1
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and len([r for r in rt.office.live() if r["agent"] == "Backend Builder"]) > 1:
        time.sleep(0.05)
    assert [r["copy"] for r in rt.office.live() if r["agent"] == "Backend Builder"] == [0]
    retired = [e for t in (a, b, c) for e in evs(rt, rt.kernel.tasks.get(t).run_id, "agent_retired")]
    assert retired and retired[0].data["copy"] == 1


def test_the_global_cap_stops_spawning(tmp_path):
    model = FakeModel({"Backend Builder": [_slow(0.4), done()]})
    rt = runtime(tmp_path, provider=model, env={"FF_SPAWN_MAX_TEMP": "0"})
    a = manual_task(rt, "Backend Builder")
    wait_task(rt, a, until=("working",))
    b = manual_task(rt, "Backend Builder")
    time.sleep(0.1)
    assert rt.kernel.tasks.get(b).state == "submitted"
    assert wait_task(rt, b).state == "completed"


def test_a_pinned_agents_fixed_copy_takes_only_its_run(tmp_path):
    model = FakeModel({"Customer Support": [done(), done()]})
    rt = runtime(tmp_path, provider=model)
    pinned = rt.start_run(rt._founder, "the refund for order 12", None, None, assign="Customer Support", pin=True)
    deadline = time.monotonic() + 10
    while rt.office_store.controls().get("Customer Support") is None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert rt.office_store.controls()["Customer Support"].pinned_run == pinned["run_id"]
    other = manual_task(rt, "Customer Support")
    time.sleep(0.2)
    # max_copies 1 and the fixed copy is pinned: other work waits
    assert rt.kernel.tasks.get(other).state == "submitted"
    rt.controls.command(rt._founder, "/unpin Customer Support")
    rt.schedule(other)
    assert wait_task(rt, other).state == "completed"


def test_live_view_shows_status_goal_and_hides_other_founders_runs(tmp_path):
    rt = runtime(tmp_path, {"Scribe": [lambda m: (time.sleep(0.5), done())[1]]}, operators=())
    tid = manual_task(rt, "Scribe", brief={"objective": "write the week 12 report", "done_when": "it is in her inbox"})
    wait_task(rt, tid, until=("working",))
    time.sleep(0.1)
    [mine] = [r for r in rt.controls.live(rt._founder) if r["agent"] == "Scribe"]
    assert mine["task_id"] == tid and mine["status"] in ("setting_up", "working")
    assert mine["goal"]["text"] == "write the week 12 report" and mine["goal"]["done_criteria"] == ["it is in her inbox"]
    other = rt.agents.svc.store.create_founder()[0]
    [theirs] = [r for r in rt.controls.live(other) if r["agent"] == "Scribe"]
    assert theirs["task_id"] is None and theirs["goal"] is None and theirs["status"] == mine["status"]
    wait_task(rt, tid)
    assert rt.controls.availability("Nobody") == {"available": False, "status": "unknown", "reason": "unknown_agent"}


def test_engineering_is_offline_without_a_workspace(tmp_path):
    rt = runtime(tmp_path, workspace=False)
    assert rt.controls.availability("Backend Builder")["reason"] == "offline"
    assert rt.controls.availability("Finance Lead")["available"] is True   # its ledger tools need no folder

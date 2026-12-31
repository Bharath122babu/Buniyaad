"""Regression tests for the review of Dec 29 (findings 2, 4, 5, 6, 11 and 13; 1, 3, 7-10 and 12 have theirs next
to the code they test). Each fails on the code before the fix."""
from __future__ import annotations

import json
import threading
import time

import pytest

from ff.kernel import Die, LeaseTimeout
from ff.runtime.registry import Caller, redact, shown_args
from ff.runtime.scripted import PYTEST, matching_test_file, targeted_test_command
from ff.tools.spec import Hints, ToolSpec

from .harness import FakeModel, call, done, evs, manual_task, runtime, wait_task
from .helpers import client, decide, events, make_app, pending, session, start, wait

SECRET = "Zq9-literal-typed-secret"


# ---- finding 2: typed text never reaches events, approvals or the API ------------------------------------------

def test_typed_text_never_reaches_events_approvals_or_the_api(tmp_path):
    holder: dict = {}

    def second(messages):
        holder["rt"].hub.desktop().backend.set_window("Sign in - Bank", "bank")   # a field it cannot tell
        return call("computer.type", {"text": SECRET}, "c2")
    model = FakeModel({"QA Tester": [call("computer.type", {"text": SECRET}, "c1"), second,
                                            done({"status": "done", "summary": "typed"})]})
    app = make_app(tmp_path, provider=model)
    holder["rt"] = app.state.runtime
    c = client(app)
    auth = session(c)
    rid = start(c, auth, "type it", pod="computer")
    assert wait(c, auth, rid)["status"] == "input_required"
    [a] = pending(c, auth, rid)
    assert a["payload"] == {"tool": "computer.type", "args": {"chars": len(SECRET)}}
    decide(c, auth, a)
    v = wait(c, auth, rid, until=("completed", "failed", "canceled"))
    started = [e for e in events(c, auth, rid) if e["kind"] == "tool_started" and e["data"]["tool"] == "computer.type"]
    assert len(started) == 3 and all(e["data"]["arguments"] == {"chars": len(SECRET)} for e in started)
    seen = json.dumps([events(c, auth, rid), c.get("/v1/agents/approvals", headers=auth).json(),
                       c.get("/v1/agents/approvals", params={"status": "approved"}, headers=auth).json(),
                       c.get(f"/v1/runs/{rid}", headers=auth).json(), v])
    assert SECRET not in seen
    # nor the outbox, where open-world calls are staged (computer.type is one)
    from sqlalchemy import select
    from ff.kernel import schema as ks
    rt = app.state.runtime
    with rt.kernel.db.read() as conn:
        staged = [dict(r._mapping) for r in conn.execute(select(ks.outbox).where(ks.outbox.c.run_id == rid))]
    assert staged and SECRET not in json.dumps(staged, default=str)


def test_typing_tools_show_lengths_and_secret_keys_are_redacted():
    assert shown_args("browser.type", {"ref": "e3", "text": "my words", "submit": False}) == \
        {"ref": "e3", "submit": False, "chars": 8}
    assert shown_args("computer.type", {"text": "abc"}) == {"chars": 3}
    assert shown_args("fs.write", {"path": "a.py", "content": "x"}) == {"path": "a.py", "content": "x"}
    out = redact({"password": "p", "Password2": "p", "access_token": "t", "authToken": "t", "otp_code": "o",
                  "pin": "1", "card_pin": "1", "aadhaar": "a", "aadhaar_no": "a", "pan": "x", "pan_number": "x",
                  "apiKey": "k", "client_secret": "s", "passcode": "c", "nested": [{"secret": "s"}],
                  "spin": "ok", "company": "ok", "tokens_in": 5, "keys": "Return", "span": "ok"})
    hidden = {k for k, v in out.items() if v == "[redacted]"}
    assert hidden == {"password", "Password2", "access_token", "authToken", "otp_code", "pin", "card_pin", "aadhaar",
                      "aadhaar_no", "pan", "pan_number", "apiKey", "client_secret", "passcode"}
    assert out["nested"] == [{"secret": "[redacted]"}] and out["tokens_in"] == 5 and out["spin"] == "ok"


# ---- finding 4: a lost lease after her yes does not ask her twice ----------------------------------------------

def _older_holder(rt, resource: str) -> str:
    run_id = rt.kernel.open_run()
    holder = rt.kernel.tasks.create_root(run_id, "Router", "holds the desktop")
    rt.kernel.tasks.transition(holder.id, "working")
    rt.registry._register(resource)
    rt.kernel.leases.acquire(holder.id, [resource])
    return holder.id


def test_an_approved_call_that_loses_its_lease_runs_after_the_retry_without_a_second_yes(tmp_path):
    model = FakeModel({"QA Tester": [call("computer.open_app", {"name": "gedit"}),
                                            done({"status": "done", "summary": "opened"})]})
    rt = runtime(tmp_path, provider=model)
    holder = rt.kernel.open_run()   # an older task, born before ours, takes the desktop while she decides
    older = rt.kernel.tasks.create_root(holder, "Router", "older")
    rt.kernel.tasks.transition(older.id, "working")
    tid = manual_task(rt, "QA Tester", grant=("computer",))
    wait_task(rt, tid, until=("input_required",))
    [a] = [x for x in rt.approvals.run_approvals(rt.kernel.tasks.get(tid).run_id) if x.status == "pending"]
    rt.registry._register("desktop:0")
    rt.kernel.leases.acquire(older.id, ["desktop:0"])
    rt.agents.decide(rt._founder, a.id, "approve", None)
    run_id = rt.kernel.tasks.get(tid).run_id
    deadline = time.monotonic() + 10
    while not evs(rt, run_id, "die") and time.monotonic() < deadline:   # her approved call died on the lease
        time.sleep(0.02)
    assert evs(rt, run_id, "die")
    assert rt.store.loop(tid).park.get("approved_call") == "c1"
    rt.kernel.leases.release(older.id)
    t = wait_task(rt, tid)
    assert t.state == "completed", t.state_reason
    assert len(rt.approvals.run_approvals(run_id)) == 1   # one yes, not two
    assert rt.hub.desktop().backend.opened == ["gedit"]   # and the call ran once
    ran = [e for e in evs(rt, run_id, "tool_started") if e.data["tool"] == "computer.open_app"]
    assert ran and ran[-1].data["approved"] is True


# ---- finding 5: leases outlive slow model turns and long handlers; a changed device is announced -------------

@pytest.fixture
def short_ttl(monkeypatch):
    monkeypatch.setenv("FF_KERNEL_LEASE_TTL_SECONDS", "0.3")
    monkeypatch.setenv("FF_KERNEL_LEASE_WAIT_SECONDS", "0.05")


def test_a_slow_handler_keeps_its_lease_through_the_heartbeat(tmp_path, short_ttl):
    rt = runtime(tmp_path)
    assert rt.kernel.laws.lease_ttl_seconds == 0.3
    started = threading.Event()

    def slow(ctx, args):
        started.set()
        time.sleep(1.5)   # five TTLs: renewed only after the call, the lease would lapse under it
        return {"done": True}
    rt.registry.add(ToolSpec("test.slow", "computer", "T1", "A slow device call.", {"type": "object"}, slow,
                             Hints(read_only=False, destructive=False, idempotent=False, open_world=False),
                             resources=("desktop:0",)))
    me_run = rt.kernel.open_run()
    me = rt.kernel.tasks.create_root(me_run, "QA Tester", "slow")
    rt.kernel.tasks.transition(me.id, "working")
    other_run = rt.kernel.open_run()
    other = rt.kernel.tasks.create_root(other_run, "QA Tester", "other")   # younger: dies on a live lease
    rt.kernel.tasks.transition(other.id, "working")
    caller = Caller(me_run, me.id, "QA Tester", "f", None, True, frozenset({"test.slow"}))
    out = {}

    def go():
        with rt.registry.heartbeat(me.id):
            out["r"] = rt.registry.execute(caller, {"id": "c1", "name": "test.slow", "arguments": {}})
    th = threading.Thread(target=go)
    th.start()
    assert started.wait(5)
    time.sleep(0.9)   # three TTLs into the call
    with pytest.raises((Die, LeaseTimeout)):
        rt.kernel.leases.acquire(other.id, ["desktop:0"])
    assert rt.kernel.leases.holder("desktop:0").task_id == me.id
    th.join(10)
    assert out["r"].status == "ok"


def test_a_slow_model_turn_keeps_the_tasks_leases(tmp_path, short_ttl):
    seen = {}

    def slow_turn(messages):
        time.sleep(1.2)   # four TTLs of thinking while it holds the desktop
        seen["holder"] = rt.kernel.leases.holder("desktop:0")
        return done({"status": "done", "summary": "looked"})
    rt = runtime(tmp_path, {"QA Tester": [call("computer.screenshot", {}), slow_turn]})
    tid = manual_task(rt, "QA Tester", grant=("computer",))
    assert wait_task(rt, tid).state == "completed"
    assert seen["holder"] is not None and seen["holder"].task_id == tid


def test_a_device_held_by_another_task_in_between_is_announced(tmp_path):
    rt = runtime(tmp_path)
    run = rt.kernel.open_run()
    a = rt.kernel.tasks.create_root(run, "QA Tester", "a")
    b = rt.kernel.tasks.create_root(run, "QA Tester", "b")
    for t in (a, b):
        rt.kernel.tasks.transition(t.id, "working")
    ca = Caller(run, a.id, "QA Tester", "f", None, True, frozenset({"computer.screenshot"}))
    cb = Caller(run, b.id, "QA Tester", "f", None, True, frozenset({"computer.screenshot"}))
    shot = {"name": "computer.screenshot", "arguments": {}}
    assert rt.registry.execute(ca, {"id": "1", **shot}).notice is None
    rt.registry.release(a.id)                       # parked: nobody else used it ...
    again = rt.registry.execute(ca, {"id": "2", **shot})
    assert again.status == "ok" and again.notice is None   # ... so no notice
    rt.registry.release(a.id)
    assert rt.registry.execute(cb, {"id": "3", **shot}).notice is None   # b's first time
    rt.registry.release(b.id)
    out = rt.registry.execute(ca, {"id": "4", **shot})
    assert out.status == "ok" and "may have changed" in out.notice
    assert "may have changed" in out.message_body()["notice"]
    acquired = [e for e in evs(rt, run, "lease_acquired") if e.task_id == a.id]
    assert acquired[-1].data["held_by_others_since"] == ["desktop:0"]


# ---- finding 6: scripted coders run the edited module's tests, in their own session ----------------------------

def test_the_test_command_targets_the_edited_module():
    files = ["calc.py", "money.py", "test_calc.py", "tests/test_money.py", "pkg/util.py", "pkg/util_test.py"]
    assert matching_test_file("calc.py", files) == "test_calc.py"
    assert matching_test_file("money.py", files) == "tests/test_money.py"
    assert matching_test_file("pkg/util.py", files) == "pkg/util_test.py"
    assert matching_test_file("test_calc.py", files) == "test_calc.py"
    assert targeted_test_command("calc.py", files) == f"{PYTEST} test_calc.py"
    assert targeted_test_command("other.py", files) == PYTEST == "python -m pytest -q -p no:cacheprovider"
    from ff.agentsys import scripted_work
    assert scripted_work.targeted_test_command("calc.py", files) == f"{PYTEST} test_calc.py"
    assert scripted_work.targeted_test_command("nothing.py", files) == PYTEST


def test_the_targeted_command_is_still_code_running_and_shown_exactly(tmp_path):
    from ff.agentsys import AgentConfig
    from ff.devices.terminal.policy import classify
    from sovereign.workspace import Workspace
    ws = tmp_path / "w"
    ws.mkdir()
    d = classify(f"{PYTEST} test_calc.py", AgentConfig(terminal_allow=("git", "ruff")), Workspace(ws))
    assert d.read_only is None   # needs her yes for that exact command (v4's T2 too)
    from ff.agentsys.tools.workspace import _terminal_tier
    from types import SimpleNamespace
    assert _terminal_tier(SimpleNamespace(config=AgentConfig(terminal_allow=("git", "ruff")), workspace=Workspace(ws)),
                          {"command": f"{PYTEST} test_calc.py"}) == "T2"


def test_two_code_runs_run_their_own_tests_in_their_own_sessions(tmp_path):
    from .helpers import workspace
    ws = workspace(tmp_path)
    (ws / "money.py").write_text("def sub(a, b):\n    return a + b\n")
    (ws / "test_money.py").write_text("from money import sub\n\n\ndef test_sub():\n    assert sub(5, 3) == 2\n")
    app = make_app(tmp_path)
    c = client(app)
    auth = session(c)
    rids = [start(c, auth, "/code fix the bug in calc.py"), start(c, auth, "/code fix the bug in money.py")]
    approvals = []
    for rid in rids:
        assert wait(c, auth, rid)["status"] == "input_required"
        [a] = pending(c, auth, rid)
        approvals.append(a)
    commands = [a["payload"]["args"]["command"] for a in approvals]
    assert commands == [f"{PYTEST} test_calc.py", f"{PYTEST} test_money.py"]
    assert approvals[0]["payload"]["args"]["session"] != approvals[1]["payload"]["args"]["session"]
    for a in approvals:
        decide(c, auth, a)
    views = [wait(c, auth, r, until=("completed", "failed", "canceled")) for r in rids]
    assert all(v["status"] == "completed" for v in views), [(v["status"], v["error"]) for v in views]
    assert all("1 passed" in v["answer"] for v in views)
    names = {s["name"] for s in c.get("/v1/devices", headers=auth).json()["terminal"]["sessions"]}
    assert len([n for n in names if n.startswith("coder-t_")]) == 2


def test_sessions_of_ended_runs_are_reclaimed_when_the_limit_is_reached(tmp_path):
    from ff.devices.terminal import SessionManager
    m = SessionManager(tmp_path, max_sessions=2)
    try:
        m.open("coder-a", "run_a")
        m.open("coder-b", "run_b")
        with pytest.raises(Exception, match="at most 2"):
            m.open("coder-c", "run_c")
        m.retire("run_a")
        m.open("coder-c", "run_c")   # run_a's idle session made room
        assert sorted(s["name"] for s in m.sessions()) == ["coder-b", "coder-c"]
    finally:
        m.close_all()


# ---- finding 11: a business goal parks its task instead of holding a pool thread --------------------------------

def test_business_goals_park_their_tasks_and_do_not_starve_the_scheduler(tmp_path):
    goals: dict[str, str] = {}
    rt = runtime(tmp_path, workers=2)

    def create_goal(founder_id, business_id, text):
        gid = f"g_{len(goals):06x}abcdef"
        goals[gid] = "running"
        return {"goal_id": gid}

    def goal_view(founder_id, gid):
        return {"goal_id": gid, "status": goals[gid], "answer": {"text": f"answer for {gid}"} if goals[gid] == "done"
                else None, "error": None}
    rt.agents.create_goal, rt.agents.goal_view = create_goal, goal_view

    def lead(messages):
        tool = [m for m in messages if m["role"] == "tool"]
        return done({"status": "done", "summary": "ok"}) if tool else call("business.goal", {"text": "how did the week go"})
    # four agents with business tools (a role runs as many tasks at once as it has copies; one each here)
    agents = ["Finance Lead", "Financial Analyst", "Compliance Advisor", "Operations Manager"]
    model = FakeModel({**{a: [lead] * 5 for a in agents}, "QA Tester": [done({"status": "done", "summary": "free"})]})
    rt.models.provider = model
    leads = [manual_task(rt, a, business_id="b_1") for a in agents]   # twice the pool size
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not all((rt.store.loop(t).park or {}).get("kind") == "goal" for t in leads):
        time.sleep(0.02)
    assert all(rt.store.loop(t).park["kind"] == "goal" for t in leads)   # parked, holding no thread
    other = manual_task(rt, "QA Tester", grant=("computer",))
    assert wait_task(rt, other, timeout=5).state == "completed"         # the scheduler is not starved
    for gid in list(goals):
        goals[gid] = "done"
        rt.agents._notify_goal(gid)   # v4's goal listener: the goal's driver stopped
    for t in leads:
        assert wait_task(rt, t).state == "completed"
        run_id = rt.kernel.tasks.get(t).run_id
        fin = [e for e in evs(rt, run_id, "tool_finished") if e.data.get("tool") == "business.goal"]
        assert fin[0].data["status"] == "waiting_for_goal" and fin[-1].data["result"]["status"] == "done"
        assert fin[-1].data["result"]["answer"].startswith("answer for g_")


def test_a_goal_that_settled_before_the_watch_began_is_not_missed(tmp_path):
    rt = runtime(tmp_path)
    state = {"n": 0}

    def goal_view(founder_id, gid):
        state["n"] += 1   # running when the tool looks; done by the time the task has parked
        return {"goal_id": gid, "status": "running" if state["n"] <= 6 else "done", "answer": {"text": "fine"},
                "error": None}
    rt.agents.create_goal = lambda f, b, t: {"goal_id": "g_00000000abcd"}
    rt.agents.goal_view = goal_view
    model = FakeModel({"Finance Lead": [call("business.goal", {"text": "how did the week go"}),
                                         done({"status": "done", "summary": "ok"})]})
    rt.models.provider = model
    tid = manual_task(rt, "Finance Lead", business_id="b_1")
    assert wait_task(rt, tid, timeout=10).state == "completed"


# ---- finding 13: stuck detectors live only while their task runs -----------------------------------------------

def test_stuck_detectors_are_trimmed_when_tasks_park_or_finish_and_keep_their_history(tmp_path):
    rt = runtime(tmp_path, {"QA Tester": [call("computer.screenshot", {}, "c0"),
                                                 call("computer.open_app", {"name": "gedit"}),
                                                 done({"status": "done", "summary": "ok"})]})
    tid = manual_task(rt, "QA Tester", grant=("computer",))
    wait_task(rt, tid, until=("input_required",))
    time.sleep(0.1)
    assert tid not in rt.loop._detectors               # parked: no detector in memory ...
    assert rt.store.loop(tid).park.get("stuck")        # ... its history went into the park
    [a] = [x for x in rt.approvals.run_approvals(rt.kernel.tasks.get(tid).run_id) if x.status == "pending"]
    rt.agents.decide(rt._founder, a.id, "approve", None)
    assert wait_task(rt, tid).state == "completed"
    assert rt.loop._detectors == {}                    # finished: trimmed

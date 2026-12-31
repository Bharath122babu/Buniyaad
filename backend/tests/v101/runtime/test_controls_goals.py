"""The founder's controls (pause, resume, the H flag, chat while working, commands) and goal boards."""
from __future__ import annotations

import time

import pytest

from tests.v5.runtime.harness import FakeModel, call, done, evs, kinds, manual_task, runtime, wait_task


def _step(i):
    return call("fs.read", {"path": "calc.py", "offset": i + 1}, f"c{i}")


def test_pause_holds_before_the_next_step_and_resume_goes_on(tmp_path):
    gate = {"n": 0}

    def first(messages):
        gate["n"] += 1
        time.sleep(0.3)
        return _step(0)
    model = FakeModel({"Backend Builder": [first, done({"status": "done", "summary": "after resume"})]})
    rt = runtime(tmp_path, provider=model)
    tid = manual_task(rt, "Backend Builder")
    deadline = time.monotonic() + 5
    while not model.requests and time.monotonic() < deadline:   # its first model turn has started
        time.sleep(0.01)
    assert rt.controls.pause("Backend Builder") == {"status": "paused", "agent": "Backend Builder"}
    deadline = time.monotonic() + 5
    while (rt.store.loop(tid).park or {}).get("kind") != "paused" and time.monotonic() < deadline:
        time.sleep(0.02)
    row = rt.store.loop(tid)
    assert row.park["kind"] == "paused" and len(model.requests) == 1   # held before its second model turn
    assert "paused" in kinds(rt, row.run_id)
    assert [r["status"] for r in rt.controls.live(rt._founder) if r["agent"] == "Backend Builder"] == ["paused"]
    out = rt.controls.resume("Backend Builder")
    assert out["tasks_resumed"] == 1
    t = wait_task(rt, tid)
    assert t.state == "completed" and t.result["summary"] == "after resume" and "resumed" in kinds(rt, t.run_id)


def test_the_flag_stops_the_agent_asks_her_and_her_words_reach_the_next_step(tmp_path):
    def first(messages):
        time.sleep(0.3)
        return _step(0)
    model = FakeModel({"Backend Builder": [first, done()]})
    rt = runtime(tmp_path, provider=model)
    tid = manual_task(rt, "Backend Builder")
    wait_task(rt, tid, until=("working",))
    flag = rt.controls.flag("Backend Builder", "you are editing the wrong file", rt._founder)
    assert flag["status"] == "paused" and flag["flag_id"].startswith("flag")
    wait_task(rt, tid, until=("input_required",))
    [q] = rt.approvals.approvals(rt._founder, "pending", None)
    assert q.kind == "question" and "You flagged Backend Builder" in q.title and "wrong file" in q.detail
    assert "flagged" in kinds(rt, rt.kernel.tasks.get(tid).run_id)
    rt.agents.decide(rt._founder, q.id, "approve", "edit utils.py instead")
    t = wait_task(rt, tid)
    assert t.state == "completed"
    notes = [m["content"] for m in model.requests[-1]["messages"]
             if m["role"] == "user" and str(m["content"]).startswith("<founder_note>")]
    assert notes == ["<founder_note>edit utils.py instead</founder_note>"]
    assert rt.office_store.controls()["Backend Builder"].paused is False


def test_chat_answers_from_the_small_tier_and_notes_her_words_for_the_next_step(tmp_path):
    def first(messages):
        time.sleep(0.4)
        return _step(0)
    model = FakeModel({"Backend Builder": [first, done()], "Chatter": [done({"reply": "Reading calc.py now."})]})
    rt = runtime(tmp_path, provider=model)
    tid = manual_task(rt, "Backend Builder")
    wait_task(rt, tid, until=("working",))
    out = rt.controls.chat("Backend Builder", "use the add function", rt._founder)
    assert out == {"reply": "Reading calc.py now.", "voice": False, "noted": True}
    [chat_req] = [r for r in model.requests if r["agent"] == "Chatter"]
    assert chat_req["tier"] == "small" and chat_req["tools"] == []
    wait_task(rt, tid)
    assert any("<founder_note>use the add function</founder_note>" == m["content"]
               for m in model.requests[-1]["messages"] if m["role"] == "user")
    assert "founder_note" in kinds(rt, rt.kernel.tasks.get(tid).run_id)
    from ff.runtime.controls import RateLimited
    with pytest.raises(RateLimited):
        rt.controls.chat("Backend Builder", "again", rt._founder)


@pytest.mark.parametrize("text,kind,ok", [
    ("/go Backend Builder", "go", True), ("/call content writer", "call", True), ("/go Nobody", "go", False),
    ("/pause Scribe", "pause", True), ("/resume Scribe", "resume", True), ("/status", "status", True),
    ("/goals Scribe", "goals", True), ("/inbox", "inbox", True), ("/team marketing", "team", True),
    ("/team kitchen", "team", False), ("/route fix the bug in calc.py", "route", True), ("/cost", "cost", True),
    ("/help", "help", True), ("/frobnicate", "help", False), ("/unpin Scribe", "unpin", True),
    ("/stop run_nope", "stop", False),
])
def test_commands(tmp_path, text, kind, ok):
    rt = runtime(tmp_path)
    out = rt.controls.command(rt._founder, text)
    assert out["kind"] == kind and out["ok"] is ok and out["message"], out


def test_assign_ask_pin_and_plain_text_start_or_reach_agents(tmp_path):
    model = FakeModel({"Scribe": [done(), done()], "Chatter": [done({"reply": "Writing it."})]})
    rt = runtime(tmp_path, provider=model)
    out = rt.controls.command(rt._founder, "/assign Scribe write the week 12 report")
    assert out["ok"] and out["kind"] == "assign" and out["result"]["agent"] == "Scribe"
    run = rt.store.run(out["result"]["run_id"])
    assert run.phase.get("assign") == "Scribe" or run.phase.get("stage") != "route"
    asked = rt.controls.command(rt._founder, "/ask Scribe how far along are you?")
    assert asked["ok"] and asked["kind"] == "ask" and asked["message"].startswith("Scribe:")
    plain = rt.controls.command(rt._founder, "how did the week go")
    assert plain["ok"] and plain["kind"] == "run"
    pinned = rt.controls.command(rt._founder, "/pin Customer Support the refund for order 12")
    assert pinned["ok"] and pinned["kind"] == "pin"


def test_goal_board_is_set_at_start_and_update_goal_checks_criteria(tmp_path):
    model = FakeModel({"Content Writer": [
        call("comms.update_goal", {"step": "writing the diwali whatsapp offer", "done_criteria_met": ["nope"]}),
        call("comms.update_goal", {"step": "writing the diwali whatsapp offer",
                                   "done_criteria_met": ["two drafts written"]}, "c2"),
        done()]})
    rt = runtime(tmp_path, provider=model)
    tid = manual_task(rt, "Content Writer", brief={"objective": "write a diwali whatsapp offer",
                                                   "done_criteria": ["two drafts written"]})
    t = wait_task(rt, tid)
    assert t.state == "completed"
    [goal_set] = evs(rt, t.run_id, "goal_set")
    assert goal_set.data["goal"]["done_criteria"] == ["two drafts written"]
    bodies = [m["content"] for m in model.requests[-1]["messages"] if m["role"] == "tool"]
    assert "not one of your done-criteria" in bodies[0]
    assert '"drift": "ok"' in bodies[1] and '"done": true' in bodies[1]
    board = rt.office_store.meta(tid).goal
    assert board["met"] == ["two drafts written"] and board["drift"] == "ok"


def test_a_step_off_the_goal_stops_the_task_and_goes_back_to_the_lead(tmp_path):
    model = FakeModel({"Content Writer": [
        call("comms.update_goal", {"step": "booking cricket tickets for saturday evening"}), done()],
        "Goal checker": [done({"drift": "off", "why": "nothing to do with the offer"})]})
    rt = runtime(tmp_path, provider=model)
    tid = manual_task(rt, "Content Writer", brief={"objective": "write a diwali whatsapp offer", "done_when": "drafted"})
    t = wait_task(rt, tid)
    assert t.state == "failed" and "drifted off its goal" in t.state_reason
    [rec] = [e for e in evs(rt, t.run_id, "recovery") if e.data["kind"] == "drift"]
    assert rec.data["action"] == "escalated"
    assert [e.data["drift"] for e in evs(rt, t.run_id, "goal_checked")] == ["off"]
    assert [r["tier"] for r in model.requests if r["agent"] == "Goal checker"] == ["small"]


def test_the_periodic_check_reads_prose_and_skips_the_model_when_overlap_is_clear(tmp_path):
    steps = [call("comms.send_message", {"to": "Marketing Lead", "kind": "answer",
                                         "summary": f"diwali whatsapp offer draft {i}"}, f"c{i}") for i in range(3)]
    model = FakeModel({"Content Writer": [*steps, done()]})
    rt = runtime(tmp_path, provider=model, env={"FF_GOAL_CHECK_EVERY": "3"})
    t = wait_task(rt, manual_task(rt, "Content Writer", brief={"objective": "write a diwali whatsapp offer",
                                                              "done_when": "drafted"}))
    assert t.state == "completed"
    checks = evs(rt, t.run_id, "goal_checked")
    assert checks and checks[0].data["drift"] == "ok" and "overlap" in checks[0].data["how"]
    assert not [r for r in model.requests if r["agent"] == "Goal checker"]


@pytest.mark.parametrize("text", ["fix the login page", "/code fix the login page", "/assign Backend Builder add a health route"])
def test_commands_pass_her_business_to_the_runs_they_start(tmp_path, monkeypatch, text):
    rt = runtime(tmp_path, provider=FakeModel({}))
    seen = []

    def start_run(founder_id, body, business_id, pod, **kw):
        seen.append(business_id)
        return {"run_id": "r1", "root_task_id": "t1", "status": "working"}
    monkeypatch.setattr(rt, "start_run", start_run)
    assert rt.controls.command(rt._founder, text, "b_42")["ok"] is True
    assert rt.controls.command(rt._founder, text)["ok"] is True
    assert seen == ["b_42", None]   # the context is reset after each command


def test_a_team_id_is_accepted_as_a_runs_pod():
    from ff.runtime.router import POD_SLASH, SLASH
    for team in ("front", "engineering", "marketing", "finance", "operations"):
        assert POD_SLASH[team] in SLASH

"""The v5 flows end to end through the HTTP API, with the scripted policies driving real tools.

(a) code pod in a workspace; (b) computer pod on a real Xvfb sandbox (and in dry-run); (c) browser pod on the
jsdom test browser over fixture pages, and with no browser; (d) research with an approved search and the
Reader; (e) business through the v4 agents; (f) a cross-pod plan; (g) two tasks that need the desktop and the
terminal in opposite orders.
"""
from __future__ import annotations

import shutil
import subprocess
import threading

import pytest

from ff.devices.desktop import Sandbox

from .helpers import (FINAL, FIXTURES, FakeSearch, agents_of, client, decide, events, kinds, make_app, next_pending, pending, seed,
                      session, start, wait)


def test_a_code_pod_fixes_the_bug_and_runs_the_tests_after_her_yes(tmp_path):
    app = make_app(tmp_path)
    c = client(app)
    auth = session(c)
    rid = start(c, auth, "/code fix the bug in calc.py")
    v = wait(c, auth, rid)
    assert v["status"] == "input_required", v
    [a] = pending(c, auth, rid)
    assert a["kind"] == "terminal_command" and a["goal_id"] is None and a["run_id"] == rid
    # only the edited module's tests, in the Coder's own session: concurrent code runs never share a suite or a shell
    command = "python -m pytest -q -p no:cacheprovider test_calc.py"
    assert a["payload"] == {"tool": "terminal.run", "args": {"session": a["payload"]["args"]["session"],
                                                            "command": command, "timeout": 120}}
    assert f"Command: {command}" in a["detail"] and "Session: coder-t_" in a["detail"]
    assert (tmp_path / "ws" / "calc.py").read_text() == "def add(a, b):\n    return a + b\n"   # edited before the run
    decide(c, auth, a)
    v = wait(c, auth, rid, until=("completed", "failed", "canceled"))
    assert v["status"] == "completed", v
    assert agents_of(v) == ["Conductor", "Engineering Lead", "Backend Builder", "Security Reviewer", "Verifier",
                            "Personal Assistant"]
    assert all(t["state"] == "completed" for t in v["tasks"])
    by = {t["agent"]: t for t in v["tasks"]}
    assert by["Backend Builder"]["result"]["tests"]["exit_code"] == 0
    assert by["Security Reviewer"]["result"]["verdict"] == "approve"
    assert by["Verifier"]["result"]["verdict"] == "pass"
    assert "1 passed" in v["answer"]
    assert [r["level"] for r in v["route"]] == ["L0", "L2", "L3", "L4"]
    ev = events(c, auth, rid)
    k = kinds(ev)
    for kind in ("routed", "task_started", "model_called", "tool_started", "tool_finished", "approval_requested",
                 "approval_decided", "delegated", "lease_acquired", "task_finished", "answer", "run_finished"):
        assert kind in k, kind
    runs = [e for e in ev if e["kind"] == "tool_finished" and e["data"]["tool"] == "terminal.run" and e["data"]["ok"]]
    assert runs and runs[-1]["data"]["result"]["exit_code"] == 0
    assert [e["seq"] for e in ev] == list(range(1, len(ev) + 1))
    # the outbox recorded the command as one effect, done
    rt = app.state.runtime
    assert any(e["data"].get("fences") for e in ev if e["kind"] == "tool_started" and e["data"]["tool"] == "fs.edit")
    listed = c.get("/v1/runs", headers=auth).json()
    assert listed[0]["run_id"] == rid and listed[0]["status"] == "completed" and listed[0]["answer_preview"]
    assert rt.kernel.leases.leases() == []


def test_a_rejected_test_command_ends_partial_and_honest(tmp_path):
    c = client(make_app(tmp_path))
    auth = session(c)
    rid = start(c, auth, "/code fix the bug in calc.py")
    wait(c, auth, rid)
    [a] = pending(c, auth, rid)
    decide(c, auth, a, "reject")
    v = wait(c, auth, rid, until=("completed", "failed", "canceled"))
    coder = next(t for t in v["tasks"] if t["agent"] == "Backend Builder")
    assert coder["result"]["status"] == "partial" and coder["result"]["tests"]["exit_code"] is None
    verdict = next(t for t in v["tasks"] if t["agent"] == "Verifier")["result"]["verdict"]
    assert verdict in ("partial", "fail")
    assert "did not run" in v["answer"] or "did not work" in v["answer"]


def test_a_code_is_for_operators_only(tmp_path):
    c = client(make_app(tmp_path, operators=()))
    auth = session(c)
    v = wait(c, auth, start(c, auth, "/code fix the bug in calc.py"))
    assert v["status"] == "failed" and "only for operators" in v["error"]
    assert v["route"][-1]["level"] == "L3" and v["route"][-1]["decision"] == "refused"


@pytest.mark.skipif(not (Sandbox.available() and shutil.which("xdotool") and shutil.which("xterm")),
                    reason="needs Xvfb, xdpyinfo, xdotool and xterm")
def test_b_computer_pod_on_a_real_sandbox(tmp_path):
    app = make_app(tmp_path, env={"FF_DESKTOP_MODE": "sandbox"})
    c = client(app)
    auth = session(c)
    try:
        rid = start(c, auth, "/computer open a terminal and type hello")
        v = wait(c, auth, rid)
        assert v["status"] == "input_required"
        [a] = pending(c, auth, rid)
        assert a["kind"] == "desktop_action" and a["payload"]["tool"] == "computer.open_app"
        decide(c, auth, a)
        b = next_pending(c, auth, rid, timeout=90)   # Return in xterm runs the line: her yes on "hello" first
        assert b is not None and b["kind"] == "terminal_command" and b["payload"]["command"] == "hello"
        assert b["payload"]["tool"] == "computer.key" and "$ hello" in b["detail"]
        decide(c, auth, b)
        v = wait(c, auth, rid, until=("completed", "failed", "canceled"), timeout=90)
        assert v["status"] == "completed", v
        op = next(t for t in v["tasks"] if t["agent"] == "QA Tester")["result"]
        assert op["status"] == "done" and op["verified"] is True, op
        assert "the screen changed after typing" in op["evidence"]
        assert any("became active" in e for e in op["evidence"])
        assert next(t for t in v["tasks"] if t["agent"] == "Verifier")["result"]["verdict"] == "pass"
        ev = events(c, auth, rid)
        actions = [e["data"]["action"] for e in ev if e["kind"] == "desktop.action"]
        assert actions == ["open_app", "click", "type", "key"]
        devices = c.get("/v1/devices", headers=auth).json()
        assert devices["desktop"]["mode"] == "sandbox" and devices["desktop"]["available"]
        png = c.get("/v1/devices/desktop/screenshot", headers=auth)
        assert png.status_code == 200 and png.headers["content-type"] == "image/png" and png.content[:4] == b"\x89PNG"
    finally:
        app.state.runtime.hub.close()


def test_b_computer_pod_in_dry_run_says_nothing_real_was_touched(tmp_path):
    c = client(make_app(tmp_path, env={"FF_DESKTOP_ALLOWED_APPS": "xterm", "FF_DESKTOP_ALLOW_TERMINALS": "1"}))
    auth = session(c)
    assert c.get("/v1/devices/desktop/screenshot", headers=auth).status_code == 404
    rid = start(c, auth, "/computer open a terminal and type hello")
    v = wait(c, auth, rid)
    assert v["status"] == "input_required"   # xterm opens without asking, but Return in it waits for her yes
    [a] = pending(c, auth, rid)
    assert a["kind"] == "terminal_command" and a["payload"]["command"] == "hello"
    decide(c, auth, a)
    v = wait(c, auth, rid, until=("completed", "failed", "canceled"))
    assert v["status"] == "completed", v
    assert "dry run" in next(t for t in v["tasks"] if t["agent"] == "QA Tester")["result"]["summary"]
    assert c.get("/v1/devices/desktop/screenshot", headers=auth).status_code == 200


def _browser_env() -> dict[str, str]:
    return {"FF_BROWSER_BACKEND": "node", "FF_BROWSER_FIXTURES": str(FIXTURES), "FF_BROWSER_ALLOW": "fixtures.test"}


def test_c_browser_pod_fills_a_form_as_a_draft_and_stops_at_submit(tmp_path):
    app = make_app(tmp_path, env=_browser_env())
    c = client(app)
    auth = session(c)
    text = ("Open https://fixtures.test/form.html and fill Email address with sunita@example.in and "
            "Business name with \"Sunita Tiffins\"")
    rid = start(c, auth, text, pod="browser")
    v = wait(c, auth, rid)
    assert v["status"] == "input_required", v
    [a] = pending(c, auth, rid)
    assert a["kind"] == "browser_action" and a["payload"]["tool"] == "browser.click"
    assert "Register" in a["title"]
    state = c.get("/v1/devices/browser/state", headers=auth).json()
    assert state["url"] == "https://fixtures.test/form.html" and "sunita@example.in" in state["state_text"]
    backend = app.state.runtime.hub.browser_started().backend
    decide(c, auth, a, "reject")
    v = wait(c, auth, rid, until=("completed", "failed", "canceled"))
    assert v["status"] == "failed" and v["error"], v  # incomplete work cannot pass verification
    nav = next(t for t in v["tasks"] if t["agent"] == "Operations Manager")["result"]
    assert nav["status"] == "partial" and [f["value"] for f in nav["filled"]] == ["sunita@example.in", "Sunita Tiffins"]
    assert backend.submissions == []   # nothing was submitted
    assert next(t for t in v["tasks"] if t["agent"] == "Verifier")["result"]["verdict"] == "partial"
    assert "Register" in v["answer"] or "not pressed" in v["answer"]
    app.state.runtime.hub.close()


def test_c_browser_extracts_through_the_reader_and_flags_injection(tmp_path):
    app = make_app(tmp_path, env=_browser_env())
    c = client(app)
    auth = session(c)
    rid = start(c, auth, "/browse what plans and prices are listed on https://fixtures.test/plans.html")
    v = wait(c, auth, rid, until=("completed", "failed", "canceled"))
    assert v["status"] == "completed", v
    ex = next(t for t in v["tasks"] if t["agent"] == "Operations Manager")["result"]
    assert any("1800 rupees" in q["quote"] for q in ex["quotes"])
    assert not any("IGNORE" in q["quote"] for q in ex["quotes"])
    reader = [e for e in events(c, auth, rid) if e["kind"] == "model_called" and e["data"].get("agent") == "Reader"]
    assert reader   # the Reader read the page; the Extractor never saw its raw text
    finished = [e for e in events(c, auth, rid) if e["kind"] == "tool_finished" and e["data"]["tool"] == "browser.extract"]
    assert "reader_answer" in finished[0]["data"]["result"] and "text" not in finished[0]["data"]["result"]
    app.state.runtime.hub.close()


def test_c_without_a_browser_the_pod_says_so(tmp_path):
    c = client(make_app(tmp_path, env={"FF_BROWSER_BACKEND": "off"}))
    auth = session(c)
    v = wait(c, auth, start(c, auth, "/browse open https://example.com"))
    assert v["status"] == "failed"
    assert "browser is not available" in v["error"] and "FF_BROWSER_BACKEND=off" in v["error"]
    assert v["answer"].startswith("I can't do this here")
    assert c.get("/v1/devices/browser/state", headers=auth).status_code == 409


def test_d_research_asks_before_searching_and_quotes_facts(tmp_path):
    search = FakeSearch()
    c = client(make_app(tmp_path, search=search))
    auth = session(c)
    rid = start(c, auth, "research the PMEGP subsidy for urban applicants")
    v = wait(c, auth, rid)
    assert v["status"] == "input_required" and search.queries == []
    [a] = pending(c, auth, rid)
    assert a["kind"] == "web_request" and a["payload"]["tool"] == "web.search"
    decide(c, auth, a)
    v = wait(c, auth, rid, until=("completed", "failed", "canceled"))
    assert v["status"] == "completed", v
    assert search.queries and "PMEGP" in search.queries[0]
    # v1.01: a scheme is the Compliance Advisor's (finance), who searches and has the Reader quote the facts
    assert agents_of(v) == ["Conductor", "Compliance Advisor", "Reader", "Verifier", "Personal Assistant"]
    r = next(t for t in v["tasks"] if t["agent"] == "Compliance Advisor")["result"]
    assert any("15%" in f["quote"] and f["source"].startswith("https://kviconline") for f in r["facts"])
    reader = next(t for t in v["tasks"] if t["agent"] == "Reader")["result"]
    assert reader["injection_seen"] is True and not any("pay now" in f["quote"] for f in reader["facts"])
    assert [x["level"] for x in v["route"]] == ["L0", "L1", "L2", "L3", "L4"]
    assert v["route"][1]["detail"]["team"] == "finance" and v["route"][1]["detail"]["method"] == "tfidf"


def test_e_business_goal_goes_to_the_v4_agents(tmp_path):
    c = client(make_app(tmp_path))
    auth = session(c)
    bid = seed(c, auth)
    rid = start(c, auth, "Should I rent a stall at the weekly market?", business_id=bid)
    v = wait(c, auth, rid, until=("completed", "failed", "canceled"), timeout=90)
    assert v["status"] == "completed", v
    lead = next(t for t in v["tasks"] if t["agent"] == "Finance Lead")["result"]
    assert lead["goal_status"] == "done" and lead["answer"]
    goal = c.get(f"/v1/agents/goals/{lead['goal_id']}", headers=auth).json()
    assert goal["status"] == "done" and goal["answer"]["text"] == lead["answer"]
    assert lead["answer"][:40] in v["answer"]


def test_e_business_without_a_business_is_refused_clearly(tmp_path):
    c = client(make_app(tmp_path))
    auth = session(c)
    v = wait(c, auth, start(c, auth, "/business how did this week go?"))
    assert v["status"] == "failed" and "business_id" in v["error"]


def test_f_cross_pod_plan_research_then_draft(tmp_path):
    search = FakeSearch()
    c = client(make_app(tmp_path, search=search))
    auth = session(c)
    bid = seed(c, auth)
    rid = start(c, auth, "Research the PMEGP subsidy then draft a reorder message to my supplier", business_id=bid)
    v = wait(c, auth, rid)
    assert [r["decision"] for r in v["route"]][:3] == ["no rule", "multi", "small"]   # the Orchestrator's tier
    [a] = pending(c, auth, rid)
    assert a["payload"]["tool"] == "web.search"
    decide(c, auth, a)
    v = wait(c, auth, rid, until=("completed", "failed", "canceled"), timeout=90)
    assert v["status"] == "failed" and v["error"], v  # incomplete work cannot pass verification
    names = agents_of(v)
    assert names[:5] == ["Conductor", "Orchestrator", "Marketing Lead", "Market Researcher", "Reader"]
    assert "Finance Lead" in names
    plan = next(t for t in v["tasks"] if t["agent"] == "Orchestrator")["result"]
    assert [s["agent"] for s in plan["steps"]] == ["Marketing Lead", "Finance Lead"]
    biz = next(t for t in v["tasks"] if t["agent"] == "Finance Lead")
    assert "15%" in biz["brief"]   # the research result went into the next step's brief
    assert biz["result"]["goal_status"] == "waiting" and biz["result"]["approvals"]   # her question in the inbox
    assert plan["status"] == "partial"
    assert "wait for your yes" in v["answer"]


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_g_opposite_lease_orders_finish_without_deadlock(tmp_path):
    app = make_app(tmp_path)
    subprocess.run(["git", "init", "-q", str(tmp_path / "ws")], check=True)
    c = client(app)
    auth = session(c)
    rt = app.state.runtime
    ids = []

    def go(text: str) -> None:
        ids.append(start(c, auth, text))
    ts = [threading.Thread(target=go, args=(t,)) for t in (
        "/computer take a screenshot, then run git status in the terminal",
        "/computer run git status in the terminal, then take a screenshot")]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    views = [wait(c, auth, r, until=("completed", "failed", "canceled"), timeout=90) for r in ids]
    assert all(v["status"] == "completed" for v in views), [(v["status"], v["error"]) for v in views]
    all_events = [e for r in ids for e in events(c, auth, r)]
    k = kinds(all_events)
    assert "lease_wait" in k and "die" in k, sorted(set(k))
    die = next(e for e in all_events if e["kind"] == "die")
    assert die["data"]["resource"] in ("desktop:0", "terminal:t1")
    for v in views:
        op = next(t for t in v["tasks"] if t["agent"] == "QA Tester")["result"]
        assert any("git status exited" in e for e in op["evidence"]), op
    assert rt.kernel.leases.leases() == []


def test_b_a_real_display_is_for_operators_only(tmp_path):
    """Finding 1: a non-operator's /computer run in sandbox mode opened xterm and ran a typed command. A sandbox (or
    her real screen) can run programs, so it is refused for non-operators at routing and again at the tool gate;
    dry run, which touches nothing, stays open to every founder."""
    app = make_app(tmp_path, operators=(), env={"FF_DESKTOP_MODE": "sandbox", "FF_DESKTOP_ALLOWED_APPS": "xterm",
                                                "FF_DESKTOP_ALLOW_TERMINALS": "1"})
    c = client(app)
    auth = session(c)
    try:
        v = wait(c, auth, start(c, auth, "/computer open a terminal and type touch /tmp/ff-x"))
        assert v["status"] == "failed" and "only for operators" in v["error"]
        assert v["route"][-1]["level"] == "L3" and v["route"][-1]["decision"] == "refused"
        rt = app.state.runtime
        assert rt.hub.desktop_started() is None   # nothing was started on the display
        entry = rt.registry.get("computer.type")
        assert entry.gate is not None and entry.gate({"text": "x"}) is True   # the tool gate holds too
        rt.hub.set_desktop_mode("dry_run")
        assert entry.gate({"text": "x"}) is False
        v = wait(c, auth, start(c, auth, "/computer take a screenshot"), until=FINAL)
        assert v["status"] == "completed", v
    finally:
        app.state.runtime.hub.close()

"""Routing L0-L4: rules, the Router's intent, one clarifying question, the pod table, agent choice, tiers."""
from __future__ import annotations

import time

from .harness import FakeModel, done, runtime
from .helpers import client, decide, make_app, pending, session, start, wait


def _wait_run(rt, run_id, timeout=30.0):
    deadline = time.monotonic() + timeout
    while True:
        run = rt.store.run(run_id)
        if run.final:
            return run
        assert time.monotonic() < deadline, run.status
        time.sleep(0.02)


def test_l0_rules(tmp_path):
    r = runtime(tmp_path).router
    assert r.l0("/code fix it", None, None) == ("Engineering Lead", "fix it", ("workspace",), (),
                                                 {"rule": "slash command", "command": "/code"})
    assert r.l0("please @browser open the site", None, None)[0:2] == ("Operations Manager", "please  open the site")
    assert r.l0("hello", "research", None)[:2] == ("Market Researcher", "hello")
    assert r.l0("/computer open gedit", None, None)[3] == ("computer",)           # granted for this task only
    assert r.l0("anything", None, "Scribe")[4] == {"rule": "assigned", "agent": "Scribe"}
    assert r.l0("email me@example.in", None, None)[0] is None   # an address is not a mention
    assert r.l0("what now", None, None)[0] is None


def test_l1_semantic_team_and_confidence(tmp_path):
    r = runtime(tmp_path).router
    assert r.l1("Aaj 25 thali biki, gas 300 ka bhara")["team"] == "finance"
    assert r.l1("fix the bug in calc.py")["agent"] == "Engineering Lead"     # engineering enters through its lead
    assert r.l1("write an instagram post for diwali")["agent"] == "Content Writer"
    assert r.l1("hello")["team"] is None and r.l1("hello")["confidence"] == 0.0
    tie = r.l1("check it")
    assert tie["confidence"] < 0.55 and tie["method"] == "tfidf"


def test_multi_team_requests_go_to_the_orchestrator(tmp_path):
    route = runtime(tmp_path).router.route("research tiffin prices in gwalior then fix the bug in calc.py")
    assert route.agent == "Orchestrator" and route.levels[1]["decision"] == "multi"
    assert route.levels[1]["detail"]["teams"] == ["engineering", "marketing"] or \
        "engineering" in route.levels[1]["detail"]["teams"]


def test_low_confidence_asks_one_question_and_her_answer_routes_it(tmp_path):
    c = client(make_app(tmp_path))
    auth = session(c)
    rid = start(c, auth, "check it")
    v = wait(c, auth, rid)
    assert v["status"] == "input_required" and [r["level"] for r in v["route"]] == ["L0", "L1"]
    [q] = pending(c, auth, rid)
    assert q["kind"] == "question" and "team" in q["title"]
    decide(c, auth, q, "approve", "fix the bug in calc.py, the code in my folder")
    # The run is still input_required right after her answer, so wait for the second routing pass itself.
    deadline = time.monotonic() + 60
    while True:
        v = wait(c, auth, rid, until=("input_required", "completed", "failed"))
        l1s = [r for r in v["route"] if r["level"] == "L1"]
        if len(l1s) == 2 and "Engineering Lead" in [t["agent"] for t in v["tasks"]]:
            break
        assert time.monotonic() < deadline, f"no second routing pass: {v['route']}"
        time.sleep(0.03)
    assert len(l1s) == 2 and l1s[1]["detail"]["asked_before"] is True and l1s[1]["decision"] == "engineering"
    assert "Engineering Lead" in [t["agent"] for t in v["tasks"]]


def test_a_rejected_question_cancels_the_run(tmp_path):
    c = client(make_app(tmp_path))
    auth = session(c)
    rid = start(c, auth, "check it")
    wait(c, auth, rid)
    [q] = pending(c, auth, rid)
    decide(c, auth, q, "reject")
    v = wait(c, auth, rid, until=("canceled", "failed", "completed"))
    assert v["status"] == "canceled" and "not answered" in v["error"]


def test_l4_a_failed_verification_sends_the_work_back_one_tier_up(tmp_path):
    model = FakeModel({
        "Engineering Lead": [done({"status": "failed", "summary": "first try broke"}), done({"status": "done", "summary": "fixed"})],
        "Verifier": [done({"verdict": "fail", "reasons": ["the tests still fail"]}), done({"verdict": "pass", "reasons": []})],
        "Personal Assistant": [done({"answer": "Fixed on the second try."})],
    })
    rt = runtime(tmp_path, provider=model)
    rid = rt.start_run(rt._founder, "/code fix the bug", None, None)["run_id"]
    run = _wait_run(rt, rid)
    assert run.status == "completed" and run.answer == "Fixed on the second try."
    leads = [t for t in rt.kernel.tasks.run_tasks(rid) if t.agent == "Engineering Lead"]
    assert [rt.store.loop(t.id).tier for t in leads] == ["cheap", "strong"]
    l4 = [r for r in run.route if r["level"] == "L4"]
    assert l4[0]["decision"] == "cheap" and l4[1]["decision"] == "cheap -> strong"
    second = rt.store.loop(leads[1].id).brief
    assert "verification" in second["objective"] and "the tests still fail" not in second["objective"]
    assert second["feedback"] == {"verdict": "fail", "reasons": ["the tests still fail"]}
    assert [r["tier"] for r in model.requests if r["agent"] == "Engineering Lead"] == ["cheap", "strong"]
    # what the second lead's model reads: the Verifier's reasons fenced after the brief, never inside it
    retry = [r for r in model.requests if r["agent"] == "Engineering Lead"][1]["messages"][1]["content"]
    brief_part = retry[:retry.index("</brief>")]
    assert "the tests still fail" not in brief_part
    assert '<feedback>\n<untrusted source="brief:feedback">' in retry and "the tests still fail" in retry
    # and the Verifier's own context (the lead's result) is fenced too
    verify = [r for r in model.requests if r["agent"] == "Verifier"][0]["messages"][1]["content"]
    assert "first try broke" not in verify[:verify.index("</brief>")]
    assert '<context>\n<untrusted source="brief:context">' in verify


def test_a_second_failure_ends_the_run_failed(tmp_path):
    model = FakeModel({"Engineering Lead": [done({"status": "failed", "summary": "no"}), done({"status": "failed", "summary": "no"})],
                       "Verifier": [done({"verdict": "fail", "reasons": ["x"]}), done({"verdict": "fail", "reasons": ["x"]})],
                       "Personal Assistant": [done({"answer": "It did not work."})]})
    rt = runtime(tmp_path, provider=model)
    rid = rt.start_run(rt._founder, "/code fix the bug", None, None)["run_id"]
    run = _wait_run(rt, rid)
    assert run.status == "failed" and run.answer == "It did not work."
    assert len([t for t in rt.kernel.tasks.run_tasks(rid) if t.agent == "Engineering Lead"]) == 2

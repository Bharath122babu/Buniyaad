"""The agent loop: exit rule, step cap, retries, bad calls, stuck rules, compaction, escalation, budgets,
device batches and the finish guard."""
from __future__ import annotations


from ff.agentsys.providers import ChatResult
from ff.runtime.loop import COMPACTION_TEMPLATE, FINAL_TURN, NOT_RUN_CHANGED
from ff.runtime.models import ContextOverflow, ModelClient, ModelSettings, RetryableError

from ff.runtime.scripted import _body

from .harness import FakeModel, call, calls, done, evs, kinds, manual_task, runtime, wait_task


def _tool_msgs(req):
    return [m for m in req["messages"] if m["role"] == "tool"]


def test_exit_rule_a_reply_without_tool_calls_ends_the_task(tmp_path):
    model = FakeModel({"Backend Builder": [call("fs.read", {"path": "calc.py"}), done({"status": "done", "summary": "read it"})]})
    rt = runtime(tmp_path, provider=model)
    tid = manual_task(rt, "Backend Builder")
    t = wait_task(rt, tid)
    assert t.state == "completed" and t.result == {"status": "done", "summary": "read it"}
    assert len(model.requests) == 2
    run_id = t.run_id
    k = kinds(rt, run_id)
    assert k.count("model_called") == 2 and "tool_finished" in k and "task_finished" in k
    assert rt.kernel.board.resolve(run_id, f"bb:result/{tid}@1") == t.result
    # budgets: the upper bound was charged before each call and the unused part refunded
    assert t.used.tokens == 2 * 15 and t.used.tool_calls == 1


def test_a_reported_failure_fails_the_task(tmp_path):
    rt = runtime(tmp_path, {"Backend Builder": [done({"status": "failed", "summary": "cannot"})]})
    assert wait_task(rt, manual_task(rt, "Backend Builder")).state == "failed"


def test_step_cap_ends_with_one_tools_off_turn(tmp_path):
    # every turn calls a different read so no stuck rule fires; the step cap comes from the agent file
    model = FakeModel({})
    rt = runtime(tmp_path, provider=model)
    cap = rt.defs["QA Tester"].max_steps
    model.script["QA Tester"] = [call("computer.elements", {"query": f"q{i}"}) for i in range(cap)] + \
        [done({"summary": "final"})]
    tid = manual_task(rt, "QA Tester", grant=("computer",))
    t = wait_task(rt, tid)
    assert t.state == "completed" and t.result == {"summary": "final"}
    mine = [r for r in model.requests if r["agent"] == "QA Tester"]
    last = mine[-1]
    assert len(mine) == cap + 1 and last["tools"] == []
    assert any(m["role"] == "user" and m["content"] == FINAL_TURN for m in last["messages"])
    assert "step_limit" in kinds(rt, t.run_id)


def test_step_cap_without_a_result_hands_the_task_to_a_fresh_copy(tmp_path):
    # v1.01 recovery: a step cap with no valid result is "stuck"; a fresh copy starts from a checkpoint
    model = FakeModel({})
    rt = runtime(tmp_path, provider=model)
    cap = rt.defs["QA Tester"].max_steps
    model.script["QA Tester"] = [call("computer.elements", {"query": f"q{i}"}) for i in range(cap + 1)] + \
        [done({"summary": "the fresh copy finished"})]
    t = wait_task(rt, manual_task(rt, "QA Tester", grant=("computer",)))
    assert t.state == "completed" and t.result == {"summary": "the fresh copy finished"}
    k = kinds(rt, t.run_id)
    assert "step_limit" in k
    [handoff] = [e for e in evs(rt, t.run_id, "recovery") if e.data.get("action") == "handoff"]
    assert handoff.data["kind"] == "step_cap" and "step limit" in handoff.data["why"]


def test_retry_waits_2s_doubling_with_jitter_capped_at_30_and_honours_retry_after(tmp_path):
    client = ModelClient(FakeModel({}), ModelSettings(), sleep=lambda s: None, rand=lambda: 1.0)
    assert [client.delay(n, None) for n in range(6)] == [2.0, 4.0, 8.0, 16.0, 30.0, 30.0]
    client.rand = lambda: 0.0
    assert client.delay(0, None) == 1.0 and client.delay(3, 7.0) == 7.0 and client.delay(0, 99.0) == 30.0
    model = FakeModel({"Backend Builder": [RetryableError("HTTP 429", 3.0), RetryableError("HTTP 503"), done()]})
    rt = runtime(tmp_path, provider=model)
    waits: list[float] = []
    rt.models.sleep, rt.models.rand = waits.append, (lambda: 1.0)
    t = wait_task(rt, manual_task(rt, "Backend Builder"))
    assert t.state == "completed" and waits == [3.0, 4.0]
    retries = evs(rt, t.run_id, "model_retry")
    assert [e.data["attempt"] for e in retries] == [1, 2] and retries[0].data["wait_s"] == 3.0


def test_retries_give_up_after_five_attempts_then_the_next_tier(tmp_path):
    # five attempts on the agent's tier, then (v1.01 recovery) five on the next tier up, then the task fails
    model = FakeModel({"Backend Builder": [RetryableError("HTTP 500")] * 10})
    rt = runtime(tmp_path, provider=model)
    rt.models.sleep = lambda s: None
    t = wait_task(rt, manual_task(rt, "Backend Builder"))
    assert t.state == "failed" and "gave up after 5 attempts" in t.state_reason
    assert [r["tier"] for r in model.requests] == ["cheap"] * 5 + ["strong"] * 5
    [rec] = [e for e in evs(rt, t.run_id, "recovery") if e.data["kind"] == "model_failure"]
    assert rec.data["action"] == "next_tier" and rec.data["tier"] == "strong"


def test_context_overflow_is_never_retried(tmp_path):
    model = FakeModel({"Backend Builder": [ContextOverflow("over")]})
    rt = runtime(tmp_path, provider=model)
    rt.models.sleep = lambda s: (_ for _ in ()).throw(AssertionError("must not sleep"))
    t = wait_task(rt, manual_task(rt, "Backend Builder"))
    assert t.state == "failed" and "context window" in t.state_reason and len(model.requests) == 1


def test_a_bad_call_is_an_error_result_the_model_fixes(tmp_path):
    model = FakeModel({"Backend Builder": [call("fs.read", {"file": "calc.py"}), call("fs.read", None, "c2"),
                                 call("fs.read", {"path": "calc.py"}, "c3"), done()]})
    rt = runtime(tmp_path, provider=model)
    t = wait_task(rt, manual_task(rt, "Backend Builder"))
    assert t.state == "completed"
    bad = _body(_tool_msgs(model.requests[1])[0]["content"])
    assert bad["ok"] is False and "invalid arguments" in bad["error"] and "Required: path" in bad["error"]
    assert "one JSON object" in _tool_msgs(model.requests[2])[1]["content"]
    assert "return a - b" in _tool_msgs(model.requests[3])[2]["content"]
    assert len(evs(rt, t.run_id, "tool_refused")) == 2


def test_a_tool_the_agent_does_not_have_is_refused(tmp_path):
    model = FakeModel({"Backend Builder": [call("browser.navigate", {"url": "https://x.in"}), done()]})
    rt = runtime(tmp_path, provider=model)
    t = wait_task(rt, manual_task(rt, "Backend Builder"))
    assert "not one of your tools" in _tool_msgs(model.requests[1])[0]["content"]
    assert t.state == "completed"


def test_stuck_same_error_three_times_is_a_doom_loop_that_stops_the_task(tmp_path):
    same = [call("fs.read", {"path": "missing.py"}, f"c{i}") for i in range(5)]
    model = FakeModel({"Backend Builder": same})
    rt = runtime(tmp_path, provider=model)
    t = wait_task(rt, manual_task(rt, "Backend Builder"))
    assert t.state == "failed" and t.state_reason.startswith("doom loop")
    [stuck] = evs(rt, t.run_id, "stuck")
    assert stuck.data["rule"] == "repeat_error" and stuck.data["severity"] == "stop"
    [rec] = [e for e in evs(rt, t.run_id, "recovery") if e.data["kind"] == "doom_loop"]
    assert rec.data["action"] == "escalated"
    assert len(model.requests) == 3


def test_doom_loop_asks_her_and_her_no_stops_it(tmp_path):
    same = [call("fs.read", {"path": "calc.py"}, f"c{i}") for i in range(5)]
    rt = runtime(tmp_path, {"Backend Builder": same})
    tid = manual_task(rt, "Backend Builder")
    wait_task(rt, tid, until=("input_required",))
    [a] = [a for a in rt.approvals.approvals(rt._founder, "pending", None)]
    assert a.kind == "question" and "repeating itself" in a.title and a.run_id
    rt.agents.decide(rt._founder, a.id, "reject", None)
    t = wait_task(rt, tid)
    assert t.state == "failed" and "she said stop" in t.state_reason


def test_monologue_three_unaccepted_replies_go_to_a_fresh_copy(tmp_path):
    rt = runtime(tmp_path, {"Backend Builder": [done(text="hmm"), done(text="thinking"), done(text="still"),
                                                done({"status": "done", "summary": "fresh copy"})]})
    t = wait_task(rt, manual_task(rt, "Backend Builder"))
    assert t.state == "completed" and t.result["summary"] == "fresh copy"
    [stuck] = evs(rt, t.run_id, "stuck")
    assert stuck.data["rule"] == "monologue"
    [rec] = [e for e in evs(rt, t.run_id, "recovery") if e.data.get("action") == "handoff"]
    assert rec.data["kind"] == "stuck" and rec.data["handoffs"] == 1


def test_finish_guard_wants_one_json_object(tmp_path):
    model = FakeModel({"Backend Builder": [done(text="all done!"), done({"status": "done", "summary": "ok"})]})
    rt = runtime(tmp_path, provider=model)
    t = wait_task(rt, manual_task(rt, "Backend Builder"))
    assert t.state == "completed"
    feedback = [m for m in model.requests[1]["messages"] if m["role"] == "user" and "not accepted" in str(m["content"])]
    assert feedback and "exactly one JSON object" in feedback[0]["content"]


def test_compaction_keeps_the_last_three_tool_results_whole(tmp_path):
    def summary(messages):
        assert messages[-1]["content"] == COMPACTION_TEMPLATE
        return ChatResult(content="Read calc.py five times at offsets 1-5.", tokens_in=10, tokens_out=5)
    reads = [call("fs.read", {"path": "calc.py", "offset": 1, "limit": n}, f"c{n}") for n in range(1, 6)]
    model = FakeModel({"Backend Builder": [*reads[:4], summary, reads[4], summary, done()]})
    rt = runtime(tmp_path, provider=model, settings=ModelSettings(context_window=2048))
    t = wait_task(rt, manual_task(rt, "Backend Builder"))
    assert t.state == "completed", t.state_reason
    comp = evs(rt, t.run_id, "compacted")
    assert comp and comp[0].data["kept_tool_results"] == 3 and comp[0].data["dropped_messages"] >= 2
    after = next(r for r in model.requests if any("<summary of the earlier part" in str(m.get("content"))
                                                  for m in r["messages"]))
    assert len(_tool_msgs(after)) == 3
    body = [m for m in after["messages"] if "<summary of the earlier part" in str(m.get("content"))][0]
    assert "offsets 1-5" in body["content"]
    tail_calls = [m["tool_calls"][0]["arguments"]["limit"] for m in after["messages"] if m.get("tool_calls")]
    assert tail_calls == [2, 3, 4]


def test_two_tool_errors_in_a_row_move_the_task_up_one_tier(tmp_path):
    model = FakeModel({"Backend Builder": [call("fs.read", {"path": "a.py"}), call("fs.read", {"path": "b.py"}, "c2"), done()]})
    rt = runtime(tmp_path, provider=model)
    t = wait_task(rt, manual_task(rt, "Backend Builder"))
    assert [r["tier"] for r in model.requests] == ["cheap", "cheap", "strong"]
    [l4] = [e for e in evs(rt, t.run_id, "routed") if e.data["level"] == "L4"]
    assert l4.data["decision"] == "cheap -> strong" and l4.data["detail"]["why"] == "two tool errors in a row"
    assert rt.store.loop(t.id).tier == "strong"


def test_no_escalation_when_under_a_third_of_the_budget_is_left(tmp_path):
    rt = None

    def drain(messages):
        task = next(t for t in rt.kernel.tasks.run_tasks(rt.store.active_runs()[-1].id) if t.agent == "Backend Builder")
        left = rt.kernel.tasks.remaining(task.id).tokens
        rt.kernel.tasks.charge(task.id, tokens=int(left * 0.9))   # spent elsewhere: under a third is left
        return call("fs.read", {"path": "b.py"}, "c2")
    model = FakeModel({"Backend Builder": [call("fs.read", {"path": "a.py"}), drain, done()]})
    rt = runtime(tmp_path, provider=model)
    t = wait_task(rt, manual_task(rt, "Backend Builder"))
    [l4] = [e for e in evs(rt, t.run_id, "routed") if e.data["level"] == "L4"]
    assert l4.data["decision"] == "stay at cheap" and "a third" in l4.data["detail"]["rule"]
    assert [r["tier"] for r in model.requests] == ["cheap", "cheap", "cheap"]


def test_an_empty_budget_asks_her_before_the_model_is_called_and_her_no_fails_it(tmp_path):
    model = FakeModel({"Backend Builder": [done()]})
    rt = runtime(tmp_path, provider=model)
    tid = manual_task(rt, "Backend Builder", share=0.000001)
    wait_task(rt, tid, until=("input_required",))
    [a] = rt.approvals.approvals(rt._founder, "pending", None)
    assert "ran out of its tokens budget" in a.title and model.requests == []
    rt.agents.decide(rt._founder, a.id, "reject", None)
    t = wait_task(rt, tid)
    assert t.state == "failed" and "budget ran out" in t.state_reason and model.requests == []


def test_a_device_batch_stops_when_the_screen_changes(tmp_path):
    model = FakeModel({"QA Tester": [calls(("computer.click", {"coordinate": [10, 10]}),
                                                  ("computer.type", {"text": "hi"})), done()]})
    rt = runtime(tmp_path, provider=model)
    t = wait_task(rt, manual_task(rt, "QA Tester", grant=("computer",)))
    assert t.state == "completed"
    click, typed = _tool_msgs(model.requests[1])
    assert '"ok": true' in click["content"]
    assert NOT_RUN_CHANGED.format(device="desktop") in typed["content"]
    refused = evs(rt, t.run_id, "tool_refused")
    assert refused and "batch stopped" in refused[0].data["reason"]


def test_an_approval_parks_the_task_and_the_rest_of_the_batch_waits(tmp_path):
    model = FakeModel({"QA Tester": [calls(("computer.open_app", {"name": "gedit"}),
                                                  ("computer.screenshot", {})), done()]})
    rt = runtime(tmp_path, provider=model)
    tid = manual_task(rt, "QA Tester", grant=("computer",))
    wait_task(rt, tid, until=("input_required",))
    row = rt.store.loop(tid)
    assert row.status == "parked" and [c["name"] for c in row.pending] == ["computer.open_app", "computer.screenshot"]
    assert rt.registry.held(tid) == {} and rt.kernel.leases.leases(tid) == []   # leases given up while waiting
    [a] = rt.approvals.approvals(rt._founder, "pending", None)
    assert a.kind == "desktop_action" and a.payload == {"tool": "computer.open_app", "args": {"name": "gedit"}}
    rt.agents.decide(rt._founder, a.id, "approve", None)
    t = wait_task(rt, tid)
    assert t.state == "completed"
    opened, shot = _tool_msgs(model.requests[1])
    assert '"ok": true' in opened["content"]
    # the screenshot was the second call of the same turn: it ran after the approved call (or was stopped
    # because the screen changed), never before it
    assert "computer.screenshot" in shot["name"]

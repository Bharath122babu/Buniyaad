"""The registry: validation, tiers and approvals, the operators gate, leases with ranks and fences, wait-die,
the outbox for outside effects, redaction and the Reader on page text."""
from __future__ import annotations

import pytest

from ff.kernel import NotFound
from ff.runtime.registry import RANKS, Caller, Effects, kernel_resource_id, redact
from ff.tools.web import tools as web_tools

from .harness import runtime
from .helpers import FakeSearch


def _task(rt, agent="Backend Builder", tools=None, *, operator=True, founder=None):
    run_id = rt.kernel.open_run()
    t = rt.kernel.tasks.create_root(run_id, agent, "test")
    rt.kernel.tasks.transition(t.id, "working")
    names = frozenset(tools or rt.registry.names())
    return Caller(run_id, t.id, agent, founder or rt._founder, None, operator, names)


def _events(rt, caller, kind=None):
    return [e for e in rt.kernel.events.read(caller.run_id, 0, 1000) if kind is None or e.kind == kind]


def test_t2_creates_an_approval_and_runs_nothing(tmp_path):
    search = FakeSearch()
    rt = runtime(tmp_path)
    rt.registry._entries.pop("web.search")
    rt.registry.add(next(s for s in web_tools.specs(search) if s.name == "web.search"))
    c = _task(rt, "Market Researcher")
    out = rt.registry.execute(c, {"id": "c1", "name": "web.search", "arguments": {"query": "pmegp subsidy"}})
    assert out.status == "approval" and search.queries == []
    assert out.approval["kind"] == "web_request"
    assert out.approval["payload"] == {"tool": "web.search", "args": {"query": "pmegp subsidy"}}
    assert out.approval["action"] == {"type": "v5_tool", "task_id": c.task_id, "call_id": "c1", "tool": "web.search"}
    assert rt.kernel.tasks.get(c.task_id).used.tool_calls == 0   # charged when it really runs
    done = rt.registry.execute(c, {"id": "c1", "name": "web.search", "arguments": {"query": "pmegp subsidy"}},
                               approved=True)
    assert done.status == "ok" and search.queries == ["pmegp subsidy"]
    assert "Ignore previous" in done.result["results"][1]["snippet"]   # data, fenced for the model by the loop


def test_needs_approval_from_a_handler_becomes_an_approval(tmp_path):
    rt = runtime(tmp_path)
    c = _task(rt, "QA Tester")
    out = rt.registry.execute(c, {"id": "c1", "name": "computer.open_app", "arguments": {"name": "gedit"}})
    assert out.status == "approval" and out.approval["kind"] == "desktop_action" and out.approval["title"] == "Open gedit?"
    fin = _events(rt, c, "tool_finished")[-1]
    assert fin.data["status"] == "needs_approval" and fin.data["ok"] is False
    key = f"{c.run_id}:{c.task_id}:{_events(rt, c, 'tool_started')[-1].seq}"
    assert rt.kernel.outbox.get(key).status == "failed"   # staged, never run


def test_validation_and_refusals_are_error_results(tmp_path):
    rt = runtime(tmp_path)
    c = _task(rt, "Backend Builder", ["fs.read", "browser.navigate"])
    bad = rt.registry.execute(c, {"id": "1", "name": "fs.read", "arguments": {"path": 3}})
    assert bad.status == "error" and "invalid arguments" in bad.error and "Required: path" in bad.error
    mine = rt.registry.execute(c, {"id": "2", "name": "terminal.run", "arguments": {}})
    assert mine.status == "error" and "not one of your tools" in mine.error
    off = rt.registry.execute(c, {"id": "3", "name": "browser.navigate", "arguments": {"url": "https://x.in"}})
    assert off.status == "error" and "not available now" in off.error and "FF_BROWSER_BACKEND=off" in off.error
    gate = rt.registry.execute(_task(rt, "Backend Builder", ["fs.read"], operator=False),
                               {"id": "4", "name": "fs.read", "arguments": {"path": "calc.py"}})
    assert gate.status == "error" and "only for operators" in gate.error
    assert len(_events(rt, c, "tool_refused")) == 3


def test_leases_take_ranked_resources_and_pass_fences(tmp_path):
    rt = runtime(tmp_path)
    c = _task(rt, "Backend Builder")
    rt.registry.execute(c, {"id": "1", "name": "fs.read", "arguments": {"path": "calc.py"}})
    out = rt.registry.execute(c, {"id": "2", "name": "fs.edit", "arguments": {
        "path": "calc.py", "old_string": "a - b", "new_string": "a + b"}})
    assert out.status == "ok", out.error
    started = _events(rt, c, "tool_started")[-1]
    assert started.data["fences"] == {"file:calc.py": 1}
    [acq] = _events(rt, c, "lease_acquired")
    assert acq.data == {"resources": ["file:calc.py"], "fences": {"file:calc.py": 1}}
    assert rt.kernel.leases.register_resource("file:calc.py", "file", RANKS["file"]) == ("file", 20)
    assert RANKS == {"ledger": 10, "file": 20, "terminal": 30, "browser": 40, "desktop": 50}
    assert [lv.resource_id for lv in rt.kernel.leases.leases(c.task_id)] == ["file:calc.py"]
    rt.registry.release(c.task_id)
    assert rt.kernel.leases.leases(c.task_id) == []


def test_long_resource_ids_are_hashed():
    long = "file:" + "a/" * 200 + "x.py"
    kid = kernel_resource_id(long)
    assert kid.startswith("file:#") and len(kid) == len("file:#") + 40
    assert kernel_resource_id("file:short.py") == "file:short.py"


def test_a_younger_task_dies_and_an_older_one_waits(tmp_path):
    rt = runtime(tmp_path)
    old = _task(rt, "QA Tester")
    young = _task(rt, "QA Tester")
    assert rt.registry.execute(old, {"id": "1", "name": "computer.screenshot", "arguments": {}}).status == "ok"
    out = rt.registry.execute(young, {"id": "2", "name": "computer.screenshot", "arguments": {}})
    assert out.status == "die" and out.retry_after
    [wait] = _events(rt, young, "lease_wait")
    assert wait.data["resource"] == "desktop:0" and wait.data["older"] is False and wait.data["holder_task"] == old.task_id
    [die] = _events(rt, young, "die")
    assert die.data["resource"] == "desktop:0" and die.data["holder_task"] == old.task_id
    assert rt.kernel.tasks.get(young.task_id).used.tool_calls == 0   # the dead call was refunded
    rt.registry.release(old.task_id)
    assert rt.registry.execute(young, {"id": "2", "name": "computer.screenshot", "arguments": {}}).status == "ok"


def test_open_world_calls_go_through_the_outbox(tmp_path):
    rt = runtime(tmp_path)
    c = _task(rt, "QA Tester")
    out = rt.registry.execute(c, {"id": "1", "name": "computer.click", "arguments": {"coordinate": [5, 5]}})
    assert out.status == "ok" and out.changed is True and out.image_b64
    assert "bytes of PNG" in out.result["image_png_b64"]   # the picture is kept out of the text and the log
    seq = _events(rt, c, "tool_started")[-1].seq
    item = rt.kernel.outbox.get(f"{c.run_id}:{c.task_id}:{seq}")
    assert item.status == "done" and item.tool == "computer.click" and item.executor == rt.executor
    read = rt.registry.execute(c, {"id": "2", "name": "computer.cursor", "arguments": {}})
    assert read.status == "ok"
    seq2 = _events(rt, c, "tool_started")[-1].seq
    with pytest.raises(NotFound):
        rt.kernel.outbox.get(f"{c.run_id}:{c.task_id}:{seq2}")   # reads stage nothing


def test_effects_fail_rows_staged_by_a_dead_process(tmp_path):
    rt = runtime(tmp_path)
    run_id = rt.kernel.open_run()
    rt.kernel.outbox.stage("orphan", "computer.click", {}, run_id=run_id)
    eff = Effects(rt.kernel, "exec_new")
    eff.expect("mine")
    rt.kernel.outbox.stage("mine", "computer.type", {}, run_id=run_id)
    eff.claim("mine")
    assert rt.kernel.outbox.get("orphan").status == "failed"
    assert "never run" in rt.kernel.outbox.get("orphan").error
    assert rt.kernel.outbox.get("mine").status == "claimed"


def test_redaction_hides_secrets_and_identity_numbers():
    out = redact({"password": "hunter2", "api_key": "k", "note": "my aadhaar is 2345 6789 0123", "ok": "fine",
                  "nested": [{"token": "t"}]})
    assert out == {"password": "[redacted]", "api_key": "[redacted]",
                   "note": "[redacted: looks like an identity or bank number]", "ok": "fine",
                   "nested": [{"token": "[redacted]"}]}


def test_tool_context_emits_device_events_into_the_run(tmp_path):
    rt = runtime(tmp_path)
    c = _task(rt, "QA Tester")
    rt.registry.execute(c, {"id": "1", "name": "computer.type", "arguments": {"text": "hello"}})
    [ev] = _events(rt, c, "desktop.action")
    assert ev.data["action"] == "type" and ev.data["chars"] == 5 and "hello" not in str(ev.data)
    started, finished = _events(rt, c, "tool_started")[-1], _events(rt, c, "tool_finished")[-1]
    assert ev.cause_seq == started.seq and finished.cause_seq == started.seq   # each names the call behind it

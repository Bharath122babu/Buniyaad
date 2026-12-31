"""The Kernel facade: composed transactions, finish and cancel releasing leases, per-task stuck detectors."""
from __future__ import annotations

import pytest

from ff.kernel import KernelError, StaleWrite, ToolStep, idem_key

from .helpers import working_child, working_root


def test_one_step_commits_its_event_effect_and_board_write_together(kernel, run):
    root = working_root(kernel, run)
    with kernel.transaction() as c:
        ev = kernel.events.append(run, "tool_started", task_id=root.id, data={"tool": "msg.send"}, conn=c)
        kernel.outbox.stage(idem_key(run, root.id, ev.seq), "msg.send", {"to": "a"}, run_id=run, conn=c)
        kernel.board.write(run, "drafts/a", {"text": "hi"}, 0, task_id=root.id, conn=c)
        kernel.saga.record_undo(run, root.id, ev.seq, {"tool": "msg.recall"}, conn=c)
    assert kernel.outbox.get(idem_key(run, root.id, ev.seq)).status == "staged"
    with pytest.raises(StaleWrite):
        with kernel.transaction() as c:
            ev2 = kernel.events.append(run, "tool_started", task_id=root.id, conn=c)
            kernel.outbox.stage(idem_key(run, root.id, ev2.seq), "msg.send", {"to": "b"}, run_id=run, conn=c)
            kernel.board.write(run, "drafts/a", {"text": "lost"}, 0, conn=c)   # stale: the whole step rolls back
    assert kernel.events.last_seq(run) == ev.seq
    assert kernel.board.read(run, "drafts/a") == ({"text": "hi"}, 1)
    assert [i.idem_key for i in kernel.outbox.claim("exec", n=5)] == [idem_key(run, root.id, ev.seq)]


def test_finish_and_cancel_release_leases(kernel, run):
    for rid in ("desktop:0", "browser:default", "terminal:1"):
        kernel.leases.register_resource(rid)
    root = working_root(kernel, run)
    a = working_child(kernel, root.id, "operator")
    b = working_child(kernel, a.id, "navigator")
    kernel.leases.acquire(root.id, ["terminal:1"])
    kernel.leases.acquire(a.id, ["desktop:0"])
    kernel.leases.acquire(b.id, ["browser:default"])
    assert set(kernel.cancel(a.id, "founder pressed stop")) == {a.id, b.id}
    assert [lease.task_id for lease in kernel.leases.leases()] == [root.id]
    with pytest.raises(KernelError):
        kernel.finish(root.id, "working")
    assert kernel.finish(root.id, "completed", result={"ok": True}).result == {"ok": True}
    assert kernel.leases.leases() == []


def test_stuck_detectors_are_per_task_with_the_kernels_laws(kernel):
    one, two = kernel.stuck_detector(), kernel.stuck_detector()
    call = ToolStep("fs.read", {"path": "a"}, "x")
    for _ in range(kernel.laws.stuck_doom_loop):
        verdict = one.record(call)
    assert verdict.rule == "doom_loop" and not two.check().stuck

"""Outbox (idempotent staging in the step's transaction, exclusive claims, recovery to unknown) and sagas."""
from __future__ import annotations

import threading

import pytest

from ff.kernel import IdempotencyConflict, KernelError, NotFound, OutboxStateError, UnknownRun, idem_key


def test_stage_in_the_steps_transaction(kernel, run):
    with kernel.transaction() as c:
        ev = kernel.events.append(run, "tool_started", task_id="t_1", data={"tool": "msg.send"}, conn=c)
        item, created = kernel.outbox.stage(idem_key(run, "t_1", ev.seq), "msg.send", {"to": "a"}, run_id=run,
                                            task_id="t_1", conn=c)
    assert created and item.status == "staged" and item.idem_key == f"{run}:t_1:1"
    with pytest.raises(RuntimeError):
        with kernel.transaction() as c:
            ev = kernel.events.append(run, "tool_started", conn=c)
            kernel.outbox.stage(idem_key(run, "t_1", ev.seq), "msg.send", {"to": "b"}, run_id=run, conn=c)
            raise RuntimeError("the step failed before commit")
    with pytest.raises(NotFound):
        kernel.outbox.get(f"{run}:t_1:2")                        # neither the event nor the effect exists
    assert kernel.events.last_seq(run) == 1


def test_stage_is_idempotent_per_key(kernel, run):
    first, created = kernel.outbox.stage("k1", "msg.send", {"to": "a", "n": 1}, run_id=run)
    again, created_again = kernel.outbox.stage("k1", "msg.send", {"n": 1, "to": "a"}, run_id=run)
    assert created and not created_again and again == first
    with pytest.raises(IdempotencyConflict):
        kernel.outbox.stage("k1", "msg.send", {"to": "b"}, run_id=run)
    with pytest.raises(UnknownRun):
        kernel.outbox.stage("k2", "msg.send", {}, run_id="run_missing")


def test_claims_are_exclusive_across_dispatchers(kernel, run):
    for i in range(40):
        kernel.outbox.stage(f"k{i:02}", "web.post", {"i": i}, run_id=run)
    claimed: dict[str, list[str]] = {}
    start = threading.Barrier(4)

    def dispatcher(name: str) -> None:
        start.wait()
        mine = claimed.setdefault(name, [])
        while batch := kernel.outbox.claim(name, n=3):
            for item in batch:
                assert item.executor == name and item.attempts == 1
                mine.append(item.idem_key)
                kernel.outbox.mark_done(item.idem_key, name, {"ok": True})

    threads = [threading.Thread(target=dispatcher, args=(f"exec{i}",)) for i in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(60)
    every = [k for keys in claimed.values() for k in keys]
    assert sorted(every) == [f"k{i:02}" for i in range(40)]        # each row exactly once
    assert kernel.outbox.claim("late") == []


def test_finish_needs_the_claiming_executor(kernel, run):
    kernel.outbox.stage("k", "web.post", {}, run_id=run)
    (item,) = kernel.outbox.claim("exec_a")
    with pytest.raises(OutboxStateError):
        kernel.outbox.mark_done("k", "exec_b", {})
    failed = kernel.outbox.mark_failed("k", "exec_a", "HTTP 500")
    assert failed.status == "failed" and failed.error == "HTTP 500"
    with pytest.raises(OutboxStateError):
        kernel.outbox.mark_done("k", "exec_a", {})               # terminal
    with pytest.raises(NotFound):
        kernel.outbox.mark_done("missing", "exec_a")


def test_recover_marks_claims_of_dead_executors_unknown_and_never_reruns_them(kernel, run):
    for key in ("a", "b", "c"):
        kernel.outbox.stage(key, "msg.send", {"k": key}, run_id=run, task_id="t_1")
    kernel.outbox.claim("dead_exec", n=2)                        # a and b
    lost = kernel.outbox.recover(alive=["live_exec"])
    assert [i.idem_key for i in lost] == ["a", "b"] and {i.status for i in lost} == {"unknown"}
    assert [i.idem_key for i in kernel.outbox.list_unknown(run)] == ["a", "b"]
    assert [i.idem_key for i in kernel.outbox.claim("live_exec", n=5)] == ["c"]     # unknown rows are not claimable
    assert kernel.outbox.recover(alive=["live_exec"]) == []      # live executors keep their claims
    with pytest.raises(OutboxStateError):
        kernel.outbox.mark_done("a", "dead_exec", {})            # a late report from the dead executor is refused
    resolved = kernel.outbox.resolve_unknown("a", "done", by="founder", result={"seen": "in sent folder"})
    assert (resolved.status, resolved.resolved_by) == ("done", "founder")
    with pytest.raises(OutboxStateError):
        kernel.outbox.resolve_unknown("a", "failed", by="founder")
    with pytest.raises(KernelError):
        kernel.outbox.resolve_unknown("b", "maybe", by="founder")
    kinds = [e.kind for e in kernel.events.read(run)]
    assert kinds.count("outbox_unknown") == 2 and kinds.count("outbox_resolved") == 1


# ---- saga ---------------------------------------------------------------------------------------


def test_compensations_run_newest_step_first(kernel, run):
    seqs = [kernel.events.append(run, "tool_finished").seq for _ in range(4)]
    kernel.saga.record_undo(run, "t_a", seqs[0], {"tool": "fs.write", "restore": "v0"})
    kernel.saga.record_undo(run, "t_b", seqs[1], {"tool": "ledger.void", "entry": "e1"})
    kernel.saga.record_undo(run, "t_a", seqs[3], {"tool": "fs.delete", "path": "new.txt"})
    plan = kernel.saga.compensations(run)
    assert [r.seq for r in plan] == [seqs[3], seqs[1], seqs[0]]
    assert [r.seq for r in kernel.saga.compensations(run, "t_a")] == [seqs[3], seqs[0]]
    done = kernel.saga.mark_compensated(plan[0].id)
    assert done.status == "compensated" and done.compensated_at is not None
    assert [r.seq for r in kernel.saga.compensations(run)] == [seqs[1], seqs[0]]
    with pytest.raises(KernelError):
        kernel.saga.mark_compensated(plan[0].id)                 # never twice
    with pytest.raises(NotFound):
        kernel.saga.mark_compensated(999)


def test_undo_records_are_unique_per_step_and_validated(kernel, run):
    kernel.saga.record_undo(run, "t_a", 1, {"tool": "fs.write"})
    with pytest.raises(KernelError):
        kernel.saga.record_undo(run, "t_a", 1, {"tool": "fs.write"})
    with pytest.raises(KernelError):
        kernel.saga.record_undo(run, "t_a", 2, {})
    with pytest.raises(KernelError):
        kernel.saga.record_undo(run, "t_a", 0, {"tool": "x"})
    with pytest.raises(UnknownRun):
        kernel.saga.record_undo("run_missing", "t_a", 1, {"tool": "x"})
    with kernel.transaction() as c:                              # a duplicate inside a step's transaction
        with pytest.raises(KernelError):                         # fails alone; the step still commits
            kernel.saga.record_undo(run, "t_a", 1, {"tool": "fs.write"}, conn=c)
        kernel.saga.record_undo(run, "t_a", 3, {"tool": "fs.write"}, conn=c)
    assert [r.seq for r in kernel.saga.compensations(run)] == [3, 1]

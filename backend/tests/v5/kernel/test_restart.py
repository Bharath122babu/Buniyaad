"""A new process on the same database: leases, fences, waits and the outbox survive and are recovered."""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine

from ff.kernel import Kernel, KernelConfigError, Laws

from .helpers import FAST, SteppableClock, working_root


def test_restart_reclaims_leases_and_marks_lost_effects_unknown(db_url):
    clock = SteppableClock()
    first = Kernel.open(db_url, laws=FAST, clock=clock)
    run = first.open_run("run_r")
    root = working_root(first, run)
    first.leases.register_resource("desktop:0")
    fence = first.leases.acquire(root.id, ["desktop:0"], ttl=5).fences["desktop:0"]
    first.outbox.stage("run_r:x:1", "msg.send", {"to": "a"}, run_id=run, task_id=root.id)
    first.outbox.stage("run_r:x:2", "msg.send", {"to": "b"}, run_id=run, task_id=root.id)
    first.outbox.claim("exec_proc1")                              # sent? the process died before it knew
    first.close()                                                 # the "crash": nothing is released

    second = Kernel.open(db_url, laws=FAST, clock=clock)
    try:
        held = second.leases.holder("desktop:0")
        assert held is not None and (held.task_id, held.fence) == (root.id, fence)   # the lease survived
        assert second.tasks.get(root.id).state == "working"
        # the old process no longer renews; once the TTL passes the new process reclaims the lease
        clock.advance(6)
        recovery = second.recover(alive_executors=["exec_proc2"])
        assert recovery.leases.expired == ["desktop:0"]
        assert [i.idem_key for i in recovery.unknown_effects] == ["run_r:x:1"]
        assert [i.idem_key for i in second.outbox.claim("exec_proc2", n=5)] == ["run_r:x:2"]
        newer = second.tasks.spawn(root.id, "coder")
        second.tasks.transition(newer.id, "working")
        assert second.leases.acquire(newer.id, ["desktop:0"]).fences["desktop:0"] == fence + 1
        # event seqs continue without a gap across processes
        seqs = [e.seq for e in second.events.read(run, limit=1000)]
        assert seqs == list(range(1, len(seqs) + 1))
    finally:
        second.close()


def test_kernel_refuses_a_file_sqlite_engine_without_wal_and_immediate_begin(db_url):
    engine = create_engine(db_url)
    try:
        with pytest.raises(KernelConfigError):
            Kernel(engine, laws=Laws())
    finally:
        engine.dispose()


def test_in_memory_kernel_serialises_on_one_connection():
    kernel = Kernel.open("sqlite://", laws=FAST)
    try:
        run = kernel.open_run()
        root = working_root(kernel, run)
        assert kernel.tasks.charge(root.id, tokens=5).tokens == FAST.root_tokens - 5
        kernel.leases.register_resource("desktop:0")
        assert kernel.leases.acquire(root.id, ["desktop:0"]).fences == {"desktop:0": 1}
        assert kernel.finish(root.id, "completed").state == "completed"
        assert kernel.leases.leases() == []
    finally:
        kernel.close()

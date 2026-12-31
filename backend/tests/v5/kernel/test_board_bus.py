"""Blackboard (optimistic versions, history, refs) and mailbox bus (at-least-once, ack, per-sender order)."""
from __future__ import annotations

import threading
import time

import pytest

from ff.kernel import KernelError, NotFound, PayloadTooLarge, StaleReceipt, StaleWrite, UnknownRun, parse_ref, ref

# ---- blackboard ---------------------------------------------------------------------------------


def test_versions_and_stale_write(kernel, run):
    assert kernel.board.read(run, "plan") == (None, 0)
    assert kernel.board.write(run, "plan", {"steps": 1}, 0, agent="planner") == 1
    assert kernel.board.write(run, "plan", {"steps": 2}, 1, agent="planner") == 2
    with pytest.raises(StaleWrite) as e:
        kernel.board.write(run, "plan", {"steps": 99}, 1)
    assert (e.value.expected, e.value.actual) == (1, 2)
    with pytest.raises(StaleWrite):
        kernel.board.write(run, "fresh", "x", 3)        # a missing key is at version 0
    assert kernel.board.read(run, "plan") == ({"steps": 2}, 2)
    assert [(h.version, h.value, h.agent) for h in kernel.board.history(run, "plan")] == [
        (1, {"steps": 1}, "planner"), (2, {"steps": 2}, "planner")]


def test_refs_resolve_to_the_exact_version(kernel, run):
    kernel.board.write(run, "page@home", "v1", 0)
    kernel.board.write(run, "page@home", "v2", 1)
    r = ref("page@home", 1)
    assert r == "bb:page@home@1" and parse_ref(r) == ("page@home", 1)
    assert kernel.board.resolve(run, r) == "v1"
    with pytest.raises(NotFound):
        kernel.board.resolve(run, ref("page@home", 3))
    with pytest.raises(KernelError):
        parse_ref("page@home@1")


def test_keys_prefix_and_laws(kernel, run):
    for key in ("facts/a", "facts/b", "facts%c", "plan"):
        kernel.board.write(run, key, 1, 0)
    assert kernel.board.keys(run, "facts/") == [("facts/a", 1), ("facts/b", 1)]   # % is not a wildcard
    with pytest.raises(PayloadTooLarge):
        kernel.board.write(run, "big", "x" * 300_000, 0)
    with pytest.raises(UnknownRun):
        kernel.board.write("run_missing", "k", 1, 0)


def test_a_stale_write_inside_a_transaction_writes_nothing(kernel, run):
    kernel.board.write(run, "k", "a", 0)
    with kernel.transaction() as c:
        with pytest.raises(StaleWrite):
            kernel.board.write(run, "k", "b", 0, conn=c)
        kernel.board.write(run, "k", "c", 1, conn=c)
    assert kernel.board.read(run, "k") == ("c", 2)


def test_concurrent_read_modify_write_loses_no_update(kernel, run):
    kernel.board.write(run, "counter", 0, 0)
    start = threading.Barrier(8)

    def bump() -> None:
        start.wait()
        for _ in range(15):
            while True:
                value, version = kernel.board.read(run, "counter")
                try:
                    kernel.board.write(run, "counter", value + 1, version)
                    break
                except StaleWrite:
                    continue

    threads = [threading.Thread(target=bump) for _ in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(60)
    assert kernel.board.read(run, "counter") == (120, 121)
    assert [h.value for h in kernel.board.history(run, "counter")] == list(range(121))


# ---- bus ----------------------------------------------------------------------------------------


def test_at_least_once_redelivery_and_ack(kernel, run, clock):
    mid = kernel.bus.send(run, "lead", "coder", "task", body={"ref": ref("plan", 1)})
    first = kernel.bus.receive("coder", run)
    assert (first.id, first.deliveries, first.body) == (mid, 1, {"ref": "bb:plan@1"})
    assert kernel.bus.receive("coder", run) is None              # in flight, not visible
    clock.advance(11)                                            # past the 10 s visibility law
    again = kernel.bus.receive("coder", run)
    assert (again.id, again.deliveries) == (mid, 2)
    with pytest.raises(StaleReceipt):
        kernel.bus.ack(first.receipt)                            # the first delivery was superseded
    kernel.bus.ack(again.receipt)
    kernel.bus.ack(again.receipt)                                # idempotent
    clock.advance(11)
    assert kernel.bus.receive("coder", run) is None and kernel.bus.pending("coder", run) == 0
    with pytest.raises(StaleReceipt):
        kernel.bus.ack("garbage")


def test_order_per_sender(kernel, run):
    a1 = kernel.bus.send(run, "a", "lead", "m", body=1)
    a2 = kernel.bus.send(run, "a", "lead", "m", body=2)
    b1 = kernel.bus.send(run, "b", "lead", "m", body=3)
    got1 = kernel.bus.receive("lead", run)
    got2 = kernel.bus.receive("lead", run)
    assert (got1.id, got2.id) == (a1, b1)                        # a2 waits behind a1, which is in flight
    assert kernel.bus.receive("lead", run) is None
    kernel.bus.ack(got1.receipt)
    got3 = kernel.bus.receive("lead", run)
    assert got3.id == a2
    assert kernel.bus.pending("lead", run) == 2                  # b1 and a2 unacked


def test_mailboxes_are_per_agent_and_per_run(kernel, run):
    other = kernel.open_run("run_other")
    kernel.bus.send(run, "lead", "coder", "m")
    assert kernel.bus.receive("tester", run) is None
    assert kernel.bus.receive("coder", other) is None
    assert kernel.bus.receive("coder", run) is not None


def test_dead_letter_after_max_deliveries(kernel, run, clock):
    mid = kernel.bus.send(run, "lead", "coder", "poison")
    for n in range(1, kernel.laws.mailbox_max_deliveries + 1):
        assert kernel.bus.receive("coder", run).deliveries == n
        clock.advance(11)
    assert kernel.bus.receive("coder", run) is None
    assert [m.id for m in kernel.bus.dead_letters(run, "coder")] == [mid]
    assert [e.kind for e in kernel.events.read(run)][-1] == "message_dead"


def test_receive_waits_for_a_send(kernel, run):
    threading.Timer(0.1, lambda: kernel.bus.send(run, "lead", "coder", "wake")).start()
    began = time.monotonic()
    got = kernel.bus.receive("coder", run, timeout=5)
    assert got is not None and got.kind == "wake" and time.monotonic() - began < 2


def test_send_in_a_rolled_back_transaction_is_not_delivered(kernel, run):
    with pytest.raises(RuntimeError):
        with kernel.transaction() as c:
            kernel.bus.send(run, "lead", "coder", "m", conn=c)
            raise RuntimeError("abort")
    assert kernel.bus.receive("coder", run) is None


def test_message_laws(kernel, run):
    with pytest.raises(PayloadTooLarge):
        kernel.bus.send(run, "lead", "coder", "m", body="x" * 10_000)   # long text belongs on the blackboard
    with pytest.raises(UnknownRun):
        kernel.bus.send("run_missing", "lead", "coder", "m")
    with pytest.raises(KernelError):
        kernel.bus.send(run, "", "coder", "m")

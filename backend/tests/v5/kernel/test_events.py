"""Event log: gap-free per-run seq under concurrency, reads, causes, payload laws and live waits."""
from __future__ import annotations

import re
import threading
import time

import pytest

from ff.kernel import KernelError, PayloadTooLarge, UnknownRun


def test_seq_is_gap_free_under_8_threads(kernel, run):
    other = kernel.open_run("run_other")
    per_thread: dict[int, list[int]] = {}
    start = threading.Barrier(8)

    def writer(i: int) -> None:
        start.wait()
        seqs = []
        for n in range(40):
            seqs.append(kernel.events.append(run if n % 4 else other, "tick", agent=f"a{i}", data={"n": n}).seq)
        per_thread[i] = seqs

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(60)
    events = kernel.events.read(run, limit=1000)
    assert [e.seq for e in events] == list(range(1, 8 * 30 + 1))
    assert [e.seq for e in kernel.events.read(other, limit=1000)] == list(range(1, 8 * 10 + 1))
    for i, seqs in per_thread.items():
        mine = [s for n, s in enumerate(seqs) if n % 4]
        assert mine == sorted(mine)                                   # each writer's own events stay in order
    assert kernel.events.last_seq(run) == 240


def test_read_pages_and_wire_form(kernel, run):
    first = kernel.events.append(run, "tool_started", task_id="t_x", agent="coder", data={"tool": "fs.read"})
    kernel.events.append(run, "tool_finished", task_id="t_x", agent="coder", cause_seq=first.seq, data={"ok": True})
    kernel.events.append(run, "note")
    page = kernel.events.read(run, after=1, limit=1)
    assert [e.seq for e in page] == [2] and page[0].cause_seq == 1
    wire = page[0].to_json()
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z", wire["at"])
    assert wire | {"at": None} == {"run_id": run, "seq": 2, "at": None, "kind": "tool_finished", "task_id": "t_x",
                                   "agent": "coder", "cause_seq": 1, "data": {"ok": True}}
    assert kernel.events.read(run, after=3) == []


def test_cause_must_be_an_earlier_event_and_refusal_leaves_no_gap(kernel, run):
    kernel.events.append(run, "a")
    with pytest.raises(KernelError):
        kernel.events.append(run, "b", cause_seq=2)
    with pytest.raises(KernelError):
        kernel.events.append(run, "b", cause_seq=0)
    with kernel.transaction() as c:   # the refusal inside a caller's transaction wrote nothing either
        with pytest.raises(KernelError):
            kernel.events.append(run, "b", cause_seq=9, conn=c)
        kernel.events.append(run, "c", cause_seq=1, conn=c)
    assert [(e.seq, e.kind) for e in kernel.events.read(run)] == [(1, "a"), (2, "c")]


def test_a_rolled_back_append_takes_its_seq_with_it(kernel, run):
    kernel.events.append(run, "a")
    with pytest.raises(RuntimeError):
        with kernel.transaction() as c:
            kernel.events.append(run, "lost", conn=c)
            raise RuntimeError("step failed")
    assert kernel.events.append(run, "b").seq == 2
    assert [e.kind for e in kernel.events.read(run)] == ["a", "b"]


def test_unknown_run_bad_kind_and_payload_laws(kernel, run):
    with pytest.raises(UnknownRun):
        kernel.events.append("run_missing", "a")
    with pytest.raises(UnknownRun):
        kernel.events.last_seq("run_missing")
    with pytest.raises(KernelError):
        kernel.events.append(run, "")
    with pytest.raises(PayloadTooLarge):
        kernel.events.append(run, "big", data={"x": "y" * 70_000})
    with pytest.raises(PayloadTooLarge):
        kernel.events.append(run, "nan", data={"x": float("nan")})
    with pytest.raises(PayloadTooLarge):
        kernel.events.append(run, "obj", data={"x": object()})
    assert kernel.events.last_seq(run) == 0


def test_open_run_is_idempotent(kernel):
    assert kernel.open_run("run_a", {"goal": "x"}) == "run_a"
    assert kernel.open_run("run_a", {"goal": "other"}) == "run_a"
    assert kernel.events.run_exists("run_a") and not kernel.events.run_exists("run_b")
    assert kernel.open_run().startswith("run_")


def test_wait_wakes_on_a_new_event(kernel, run):
    kernel.events.append(run, "a")
    threading.Timer(0.1, lambda: kernel.events.append(run, "b")).start()
    began = time.monotonic()
    got = kernel.events.wait(run, after=1, timeout=5)
    assert [e.kind for e in got] == ["b"] and time.monotonic() - began < 2
    assert kernel.events.wait(run, after=2, timeout=0.05) == []

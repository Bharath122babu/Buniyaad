"""Leases: all-or-none, rank order, fencing, renew, wait-die both ways, no deadlock in opposite order,
the watchdog (expiry, reaping, cycle breaking, abandoned waits) and FenceGate."""
from __future__ import annotations

import random
import threading
import time
from datetime import timedelta

import pytest
from sqlalchemy import insert, update

from ff.kernel import (DeadlockAbort, Die, FenceGate, KernelError, LeaseLost, LeaseTimeout, ResourceMismatch,
                       StaleFence, TaskStateError, UnknownResource)
from ff.kernel import schema as t

from .helpers import wait_until, working_child, working_root


@pytest.fixture
def res(kernel):
    for rid in ("desktop:0", "browser:default", "file:/a.py", "file:/b.py"):
        kernel.leases.register_resource(rid)
    return kernel


def tasks(kernel, run, n):
    """n working tasks, oldest first (a root and its children, all distinct agents)."""
    root = working_root(kernel, run, "router")
    return [root] + [working_child(kernel, root.id, f"w{i}") for i in range(n - 1)]


# ---- registration -------------------------------------------------------------------------------


def test_register_is_idempotent_and_checks_kind_and_rank(kernel):
    assert kernel.leases.register_resource("desktop:0") == ("desktop", 100)
    assert kernel.leases.register_resource("desktop:0", "desktop", 100) == ("desktop", 100)
    with pytest.raises(ResourceMismatch):
        kernel.leases.register_resource("desktop:0", rank=5)
    with pytest.raises(KernelError):
        kernel.leases.register_resource("gizmo:1")            # no default rank for an unknown kind
    assert kernel.leases.register_resource("gizmo:1", rank=50) == ("gizmo", 50)


# ---- acquire ------------------------------------------------------------------------------------


def test_all_or_none(res, run):
    old, young = tasks(res, run, 2)
    res.leases.acquire(young.id, ["file:/b.py"])
    with pytest.raises(LeaseTimeout):                            # older: waits, then gives up (wait=0)
        res.leases.acquire(old.id, ["desktop:0", "file:/a.py", "file:/b.py"], wait=0)
    assert res.leases.leases(old.id) == []                       # took none of the free ones either
    with pytest.raises(UnknownResource):
        res.leases.acquire(old.id, ["desktop:0", "file:/nope"])
    assert res.leases.leases(old.id) == []


def test_grant_is_in_rank_order_whatever_the_request_order(res, run):
    (task,) = tasks(res, run, 1)
    grant = res.leases.acquire(task.id, ["file:/b.py", "desktop:0", "file:/a.py", "browser:default", "desktop:0"])
    assert list(grant.fences) == ["desktop:0", "browser:default", "file:/a.py", "file:/b.py"]


def test_fences_are_monotonic_per_resource(res, run, clock):
    a, b = tasks(res, run, 2)
    f1 = res.leases.acquire(a.id, ["desktop:0"]).fences["desktop:0"]
    assert res.leases.acquire(a.id, ["desktop:0"]).fences["desktop:0"] == f1     # re-entrant: same lease
    res.leases.release(a.id)
    f2 = res.leases.acquire(b.id, ["desktop:0"], ttl=1).fences["desktop:0"]
    clock.advance(2)                                                             # b stopped renewing
    f3 = res.leases.acquire(a.id, ["desktop:0"]).fences["desktop:0"]             # a reclaims the dead lease
    assert f1 < f2 < f3
    assert res.leases.holder("desktop:0").task_id == a.id
    kinds = [e.kind for e in res.events.read(run)]
    assert "lease_expired" in kinds


def test_fence_gate_rejects_older_tokens(res, run, clock):
    gate = FenceGate()
    a, b = tasks(res, run, 2)
    old = res.leases.acquire(a.id, ["desktop:0"], ttl=1).fences["desktop:0"]
    gate.check("desktop:0", old)
    clock.advance(2)
    new = res.leases.acquire(b.id, ["desktop:0"]).fences["desktop:0"]
    gate.check("desktop:0", new)
    gate.check("desktop:0", new)                                 # the same lease again is fine
    with pytest.raises(StaleFence) as e:
        gate.check("desktop:0", old)                             # the paused old holder wakes up: refused
    assert (e.value.fence, e.value.newest) == (old, new) and gate.newest("desktop:0") == new
    gate.check("browser:default", 1)                             # tokens are per resource


def test_renew_extends_and_lost_leases_are_reported(res, run, clock):
    a, b = tasks(res, run, 2)
    first = res.leases.acquire(a.id, ["desktop:0", "file:/a.py"], ttl=5)
    clock.advance(4)
    renewed = res.leases.renew(a.id, ttl=5)
    assert renewed.fences == first.fences and renewed.expires_at > first.expires_at
    clock.advance(4)
    assert res.leases.holder("desktop:0").task_id == a.id        # still live thanks to the renewal
    res.leases.release(a.id, ["file:/a.py"])
    with pytest.raises(LeaseLost):
        res.leases.renew(a.id, ["desktop:0", "file:/a.py"])
    clock.advance(10)
    with pytest.raises(LeaseLost):
        res.leases.renew(a.id)                                    # expired: renewing is refused
    res.leases.acquire(b.id, ["desktop:0"])
    with pytest.raises(LeaseLost):
        res.leases.renew(a.id, ["desktop:0"])


def test_release_is_idempotent_and_finished_tasks_cannot_acquire(res, run):
    (a,) = tasks(res, run, 1)
    res.leases.acquire(a.id, ["desktop:0", "file:/a.py"])
    assert res.leases.release(a.id, ["file:/a.py", "file:/b.py"]) == ["file:/a.py"]
    assert res.leases.release(a.id) == ["desktop:0"] and res.leases.release(a.id) == []
    res.tasks.transition(a.id, "completed")
    with pytest.raises(TaskStateError):
        res.leases.acquire(a.id, ["desktop:0"])


# ---- wait-die -----------------------------------------------------------------------------------


def test_older_requester_waits_and_gets_the_lease(res, run):
    old, young = tasks(res, run, 2)
    res.leases.acquire(young.id, ["desktop:0"])
    out = {}
    th = threading.Thread(target=lambda: out.setdefault("grant", res.leases.acquire(old.id, ["desktop:0"])))
    th.start()
    wait_until(lambda: res.leases.waits(old.id, open_only=True))
    (w,) = res.leases.waits(old.id, open_only=True)
    assert (w.resource_id, w.holder_task_id) == ("desktop:0", young.id)
    res.leases.release(young.id)
    th.join(5)
    assert out["grant"].fences["desktop:0"] == 2
    (w,) = res.leases.waits(old.id)
    assert w.outcome == "granted" and w.ended_at is not None


def test_younger_requester_dies_and_releases_what_it_held(res, run):
    old, young = tasks(res, run, 2)
    res.leases.acquire(old.id, ["desktop:0"])
    res.leases.acquire(young.id, ["file:/a.py"])
    began = time.monotonic()
    with pytest.raises(Die) as e:
        res.leases.acquire(young.id, ["desktop:0"])
    assert time.monotonic() - began < 1                           # dies at once, never waits
    assert (e.value.resource_id, e.value.holder_task_id) == ("desktop:0", old.id)
    assert res.leases.leases(young.id) == []                     # its file lease went with it
    (w,) = res.leases.waits(young.id)
    assert w.outcome == "died" and w.detail["released"] == ["file:/a.py"]
    # retrying later with the same task (same birth) succeeds once the older one is done
    res.leases.release(old.id)
    assert res.leases.acquire(young.id, ["desktop:0", "file:/a.py"]).task_id == young.id


def test_waiting_older_task_dies_if_an_even_older_task_takes_over(res, run, clock):
    oldest, mid, young = tasks(res, run, 3)
    res.leases.acquire(young.id, ["desktop:0"], ttl=1)
    out = {}

    def wait_for_it() -> None:
        try:
            res.leases.acquire(mid.id, ["desktop:0"], wait=5)
        except Die as e:
            out["died"] = e

    th = threading.Thread(target=wait_for_it)
    th.start()
    wait_until(lambda: res.leases.waits(mid.id, open_only=True))
    clock.advance(2)                                                 # young's lease expires...
    with res.transaction() as c:                                     # ...and the oldest takes it first
        c.execute(update(t.leases).where(t.leases.c.resource_id == "desktop:0")
                  .values(task_id=oldest.id, expires_at=clock() + timedelta(seconds=30)))
    th.join(5)
    assert out["died"].holder_task_id == oldest.id
    assert res.leases.waits(mid.id)[-1].outcome == "died"


def test_opposite_order_acquisition_never_deadlocks(res, run):
    rounds = 5
    old, young = tasks(res, run, 2)
    deaths = {old.id: 0, young.id: 0}
    done = {old.id: 0, young.id: 0}
    errors: list[BaseException] = []

    def worker(task_id: str, first: str, second: str, barrier: threading.Barrier) -> None:
        try:
            for _ in range(rounds):
                barrier.wait(10)
                while True:
                    try:
                        res.leases.acquire(task_id, [first], wait=5)
                        time.sleep(0.02)                         # both hold their first before asking more
                        res.leases.acquire(task_id, [second], wait=5)
                        break
                    except Die:
                        deaths[task_id] += 1                      # the kernel released our first lease
                        time.sleep(0.01)
                res.leases.release(task_id)
                done[task_id] += 1
        except BaseException as e:   # noqa: BLE001 - surfaced below
            errors.append(e)

    barrier = threading.Barrier(2)
    a = threading.Thread(target=worker, args=(old.id, "file:/a.py", "file:/b.py", barrier))
    b = threading.Thread(target=worker, args=(young.id, "file:/b.py", "file:/a.py", barrier))
    a.start()
    b.start()
    a.join(30)
    b.join(30)
    assert not a.is_alive() and not b.is_alive(), "deadlock"
    assert not errors and done == {old.id: rounds, young.id: rounds}
    assert deaths[old.id] == 0 and deaths[young.id] >= 1          # only the younger ever dies
    assert res.leases.leases() == []


# ---- watchdog -----------------------------------------------------------------------------------


def test_tick_expires_stale_leases_and_reaps_finished_holders(res, run, clock):
    a, b = tasks(res, run, 2)
    res.leases.acquire(a.id, ["desktop:0"], ttl=1)
    res.leases.acquire(b.id, ["file:/a.py"], ttl=60)
    res.tasks.transition(b.id, "failed")                        # died without releasing
    clock.advance(2)
    report = res.leases.tick()
    assert report.expired == ["desktop:0"] and report.reaped == ["file:/a.py"]
    assert res.leases.leases() == []
    kinds = [e.kind for e in res.events.read(run)]
    assert kinds.count("lease_expired") == 1 and kinds.count("lease_reaped") == 1
    assert not res.leases.tick().changed()


def _inject_wait(kernel, waiter: str, resource: str, holder: str) -> None:
    now = kernel.db.now()
    with kernel.transaction() as c:
        c.execute(insert(t.lease_waits).values(task_id=waiter, resource_id=resource, holder_task_id=holder,
                                               started_at=now, deadline_at=now.replace(year=now.year + 1)))


def test_watchdog_breaks_an_injected_cycle_by_aborting_the_youngest(res, run):
    t1, t2, t3 = tasks(res, run, 3)
    res.leases.acquire(t1.id, ["desktop:0"])
    res.leases.acquire(t2.id, ["browser:default"])
    res.leases.acquire(t3.id, ["file:/a.py"])
    _inject_wait(res, t1.id, "browser:default", t2.id)          # t1 -> t2 -> t3 -> t1
    _inject_wait(res, t2.id, "file:/a.py", t3.id)
    _inject_wait(res, t3.id, "desktop:0", t1.id)
    report = res.leases.tick()
    assert len(report.cycles) == 1 and report.cycles[0]["victim"] == t3.id
    assert set(report.cycles[0]["cycle"]) == {t1.id, t2.id, t3.id}
    assert res.leases.leases(t3.id) == []                        # the victim's leases are released
    aborted = [w for w in res.leases.waits(t3.id) if w.outcome == "aborted"]
    assert len(aborted) == 1 and aborted[0].detail["victim"] == t3.id
    assert aborted[0].detail["rule"] == "youngest task in the wait-for cycle"
    broken = [e for e in res.events.read(run) if e.kind == "deadlock_broken"]
    assert broken[0].task_id == t3.id and broken[0].data["released"] == ["file:/a.py"]
    assert res.leases.tick().cycles == []                        # the graph is acyclic now


def test_watchdog_breaks_two_cycles_in_one_pass(res, run):
    t1, t2, t3, t4 = tasks(res, run, 4)
    for task, rid in ((t1, "desktop:0"), (t2, "browser:default"), (t3, "file:/a.py"), (t4, "file:/b.py")):
        res.leases.acquire(task.id, [rid])
    _inject_wait(res, t1.id, "browser:default", t2.id)
    _inject_wait(res, t2.id, "desktop:0", t1.id)
    _inject_wait(res, t3.id, "file:/b.py", t4.id)
    _inject_wait(res, t4.id, "file:/a.py", t3.id)
    victims = sorted(c["victim"] for c in res.leases.tick().cycles)
    assert victims == sorted([t2.id, t4.id])


def test_breaking_a_cycle_unblocks_a_live_waiter(res, run):
    old, young = tasks(res, run, 2)
    res.leases.acquire(old.id, ["desktop:0"])
    res.leases.acquire(young.id, ["file:/a.py"])
    out = {}
    th = threading.Thread(target=lambda: out.setdefault("grant", res.leases.acquire(old.id, ["file:/a.py"])))
    th.start()
    wait_until(lambda: res.leases.waits(old.id, open_only=True))
    _inject_wait(res, young.id, "desktop:0", old.id)            # e.g. a row left by another process
    assert res.leases.tick().cycles[0]["victim"] == young.id
    th.join(5)
    assert "file:/a.py" in out["grant"].fences


def test_the_chosen_victim_gets_deadlock_abort(res, run):
    a, b = tasks(res, run, 2)
    res.leases.acquire(b.id, ["file:/a.py"])
    res.leases.acquire(a.id, ["desktop:0"])
    out = {}

    def wait() -> None:
        try:
            res.leases.acquire(a.id, ["file:/a.py"], wait=5)
        except DeadlockAbort as e:
            out["abort"] = e

    th = threading.Thread(target=wait)
    th.start()
    wait_until(lambda: res.leases.waits(a.id, open_only=True))
    # Make a's waiting thread the youngest of a cycle (an ordering only a crashed or foreign writer can leave).
    with res.transaction() as c:
        c.execute(update(t.tasks).where(t.tasks.c.id == a.id).values(birth=10_000))
    _inject_wait(res, b.id, "desktop:0", a.id)
    assert res.leases.tick().cycles[0]["victim"] == a.id
    th.join(5)
    assert set(out["abort"].cycle) == {a.id, b.id} and isinstance(out["abort"], Die)
    assert res.leases.leases(a.id) == []


def test_abandoned_waits_are_closed(res, run, clock):
    a, b = tasks(res, run, 2)
    res.leases.acquire(b.id, ["desktop:0"])
    now = res.db.now()
    with res.transaction() as c:   # a waiter that died mid-wait in an earlier process
        c.execute(insert(t.lease_waits).values(task_id=a.id, resource_id="desktop:0", holder_task_id=b.id,
                                               started_at=now, deadline_at=now))
    assert res.leases.tick().abandoned == []                      # within the grace period
    clock.advance(2)
    (wid,) = res.leases.tick().abandoned
    assert res.leases.waits(a.id)[0].outcome == "abandoned" and res.leases.waits(a.id)[0].id == wid


def test_background_watchdog_runs_ticks(res, run, clock):
    (a,) = tasks(res, run, 1)
    res.leases.acquire(a.id, ["desktop:0"], ttl=1)
    clock.advance(2)
    res.leases.start_watchdog()
    res.leases.start_watchdog()                                   # idempotent
    wait_until(lambda: res.leases.leases() == [])
    res.leases.stop_watchdog()


def test_random_multi_resource_load_keeps_mutual_exclusion_and_finishes(res, run):
    """6 threads, random subsets of 4 resources, partly acquired later (wait-die path): every critical
    section is exclusive, fences pass a FenceGate per resource, and every thread finishes."""
    workers = tasks(res, run, 6)
    names = ["desktop:0", "browser:default", "file:/a.py", "file:/b.py"]
    inside = {n: 0 for n in names}
    guard = threading.Lock()
    gate = FenceGate()
    violations: list[str] = []
    errors: list[BaseException] = []
    finished = []

    def use(grant_fences: dict[str, int]) -> None:
        with guard:
            for rid, fence in grant_fences.items():
                inside[rid] += 1
                if inside[rid] > 1:
                    violations.append(rid)
                gate.check(rid, fence)
        time.sleep(0.002)
        with guard:
            for rid in grant_fences:
                inside[rid] -= 1

    def worker(task_id: str, seed: int) -> None:
        rnd = random.Random(seed)
        try:
            for _ in range(8):
                want = rnd.sample(names, rnd.randint(1, 3))
                first, later = want[:1], want[1:]
                while True:
                    try:
                        held = dict(res.leases.acquire(task_id, first, wait=10).fences)
                        if later:
                            held.update(res.leases.acquire(task_id, later, wait=10).fences)
                        break
                    except Die:
                        time.sleep(rnd.uniform(0.001, 0.01))
                use(held)
                res.leases.release(task_id)
            finished.append(task_id)
        except BaseException as e:   # noqa: BLE001 - surfaced below
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(w.id, i)) for i, w in enumerate(workers)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(60)
    assert not any(th.is_alive() for th in threads), "deadlock or livelock"
    assert not errors and not violations and len(finished) == 6
    assert res.leases.leases() == [] and res.leases.waits(open_only=True) == []
    assert res.leases.tick().cycles == []

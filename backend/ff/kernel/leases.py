"""Leases on devices and other shared resources: all-or-none in rank order, fencing tokens, wait-die and a
watchdog that expires leases and breaks wait-for cycles.

Invariants:
- A resource has at most one live lease (its row in kernel_leases, keyed by the resource). A lease whose
  `expires_at` has passed is dead: nobody may renew it, and the next acquirer or the watchdog removes it.
- `acquire` takes every requested resource in one transaction or none of them. Resource rows are locked in
  (rank, id) order, so concurrent acquisitions cannot deadlock in the database either.
- Every new lease gets the resource's next fencing token. Tokens only grow per resource (the counter is on
  the resource row and survives release and restart); re-acquiring a live lease one already holds keeps
  its token. `FenceGate` lets a device actor refuse any command whose token is older than the newest seen.
- Wait-die on task birth (lower is older): when a resource is held by another task, an older requester
  waits (bounded by `wait` seconds) and a younger requester dies: Die is raised after the kernel released
  every lease the requester held. So waits only ever point from older to younger tasks and no cycle can
  form through `acquire`; the watchdog still checks the wait-for graph every tick, and breaks any cycle
  (for example from rows of a crashed process) by aborting the youngest task in it.
- Every wait, and every death, is a row in kernel_lease_waits with its outcome.
- Leases live in the database, so they survive a restart; a restarted process reclaims expired leases
  through `tick()` or simply by acquiring them.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Iterable, Sequence

from sqlalchemy import delete, insert, select, update
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from . import schema as t
from ._db import Database
from .errors import (DeadlockAbort, Die, InvalidArgument, KernelError, LeaseLost, LeaseTimeout, ResourceMismatch,
                     StaleFence, TaskNotFound, TaskStateError, UnknownResource)
from .events import EventLog
from .laws import Laws
from .tasks import TERMINAL

log = logging.getLogger("ff.kernel")

TOPIC = "leases"


@dataclass(frozen=True)
class Grant:
    """The leases a task holds after acquire or renew: fencing token per resource, and when they expire."""
    task_id: str
    fences: dict[str, int]
    expires_at: datetime


@dataclass(frozen=True)
class LeaseView:
    resource_id: str
    task_id: str
    fence: int
    acquired_at: datetime
    renewed_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class WaitView:
    id: int
    task_id: str
    resource_id: str
    holder_task_id: str
    started_at: datetime
    deadline_at: datetime
    ended_at: datetime | None
    outcome: str | None
    detail: dict[str, Any] | None


@dataclass
class TickReport:
    """What one watchdog pass did."""
    expired: list[str] = field(default_factory=list)       # resource ids whose lease ran out
    reaped: list[str] = field(default_factory=list)        # resource ids held by finished tasks
    abandoned: list[int] = field(default_factory=list)     # wait rows of waiters long past their deadline
    cycles: list[dict[str, Any]] = field(default_factory=list)   # {"cycle": [task ids], "victim": task id}

    def changed(self) -> bool:
        return bool(self.expired or self.reaped or self.abandoned or self.cycles)


class _Conflict(Exception):
    def __init__(self, holders: list[tuple[str, str]], births: dict[str, int], me: int):
        super().__init__("held")
        self.holders, self.births, self.me = holders, births, me


class _Aborted(Exception):
    def __init__(self, wait: Any):
        super().__init__("aborted")
        self.wait = wait


class _Finished(Exception):
    def __init__(self, state: str):
        super().__init__(state)
        self.state = state


def _lease(r: Any) -> LeaseView:
    return LeaseView(r.resource_id, r.task_id, r.fence, r.acquired_at, r.renewed_at, r.expires_at)


def _wait(r: Any) -> WaitView:
    return WaitView(r.id, r.task_id, r.resource_id, r.holder_task_id, r.started_at, r.deadline_at, r.ended_at,
                    r.outcome, r.detail)


def find_cycle(graph: dict[str, set[str]]) -> list[str] | None:
    """One cycle of a directed graph (nodes in edge order), or None if it is acyclic. Iterative DFS with
    white/grey/black colouring, visiting nodes in sorted order so the result is deterministic."""
    colour: dict[str, int] = {}
    for start in sorted(graph):
        if start in colour:
            continue
        colour[start] = 1
        path = [start]
        stack = [iter(sorted(graph.get(start, ())))]
        while stack:
            nxt = next(stack[-1], None)
            if nxt is None:
                colour[path.pop()] = 2
                stack.pop()
                continue
            state = colour.get(nxt)
            if state == 1:
                return path[path.index(nxt):]
            if state is None:
                colour[nxt] = 1
                path.append(nxt)
                stack.append(iter(sorted(graph.get(nxt, ()))))
    return None


class FenceGate:
    """Used by a device actor: refuse commands whose fencing token is older than the newest it has seen.

    Invariant: per resource, the accepted tokens never decrease; an equal token (the same lease) passes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._newest: dict[str, int] = {}

    def check(self, resource_id: str, fence: int) -> None:
        """Accept `fence` for `resource_id` (remembering it as the newest) or raise StaleFence."""
        with self._lock:
            newest = self._newest.get(resource_id, 0)
            if fence < newest:
                raise StaleFence(resource_id, fence, newest)
            self._newest[resource_id] = fence

    def newest(self, resource_id: str) -> int:
        """The newest token accepted for the resource (0 if none)."""
        with self._lock:
            return self._newest.get(resource_id, 0)


class LeaseManager:
    def __init__(self, db: Database, laws: Laws, events: EventLog):
        self.db, self.laws, self.events = db, laws, events
        self._watchdog: threading.Thread | None = None
        self._stop = threading.Event()

    # ---- resources ------------------------------------------------------------------------------

    def register_resource(self, resource_id: str, kind: str | None = None, rank: int | None = None) -> tuple[str, int]:
        """Make a resource leasable; return its (kind, rank). Idempotent for the same kind and rank;
        registering an id again with a different kind or rank raises ResourceMismatch. `kind` defaults to
        the id's prefix before ':' and `rank` to the laws' rank for the kind."""
        if not resource_id or len(resource_id) > 300:
            raise InvalidArgument("resource id must be 1-300 characters")
        kind = kind or resource_id.split(":", 1)[0]
        if rank is None:
            rank = self.laws.rank_of(kind)
            if rank is None:
                raise InvalidArgument(f"resource kind {kind!r} has no default rank; pass one")
        existing = self._resource(resource_id)
        if existing is None:
            try:
                with self.db.tx() as c:
                    c.execute(insert(t.resources).values(id=resource_id, kind=kind, rank=rank, fence=0,
                                                         created_at=self.db.now()))
                return kind, rank
            except IntegrityError:   # registered concurrently: compare with what won
                existing = self._resource(resource_id)
        if existing is None:   # the insert failed for another reason than a concurrent twin
            raise KernelError(f"could not register {resource_id}")
        if (existing.kind, existing.rank) != (kind, rank):
            raise ResourceMismatch(f"{resource_id} is registered as {existing.kind} rank {existing.rank}, "
                                   f"not {kind} rank {rank}")
        return kind, rank

    def _resource(self, resource_id: str) -> Any:
        with self.db.read() as c:
            return c.execute(select(t.resources).where(t.resources.c.id == resource_id)).first()

    # ---- acquire, renew, release ----------------------------------------------------------------

    def acquire(self, task_id: str, resources: Sequence[str], ttl: float | None = None, *,
                wait: float | None = None) -> Grant:
        """Lease every resource in `resources` for `task_id`, all or none, for `ttl` seconds.

        Invariant: on return the task holds all of them, each with its fencing token; on any exception it
        took none of them. When another task holds one: if the requester is older than every holder it
        waits (in-process wake-ups plus polling with backoff) up to `wait` seconds, then LeaseTimeout; if it
        is younger than a holder it raises Die after releasing everything it held. A wait the watchdog chose
        to break raises DeadlockAbort (a Die). A finished task cannot acquire (TaskStateError)."""
        ids = list(dict.fromkeys(resources))
        if not ids:
            raise InvalidArgument("acquire needs at least one resource")
        ttl = self.laws.lease_ttl_seconds if ttl is None else ttl
        if not (ttl > 0):
            raise InvalidArgument("lease ttl must be > 0 seconds")
        wait = self.laws.lease_wait_seconds if wait is None else max(0.0, wait)
        deadline = time.monotonic() + wait
        wait_id: int | None = None
        pause = 0.005
        while True:
            gen = self.db.notifier.generation(TOPIC)
            try:
                return self._try_acquire(task_id, ids, ttl, wait_id)
            except _Aborted as a:
                detail = a.wait.detail or {}
                raise DeadlockAbort(task_id, a.wait.resource_id, a.wait.holder_task_id,
                                    list(detail.get("cycle", []))) from None
            except _Finished as f:
                if wait_id is not None:
                    self._end_wait(wait_id, "canceled", {"state": f.state})
                raise TaskStateError(f"task {task_id} is {f.state}; it cannot acquire leases") from None
            except _Conflict as conflict:
                older = [(rid, h) for rid, h in conflict.holders if conflict.births[h] < conflict.me]
                if older:
                    rid, holder = older[0]
                    self._die(task_id, rid, holder, wait_id)
                    raise Die(task_id, rid, holder) from None
                rid, holder = conflict.holders[0]
                if wait_id is None:
                    wait_id = self._open_wait(task_id, rid, holder, wait)
                else:
                    self._retarget_wait(wait_id, rid, holder)
            left = deadline - time.monotonic()
            if left <= 0:
                self._end_wait(wait_id, "timeout", None)
                raise LeaseTimeout(f"task {task_id} waited {wait:.3g}s for {', '.join(ids)}")
            self.db.notifier.wait(TOPIC, gen, min(pause, left))
            pause = min(pause * 2, self.laws.poll_max_seconds)

    def _try_acquire(self, task_id: str, ids: list[str], ttl: float, wait_id: int | None) -> Grant:
        with self.db.tx() as c:
            me = c.execute(select(t.tasks.c.birth, t.tasks.c.state).where(t.tasks.c.id == task_id)).first()
            if me is None:
                raise TaskNotFound(f"task {task_id} not found")
            if wait_id is not None:
                w = c.execute(select(t.lease_waits).where(t.lease_waits.c.id == wait_id).with_for_update()).first()
                if w is not None and w.outcome == "aborted":
                    raise _Aborted(w)
            if me.state in TERMINAL:
                raise _Finished(me.state)
            res_rows = list(c.execute(select(t.resources).where(t.resources.c.id.in_(ids))
                                      .order_by(t.resources.c.rank, t.resources.c.id).with_for_update()))
            if len(res_rows) != len(ids):
                missing = sorted(set(ids) - {r.id for r in res_rows})
                raise UnknownResource(f"not registered: {', '.join(missing)}")
            held = {r.resource_id: r for r in c.execute(select(t.leases).where(t.leases.c.resource_id.in_(ids))
                                                         .with_for_update())}
            now = self.db.now()
            conflicts = [(r.id, held[r.id].task_id) for r in res_rows
                         if r.id in held and held[r.id].task_id != task_id and held[r.id].expires_at > now]
            if conflicts:
                holders = {h for _, h in conflicts}
                births = {r.id: r.birth for r in c.execute(select(t.tasks.c.id, t.tasks.c.birth)
                                                           .where(t.tasks.c.id.in_(holders)))}
                raise _Conflict(conflicts, births, me.birth)
            expires = now + timedelta(seconds=ttl)
            fences: dict[str, int] = {}
            for r in res_rows:
                lease = held.get(r.id)
                if lease is not None and lease.task_id == task_id and lease.expires_at > now:
                    c.execute(update(t.leases).where(t.leases.c.resource_id == r.id)
                              .values(expires_at=expires, renewed_at=now))
                    fences[r.id] = lease.fence
                    continue
                if lease is not None:   # dead lease (ours or another's): its holder learns through the fence
                    c.execute(delete(t.leases).where(t.leases.c.resource_id == r.id))
                    self._log(c, lease.task_id, "lease_expired", {"resource": r.id, "fence": lease.fence,
                                                                  "reclaimed_by": task_id})
                fence = r.fence + 1
                c.execute(update(t.resources).where(t.resources.c.id == r.id).values(fence=fence))
                c.execute(insert(t.leases).values(resource_id=r.id, task_id=task_id, fence=fence, acquired_at=now,
                                                  renewed_at=now, expires_at=expires))
                fences[r.id] = fence
            if wait_id is not None:
                c.execute(update(t.lease_waits).where(t.lease_waits.c.id == wait_id)
                          .values(ended_at=now, outcome="granted"))
        return Grant(task_id, fences, expires)

    def renew(self, task_id: str, resources: Iterable[str] | None = None, ttl: float | None = None) -> Grant:
        """Extend the task's live leases (all of them, or the ones named) by `ttl` from now, keeping their
        tokens. Invariant: if any named lease is no longer the task's live lease (or, with no names, if any
        of its leases has expired) LeaseLost is raised and nothing is extended."""
        ttl = self.laws.lease_ttl_seconds if ttl is None else ttl
        if not (ttl > 0):
            raise InvalidArgument("lease ttl must be > 0 seconds")
        wanted = None if resources is None else list(dict.fromkeys(resources))
        with self.db.tx() as c:
            q = select(t.leases).where(t.leases.c.task_id == task_id)
            if wanted is not None:
                q = q.where(t.leases.c.resource_id.in_(wanted))
            rows = list(c.execute(q.order_by(t.leases.c.resource_id).with_for_update()))
            now = self.db.now()
            live = {r.resource_id: r for r in rows if r.expires_at > now}
            lost = sorted((set(wanted) if wanted is not None else {r.resource_id for r in rows}) - set(live))
            if lost:
                raise LeaseLost(f"task {task_id} no longer holds {', '.join(lost)}")
            expires = now + timedelta(seconds=ttl)
            if live:
                c.execute(update(t.leases).where(t.leases.c.task_id == task_id,
                                                 t.leases.c.resource_id.in_(list(live)))
                          .values(expires_at=expires, renewed_at=now))
        return Grant(task_id, {rid: r.fence for rid, r in live.items()}, expires)

    def release(self, task_id: str, resources: Iterable[str] | None = None) -> list[str]:
        """Drop the task's leases (all, or the ones named); return the released resource ids. Idempotent:
        a resource the task does not hold is skipped. Waiters in this process are woken."""
        with self.db.tx() as c:
            released = self._release(c, task_id, None if resources is None else list(resources))
        if released:
            self.db.notifier.notify(TOPIC)
        return released

    @staticmethod
    def _release(c: Connection, task_id: str, resources: list[str] | None) -> list[str]:
        q = select(t.leases.c.resource_id).where(t.leases.c.task_id == task_id)
        if resources is not None:
            q = q.where(t.leases.c.resource_id.in_(resources))
        ids = sorted(c.execute(q.with_for_update()).scalars())
        if ids:
            c.execute(delete(t.leases).where(t.leases.c.task_id == task_id, t.leases.c.resource_id.in_(ids)))
        return ids

    # ---- reads ----------------------------------------------------------------------------------

    def leases(self, task_id: str | None = None) -> list[LeaseView]:
        """Lease rows (live or not yet reaped), by resource id; only the task's when `task_id` is given."""
        with self.db.read() as c:
            q = select(t.leases)
            if task_id is not None:
                q = q.where(t.leases.c.task_id == task_id)
            return [_lease(r) for r in c.execute(q.order_by(t.leases.c.resource_id))]

    def holder(self, resource_id: str) -> LeaseView | None:
        """The live lease on a resource, or None when it is free or its lease has expired."""
        with self.db.read() as c:
            r = c.execute(select(t.leases).where(t.leases.c.resource_id == resource_id)).first()
        return _lease(r) if r is not None and r.expires_at > self.db.now() else None

    def waits(self, task_id: str | None = None, *, open_only: bool = False) -> list[WaitView]:
        """Recorded waits (and deaths), oldest first."""
        with self.db.read() as c:
            q = select(t.lease_waits)
            if task_id is not None:
                q = q.where(t.lease_waits.c.task_id == task_id)
            if open_only:
                q = q.where(t.lease_waits.c.ended_at.is_(None))
            return [_wait(r) for r in c.execute(q.order_by(t.lease_waits.c.id))]

    # ---- watchdog -------------------------------------------------------------------------------

    def tick(self) -> TickReport:
        """One watchdog pass in one transaction. Invariant: afterwards no lease row is expired or held by
        a finished task, no open wait is past its deadline plus the grace law, and the wait-for graph
        (open wait -> live holder of the awaited resource) is acyclic: each cycle lost its youngest task,
        whose open waits are marked aborted (with the cycle as the reason) and whose leases are released."""
        report = TickReport()
        with self.db.tx() as c:
            now = self.db.now()
            for r in list(c.execute(select(t.leases).where(t.leases.c.expires_at <= now).with_for_update())):
                c.execute(delete(t.leases).where(t.leases.c.resource_id == r.resource_id))
                self._log(c, r.task_id, "lease_expired", {"resource": r.resource_id, "fence": r.fence,
                                                          "reclaimed_by": None})
                report.expired.append(r.resource_id)
            done = list(c.execute(select(t.leases.c.resource_id, t.leases.c.task_id, t.leases.c.fence)
                                  .join(t.tasks, t.tasks.c.id == t.leases.c.task_id)
                                  .where(t.tasks.c.state.in_(sorted(TERMINAL)))))
            for r in done:
                c.execute(delete(t.leases).where(t.leases.c.resource_id == r.resource_id))
                self._log(c, r.task_id, "lease_reaped", {"resource": r.resource_id, "fence": r.fence})
                report.reaped.append(r.resource_id)
            cutoff = now - timedelta(seconds=self.laws.wait_grace_seconds)
            stale = list(c.execute(select(t.lease_waits.c.id).where(t.lease_waits.c.ended_at.is_(None),
                                                                     t.lease_waits.c.deadline_at <= cutoff)
                                   .with_for_update()).scalars())
            if stale:
                c.execute(update(t.lease_waits).where(t.lease_waits.c.id.in_(stale))
                          .values(ended_at=now, outcome="abandoned"))
                report.abandoned.extend(stale)
            self._break_cycles(c, now, report)
        if report.changed():
            self.db.notifier.notify(TOPIC)
        return report

    def _break_cycles(self, c: Connection, now: datetime, report: TickReport) -> None:
        holders = {r.resource_id: r.task_id for r in c.execute(select(t.leases.c.resource_id, t.leases.c.task_id)
                                                               .where(t.leases.c.expires_at > now))}
        graph: dict[str, set[str]] = {}
        via: dict[tuple[str, str], str] = {}
        for w in c.execute(select(t.lease_waits.c.task_id, t.lease_waits.c.resource_id)
                           .where(t.lease_waits.c.ended_at.is_(None))):
            holder = holders.get(w.resource_id)
            if holder is not None and holder != w.task_id:
                graph.setdefault(w.task_id, set()).add(holder)
                via[(w.task_id, holder)] = w.resource_id
        while (cycle := find_cycle(graph)) is not None:
            births = {r.id: r.birth for r in c.execute(select(t.tasks.c.id, t.tasks.c.birth)
                                                       .where(t.tasks.c.id.in_(cycle)))}
            victim = max(cycle, key=lambda task: births[task])
            nxt = cycle[(cycle.index(victim) + 1) % len(cycle)]
            reason = {"cycle": cycle, "victim": victim, "rule": "youngest task in the wait-for cycle",
                      "waited_for": via[(victim, nxt)], "holder": nxt}
            c.execute(update(t.lease_waits).where(t.lease_waits.c.task_id == victim,
                                                  t.lease_waits.c.ended_at.is_(None))
                      .values(ended_at=now, outcome="aborted", detail=reason))
            released = self._release(c, victim, None)
            self._log(c, victim, "deadlock_broken", {**reason, "released": released})
            report.cycles.append({"cycle": cycle, "victim": victim})
            graph.pop(victim, None)
            for edges in graph.values():
                edges.discard(victim)

    def start_watchdog(self, interval: float | None = None) -> None:
        """Run `tick()` every `interval` seconds (the law's watchdog interval by default) on a daemon thread
        until `stop_watchdog()`. A failing tick is logged and the next one still runs. Idempotent."""
        if self._watchdog is not None and self._watchdog.is_alive():
            return
        every = self.laws.watchdog_interval_seconds if interval is None else interval
        if not (every > 0):
            raise InvalidArgument("watchdog interval must be > 0 seconds")
        self._stop.clear()

        def loop() -> None:
            while not self._stop.is_set():
                try:
                    self.tick()
                except Exception:   # noqa: BLE001 - the watchdog must outlive one bad pass
                    log.exception("kernel watchdog tick failed")
                self._stop.wait(every)

        self._watchdog = threading.Thread(target=loop, name="ff-kernel-watchdog", daemon=True)
        self._watchdog.start()

    def stop_watchdog(self, timeout: float = 5.0) -> None:
        """Stop the watchdog thread and wait for it (idempotent)."""
        self._stop.set()
        if self._watchdog is not None:
            self._watchdog.join(timeout)
            self._watchdog = None

    # ---- internals ------------------------------------------------------------------------------

    def _open_wait(self, task_id: str, resource_id: str, holder: str, wait: float) -> int:
        now = self.db.now()
        with self.db.tx() as c:
            res = c.execute(insert(t.lease_waits).values(
                task_id=task_id, resource_id=resource_id, holder_task_id=holder, started_at=now,
                deadline_at=now + timedelta(seconds=wait)))
            return int(res.inserted_primary_key[0])

    def _retarget_wait(self, wait_id: int, resource_id: str, holder: str) -> None:
        with self.db.tx() as c:
            c.execute(update(t.lease_waits).where(t.lease_waits.c.id == wait_id, t.lease_waits.c.ended_at.is_(None),
                                                  (t.lease_waits.c.resource_id != resource_id)
                                                  | (t.lease_waits.c.holder_task_id != holder))
                      .values(resource_id=resource_id, holder_task_id=holder))

    def _end_wait(self, wait_id: int | None, outcome: str, detail: dict[str, Any] | None) -> None:
        if wait_id is None:
            return
        with self.db.tx() as c:
            c.execute(update(t.lease_waits).where(t.lease_waits.c.id == wait_id, t.lease_waits.c.ended_at.is_(None))
                      .values(ended_at=self.db.now(), outcome=outcome, detail=detail))

    def _die(self, task_id: str, resource_id: str, holder: str, wait_id: int | None) -> None:
        """Record the death and release every lease of the dying task, in one transaction."""
        now = self.db.now()
        with self.db.tx() as c:
            released = self._release(c, task_id, None)
            detail = {"rule": "wait-die: requester younger than holder", "released": released}
            if wait_id is not None:
                c.execute(update(t.lease_waits).where(t.lease_waits.c.id == wait_id, t.lease_waits.c.ended_at.is_(None))
                          .values(ended_at=now, outcome="died", detail=detail, resource_id=resource_id,
                                  holder_task_id=holder))
            else:
                c.execute(insert(t.lease_waits).values(task_id=task_id, resource_id=resource_id, holder_task_id=holder,
                                                       started_at=now, deadline_at=now, ended_at=now, outcome="died",
                                                       detail=detail))
        if released:
            self.db.notifier.notify(TOPIC)

    def _log(self, c: Connection, task_id: str, kind: str, data: dict[str, Any]) -> None:
        """An event in the run of `task_id`, inside the caller's transaction."""
        task = c.execute(select(t.tasks.c.run_id, t.tasks.c.agent).where(t.tasks.c.id == task_id)).first()
        if task is not None:
            self.events.append(task.run_id, kind, task_id=task_id, agent=task.agent, data=data, conn=c)

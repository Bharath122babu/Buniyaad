"""The office: copies of each agent, the per-role queue, dynamic spawning, pins, pauses and the live view.

Every roster agent has one fixed copy (index 0). A task takes a copy of its agent before its first step and keeps
it until it ends (parked tasks keep theirs, so the office shows them waiting at their desk). When none is free:

- if the role's queue is longer than its free copies (it is: there are none) and the role has fewer than
  `max_copies` copies and fewer than FF_SPAWN_MAX_TEMP (default 6) temporary copies exist in all, a temporary
  copy is spawned (`agent_spawned {agent, copy}`) and takes the task;
- otherwise the task waits in the role's queue and starts when a copy is released.

A temporary copy that has been idle FF_SPAWN_IDLE_S seconds (default 120) is retired (`agent_retired`). A pinned
agent's fixed copy takes only the pinned run's tasks (`/pin`); a paused agent's tasks stop before their next step
(the loop's job). The runtime's conductor (a run's root task) is code and takes no copy.

A copy whose task is parked (waiting for the founder, its children or a v4 goal) is lent to a new task when no copy
is free; the waiting task takes a copy again when it resumes. So waiting never starves a role, and delegation being
a one-way graph (the loader refuses cycles) means the queue cannot deadlock.
"""
from __future__ import annotations

import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Mapping

from .goals import public

if TYPE_CHECKING:
    from .runtime import Runtime

STATUSES = ("idle", "setting_up", "working", "waiting", "paused", "handoff", "delivering", "offline")
DELIVERING_TOOLS = ("comms.drop_report", "comms.send_message")


@dataclass
class Copy:
    index: int
    temp: bool
    task_id: str | None = None
    run_id: str | None = None
    idle_since: float = 0.0
    last_run: str | None = None


class Office:
    def __init__(self, rt: "Runtime", env: Mapping[str, str] | None = None):
        e = os.environ if env is None else env
        self.rt = rt
        self.idle_s = float(e.get("FF_SPAWN_IDLE_S", "120"))
        self.max_temp = int(e.get("FF_SPAWN_MAX_TEMP", "6"))
        self._lock = threading.RLock()
        self._copies: dict[str, dict[int, Copy]] = {}
        self._queues: dict[str, deque[str]] = {}
        self._handing_off: set[str] = set()
        self._timers: set[threading.Timer] = set()

    # ---- copies ---------------------------------------------------------------------------------

    def _role(self, agent: str) -> dict[int, Copy]:
        return self._copies.setdefault(agent, {0: Copy(0, temp=False, idle_since=time.time())})

    def _temps(self) -> int:
        return sum(1 for copies in self._copies.values() for c in copies.values() if c.temp)

    def copy_of(self, task_id: str) -> tuple[str, int] | None:
        with self._lock:
            for agent, copies in self._copies.items():
                for c in copies.values():
                    if c.task_id == task_id:
                        return agent, c.index
        return None

    def acquire(self, task_id: str, agent: str, run_id: str) -> int | None:
        """The copy that runs this task (taking one, or spawning a temporary one), or None: queued."""
        d = self.rt.defs.get(agent)
        if d is None or d.system:
            return 0   # an internal helper (the Reader) is not an office agent: no desk, no queue
        spawned = None
        with self._lock:
            held = self.copy_of(task_id)
            if held is not None:
                return held[1]
            pinned = self.rt.office_store.controls().get(agent)
            pinned_run = pinned.pinned_run if pinned else None
            copies = self._role(agent)
            free = [c for c in sorted(copies.values(), key=lambda c: c.index) if c.task_id is None
                    and not (c.index == 0 and pinned_run and pinned_run != run_id)]
            if pinned_run == run_id and copies[0].task_id is None:
                free = [copies[0]]
            queue = self._queues.setdefault(agent, deque())
            if not free and len(copies) < d.max_copies and self._temps() < self.max_temp:
                index = max(copies) + 1
                copies[index] = Copy(index, temp=True)
                free = [copies[index]]
                spawned = index
            if not free:
                # A copy whose task is parked (waiting for her, for its children or a v4 goal) is lent out: the
                # waiting task takes a copy again when it resumes, so waiting never starves the role.
                lent = self._parked_copy(copies, run_id, pinned_run)
                if lent is not None:
                    self._evict(lent)
                    free = [lent]
            if not free:
                if task_id not in queue:
                    queue.append(task_id)
                return None
            c = free[0]
            c.task_id, c.run_id, c.last_run = task_id, run_id, run_id
            if task_id in queue:
                queue.remove(task_id)
        meta = self.rt.office_store.ensure_meta(task_id, run_id, agent)
        meta.copy = c.index
        self.rt.office_store.save_meta(meta)
        if spawned is not None:
            self.rt.kernel.events.append(run_id, "agent_spawned", task_id=task_id, agent=agent,
                                         data={"agent": agent, "copy": spawned, "temp": True,
                                               "reason": "the queue was longer than the free copies"})
        return c.index

    def _parked_copy(self, copies: dict[int, Copy], run_id: str, pinned_run: str | None) -> Copy | None:
        for c in sorted(copies.values(), key=lambda c: c.index):
            if c.task_id is None or (c.index == 0 and pinned_run and pinned_run != run_id):
                continue
            row = self.rt.store.loop(c.task_id)
            if row is not None and row.status == "parked":
                return c
        return None

    def _evict(self, c: Copy) -> None:
        meta = self.rt.office_store.meta(c.task_id) if c.task_id else None
        if meta is not None:
            meta.copy = None
            self.rt.office_store.save_meta(meta)
        c.task_id, c.run_id = None, None

    def release(self, task_id: str) -> None:
        """The task ended: free its copy, start the next queued task of the role, retire idle temp copies later."""
        nxt = None
        with self._lock:
            for agent, copies in self._copies.items():
                q = self._queues.get(agent)
                if q and task_id in q:
                    q.remove(task_id)
                for c in copies.values():
                    if c.task_id != task_id:
                        continue
                    c.task_id, c.run_id, c.idle_since = None, None, time.time()
                    if q:
                        nxt = q[0]
                    if c.temp:  # A queued worker can take the permanent slot instead.
                        self._retire_later(agent, c.index)
                    break
        if nxt is not None:
            self.rt.schedule(nxt)

    def handoff(self, task_id: str) -> int | None:
        """Hand a stuck or crashed task to a fresh copy: drop the copy it had (a temp copy is retired) and take
        another one (a new temp copy when the role may have one, else the next free one)."""
        held = self.copy_of(task_id)
        if held is None:
            return None
        agent, index = held
        row = self.rt.store.loop(task_id)
        run_id = row.run_id if row else ""
        with self._lock:
            copies = self._role(agent)
            old = copies[index]
            old.task_id, old.run_id, old.idle_since = None, None, time.time()
            d = self.rt.defs[agent]
            fresh = None
            if len(copies) < d.max_copies and self._temps() < self.max_temp:
                fresh = max(copies) + 1
                copies[fresh] = Copy(fresh, temp=True, task_id=task_id, run_id=run_id, last_run=run_id)
            if old.temp:
                del copies[index]
        if old.temp:
            self.rt.kernel.events.append(run_id, "agent_retired", agent=agent,
                                         data={"agent": agent, "copy": index, "reason": "handed off"})
        if fresh is not None:
            self.rt.kernel.events.append(run_id, "agent_spawned", task_id=task_id, agent=agent,
                                         data={"agent": agent, "copy": fresh, "temp": True, "reason": "handoff"})
            meta = self.rt.office_store.ensure_meta(task_id, run_id, agent)
            meta.copy = fresh
            self.rt.office_store.save_meta(meta)
            return fresh
        return self.acquire(task_id, agent, run_id)

    def _retire_later(self, agent: str, index: int) -> None:
        timer = threading.Timer(self.idle_s, self._retire, args=(agent, index))
        timer.daemon = True
        self._timers = {t for t in self._timers if t.is_alive()}
        self._timers.add(timer)
        timer.start()

    def _retire(self, agent: str, index: int) -> None:
        with self._lock:
            c = self._copies.get(agent, {}).get(index)
            if c is None or not c.temp or c.task_id is not None or time.time() - c.idle_since < self.idle_s - 0.01:
                return
            del self._copies[agent][index]
            run_id = c.last_run
        if run_id:
            self.rt.kernel.events.append(run_id, "agent_retired", agent=agent,
                                         data={"agent": agent, "copy": index, "reason": f"idle {int(self.idle_s)} s"})

    def retire_idle(self) -> list[tuple[str, int]]:
        """Retire every temporary copy idle long enough now (the timers do this too); what was retired."""
        out = []
        with self._lock:
            due = [(a, c.index) for a, copies in self._copies.items() for c in copies.values()
                   if c.temp and c.task_id is None and time.time() - c.idle_since >= self.idle_s]
        for agent, index in due:
            self._retire(agent, index)
            out.append((agent, index))
        return out

    def queued(self, agent: str) -> list[str]:
        with self._lock:
            return list(self._queues.get(agent, ()))

    def restore(self, task_id: str, agent: str, run_id: str, index: int) -> None:
        """After a restart: the task keeps the copy it had."""
        with self._lock:
            copies = self._role(agent)
            c = copies.get(index)
            if c is None:
                c = copies[index] = Copy(index, temp=index != 0)
            c.task_id, c.run_id, c.last_run = task_id, run_id, run_id

    def shutdown(self) -> None:
        for t in list(self._timers):
            t.cancel()

    # ---- handoff marker (the live view shows "handoff" while a task moves to a fresh copy) -------

    def mark_handoff(self, task_id: str, on: bool) -> None:
        with self._lock:
            (self._handing_off.add if on else self._handing_off.discard)(task_id)

    # ---- live view and availability -------------------------------------------------------------

    def offline_reason(self, agent: str) -> str | None:
        """An agent is offline when none of its working tools is available (comms aside): engineering with no
        workspace, research with search off."""
        d = self.rt.defs[agent]
        work = [t for t in d.tools if not t.startswith(("comms.", "task.", "board.", "phone."))]
        if not work:
            return None
        for t in work:
            if self.rt.registry.get(t).available()[0]:
                return None
        ok, reason = self.rt.registry.get(work[0]).available()
        return reason or "its tools are not available"

    def status(self, agent: str, c: Copy, paused: bool, rows: Mapping[str, Any], metas: Mapping[str, Any]) -> str:
        if c.task_id is None:
            if paused:
                return "paused"
            return "offline" if c.index == 0 and self.offline_reason(agent) else "idle"
        if c.task_id in self._handing_off:
            return "handoff"
        row, meta = rows.get(c.task_id), metas.get(c.task_id)
        park = (row.park or {}) if row is not None else {}
        if paused or park.get("kind") in ("paused", "flag"):
            return "paused"
        if row is not None and row.status == "parked":
            return "waiting"
        if row is None or row.steps == 0:
            return "setting_up"
        if meta is not None and meta.last_tool in DELIVERING_TOOLS:
            return "delivering"
        return "working"

    def live(self) -> list[dict[str, Any]]:
        from .agents import roster
        controls = self.rt.office_store.controls()
        with self._lock:
            snapshot = {a.name: sorted(((c.index, Copy(**vars(c))) for c in self._role(a.name).values()))
                        for a in roster(self.rt.defs)}
            queues = {a: len(q) for a, q in self._queues.items()}
        task_ids = [c.task_id for copies in snapshot.values() for _, c in copies if c.task_id]
        rows = {t: self.rt.store.loop(t) for t in task_ids}
        metas = self.rt.office_store.metas(task_ids)
        out = []
        for agent, copies in snapshot.items():
            ctl = controls.get(agent)
            paused = bool(ctl and ctl.paused)
            for _, c in copies:
                meta = metas.get(c.task_id) if c.task_id else None
                out.append({"agent": agent, "copy": c.index, "status": self.status(agent, c, paused, rows, metas),
                            "run_id": c.run_id, "task_id": c.task_id,
                            "goal": public(meta.goal) if meta else None,
                            "last_line": (meta.last_line if meta else None) or "",
                            "temp": c.temp, "pinned": bool(ctl and ctl.pinned_run) and c.index == 0,
                            "queued": queues.get(agent, 0) if c.index == 0 else 0})
        return out

    def availability(self, agent: str) -> dict[str, Any]:
        """/v1/agents/{name}/availability: used by /go and /call."""
        d = self.rt.defs.get(agent)
        if d is None or d.system:
            return {"available": False, "status": "unknown", "reason": "unknown_agent"}
        rows = [r for r in self.live() if r["agent"] == agent]
        base = next(r for r in rows if r["copy"] == 0)
        if base["status"] == "paused":
            return {"available": False, "status": "paused", "reason": "paused"}
        if base["status"] == "offline":
            return {"available": False, "status": "offline", "reason": "offline"}
        if any(r["status"] == "idle" for r in rows) or len(rows) < d.max_copies:
            return {"available": True, "status": base["status"], "reason": None}
        return {"available": False, "status": base["status"], "reason": "busy"}

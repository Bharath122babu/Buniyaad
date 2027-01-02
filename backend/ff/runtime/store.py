"""The runtime's own tables, next to the kernel's and v4's in the same database.

- `v5_runs`: one row per run (the founder's request, its owner, route, conductor phase, answer, status).
- `v5_task_loops`: one row per task: what its agent loop needs to resume after a park or a restart (its
  transcript, the calls of the current turn not yet run, why it is parked, counters, last observations).

Invariants:
- A task's transcript is saved after every model turn and every tool result, so a restart loses at most the
  call that was running; that call is recorded in `inflight` before it starts and is reported as unknown on
  recovery, never replayed.
- Inside a transaction nothing else is read: with one shared in-memory connection (tests, sqlite://) a
  separate read ends with a rollback of that connection, which would undo the open transaction.
- Parking a task for an approval writes the approval row, the parked loop row, the task's input_required state
  and the approval_requested event in one transaction, so a decision that comes at once finds the task parked.
"""
from __future__ import annotations

import contextlib
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterator

from sqlalchemy import JSON, Column, DateTime, Integer, MetaData, String, Table, Text, insert, select, update
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.pool import StaticPool

from ff.agentsys.store import ApprovalRow, new_id
from ff.kernel import Kernel
from ff.kernel._db import iso_z, utcnow

metadata = MetaData()

runs = Table(
    "v5_runs", metadata,
    Column("id", String(64), primary_key=True),
    Column("founder_id", String(40), index=True, nullable=False),
    Column("business_id", String(40)),
    Column("text", Text, nullable=False),
    Column("pod", String(20)),
    Column("status", String(20), nullable=False),
    Column("root_task_id", String(64)),
    Column("route", JSON, nullable=False),
    Column("phase", JSON, nullable=False),
    Column("answer", Text),
    Column("error", Text),
    Column("created_at", DateTime, nullable=False),
    Column("finished_at", DateTime),
)

loops = Table(
    "v5_task_loops", metadata,
    Column("task_id", String(64), primary_key=True),
    Column("run_id", String(64), index=True, nullable=False),
    Column("agent", String(80), nullable=False),
    Column("tier", String(10), nullable=False),
    Column("tools", JSON, nullable=False),
    Column("brief", JSON, nullable=False),
    Column("messages", JSON, nullable=False),
    Column("pending", JSON, nullable=False),
    Column("status", String(10), nullable=False),        # ready | running | parked | done
    Column("park", JSON),
    Column("steps", Integer, nullable=False),
    Column("tool_errors", Integer, nullable=False),
    Column("finish_fails", Integer, nullable=False),
    Column("escalations", Integer, nullable=False),
    Column("inflight", JSON),
    Column("last_obs", JSON, nullable=False),
    Column("last_image", Text),
    Column("updated_at", DateTime, nullable=False),
)

RUN_FINAL = ("completed", "failed", "canceled")


@dataclass
class RunRow:
    id: str
    founder_id: str
    business_id: str | None
    text: str
    pod: str | None
    status: str
    root_task_id: str | None
    route: list[dict[str, Any]]
    phase: dict[str, Any]
    answer: str | None
    error: str | None
    created_at: datetime
    finished_at: datetime | None

    @property
    def final(self) -> bool:
        return self.status in RUN_FINAL


@dataclass
class LoopRow:
    task_id: str
    run_id: str
    agent: str
    tier: str
    tools: list[str]
    brief: dict[str, Any]
    messages: list[dict[str, Any]] = field(default_factory=list)
    pending: list[dict[str, Any]] = field(default_factory=list)
    status: str = "ready"
    park: dict[str, Any] | None = None
    steps: int = 0
    tool_errors: int = 0
    finish_fails: int = 0
    escalations: int = 0
    inflight: dict[str, Any] | None = None
    last_obs: dict[str, Any] = field(default_factory=dict)
    last_image: str | None = None


def _run(r: Any) -> RunRow:
    return RunRow(r.id, r.founder_id, r.business_id, r.text, r.pod, r.status, r.root_task_id, list(r.route or []),
                  dict(r.phase or {}), r.answer, r.error, r.created_at, r.finished_at)


def _loop(r: Any) -> LoopRow:
    return LoopRow(r.task_id, r.run_id, r.agent, r.tier, list(r.tools), dict(r.brief), list(r.messages),
                   list(r.pending), r.status, r.park, r.steps, r.tool_errors, r.finish_fails, r.escalations,
                   r.inflight, dict(r.last_obs or {}), r.last_image)


class RuntimeStore:
    def __init__(self, engine: Engine, kernel: Kernel, lock: threading.RLock):
        self.engine, self.kernel = engine, kernel
        self._lock = lock
        self._shared = isinstance(engine.pool, StaticPool)
        with self._guard():
            metadata.create_all(engine)

    def _guard(self) -> contextlib.AbstractContextManager[Any]:
        return self._lock if self._shared else contextlib.nullcontext()

    @contextlib.contextmanager
    def tx(self) -> Iterator[Connection]:
        with self._guard(), self.engine.begin() as c:
            yield c

    @contextlib.contextmanager
    def read(self) -> Iterator[Connection]:
        with self._guard(), self.engine.connect() as c:
            yield c

    # ---- runs -----------------------------------------------------------------------------------

    def create_run(self, run_id: str, founder_id: str, business_id: str | None, text: str, pod: str | None,
                   root_task_id: str, conn: Connection | None = None) -> None:
        values = dict(id=run_id, founder_id=founder_id, business_id=business_id, text=text, pod=pod, status="working",
                      root_task_id=root_task_id, route=[], phase={"stage": "route"}, created_at=utcnow())
        if conn is not None:
            conn.execute(insert(runs).values(**values))
            return
        with self.tx() as c:
            c.execute(insert(runs).values(**values))

    def run(self, run_id: str) -> RunRow | None:
        with self.read() as c:
            r = c.execute(select(runs).where(runs.c.id == run_id)).first()
        return _run(r) if r is not None else None

    def runs_of(self, founder_id: str, limit: int, business_id: str | None = None) -> list[RunRow]:
        with self.read() as c:
            query = select(runs).where(runs.c.founder_id == founder_id)
            if business_id is not None:
                query = query.where(runs.c.business_id == business_id)
            rows = c.execute(query.order_by(runs.c.created_at.desc()).limit(limit))
            return [_run(r) for r in rows]

    def active_runs(self) -> list[RunRow]:
        with self.read() as c:
            rows = c.execute(select(runs).where(runs.c.status.not_in(RUN_FINAL)).order_by(runs.c.created_at))
            return [_run(r) for r in rows]

    def update_run(self, run_id: str, conn: Connection | None = None, **fields: Any) -> None:
        if fields.get("status") in RUN_FINAL and "finished_at" not in fields:
            fields["finished_at"] = utcnow()
        if conn is not None:
            conn.execute(update(runs).where(runs.c.id == run_id).values(**fields))
            return
        with self.tx() as c:
            c.execute(update(runs).where(runs.c.id == run_id).values(**fields))

    def finish_run(self, run_id: str, status: str, *, answer: str | None = None, error: str | None = None) -> bool:
        """Move a run to a final status once; False when it already was final."""
        with self.tx() as c:
            res = c.execute(update(runs).where(runs.c.id == run_id, runs.c.status.not_in(RUN_FINAL))
                            .values(status=status, answer=answer, error=error, finished_at=utcnow()))
            return res.rowcount == 1

    def add_route(self, run_id: str, decision: dict[str, Any]) -> None:
        with self.tx() as c:
            r = c.execute(select(runs.c.route).where(runs.c.id == run_id)).first()
            route = list(r.route or []) if r else []
            route.append(decision)
            c.execute(update(runs).where(runs.c.id == run_id).values(route=route))

    # ---- loops ----------------------------------------------------------------------------------

    def create_loop(self, row: LoopRow, conn: Connection | None = None) -> None:
        values = dict(task_id=row.task_id, run_id=row.run_id, agent=row.agent, tier=row.tier, tools=row.tools,
                      brief=row.brief, messages=row.messages, pending=row.pending, status=row.status, park=row.park,
                      steps=0, tool_errors=0, finish_fails=0, escalations=0, inflight=None, last_obs={},
                      last_image=None, updated_at=utcnow())
        if conn is not None:
            conn.execute(insert(loops).values(**values))
            return
        with self.tx() as c:
            c.execute(insert(loops).values(**values))

    def loop(self, task_id: str) -> LoopRow | None:
        with self.read() as c:
            r = c.execute(select(loops).where(loops.c.task_id == task_id)).first()
        return _loop(r) if r is not None else None

    def run_loops(self, run_id: str) -> list[LoopRow]:
        with self.read() as c:
            return [_loop(r) for r in c.execute(select(loops).where(loops.c.run_id == run_id))]

    def save(self, row: LoopRow, conn: Connection | None = None) -> None:
        values = dict(brief=row.brief, tier=row.tier, tools=row.tools, messages=row.messages, pending=row.pending, status=row.status,
                      park=row.park, steps=row.steps, tool_errors=row.tool_errors, finish_fails=row.finish_fails,
                      escalations=row.escalations, inflight=row.inflight, last_obs=row.last_obs,
                      last_image=row.last_image, updated_at=utcnow())
        if conn is not None:
            conn.execute(update(loops).where(loops.c.task_id == row.task_id).values(**values))
            return
        with self.tx() as c:
            c.execute(update(loops).where(loops.c.task_id == row.task_id).values(**values))

    # ---- approvals ------------------------------------------------------------------------------

    def park_for_approval(self, row: LoopRow, *, founder_id: str, business_id: str | None, agent: str,
                          approval: dict[str, Any], call_id: str | None, park_kind: str = "approval") -> str | None:
        """Create the approval and park the task on it, in one transaction (see the module invariants). A task
        that already ended (its run was cancelled meanwhile) gets no approval: None."""
        approval_id = new_id("ap")
        # Read first: on a shared in-memory connection a read inside the transaction would roll it back.
        task = self.kernel.tasks.get(row.task_id)
        if task.terminal:
            row.status, row.park = "done", None
            self.save(row)
            return None
        with self.kernel.transaction() as c:
            c.execute(insert(ApprovalRow.__table__).values(
                id=approval_id, business_id=business_id, founder_id=founder_id, goal_id=None, run_id=row.run_id,
                step_id=row.task_id[:20], agent=agent[:30], kind=approval["kind"], title=approval["title"][:200],
                detail=approval["detail"], payload=approval.get("payload") or {}, action=approval.get("action") or {},
                call_id=call_id, status="pending", created_at=utcnow()))
            row.status, row.park = "parked", {"kind": park_kind, "approval_id": approval_id, "call_id": call_id}
            self.save(row, conn=c)
            if task.state == "working":
                self.kernel.tasks.transition(row.task_id, "input_required", reason=approval["title"][:200], conn=c)
            self.kernel.events.append(row.run_id, "approval_requested", task_id=row.task_id, agent=agent, conn=c,
                                      data={"approval_id": approval_id, "kind": approval["kind"],
                                            "title": approval["title"][:200], "call_id": call_id,
                                            "tool": (approval.get("payload") or {}).get("tool")})
        self.kernel.db.notifier.notify(self.kernel.events.topic(row.run_id))
        return approval_id


def run_json(r: RunRow, tasks: list[dict[str, Any]], approvals: list[str], status: str) -> dict[str, Any]:
    return {"run_id": r.id, "text": r.text, "status": status, "pod": r.pod, "created_at": iso_z(r.created_at),
            "finished_at": iso_z(r.finished_at), "route": r.route, "tasks": tasks, "answer": r.answer,
            "error": r.error, "approvals": approvals}


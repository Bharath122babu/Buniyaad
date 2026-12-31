"""Agent tables and their data access, in the same database as the business core.

Invariants:
- Events are append-only; `seq` is per goal, gapless, and allocated in the
  same transaction that writes the event (the goal row holds the counter).
- Every write and every read here runs under `guard()`. With a single
  shared SQLite connection (in-memory databases) the guard is one lock per
  engine and also serialises the core store's work done by tools, so one
  thread's rollback can never undo another thread's open transaction. With
  a file or server database the guard is a no-op: each call is its own short
  transaction (file SQLite runs in WAL mode with BEGIN IMMEDIATE and a busy
  timeout, see `db.make_engine`), so a slow tool never blocks event polls.
- State changes that must not interleave are single conditional UPDATEs or
  single transactions: claiming an approval, finishing a goal, and creating
  an approval together with putting its step to waiting.
- Goal usage counters change only together with a usage row or an event.
"""
from __future__ import annotations

import contextlib
import secrets
import threading
import weakref
from datetime import datetime
from typing import Any

from sqlalchemy import (JSON, Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func,
                        inspect, select, update)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, mapped_column, sessionmaker
from sqlalchemy.pool import StaticPool

from .. import db
from ..ledger import today_local
from ..store import Conflict, NotFound

GOAL_ACTIVE = ("queued", "planning", "running")
GOAL_FINAL = ("done", "failed", "cancelled")


_LOCKS: "weakref.WeakKeyDictionary[Engine, threading.RLock]" = weakref.WeakKeyDictionary()
_LOCKS_GUARD = threading.Lock()


def engine_lock(engine: Engine) -> threading.RLock:
    """One lock per database engine, shared by every AgentStore on it (and so by every orchestrator)."""
    with _LOCKS_GUARD:
        if engine not in _LOCKS:
            _LOCKS[engine] = threading.RLock()
        return _LOCKS[engine]


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


class GoalRow(db.Base):
    __tablename__ = "agent_goals"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    business_id: Mapped[str] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), index=True)
    founder_id: Mapped[str] = mapped_column(String(40), index=True)
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12), default="queued", index=True)
    route: Mapped[dict | None] = mapped_column(JSON)
    plan: Mapped[list | None] = mapped_column(JSON)
    answer: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    event_seq: Mapped[int] = mapped_column(Integer, default=0)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0)
    model_calls: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=db.utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class StepRow(db.Base):
    """One unit of agent work: role route, plan, work, child or compose."""
    __tablename__ = "agent_steps"
    __table_args__ = (UniqueConstraint("goal_id", "key"),)
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    goal_id: Mapped[str] = mapped_column(ForeignKey("agent_goals.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(20))
    role: Mapped[str] = mapped_column(String(10))
    position: Mapped[int] = mapped_column(Integer, default=0)
    agent: Mapped[str] = mapped_column(String(30))
    instruction: Mapped[str] = mapped_column(Text, default="")
    inputs: Mapped[dict] = mapped_column(JSON, default=dict)
    depends_on: Mapped[list] = mapped_column(JSON, default=list)
    success: Mapped[list] = mapped_column(JSON, default=list)
    reads: Mapped[list] = mapped_column(JSON, default=list)
    tools: Mapped[list | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(12), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    escalated: Mapped[bool] = mapped_column(Boolean, default=False)
    feedback: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict | None] = mapped_column(JSON)
    verification: Mapped[dict | None] = mapped_column(JSON)
    transcript: Mapped[list] = mapped_column(JSON, default=list)
    todo: Mapped[list | None] = mapped_column(JSON)
    tool_count: Mapped[int] = mapped_column(Integer, default=0)
    tokens: Mapped[int] = mapped_column(Integer, default=0)
    pending_call: Mapped[dict | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)
    parent_key: Mapped[str | None] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=db.utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class EventRow(db.Base):
    __tablename__ = "agent_events"
    __table_args__ = (UniqueConstraint("goal_id", "seq"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    goal_id: Mapped[str] = mapped_column(ForeignKey("agent_goals.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    at: Mapped[datetime] = mapped_column(DateTime, default=db.utcnow)
    kind: Mapped[str] = mapped_column(String(30))
    step_id: Mapped[str | None] = mapped_column(String(20))
    agent: Mapped[str | None] = mapped_column(String(30))
    data: Mapped[dict] = mapped_column(JSON, default=dict)


class ApprovalRow(db.Base):
    __tablename__ = "agent_approvals"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    # None for a v5 run that names no business (a code or computer task).
    business_id: Mapped[str | None] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), index=True)
    founder_id: Mapped[str] = mapped_column(String(40), index=True)
    goal_id: Mapped[str | None] = mapped_column(ForeignKey("agent_goals.id", ondelete="CASCADE"), index=True)
    # The v5 run (ff.runtime) that asked; a decision on such an approval resumes that run's task.
    run_id: Mapped[str | None] = mapped_column(String(64), index=True)
    step_id: Mapped[str | None] = mapped_column(String(20))
    agent: Mapped[str | None] = mapped_column(String(30))
    kind: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(200))
    detail: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    action: Mapped[dict] = mapped_column(JSON, default=dict)
    call_id: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)
    answer: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=db.utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)


class UsageRow(db.Base):
    __tablename__ = "agent_usage"
    __table_args__ = (Index("ix_agent_usage_business_day", "business_id", "day"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    business_id: Mapped[str] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), index=True)
    goal_id: Mapped[str | None] = mapped_column(String(40))
    step_id: Mapped[str | None] = mapped_column(String(20))
    agent: Mapped[str] = mapped_column(String(30))
    model: Mapped[str] = mapped_column(String(80))
    day: Mapped[str] = mapped_column(String(10), index=True)
    tokens_in: Mapped[int] = mapped_column(Integer)
    tokens_out: Mapped[int] = mapped_column(Integer)
    at: Mapped[datetime] = mapped_column(DateTime, default=db.utcnow)


class MemoryRow(db.Base):
    __tablename__ = "agent_memory"
    business_id: Mapped[str] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), primary_key=True)
    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=db.utcnow)


class OutboxRow(db.Base):
    __tablename__ = "agent_outbox"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    business_id: Mapped[str] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), index=True)
    goal_id: Mapped[str | None] = mapped_column(String(40))
    channel: Mapped[str] = mapped_column(String(10))
    to_name: Mapped[str] = mapped_column(String(80))
    to_contact: Mapped[str | None] = mapped_column(String(120))
    subject: Mapped[str | None] = mapped_column(String(200))
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12), default="draft")
    link: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=db.utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)


class ReminderRow(db.Base):
    __tablename__ = "agent_reminders"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    business_id: Mapped[str] = mapped_column(ForeignKey("businesses.id", ondelete="CASCADE"), index=True)
    goal_id: Mapped[str | None] = mapped_column(String(40))
    text: Mapped[str] = mapped_column(String(300))
    due_date: Mapped[str] = mapped_column(String(10), index=True)
    status: Mapped[str] = mapped_column(String(10), default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=db.utcnow)


TABLES = [m.__table__ for m in (GoalRow, StepRow, EventRow, ApprovalRow, UsageRow, MemoryRow, OutboxRow, ReminderRow)]


def event_json(e: EventRow) -> dict[str, Any]:
    return {"seq": e.seq, "at": e.at.isoformat(), "kind": e.kind, "step_id": e.step_id, "agent": e.agent,
            "data": e.data}


def approval_json(a: ApprovalRow) -> dict[str, Any]:
    return {"approval_id": a.id, "goal_id": a.goal_id, "run_id": a.run_id, "step_id": a.step_id, "kind": a.kind,
            "title": a.title,
            "detail": a.detail, "payload": a.payload, "status": a.status, "answer": a.answer, "result": a.result,
            "created_at": a.created_at.isoformat(), "decided_at": a.decided_at.isoformat() if a.decided_at else None}


def _upgrade_approvals(engine: Engine) -> None:
    """Bring an agent_approvals table made before v5 up to date: add run_id, and let business_id be NULL.

    SQLite cannot drop NOT NULL in place, so there the table is rebuilt in one transaction (copy, drop,
    rename), as SQLite's documentation prescribes; Postgres alters the column."""
    cols = {c["name"]: c for c in inspect(engine).get_columns("agent_approvals")}
    if "run_id" in cols and cols["business_id"]["nullable"]:
        return
    lock = engine_lock(engine)
    with lock, engine.begin() as c:
        if engine.dialect.name != "sqlite":
            if "run_id" not in cols:
                c.exec_driver_sql("ALTER TABLE agent_approvals ADD COLUMN run_id VARCHAR(64)")
                c.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_agent_approvals_run_id ON agent_approvals (run_id)")
            c.exec_driver_sql("ALTER TABLE agent_approvals ALTER COLUMN business_id DROP NOT NULL")
            return
        old = [n for n in cols if n in ApprovalRow.__table__.c]
        c.exec_driver_sql("ALTER TABLE agent_approvals RENAME TO agent_approvals_pre_v5")
        for index in ApprovalRow.__table__.indexes:
            c.exec_driver_sql(f"DROP INDEX IF EXISTS {index.name}")
        ApprovalRow.__table__.create(c)
        names = ", ".join(old)
        c.exec_driver_sql(f"INSERT INTO agent_approvals ({names}) SELECT {names} FROM agent_approvals_pre_v5")
        c.exec_driver_sql("DROP TABLE agent_approvals_pre_v5")


class AgentStore:
    def __init__(self, sessions: sessionmaker):
        self.sessions = sessions
        engine = sessions.kw["bind"]
        db.Base.metadata.create_all(engine, tables=TABLES)
        _upgrade_approvals(engine)
        for index in UsageRow.__table__.indexes:      # tables made before the index existed get it too
            index.create(engine, checkfirst=True)
        self._lock = engine_lock(engine)
        self.shared_connection = isinstance(engine.pool, StaticPool)

    def guard(self) -> contextlib.AbstractContextManager[Any]:
        """The engine lock when all threads share one connection, else nothing."""
        return self._lock if self.shared_connection else contextlib.nullcontext()

    def shared_guard(self) -> contextlib.AbstractContextManager[Any]:
        """Used around core-store calls; the same as `guard()`."""
        return self.guard()

    # ---- goals ----------------------------------------------------------------------

    def create_goal(self, business_id: str, founder_id: str, text: str) -> str:
        goal_id = new_id("g")
        with self.guard(), self.sessions.begin() as s:
            s.add(GoalRow(id=goal_id, business_id=business_id, founder_id=founder_id, text=text, status="queued"))
        return goal_id

    def goal(self, goal_id: str) -> GoalRow:
        with self.guard(), self.sessions() as s:
            row = s.get(GoalRow, goal_id)
            if row is None:
                raise NotFound("goal not found")
            s.expunge(row)
            return row

    def update_goal(self, goal_id: str, **fields: Any) -> None:
        with self.guard(), self.sessions.begin() as s:
            row = s.get(GoalRow, goal_id)
            for k, v in fields.items():
                setattr(row, k, v)

    def goals(self, founder_id: str, business_id: str | None, limit: int = 50) -> list[GoalRow]:
        with self.guard(), self.sessions() as s:
            q = select(GoalRow).where(GoalRow.founder_id == founder_id)
            if business_id:
                q = q.where(GoalRow.business_id == business_id)
            rows = list(s.scalars(q.order_by(GoalRow.created_at.desc(), GoalRow.id).limit(limit)))
            s.expunge_all()
            return rows

    def finish_goal(self, goal_id: str, status: str, error: str | None) -> bool:
        """Move a goal to a final status; False when it already had one (one conditional UPDATE)."""
        with self.guard(), self.sessions.begin() as s:
            res = s.execute(update(GoalRow).where(GoalRow.id == goal_id, GoalRow.status.not_in(GOAL_FINAL))
                            .values(status=status, error=error, finished_at=db.utcnow()))
            return res.rowcount == 1

    def goals_with_status(self, statuses: tuple[str, ...]) -> list[GoalRow]:
        with self.guard(), self.sessions() as s:
            rows = list(s.scalars(select(GoalRow).where(GoalRow.status.in_(statuses))))
            s.expunge_all()
            return rows

    def goal_detail(self, goal_id: str) -> tuple[GoalRow, list[StepRow], list[str]]:
        """The goal, its work steps in order and its approval ids: three queries, no N+1."""
        with self.guard(), self.sessions() as s:
            goal = s.get(GoalRow, goal_id)
            if goal is None:
                raise NotFound("goal not found")
            steps = list(s.scalars(select(StepRow).where(StepRow.goal_id == goal_id, StepRow.role == "work")
                                   .order_by(StepRow.position)))
            approvals = list(s.scalars(select(ApprovalRow.id).where(ApprovalRow.goal_id == goal_id)
                                       .order_by(ApprovalRow.created_at)))
            s.expunge_all()
            return goal, steps, approvals

    # ---- steps ----------------------------------------------------------------------

    def add_step(self, goal_id: str, key: str, role: str, agent: str, **fields: Any) -> StepRow:
        with self.guard(), self.sessions.begin() as s:
            row = StepRow(id=new_id("st"), goal_id=goal_id, key=key, role=role, agent=agent, **fields)
            s.add(row)
        return row

    def step(self, goal_id: str, key: str) -> StepRow | None:
        with self.guard(), self.sessions() as s:
            row = s.scalars(select(StepRow).where(StepRow.goal_id == goal_id, StepRow.key == key)).first()
            if row is not None:
                s.expunge(row)
            return row

    def steps(self, goal_id: str, role: str | None = None) -> list[StepRow]:
        with self.guard(), self.sessions() as s:
            q = select(StepRow).where(StepRow.goal_id == goal_id)
            if role:
                q = q.where(StepRow.role == role)
            rows = list(s.scalars(q.order_by(StepRow.position, StepRow.created_at)))
            s.expunge_all()
            return rows

    def update_step(self, goal_id: str, key: str, **fields: Any) -> None:
        with self.guard(), self.sessions.begin() as s:
            row = s.scalars(select(StepRow).where(StepRow.goal_id == goal_id, StepRow.key == key)).one()
            for k, v in fields.items():
                setattr(row, k, v)

    # ---- events ---------------------------------------------------------------------

    def append_event(self, goal_id: str, kind: str, step_id: str | None = None, agent: str | None = None,
                     data: dict[str, Any] | None = None, *, tool_call: bool = False) -> int:
        """Commit one event and return its seq. Counts a tool call when `tool_call` is set."""
        with self.guard(), self.sessions.begin() as s:
            goal = s.get(GoalRow, goal_id)
            goal.event_seq += 1
            if tool_call:
                goal.tool_calls += 1
            s.add(EventRow(goal_id=goal_id, seq=goal.event_seq, kind=kind, step_id=step_id, agent=agent,
                           data=data or {}))
            return goal.event_seq

    def events(self, goal_id: str, after: int = 0, limit: int = 500) -> list[dict[str, Any]]:
        with self.guard(), self.sessions() as s:
            rows = s.scalars(select(EventRow).where(EventRow.goal_id == goal_id, EventRow.seq > after)
                             .order_by(EventRow.seq).limit(limit))
            return [event_json(e) for e in rows]

    def tool_events(self, goal_id: str, step_id: str | None = None, after: int = 0) -> list[dict[str, Any]]:
        """tool_finished events of a goal (or one step) after seq `after`, oldest first."""
        with self.guard(), self.sessions() as s:
            q = select(EventRow).where(EventRow.goal_id == goal_id, EventRow.kind == "tool_finished",
                                       EventRow.seq > after)
            if step_id is not None:
                q = q.where(EventRow.step_id == step_id)
            return [event_json(e) for e in s.scalars(q.order_by(EventRow.seq))]

    def attempt_start(self, goal_id: str, step_id: str) -> int:
        """Seq of the step_started event that began the step's current attempt (0 if none)."""
        with self.guard(), self.sessions() as s:
            for e in s.scalars(select(EventRow).where(EventRow.goal_id == goal_id, EventRow.step_id == step_id,
                                                      EventRow.kind == "step_started").order_by(EventRow.seq.desc())):
                if not (e.data or {}).get("resumed"):
                    return e.seq
            return 0

    def unfinished_tool_calls(self, goal_id: str) -> list[dict[str, Any]]:
        """tool_started events with no tool_finished for the same call id."""
        with self.guard(), self.sessions() as s:
            rows = list(s.scalars(select(EventRow).where(EventRow.goal_id == goal_id,
                                                         EventRow.kind.in_(("tool_started", "tool_finished")))))
        finished = {e.data.get("call_id") for e in rows if e.kind == "tool_finished"}
        return [event_json(e) for e in rows if e.kind == "tool_started" and e.data.get("call_id") not in finished]

    # ---- usage ----------------------------------------------------------------------

    def record_usage(self, business_id: str, goal_id: str | None, step_id: str | None, agent: str, model: str,
                     tokens_in: int, tokens_out: int) -> None:
        with self.guard(), self.sessions.begin() as s:
            s.add(UsageRow(business_id=business_id, goal_id=goal_id, step_id=step_id, agent=agent, model=model,
                           day=today_local().isoformat(), tokens_in=tokens_in, tokens_out=tokens_out))
            if goal_id:
                goal = s.get(GoalRow, goal_id)
                goal.tokens_in += tokens_in
                goal.tokens_out += tokens_out
                goal.model_calls += 1

    def used_today(self, business_ids: list[str]) -> int:
        if not business_ids:
            return 0
        with self.guard(), self.sessions() as s:
            total = s.scalar(select(func.coalesce(func.sum(UsageRow.tokens_in + UsageRow.tokens_out), 0)).where(
                UsageRow.business_id.in_(business_ids), UsageRow.day == today_local().isoformat()))
            return int(total or 0)

    # ---- approvals ------------------------------------------------------------------

    def create_approval(self, *, business_id: str, founder_id: str, goal_id: str | None, step_id: str | None,
                        agent: str | None, kind: str, title: str, detail: str, payload: dict[str, Any],
                        action: dict[str, Any], call_id: str | None, run_id: str | None = None) -> str:
        approval_id = new_id("ap")
        with self.guard(), self.sessions.begin() as s:
            s.add(ApprovalRow(id=approval_id, business_id=business_id, founder_id=founder_id, goal_id=goal_id,
                              run_id=run_id, step_id=step_id, agent=agent, kind=kind, title=title[:200],
                              detail=detail, payload=payload, action=action, call_id=call_id, status="pending"))
        return approval_id

    def run_approvals(self, run_id: str) -> list[ApprovalRow]:
        """Every approval of one v5 run, oldest first."""
        with self.guard(), self.sessions() as s:
            rows = list(s.scalars(select(ApprovalRow).where(ApprovalRow.run_id == run_id)
                                  .order_by(ApprovalRow.created_at)))
            s.expunge_all()
            return rows

    def cancel_run_approvals(self, run_id: str) -> list[str]:
        """Cancel a v5 run's pending approvals (the run was cancelled); returns their ids."""
        with self.guard(), self.sessions.begin() as s:
            rows = list(s.scalars(select(ApprovalRow).where(ApprovalRow.run_id == run_id,
                                                            ApprovalRow.status == "pending")))
            for r in rows:
                r.status, r.decided_at = "cancelled", db.utcnow()
            return [r.id for r in rows]

    def create_waiting_approval(self, *, goal_id: str, step_key: str, step_fields: dict[str, Any],
                                **approval: Any) -> str:
        """Create an approval and put its step to waiting in one transaction.

        `step_fields` must hold the step's full transcript and its pending_call (without the approval id,
        which is filled in here), so a decision that comes at once finds the step complete and waiting."""
        approval_id = new_id("ap")
        with self.guard(), self.sessions.begin() as s:
            s.add(ApprovalRow(id=approval_id, goal_id=goal_id, status="pending", **(approval | {
                "title": approval["title"][:200]})))
            row = s.scalars(select(StepRow).where(StepRow.goal_id == goal_id, StepRow.key == step_key)).one()
            for k, v in step_fields.items():
                setattr(row, k, v)
            row.pending_call = {**(step_fields.get("pending_call") or {}), "approval_id": approval_id}
            row.status = "waiting"
        return approval_id

    def answers(self, goal_id: str) -> list[str]:
        """Her own answers to this goal's questions (her words, like the goal text)."""
        with self.guard(), self.sessions() as s:
            return [a for a in s.scalars(select(ApprovalRow.answer).where(ApprovalRow.goal_id == goal_id,
                                                                         ApprovalRow.answer.is_not(None))) if a]

    def decision_results(self, goal_id: str, step_id: str) -> list[dict[str, Any]]:
        """What carrying out this step's decided approvals returned (written by code, e.g. an applied version)."""
        with self.guard(), self.sessions() as s:
            return [r for r in s.scalars(select(ApprovalRow.result).where(
                ApprovalRow.goal_id == goal_id, ApprovalRow.step_id == step_id, ApprovalRow.result.is_not(None))) if r]

    def unsettled_decisions(self, goal_id: str) -> list[ApprovalRow]:
        """Approvals of a goal that were decided but whose action never recorded a result (a crash in between)."""
        with self.guard(), self.sessions() as s:
            rows = list(s.scalars(select(ApprovalRow).where(
                ApprovalRow.goal_id == goal_id, ApprovalRow.status.in_(("approved", "rejected", "done")),
                ApprovalRow.result.is_(None)).order_by(ApprovalRow.created_at)))
            s.expunge_all()
            return [r for r in rows if r.result is None]

    def approval(self, approval_id: str) -> ApprovalRow:
        with self.guard(), self.sessions() as s:
            row = s.get(ApprovalRow, approval_id)
            if row is None:
                raise NotFound("approval not found")
            s.expunge(row)
            return row

    def approvals(self, founder_id: str, status: str | None, business_id: str | None) -> list[ApprovalRow]:
        with self.guard(), self.sessions() as s:
            q = select(ApprovalRow).where(ApprovalRow.founder_id == founder_id)
            if status:
                q = q.where(ApprovalRow.status == status)
            if business_id:
                q = q.where(ApprovalRow.business_id == business_id)
            rows = list(s.scalars(q.order_by(ApprovalRow.created_at.desc()).limit(200)))
            s.expunge_all()
            return rows

    def goal_approvals(self, goal_id: str) -> list[ApprovalRow]:
        """Every approval of one goal, oldest first."""
        with self.guard(), self.sessions() as s:
            rows = list(s.scalars(select(ApprovalRow).where(ApprovalRow.goal_id == goal_id)
                                  .order_by(ApprovalRow.created_at)))
            s.expunge_all()
            return rows

    def approval_kinds(self, goal_id: str, step_id: str) -> list[str]:
        with self.guard(), self.sessions() as s:
            return list(s.scalars(select(ApprovalRow.kind).where(ApprovalRow.goal_id == goal_id,
                                                                 ApprovalRow.step_id == step_id)))

    def claim_approval(self, approval_id: str, status: str, answer: str | None) -> ApprovalRow:
        """Move a pending approval to its decided status exactly once (a conditional UPDATE); a second
        decision, even a concurrent one, conflicts."""
        with self.guard(), self.sessions.begin() as s:
            res = s.execute(update(ApprovalRow).where(ApprovalRow.id == approval_id, ApprovalRow.status == "pending")
                            .values(status=status, answer=answer, decided_at=db.utcnow()))
            row = s.get(ApprovalRow, approval_id)
            if row is None:
                raise NotFound("approval not found")
            if res.rowcount != 1:
                raise Conflict(f"approval is {row.status}")
            s.expunge(row)
            return row

    def set_approval_result(self, approval_id: str, result: dict[str, Any]) -> None:
        with self.guard(), self.sessions.begin() as s:
            s.get(ApprovalRow, approval_id).result = result

    def cancel_approvals(self, goal_id: str) -> list[str]:
        with self.guard(), self.sessions.begin() as s:
            rows = list(s.scalars(select(ApprovalRow).where(ApprovalRow.goal_id == goal_id,
                                                            ApprovalRow.status == "pending")))
            for r in rows:
                r.status, r.decided_at = "cancelled", db.utcnow()
            return [r.id for r in rows]

    # ---- memory, outbox, reminders ------------------------------------------------------

    def memory_get(self, business_id: str, key: str) -> str | None:
        with self.guard(), self.sessions() as s:
            row = s.get(MemoryRow, (business_id, key))
            return row.value if row else None

    def memory_list(self, business_id: str, limit: int = 20) -> list[dict[str, str]]:
        with self.guard(), self.sessions() as s:
            rows = s.scalars(select(MemoryRow).where(MemoryRow.business_id == business_id)
                             .order_by(MemoryRow.updated_at.desc()).limit(limit))
            return [{"key": r.key, "value": r.value} for r in rows]

    def memory_put(self, business_id: str, key: str, value: str) -> None:
        with self.guard(), self.sessions.begin() as s:
            row = s.get(MemoryRow, (business_id, key))
            if row is None:
                s.add(MemoryRow(business_id=business_id, key=key, value=value))
            else:
                row.value, row.updated_at = value, db.utcnow()

    def outbox_add(self, **fields: Any) -> OutboxRow:
        with self.guard(), self.sessions.begin() as s:
            row = OutboxRow(id=new_id("m"), **fields)
            s.add(row)
        return row

    def outbox_get(self, business_id: str, draft_id: str) -> OutboxRow:
        with self.guard(), self.sessions() as s:
            row = s.get(OutboxRow, draft_id)
            if row is None or row.business_id != business_id:
                raise NotFound("message draft not found")
            s.expunge(row)
            return row

    def outbox_set(self, draft_id: str, **fields: Any) -> None:
        with self.guard(), self.sessions.begin() as s:
            row = s.get(OutboxRow, draft_id)
            for k, v in fields.items():
                setattr(row, k, v)

    def reminder_add(self, business_id: str, goal_id: str | None, text: str, due_date: str) -> ReminderRow:
        with self.guard(), self.sessions.begin() as s:
            row = ReminderRow(id=new_id("r"), business_id=business_id, goal_id=goal_id, text=text, due_date=due_date)
            s.add(row)
        return row

    def reminders(self, business_id: str, status: str = "open") -> list[dict[str, Any]]:
        with self.guard(), self.sessions() as s:
            rows = s.scalars(select(ReminderRow).where(ReminderRow.business_id == business_id,
                                                       ReminderRow.status == status)
                             .order_by(ReminderRow.due_date, ReminderRow.created_at).limit(100))
            return [{"reminder_id": r.id, "text": r.text, "due_date": r.due_date, "status": r.status} for r in rows]

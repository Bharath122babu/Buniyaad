"""v1.01 tables: the office's state next to the runtime's (docs/V1_01_PLAN.md sections 3, 6, 12, 13).

- `v101_task_meta`: per task, what the office and recovery need: the copy of its agent that runs it, its goal
  board, its handoffs and last checkpoint, founder notes and peer messages waiting for its next step, the count of
  malformed tool calls in a row, its last line and tool (for the live view), and its git checkpoint.
- `v101_agent_controls`: per agent, the founder's controls: paused, pinned (to a run), a flag waiting.
- `v101_messages`: messages between agents (only along allowed edges; refused ones are events only).
- `v101_reports`: reports dropped in the founder's inbox (the rendered file itself).
- `v101_route_history`: routed requests and their outcome (L1's past requests, L2's failure rates, learning).
- `v101_usage`: tokens and tool calls per day and agent (`/v1/cost`, the daily budget).
- `v101_deploys`: deploys and their health (the previous good image for a rollback).
- `ff_schema_version`: which migrations ran. Every migration runs after a backup of the database file
  (ff.runtime.backup), so `scripts/db_rollback.sh` can undo it.

Inside a transaction nothing else is read (the shared in-memory connection rule of ff.runtime.store).
"""
from __future__ import annotations

import contextlib
import threading
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Iterator

from sqlalchemy import (JSON, Boolean, Column, DateTime, Integer, LargeBinary, MetaData, String, Table, Text, delete,
                        func, insert, select, update)
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.pool import StaticPool

from ff.agentsys.store import new_id
from ff.kernel._db import iso_z, utcnow

metadata = MetaData()

schema_version = Table(
    "ff_schema_version", metadata,
    Column("component", String(40), primary_key=True),
    Column("version", Integer, nullable=False),
    Column("applied_at", DateTime, nullable=False),
)

task_meta = Table(
    "v101_task_meta", metadata,
    Column("task_id", String(64), primary_key=True),
    Column("run_id", String(64), index=True, nullable=False),
    Column("agent", String(80), nullable=False),
    Column("copy", Integer),
    Column("goal", JSON),
    Column("handoffs", Integer, nullable=False, default=0),
    Column("checkpoint", JSON),
    Column("notes", JSON, nullable=False, default=list),
    Column("malformed", Integer, nullable=False, default=0),
    Column("last_line", Text),
    Column("last_tool", String(80)),
    Column("git_checkpoint", String(80)),
    Column("updated_at", DateTime, nullable=False),
)

controls = Table(
    "v101_agent_controls", metadata,
    Column("agent", String(80), primary_key=True),
    Column("paused", Boolean, nullable=False, default=False),
    Column("pinned_run", String(64)),
    Column("pinned_text", Text),
    Column("flag", JSON),
    Column("updated_at", DateTime, nullable=False),
)

messages = Table(
    "v101_messages", metadata,
    Column("id", String(40), primary_key=True),
    Column("run_id", String(64), index=True, nullable=False),
    Column("task_id", String(64)),
    Column("sender", String(80), nullable=False),
    Column("recipient", String(80), nullable=False),
    Column("kind", String(20), nullable=False),
    Column("summary", String(200), nullable=False),
    Column("body", Text, nullable=False),
    Column("delivered_task", String(64)),
    Column("created_at", DateTime, nullable=False),
)

reports = Table(
    "v101_reports", metadata,
    Column("id", String(40), primary_key=True),
    Column("founder_id", String(40), index=True, nullable=False),
    Column("run_id", String(64)),
    Column("agent", String(80), nullable=False),
    Column("title", String(200), nullable=False),
    Column("format", String(10), nullable=False),
    Column("content", LargeBinary, nullable=False),
    Column("read", Boolean, nullable=False, default=False),
    Column("created_at", DateTime, nullable=False),
)

route_history = Table(
    "v101_route_history", metadata,
    Column("run_id", String(64), primary_key=True),
    Column("text", Text, nullable=False),
    Column("team", String(20), nullable=False),
    Column("agent", String(80), nullable=False),
    Column("tier", String(10), nullable=False),
    Column("outcome", String(10)),           # pass | fail | None while running
    Column("tokens", Integer),
    Column("created_at", DateTime, nullable=False),
)

usage = Table(
    "v101_usage", metadata,
    Column("day", String(10), primary_key=True),
    Column("agent", String(80), primary_key=True),
    Column("tokens", Integer, nullable=False, default=0),
    Column("tool_calls", Integer, nullable=False, default=0),
)

deploys = Table(
    "v101_deploys", metadata,
    Column("id", String(40), primary_key=True),
    Column("run_id", String(64), nullable=False),
    Column("file", String(300), nullable=False),
    Column("images", JSON, nullable=False),     # service -> image id at deploy time
    Column("healthy", Boolean),
    Column("created_at", DateTime, nullable=False),
)

COMPONENT = "runtime_v101"


def _migration_1(c: Connection) -> None:
    for table in (task_meta, controls, messages, reports, route_history, usage, deploys):
        table.create(c, checkfirst=True)


#: (version, what it does, the step). Append only; each runs once, after a backup of the database file.
MIGRATIONS: tuple[tuple[int, str, Callable[[Connection], None]], ...] = (
    (1, "v1.01 office tables", _migration_1),
)
LATEST = MIGRATIONS[-1][0]


def current_version(engine: Engine) -> int:
    with engine.connect() as c:
        schema_version.create(c, checkfirst=True)
        c.commit()
        row = c.execute(select(schema_version.c.version).where(schema_version.c.component == COMPONENT)).first()
    return int(row.version) if row else 0


def migrate(engine: Engine, *, backup: Callable[[str], Any] | None = None) -> list[int]:
    """Run the migrations this database has not had, each after `backup(reason)`; the versions applied."""
    done = current_version(engine)
    applied = []
    for version, what, step in MIGRATIONS:
        if version <= done:
            continue
        if backup is not None:
            backup(f"before-migration-{version}")
        with engine.begin() as c:
            step(c)
            if done == 0 and not applied:
                c.execute(insert(schema_version).values(component=COMPONENT, version=version, applied_at=utcnow()))
            else:
                c.execute(update(schema_version).where(schema_version.c.component == COMPONENT)
                          .values(version=version, applied_at=utcnow()))
        applied.append(version)
    return applied


@dataclass
class TaskMeta:
    task_id: str
    run_id: str
    agent: str
    copy: int | None = None
    goal: dict[str, Any] | None = None
    handoffs: int = 0
    checkpoint: dict[str, Any] | None = None
    notes: list[dict[str, Any]] = field(default_factory=list)
    malformed: int = 0
    last_line: str | None = None
    last_tool: str | None = None
    git_checkpoint: str | None = None


@dataclass
class Control:
    agent: str
    paused: bool = False
    pinned_run: str | None = None
    pinned_text: str | None = None
    flag: dict[str, Any] | None = None


def _meta(r: Any) -> TaskMeta:
    return TaskMeta(r.task_id, r.run_id, r.agent, r.copy, r.goal, r.handoffs or 0, r.checkpoint, list(r.notes or []),
                    r.malformed or 0, r.last_line, r.last_tool, r.git_checkpoint)


def today() -> str:
    return date.today().isoformat()


class OfficeStore:
    def __init__(self, engine: Engine, lock: threading.RLock, *, backup: Callable[[str], Any] | None = None):
        self.engine = engine
        self._lock = lock
        self._shared = isinstance(engine.pool, StaticPool)
        with self._guard():
            migrate(engine, backup=backup)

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

    # ---- task meta ------------------------------------------------------------------------------

    def meta(self, task_id: str) -> TaskMeta | None:
        with self.read() as c:
            r = c.execute(select(task_meta).where(task_meta.c.task_id == task_id)).first()
        return _meta(r) if r is not None else None

    def ensure_meta(self, task_id: str, run_id: str, agent: str) -> TaskMeta:
        m = self.meta(task_id)
        if m is not None:
            return m
        m = TaskMeta(task_id, run_id, agent)
        with self.tx() as c:
            c.execute(insert(task_meta).values(task_id=task_id, run_id=run_id, agent=agent, handoffs=0, notes=[],
                                               malformed=0, updated_at=utcnow()))
        return m

    def save_meta(self, m: TaskMeta) -> None:
        values = dict(copy=m.copy, goal=m.goal, handoffs=m.handoffs, checkpoint=m.checkpoint, notes=m.notes,
                      malformed=m.malformed, last_line=(m.last_line or "")[:500] or None, last_tool=m.last_tool,
                      git_checkpoint=m.git_checkpoint, updated_at=utcnow())
        with self.tx() as c:
            res = c.execute(update(task_meta).where(task_meta.c.task_id == m.task_id).values(**values))
            if res.rowcount == 0:
                c.execute(insert(task_meta).values(task_id=m.task_id, run_id=m.run_id, agent=m.agent, **values))

    def add_note(self, task_id: str, note: dict[str, Any]) -> bool:
        """Queue a note (a founder note or a peer message) for the task's next step; False without meta."""
        with self.tx() as c:
            r = c.execute(select(task_meta.c.notes).where(task_meta.c.task_id == task_id)).first()
            if r is None:
                return False
            c.execute(update(task_meta).where(task_meta.c.task_id == task_id)
                      .values(notes=[*(r.notes or []), note], updated_at=utcnow()))
        return True

    def take_notes(self, task_id: str) -> list[dict[str, Any]]:
        with self.tx() as c:
            r = c.execute(select(task_meta.c.notes).where(task_meta.c.task_id == task_id)).first()
            if r is None or not r.notes:
                return []
            c.execute(update(task_meta).where(task_meta.c.task_id == task_id).values(notes=[], updated_at=utcnow()))
            return list(r.notes)

    def metas(self, task_ids: list[str]) -> dict[str, TaskMeta]:
        if not task_ids:
            return {}
        with self.read() as c:
            return {r.task_id: _meta(r) for r in c.execute(select(task_meta).where(task_meta.c.task_id.in_(task_ids)))}

    # ---- controls -------------------------------------------------------------------------------

    def controls(self) -> dict[str, Control]:
        with self.read() as c:
            return {r.agent: Control(r.agent, bool(r.paused), r.pinned_run, r.pinned_text, r.flag)
                    for r in c.execute(select(controls))}

    def set_control(self, agent: str, **fields: Any) -> Control:
        with self.tx() as c:
            r = c.execute(select(controls).where(controls.c.agent == agent)).first()
            if r is None:
                values = {"paused": False, "pinned_run": None, "pinned_text": None, "flag": None, **fields}
                c.execute(insert(controls).values(agent=agent, updated_at=utcnow(), **values))
            else:
                values = {"paused": bool(r.paused), "pinned_run": r.pinned_run, "pinned_text": r.pinned_text,
                          "flag": r.flag, **fields}
                c.execute(update(controls).where(controls.c.agent == agent).values(updated_at=utcnow(), **fields))
        return Control(agent, bool(values["paused"]), values["pinned_run"], values["pinned_text"], values["flag"])

    # ---- messages and reports -------------------------------------------------------------------

    def add_message(self, run_id: str, task_id: str | None, sender: str, recipient: str, kind: str, summary: str,
                    body: str, delivered_task: str | None) -> str:
        mid = new_id("msg")
        with self.tx() as c:
            c.execute(insert(messages).values(id=mid, run_id=run_id, task_id=task_id, sender=sender,
                                              recipient=recipient, kind=kind, summary=summary[:200], body=body,
                                              delivered_task=delivered_task, created_at=utcnow()))
        return mid

    def run_messages(self, run_id: str) -> list[dict[str, Any]]:
        with self.read() as c:
            rows = c.execute(select(messages).where(messages.c.run_id == run_id).order_by(messages.c.created_at))
            return [{"id": r.id, "from": r.sender, "to": r.recipient, "kind": r.kind, "summary": r.summary,
                     "delivered_task": r.delivered_task, "created_at": iso_z(r.created_at)} for r in rows]

    def add_report(self, founder_id: str, run_id: str | None, agent: str, title: str, fmt: str, content: bytes) -> str:
        rid = new_id("rep")
        with self.tx() as c:
            c.execute(insert(reports).values(id=rid, founder_id=founder_id, run_id=run_id, agent=agent,
                                             title=title[:200], format=fmt, content=content, read=False,
                                             created_at=utcnow()))
        return rid

    def reports_of(self, founder_id: str, limit: int = 100) -> list[dict[str, Any]]:
        with self.read() as c:
            rows = c.execute(select(reports.c.id, reports.c.run_id, reports.c.agent, reports.c.title, reports.c.format,
                                    reports.c.created_at, reports.c.read)
                             .where(reports.c.founder_id == founder_id).order_by(reports.c.created_at.desc())
                             .limit(limit))
            return [{"id": r.id, "run_id": r.run_id, "agent": r.agent, "title": r.title, "format": r.format,
                     "created_at": iso_z(r.created_at), "read": bool(r.read)} for r in rows]

    def report(self, report_id: str) -> dict[str, Any] | None:
        with self.read() as c:
            r = c.execute(select(reports).where(reports.c.id == report_id)).first()
        if r is None:
            return None
        return {"id": r.id, "founder_id": r.founder_id, "agent": r.agent, "run_id": r.run_id, "title": r.title, "format": r.format, "content": r.content}

    def mark_read(self, report_id: str) -> None:
        with self.tx() as c:
            c.execute(update(reports).where(reports.c.id == report_id).values(read=True))

    # ---- routing history ------------------------------------------------------------------------

    def record_route(self, run_id: str, text: str, team: str, agent: str, tier: str) -> None:
        with self.tx() as c:
            c.execute(delete(route_history).where(route_history.c.run_id == run_id))
            c.execute(insert(route_history).values(run_id=run_id, text=text[:2000], team=team, agent=agent, tier=tier,
                                                   outcome=None, tokens=None, created_at=utcnow()))

    def route_outcome(self, run_id: str, outcome: str, tokens: int) -> None:
        with self.tx() as c:
            c.execute(update(route_history).where(route_history.c.run_id == run_id)
                      .values(outcome=outcome, tokens=tokens))

    def route_history(self, limit: int = 2000) -> list[dict[str, Any]]:
        with self.read() as c:
            rows = c.execute(select(route_history).order_by(route_history.c.created_at.desc()).limit(limit))
            return [{"run_id": r.run_id, "text": r.text, "team": r.team, "agent": r.agent, "tier": r.tier,
                     "outcome": r.outcome, "tokens": r.tokens} for r in rows]

    # ---- usage ----------------------------------------------------------------------------------

    def add_usage(self, agent: str, *, tokens: int = 0, tool_calls: int = 0, day: str | None = None) -> None:
        if not tokens and not tool_calls:
            return
        d = day or today()
        with self.tx() as c:
            r = c.execute(select(usage).where(usage.c.day == d, usage.c.agent == agent)).first()
            if r is None:
                c.execute(insert(usage).values(day=d, agent=agent, tokens=tokens, tool_calls=tool_calls))
            else:
                c.execute(update(usage).where(usage.c.day == d, usage.c.agent == agent)
                          .values(tokens=usage.c.tokens + tokens, tool_calls=usage.c.tool_calls + tool_calls))

    def usage_on(self, day: str | None = None) -> list[dict[str, Any]]:
        with self.read() as c:
            rows = c.execute(select(usage).where(usage.c.day == (day or today())).order_by(usage.c.tokens.desc()))
            return [{"agent": r.agent, "tokens": int(r.tokens), "tool_calls": int(r.tool_calls)} for r in rows]

    def tokens_on(self, day: str | None = None) -> int:
        with self.read() as c:
            v = c.execute(select(func.coalesce(func.sum(usage.c.tokens), 0)).where(usage.c.day == (day or today())))
            return int(v.scalar() or 0)

    # ---- deploys --------------------------------------------------------------------------------

    def record_deploy(self, run_id: str, file: str, images: dict[str, str], healthy: bool | None) -> str:
        did = new_id("dep")
        with self.tx() as c:
            c.execute(insert(deploys).values(id=did, run_id=run_id, file=file, images=images, healthy=healthy,
                                             created_at=utcnow()))
        return did

    def set_deploy_health(self, deploy_id: str, healthy: bool) -> None:
        with self.tx() as c:
            c.execute(update(deploys).where(deploys.c.id == deploy_id).values(healthy=healthy))

    def deploys_of(self, file: str) -> list[dict[str, Any]]:
        """Deploys of one Compose file, newest first."""
        with self.read() as c:
            rows = c.execute(select(deploys).where(deploys.c.file == file).order_by(deploys.c.created_at.desc()))
            return [{"id": r.id, "run_id": r.run_id, "images": dict(r.images or {}), "healthy": r.healthy,
                     "created_at": r.created_at} for r in rows]


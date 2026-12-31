"""Kernel tables (SQLAlchemy Core), kept in their own MetaData so they never mix with the v3/v4 ORM tables.

Portable by construction: no dialect-specific types or SQL. Timestamps are naive UTC (as in ff.db).
Every counter that must be gap-free or monotonic (task births, per-run event seq, per-resource fences)
is a row that is incremented inside the same transaction that uses the new value.
"""
from __future__ import annotations

from sqlalchemy import (JSON, BigInteger, Column, DateTime, ForeignKey, Index, Integer, MetaData, String, Table,
                        Text, UniqueConstraint, insert, select)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

metadata = MetaData()

counters = Table(
    "kernel_counters", metadata,
    Column("name", String(40), primary_key=True),
    Column("value", BigInteger, nullable=False),
)

runs = Table(
    "kernel_runs", metadata,
    Column("id", String(64), primary_key=True),
    Column("event_seq", BigInteger, nullable=False),
    Column("meta", JSON, nullable=False),
    Column("created_at", DateTime, nullable=False),
)

tasks = Table(
    "kernel_tasks", metadata,
    Column("id", String(40), primary_key=True),
    Column("run_id", ForeignKey("kernel_runs.id"), nullable=False, index=True),
    Column("parent_id", ForeignKey("kernel_tasks.id"), index=True),
    Column("path", JSON, nullable=False),          # ancestor task ids, root first
    Column("agents", JSON, nullable=False),        # ancestor agents, root first
    Column("depth", Integer, nullable=False),
    Column("agent", String(80), nullable=False),
    Column("brief", Text, nullable=False),
    Column("state", String(16), nullable=False),
    Column("state_reason", Text),
    Column("result", JSON),
    Column("birth", BigInteger, nullable=False, unique=True),   # wait-die timestamp: lower is older
    Column("child_count", Integer, nullable=False),
    Column("lim_tokens", BigInteger, nullable=False),
    Column("lim_cost_micros", BigInteger, nullable=False),
    Column("lim_wall_ms", BigInteger, nullable=False),
    Column("lim_tool_calls", BigInteger, nullable=False),
    Column("used_tokens", BigInteger, nullable=False),
    Column("used_cost_micros", BigInteger, nullable=False),
    Column("used_wall_ms", BigInteger, nullable=False),
    Column("used_tool_calls", BigInteger, nullable=False),
    Column("created_at", DateTime, nullable=False),
    Column("updated_at", DateTime, nullable=False),
    Column("finished_at", DateTime),
)

events = Table(
    "kernel_events", metadata,
    Column("id", BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True),
    Column("run_id", ForeignKey("kernel_runs.id"), nullable=False),
    Column("seq", BigInteger, nullable=False),
    Column("at", DateTime, nullable=False),
    Column("kind", String(40), nullable=False),
    Column("task_id", String(40)),
    Column("agent", String(80)),
    Column("cause_seq", BigInteger),
    Column("data", JSON, nullable=False),
    UniqueConstraint("run_id", "seq", name="uq_kernel_events_run_seq"),
)

resources = Table(
    "kernel_resources", metadata,
    Column("id", String(300), primary_key=True),
    Column("kind", String(30), nullable=False),
    Column("rank", Integer, nullable=False),
    Column("fence", BigInteger, nullable=False),    # last fencing token issued; only ever grows
    Column("created_at", DateTime, nullable=False),
)

leases = Table(
    "kernel_leases", metadata,
    Column("resource_id", ForeignKey("kernel_resources.id"), primary_key=True),
    Column("task_id", ForeignKey("kernel_tasks.id"), nullable=False, index=True),
    Column("fence", BigInteger, nullable=False),
    Column("acquired_at", DateTime, nullable=False),
    Column("renewed_at", DateTime, nullable=False),
    Column("expires_at", DateTime, nullable=False),
)

lease_waits = Table(
    "kernel_lease_waits", metadata,
    Column("id", BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True),
    Column("task_id", ForeignKey("kernel_tasks.id"), nullable=False),
    Column("resource_id", ForeignKey("kernel_resources.id"), nullable=False),
    Column("holder_task_id", String(40), nullable=False),
    Column("started_at", DateTime, nullable=False),
    Column("deadline_at", DateTime, nullable=False),
    Column("ended_at", DateTime),
    # granted | died | timeout | aborted | abandoned | canceled; NULL while the wait is open
    Column("outcome", String(12)),
    Column("detail", JSON),
    Index("ix_kernel_lease_waits_open", "ended_at", "task_id"),
)

messages = Table(
    "kernel_messages", metadata,
    Column("id", BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True),
    Column("run_id", ForeignKey("kernel_runs.id"), nullable=False),
    Column("sender", String(80), nullable=False),
    Column("recipient", String(80), nullable=False),
    Column("kind", String(40), nullable=False),
    Column("body", JSON),
    Column("body_ref", String(300)),
    Column("status", String(8), nullable=False),     # queued | acked | dead
    Column("deliveries", Integer, nullable=False),
    Column("visible_after", DateTime, nullable=False),
    Column("sent_at", DateTime, nullable=False),
    Column("delivered_at", DateTime),
    Column("acked_at", DateTime),
    Index("ix_kernel_messages_box", "run_id", "recipient", "status", "id"),
)

board = Table(
    "kernel_board", metadata,
    Column("run_id", ForeignKey("kernel_runs.id"), primary_key=True),
    Column("key", String(200), primary_key=True),
    Column("version", BigInteger, nullable=False),
    Column("value", JSON),
    Column("task_id", String(40)),
    Column("agent", String(80)),
    Column("updated_at", DateTime, nullable=False),
)

board_history = Table(
    "kernel_board_history", metadata,
    Column("run_id", String(64), primary_key=True),
    Column("key", String(200), primary_key=True),
    Column("version", BigInteger, primary_key=True),
    Column("value", JSON),
    Column("task_id", String(40)),
    Column("agent", String(80)),
    Column("written_at", DateTime, nullable=False),
)

outbox = Table(
    "kernel_outbox", metadata,
    Column("idem_key", String(200), primary_key=True),
    Column("run_id", ForeignKey("kernel_runs.id"), nullable=False, index=True),
    Column("task_id", String(40)),
    Column("tool", String(80), nullable=False),
    Column("args", JSON, nullable=False),
    Column("status", String(10), nullable=False),    # staged | claimed | done | failed | unknown
    Column("executor", String(80)),
    Column("attempts", Integer, nullable=False),
    Column("result", JSON),
    Column("error", Text),
    Column("resolved_by", String(80)),
    Column("created_at", DateTime, nullable=False),
    Column("claimed_at", DateTime),
    Column("finished_at", DateTime),
    Index("ix_kernel_outbox_status", "status", "created_at"),
)

undo = Table(
    "kernel_undo", metadata,
    Column("id", BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True),
    Column("run_id", ForeignKey("kernel_runs.id"), nullable=False),
    Column("task_id", String(40), nullable=False),
    Column("seq", BigInteger, nullable=False),
    Column("action", JSON, nullable=False),
    Column("status", String(12), nullable=False),    # pending | compensated
    Column("recorded_at", DateTime, nullable=False),
    Column("compensated_at", DateTime),
    UniqueConstraint("run_id", "task_id", "seq", name="uq_kernel_undo_step"),
)


COUNTERS = ("task_birth",)


def create_kernel_tables(engine: Engine) -> None:
    """Create every kernel table that does not exist yet and seed the global counters at 0.
    Idempotent and safe to race: it never alters, drops or resets anything that exists."""
    metadata.create_all(engine, checkfirst=True)
    for name in COUNTERS:
        with engine.connect() as c:
            if c.execute(select(counters.c.name).where(counters.c.name == name)).first() is not None:
                continue
        try:
            with engine.begin() as c:
                c.execute(insert(counters).values(name=name, value=0))
        except IntegrityError:   # another process seeded it in between
            pass

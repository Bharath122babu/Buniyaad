"""The run's append-only event log.

Invariants:
- A run exists only after `open_run`; its row holds the event counter.
- `seq` is per run, starts at 1 and has no gaps: the counter is incremented and the event inserted in one
  transaction, so a rolled-back append takes its number back with it. Concurrent appends serialise on the
  run row (the SQLite write lock, or the Postgres row lock taken by the UPDATE).
- Events are never updated or deleted.
- `cause_seq`, when given, names an earlier event of the same run (1 <= cause_seq < seq).
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import insert, select, update
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from . import schema as t
from ._db import Database, check_json, iso_z, new_id
from .errors import InvalidArgument, UnknownRun
from .laws import Laws

MAX_READ = 1000


@dataclass(frozen=True)
class Event:
    run_id: str
    seq: int
    at: datetime
    kind: str
    task_id: str | None
    agent: str | None
    cause_seq: int | None
    data: dict[str, Any]

    def to_json(self) -> dict[str, Any]:
        """The wire form: `at` is UTC ISO 8601 with a Z."""
        return {"run_id": self.run_id, "seq": self.seq, "at": iso_z(self.at), "kind": self.kind,
                "task_id": self.task_id, "agent": self.agent, "cause_seq": self.cause_seq, "data": self.data}


def _event(row: Any) -> Event:
    return Event(row.run_id, row.seq, row.at, row.kind, row.task_id, row.agent, row.cause_seq, row.data or {})


class EventLog:
    def __init__(self, db: Database, laws: Laws):
        self.db, self.laws = db, laws

    @staticmethod
    def topic(run_id: str) -> str:
        return f"events:{run_id}"

    def open_run(self, run_id: str | None = None, meta: dict[str, Any] | None = None) -> str:
        """Create the run row if it is missing and return the run id. Idempotent: opening an existing run
        changes nothing (its meta is kept)."""
        run_id = run_id or new_id("run")
        if not run_id or len(run_id) > 64:
            raise InvalidArgument("run id must be 1-64 characters")
        meta = meta or {}
        check_json(meta, self.laws.event_data_max_bytes, "run meta")
        with self.db.read() as c:
            if c.execute(select(t.runs.c.id).where(t.runs.c.id == run_id)).first():
                return run_id
        try:
            with self.db.tx() as c:
                c.execute(insert(t.runs).values(id=run_id, event_seq=0, meta=meta, created_at=self.db.now()))
        except IntegrityError:   # another thread or process opened it first
            pass
        return run_id

    def run_exists(self, run_id: str) -> bool:
        with self.db.read() as c:
            return c.execute(select(t.runs.c.id).where(t.runs.c.id == run_id)).first() is not None

    def append(self, run_id: str, kind: str, *, task_id: str | None = None, agent: str | None = None,
               cause_seq: int | None = None, data: dict[str, Any] | None = None,
               conn: Connection | None = None) -> Event:
        """Append one event and return it with its seq. Invariant: seqs of a run are 1, 2, 3, ... with no
        gap and no duplicate, whatever the concurrency; with `conn` the event commits with the caller."""
        if not kind or len(kind) > 40:
            raise InvalidArgument("event kind must be 1-40 characters")
        data = {} if data is None else data
        if not isinstance(data, dict):
            raise InvalidArgument("event data must be a JSON object")
        check_json(data, self.laws.event_data_max_bytes, f"event {kind} data")
        at = self.db.now()
        with self.db.tx(conn) as c:
            # Every check comes before the first write, so a refusal inside the caller's transaction leaves
            # nothing behind (no counter bump without its event). The counter only grows, so a cause that is
            # at most the current seq is still earlier than the seq allocated below.
            current = c.execute(select(t.runs.c.event_seq).where(t.runs.c.id == run_id)).scalar()
            if current is None:
                raise UnknownRun(f"run {run_id} was never opened")
            if cause_seq is not None and not (1 <= cause_seq <= current):
                raise InvalidArgument(f"cause_seq {cause_seq} is not an earlier event of run {run_id} (now {current})")
            c.execute(update(t.runs).where(t.runs.c.id == run_id).values(event_seq=t.runs.c.event_seq + 1))
            seq = int(c.execute(select(t.runs.c.event_seq).where(t.runs.c.id == run_id)).scalar_one())
            c.execute(insert(t.events).values(run_id=run_id, seq=seq, at=at, kind=kind, task_id=task_id,
                                              agent=agent, cause_seq=cause_seq, data=data))
        if conn is None:
            self.db.notifier.notify(self.topic(run_id))
        return Event(run_id, seq, at, kind, task_id, agent, cause_seq, data)

    def read(self, run_id: str, after: int = 0, limit: int = 500) -> list[Event]:
        """Events of the run with seq > `after`, oldest first, at most `limit` (capped at 1000)."""
        limit = max(1, min(int(limit), MAX_READ))
        with self.db.read() as c:
            rows = c.execute(select(t.events).where(t.events.c.run_id == run_id, t.events.c.seq > after)
                             .order_by(t.events.c.seq).limit(limit))
            return [_event(r) for r in rows]

    def last_seq(self, run_id: str) -> int:
        """The newest seq of the run (0 when it has no events). Raises UnknownRun for a run never opened."""
        with self.db.read() as c:
            seq = c.execute(select(t.runs.c.event_seq).where(t.runs.c.id == run_id)).scalar()
        if seq is None:
            raise UnknownRun(f"run {run_id} was never opened")
        return int(seq)

    def wait(self, run_id: str, after: int, timeout: float, limit: int = 500) -> list[Event]:
        """Events after `after`, waiting up to `timeout` seconds for the first one (for live streams).
        Returns [] on timeout. Woken at once by appends in this process; other writers are seen within
        the law's poll bound."""
        deadline = time.monotonic() + max(0.0, timeout)
        topic = self.topic(run_id)
        while True:
            gen = self.db.notifier.generation(topic)
            found = self.read(run_id, after, limit)
            left = deadline - time.monotonic()
            if found or left <= 0:
                return found
            self.db.notifier.wait(topic, gen, min(left, self.laws.poll_max_seconds))

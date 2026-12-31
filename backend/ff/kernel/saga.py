"""Sagas: steps that can be undone record how, so a failed plan is rolled back in reverse order.

Invariants:
- One undo record per (run, task, seq); `seq` is the event seq of the step it undoes, so it orders the
  run's steps totally and `compensations` returns pending records newest step first.
- A record goes pending -> compensated exactly once (a conditional UPDATE); compensating it twice raises.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import insert, select, update
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from . import schema as t
from ._db import Database, check_json
from .errors import AlreadyRecorded, InvalidArgument, NotFound, UnknownRun
from .laws import Laws


@dataclass(frozen=True)
class UndoRecord:
    id: int
    run_id: str
    task_id: str
    seq: int
    action: dict[str, Any]
    status: str
    recorded_at: datetime
    compensated_at: datetime | None


def _record(r: Any) -> UndoRecord:
    return UndoRecord(r.id, r.run_id, r.task_id, int(r.seq), r.action, r.status, r.recorded_at, r.compensated_at)


class Saga:
    def __init__(self, db: Database, laws: Laws):
        self.db, self.laws = db, laws

    def record_undo(self, run_id: str, task_id: str, seq: int, action: dict[str, Any], *,
                    conn: Connection | None = None) -> int:
        """Record how to undo the step `seq` of `task_id` (best in the step's own transaction, via `conn`);
        return the record id. Recording the same step twice raises AlreadyRecorded and writes nothing."""
        if not isinstance(action, dict) or not action:
            raise InvalidArgument("an undo action must be a non-empty JSON object")
        if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
            raise InvalidArgument("seq must be an event seq (int >= 1)")
        check_json(action, self.laws.event_data_max_bytes, "undo action")
        with self.db.tx(conn) as c:
            if c.execute(select(t.runs.c.id).where(t.runs.c.id == run_id)).first() is None:
                raise UnknownRun(f"run {run_id} was never opened")
            try:
                with c.begin_nested():
                    res = c.execute(insert(t.undo).values(run_id=run_id, task_id=task_id, seq=seq, action=action,
                                                          status="pending", recorded_at=self.db.now()))
            except IntegrityError:
                raise AlreadyRecorded(f"an undo is already recorded for {run_id}:{task_id}:{seq}") from None
            return int(res.inserted_primary_key[0])

    def compensations(self, run_id: str, task_id: str | None = None) -> list[UndoRecord]:
        """Pending undo records of the run (or of one task), in the order to run them: newest step first."""
        with self.db.read() as c:
            q = select(t.undo).where(t.undo.c.run_id == run_id, t.undo.c.status == "pending")
            if task_id is not None:
                q = q.where(t.undo.c.task_id == task_id)
            return [_record(r) for r in c.execute(q.order_by(t.undo.c.seq.desc(), t.undo.c.id.desc()))]

    def mark_compensated(self, undo_id: int, *, conn: Connection | None = None) -> UndoRecord:
        """Mark one record carried out. Invariant: only a pending record can be marked (AlreadyRecorded
        otherwise), so a compensation is never counted twice."""
        with self.db.tx(conn) as c:
            row = c.execute(select(t.undo).where(t.undo.c.id == undo_id).with_for_update()).first()
            if row is None:
                raise NotFound(f"undo record {undo_id} not found")
            if row.status != "pending":
                raise AlreadyRecorded(f"undo record {undo_id} is already {row.status}")
            c.execute(update(t.undo).where(t.undo.c.id == undo_id, t.undo.c.status == "pending")
                      .values(status="compensated", compensated_at=self.db.now()))
            return _record(c.execute(select(t.undo).where(t.undo.c.id == undo_id)).one())

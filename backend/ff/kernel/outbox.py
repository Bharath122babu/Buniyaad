"""Durable outside effects: the transactional outbox.

A step whose tool reaches outside our database (a message, a browser action, a command) stages an outbox
row with the idempotency key `run:task:seq` in the same transaction that records the step, then a
dispatcher claims the row, runs the effect and records the result.

Invariants:
- `idem_key` is unique: staging the same key again with the same tool and arguments returns the existing
  row (created=False) and never makes a second one; with other arguments it is an IdempotencyConflict.
- Status moves only forward: staged -> claimed -> done | failed, or claimed -> unknown -> done | failed.
  A row is claimed by exactly one executor (row locks with SKIP LOCKED on Postgres; the write lock on SQLite).
- Nothing is ever run twice by the kernel: `recover()` turns rows claimed by an executor that is gone into
  `unknown` (the effect may or may not have happened) and they are never claimed again; a person decides
  with `resolve_unknown`.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Collection

from sqlalchemy import insert, select, update
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from . import schema as t
from ._db import Database, canonical, check_json
from .errors import IdempotencyConflict, InvalidArgument, NotFound, OutboxStateError, UnknownRun
from .events import EventLog
from .laws import Laws


def idem_key(run_id: str, task_id: str, seq: int) -> str:
    """The idempotency key of a step: `run:task:seq`, seq being the event that started the step."""
    return f"{run_id}:{task_id}:{seq}"


@dataclass(frozen=True)
class OutboxItem:
    idem_key: str
    run_id: str
    task_id: str | None
    tool: str
    args: dict[str, Any]
    status: str
    executor: str | None
    attempts: int
    result: Any
    error: str | None
    resolved_by: str | None
    created_at: datetime
    claimed_at: datetime | None
    finished_at: datetime | None


def _item(r: Any) -> OutboxItem:
    return OutboxItem(r.idem_key, r.run_id, r.task_id, r.tool, r.args, r.status, r.executor, r.attempts, r.result,
                      r.error, r.resolved_by, r.created_at, r.claimed_at, r.finished_at)


class Outbox:
    def __init__(self, db: Database, laws: Laws, events: EventLog):
        self.db, self.laws, self.events = db, laws, events

    def stage(self, key: str, tool: str, args: dict[str, Any], *, run_id: str, task_id: str | None = None,
              conn: Connection | None = None) -> tuple[OutboxItem, bool]:
        """Stage an effect (in the caller's transaction when `conn` is given); return (row, created).
        Invariant: one row per key, whatever the concurrency; the same key with other content raises
        IdempotencyConflict and writes nothing."""
        if not key or len(key) > 200:
            raise InvalidArgument("idempotency key must be 1-200 characters")
        if not tool or len(tool) > 80:
            raise InvalidArgument("tool name must be 1-80 characters")
        if not isinstance(args, dict):
            raise InvalidArgument("outbox args must be a JSON object")
        check_json(args, self.laws.event_data_max_bytes, f"outbox args of {tool}")
        with self.db.tx(conn) as c:
            existing = self._get(c, key)
            if existing is None:
                if c.execute(select(t.runs.c.id).where(t.runs.c.id == run_id)).first() is None:
                    raise UnknownRun(f"run {run_id} was never opened")
                try:
                    with c.begin_nested():
                        c.execute(insert(t.outbox).values(idem_key=key, run_id=run_id, task_id=task_id, tool=tool,
                                                          args=args, status="staged", attempts=0,
                                                          created_at=self.db.now()))
                    return _item(self._get(c, key)), True
                except IntegrityError:   # staged concurrently on Postgres: compare with the winner
                    existing = self._get(c, key)
            if existing.tool != tool or canonical(existing.args) != canonical(args):
                raise IdempotencyConflict(key, {"tool": existing.tool, "args": existing.args})
            return _item(existing), False

    def claim(self, executor: str, n: int = 1) -> list[OutboxItem]:
        """Claim up to `n` staged rows, oldest first, for `executor`. Invariant: no row is ever claimed by two
        executors; concurrent dispatchers on Postgres skip each other's locked rows instead of waiting."""
        if not executor or len(executor) > 80:
            raise InvalidArgument("executor id must be 1-80 characters")
        with self.db.tx() as c:
            keys = list(c.execute(select(t.outbox.c.idem_key).where(t.outbox.c.status == "staged")
                                  .order_by(t.outbox.c.created_at, t.outbox.c.idem_key).limit(max(1, n))
                                  .with_for_update(skip_locked=True)).scalars())
            if not keys:
                return []
            c.execute(update(t.outbox).where(t.outbox.c.idem_key.in_(keys), t.outbox.c.status == "staged")
                      .values(status="claimed", executor=executor, claimed_at=self.db.now(),
                              attempts=t.outbox.c.attempts + 1))
            rows = c.execute(select(t.outbox).where(t.outbox.c.idem_key.in_(keys), t.outbox.c.executor == executor,
                                                    t.outbox.c.status == "claimed")
                             .order_by(t.outbox.c.created_at, t.outbox.c.idem_key))
            return [_item(r) for r in rows]

    def mark_done(self, key: str, executor: str, result: Any = None) -> OutboxItem:
        """Record that `executor` carried out its claimed row. Raises OutboxStateError if the row is not
        claimed by that executor (for example recover() already marked it unknown)."""
        return self._finish(key, executor, "done", result=result, error=None)

    def mark_failed(self, key: str, executor: str, error: str) -> OutboxItem:
        """Record that the effect failed (terminal; a retry is a new step with a new key)."""
        return self._finish(key, executor, "failed", result=None, error=error)

    def _finish(self, key: str, executor: str, status: str, *, result: Any, error: str | None) -> OutboxItem:
        if result is not None:
            check_json(result, self.laws.event_data_max_bytes, "outbox result")
        with self.db.tx() as c:
            res = c.execute(update(t.outbox).where(t.outbox.c.idem_key == key, t.outbox.c.status == "claimed",
                                                   t.outbox.c.executor == executor)
                            .values(status=status, result=result, error=error, finished_at=self.db.now()))
            row = self._get(c, key)
        if row is None:
            raise NotFound(f"outbox row {key} not found")
        if res.rowcount != 1:
            raise OutboxStateError(f"outbox row {key} is {row.status} (executor {row.executor}), "
                                   f"not claimed by {executor}")
        return _item(row)

    def recover(self, alive: Collection[str] = ()) -> list[OutboxItem]:
        """After a restart: every row claimed by an executor not in `alive` becomes unknown (never re-run
        automatically) and gets an `outbox_unknown` event. Returns those rows."""
        alive = list(alive)
        with self.db.tx() as c:
            q = select(t.outbox).where(t.outbox.c.status == "claimed")
            if alive:
                q = q.where(t.outbox.c.executor.not_in(alive))
            rows = list(c.execute(q.order_by(t.outbox.c.created_at, t.outbox.c.idem_key).with_for_update()))
            for r in rows:
                c.execute(update(t.outbox).where(t.outbox.c.idem_key == r.idem_key, t.outbox.c.status == "claimed")
                          .values(status="unknown"))
                self.events.append(r.run_id, "outbox_unknown", task_id=r.task_id, conn=c,
                                   data={"idem_key": r.idem_key, "tool": r.tool, "executor": r.executor})
            keys = [r.idem_key for r in rows]
            out = [_item(r) for r in c.execute(select(t.outbox).where(t.outbox.c.idem_key.in_(keys))
                                               .order_by(t.outbox.c.created_at, t.outbox.c.idem_key))] if keys else []
        return out

    def list_unknown(self, run_id: str | None = None) -> list[OutboxItem]:
        """Rows whose effect is unknown, oldest first (to show to a person)."""
        with self.db.read() as c:
            q = select(t.outbox).where(t.outbox.c.status == "unknown")
            if run_id is not None:
                q = q.where(t.outbox.c.run_id == run_id)
            return [_item(r) for r in c.execute(q.order_by(t.outbox.c.created_at, t.outbox.c.idem_key))]

    def resolve_unknown(self, key: str, outcome: str, *, by: str, result: Any = None,
                        error: str | None = None) -> OutboxItem:
        """A person's verdict on an unknown row: `outcome` done or failed. Only an unknown row can be
        resolved (OutboxStateError otherwise), and the verdict is an event."""
        if outcome not in ("done", "failed"):
            raise InvalidArgument("outcome must be done or failed")
        if result is not None:
            check_json(result, self.laws.event_data_max_bytes, "outbox result")
        with self.db.tx() as c:
            res = c.execute(update(t.outbox).where(t.outbox.c.idem_key == key, t.outbox.c.status == "unknown")
                            .values(status=outcome, result=result, error=error, resolved_by=by,
                                    finished_at=self.db.now()))
            row = self._get(c, key)
            if row is None:
                raise NotFound(f"outbox row {key} not found")
            if res.rowcount != 1:
                raise OutboxStateError(f"outbox row {key} is {row.status}, not unknown")
            self.events.append(row.run_id, "outbox_resolved", task_id=row.task_id, conn=c,
                               data={"idem_key": key, "outcome": outcome, "by": by})
        return _item(row)

    def get(self, key: str) -> OutboxItem:
        with self.db.read() as c:
            row = self._get(c, key)
        if row is None:
            raise NotFound(f"outbox row {key} not found")
        return _item(row)

    @staticmethod
    def _get(c: Connection, key: str) -> Any:
        return c.execute(select(t.outbox).where(t.outbox.c.idem_key == key)).first()

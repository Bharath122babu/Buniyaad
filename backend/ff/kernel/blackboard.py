"""The run's blackboard: versioned keys with optimistic concurrency and full history.

Invariants:
- A key's version starts at 0 (absent) and goes up by exactly 1 per successful write.
- `write` succeeds only when the caller names the current version (0 to create); otherwise StaleWrite is
  raised and nothing changes, so a writer that read an old value must re-read before writing.
- Every successful write is also kept in the history, so a reference `bb:<key>@<version>` (what mailbox
  messages carry instead of long text) always resolves to the value that version had.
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
from .errors import InvalidArgument, NotFound, StaleWrite, UnknownRun
from .laws import Laws

REF_PREFIX = "bb:"


@dataclass(frozen=True)
class Entry:
    run_id: str
    key: str
    version: int
    value: Any
    task_id: str | None
    agent: str | None
    at: datetime


def ref(key: str, version: int) -> str:
    """The reference to one version of a key, for messages and events."""
    return f"{REF_PREFIX}{key}@{version}"


def parse_ref(reference: str) -> tuple[str, int]:
    """(key, version) of a reference made by `ref`; raises InvalidArgument for anything else."""
    if not reference.startswith(REF_PREFIX) or "@" not in reference:
        raise InvalidArgument(f"not a blackboard reference: {reference!r}")
    key, _, version = reference[len(REF_PREFIX):].rpartition("@")
    if not key or not version.isdigit() or int(version) < 1:
        raise InvalidArgument(f"not a blackboard reference: {reference!r}")
    return key, int(version)


class Blackboard:
    def __init__(self, db: Database, laws: Laws):
        self.db, self.laws = db, laws

    def read(self, run_id: str, key: str) -> tuple[Any, int]:
        """(value, version) of the key now; (None, 0) when it was never written."""
        with self.db.read() as c:
            r = c.execute(select(t.board.c.value, t.board.c.version)
                          .where(t.board.c.run_id == run_id, t.board.c.key == key)).first()
        return (None, 0) if r is None else (r.value, int(r.version))

    def write(self, run_id: str, key: str, value: Any, expected_version: int, *, task_id: str | None = None,
              agent: str | None = None, conn: Connection | None = None) -> int:
        """Write `value` if the key is still at `expected_version` and return the new version.
        Invariant: on StaleWrite nothing was written (not even inside the caller's transaction)."""
        if not key or len(key) > 200:
            raise InvalidArgument("blackboard key must be 1-200 characters")
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0:
            raise InvalidArgument("expected_version must be an int >= 0")
        check_json(value, self.laws.board_value_max_bytes, f"blackboard value {key!r}")
        now = self.db.now()
        new = expected_version + 1
        with self.db.tx(conn) as c:
            if c.execute(select(t.runs.c.id).where(t.runs.c.id == run_id)).first() is None:
                raise UnknownRun(f"run {run_id} was never opened")
            current = c.execute(select(t.board.c.version).where(t.board.c.run_id == run_id, t.board.c.key == key)
                                .with_for_update()).scalar()
            actual = 0 if current is None else int(current)
            if actual != expected_version:
                raise StaleWrite(key, expected_version, actual)
            if current is None:
                try:
                    with c.begin_nested():   # a concurrent creator on Postgres fails only this savepoint
                        c.execute(insert(t.board).values(run_id=run_id, key=key, version=new, value=value,
                                                         task_id=task_id, agent=agent, updated_at=now))
                except IntegrityError:
                    raise StaleWrite(key, expected_version, self._version(c, run_id, key)) from None
            else:
                res = c.execute(update(t.board).where(t.board.c.run_id == run_id, t.board.c.key == key,
                                                      t.board.c.version == expected_version)
                                .values(version=new, value=value, task_id=task_id, agent=agent, updated_at=now))
                if res.rowcount != 1:   # cannot happen under the row lock; the condition is the invariant itself
                    raise StaleWrite(key, expected_version, self._version(c, run_id, key))
            c.execute(insert(t.board_history).values(run_id=run_id, key=key, version=new, value=value,
                                                     task_id=task_id, agent=agent, written_at=now))
        return new

    def history(self, run_id: str, key: str) -> list[Entry]:
        """Every version of the key, oldest first."""
        with self.db.read() as c:
            rows = c.execute(select(t.board_history).where(t.board_history.c.run_id == run_id,
                                                           t.board_history.c.key == key)
                             .order_by(t.board_history.c.version))
            return [Entry(r.run_id, r.key, int(r.version), r.value, r.task_id, r.agent, r.written_at) for r in rows]

    def keys(self, run_id: str, prefix: str = "") -> list[tuple[str, int]]:
        """(key, version) of every key of the run that starts with `prefix`, sorted by key."""
        with self.db.read() as c:
            q = select(t.board.c.key, t.board.c.version).where(t.board.c.run_id == run_id)
            if prefix:
                q = q.where(t.board.c.key.startswith(prefix, autoescape=True))
            return [(r.key, int(r.version)) for r in c.execute(q.order_by(t.board.c.key))]

    def resolve(self, run_id: str, reference: str) -> Any:
        """The value a reference names (that exact version); NotFound if it was never written."""
        key, version = parse_ref(reference)
        with self.db.read() as c:
            r = c.execute(select(t.board_history.c.value).where(
                t.board_history.c.run_id == run_id, t.board_history.c.key == key,
                t.board_history.c.version == version)).first()
        if r is None:
            raise NotFound(f"{reference} is not on the blackboard of run {run_id}")
        return r.value

    @staticmethod
    def _version(c: Connection, run_id: str, key: str) -> int:
        v = c.execute(select(t.board.c.version).where(t.board.c.run_id == run_id, t.board.c.key == key)).scalar()
        return 0 if v is None else int(v)

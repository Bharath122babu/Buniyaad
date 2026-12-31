"""Shared plumbing of the kernel modules: transactions, the clock, JSON checks and in-process wake-ups.

Transactions. Every write is one short transaction. On file SQLite the engine must come from
`ff.db.make_engine` (WAL, busy_timeout and BEGIN IMMEDIATE on every transaction), so a read-then-write
transaction can never fail half-way because another thread wrote in between; `Database` checks the
pragmas and refuses an engine without them. On Postgres the code takes row locks (`FOR UPDATE`,
`SKIP LOCKED`), which SQLAlchemy leaves out on SQLite, where the write lock already serialises writers.
With one shared in-memory connection (StaticPool) all kernel transactions are serialised by one lock per
engine; pass the lock other stores on the same engine use (for example `ff.agentsys.store.engine_lock`),
so their transactions and the kernel's never interleave on the one connection.

Callers may pass their own `conn` to most writes so several kernel writes (an event and an outbox row)
commit together. Such a write runs inside the caller's transaction and commits with it; in-process
wake-ups for it are sent by the caller (or waiters find it on their next poll, which is bounded).
"""
from __future__ import annotations

import contextlib
import json
import secrets
import threading
import weakref
from datetime import datetime, timezone
from typing import Any, Callable, Iterator

from sqlalchemy.engine import Connection, Engine
from sqlalchemy.pool import StaticPool

from .errors import KernelConfigError, PayloadTooLarge

Clock = Callable[[], datetime]


def utcnow() -> datetime:
    """Naive UTC now, the form every kernel timestamp is stored in."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def iso_z(at: datetime | None) -> str | None:
    """A stored naive-UTC timestamp as ISO 8601 with a trailing Z."""
    return None if at is None else at.isoformat(timespec="microseconds") + "Z"


def new_id(prefix: str) -> str:
    """A random id with a readable prefix (64 bits of entropy)."""
    return f"{prefix}_{secrets.token_hex(8)}"


def check_json(value: Any, limit: int, what: str) -> int:
    """Raise PayloadTooLarge unless `value` is JSON-serialisable (strictly: no NaN) within `limit` bytes;
    return its encoded size."""
    try:
        size = len(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode())
    except (TypeError, ValueError) as e:
        raise PayloadTooLarge(f"{what} is not JSON: {e}") from None
    if size > limit:
        raise PayloadTooLarge(f"{what} is {size} bytes, over the {limit}-byte law")
    return size


def canonical(value: Any) -> str:
    """Stable JSON text for equality checks (sorted keys, no whitespace); non-JSON values use repr."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=repr)


class Notifier:
    """In-process wake-ups by topic, with generations so a notify between a poll and a wait is never lost.

    Usage: `g = n.generation(t)`; look in the database; if nothing, `n.wait(t, g, timeout)`. Waiters always
    re-check the database after waking, so a notification is only ever a hint and polling stays correct
    across processes."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._gen: dict[str, int] = {}

    def generation(self, topic: str) -> int:
        with self._cond:
            return self._gen.get(topic, 0)

    def notify(self, *topics: str) -> None:
        with self._cond:
            for topic in topics:
                self._gen[topic] = self._gen.get(topic, 0) + 1
            self._cond.notify_all()

    def wait(self, topic: str, since: int, timeout: float) -> bool:
        """Block until `topic` moves past generation `since` or `timeout` seconds pass; True if it moved."""
        with self._cond:
            return self._cond.wait_for(lambda: self._gen.get(topic, 0) != since, max(0.0, timeout))


_PER_ENGINE: "weakref.WeakKeyDictionary[Engine, tuple[threading.RLock, Notifier]]" = weakref.WeakKeyDictionary()
_PER_ENGINE_GUARD = threading.Lock()


def _engine_shared(engine: Engine) -> tuple[threading.RLock, Notifier]:
    with _PER_ENGINE_GUARD:
        if engine not in _PER_ENGINE:
            _PER_ENGINE[engine] = (threading.RLock(), Notifier())
        return _PER_ENGINE[engine]


class Database:
    """One engine, the clock, the shared-connection guard and the engine's notifier.

    Invariant: `tx()` without a connection is exactly one committed-or-rolled-back transaction."""

    def __init__(self, engine: Engine, *, clock: Clock | None = None, lock: threading.RLock | None = None):
        self.engine = engine
        self.clock: Clock = clock or utcnow
        self.dialect = engine.dialect.name
        self.shared_connection = isinstance(engine.pool, StaticPool)
        engine_lock, self.notifier = _engine_shared(engine)
        self._lock = lock or engine_lock
        self._check_engine()

    def _check_engine(self) -> None:
        if self.dialect != "sqlite" or self.shared_connection:
            return
        with self.engine.connect() as c:
            mode = str(c.exec_driver_sql("PRAGMA journal_mode").scalar()).lower()
            busy = int(c.exec_driver_sql("PRAGMA busy_timeout").scalar() or 0)
            began = c.connection.dbapi_connection.in_transaction  # BEGIN IMMEDIATE was issued on begin
        if mode != "wal" or busy <= 0 or not began:
            raise KernelConfigError("file SQLite engines for the kernel must come from ff.db.make_engine "
                                    f"(WAL, busy_timeout, BEGIN IMMEDIATE); got journal_mode={mode}, "
                                    f"busy_timeout={busy}, immediate_begin={began}")

    def now(self) -> datetime:
        return self.clock()

    def guard(self) -> contextlib.AbstractContextManager[Any]:
        """The engine lock when every thread shares one connection, else nothing."""
        return self._lock if self.shared_connection else contextlib.nullcontext()

    @contextlib.contextmanager
    def tx(self, conn: Connection | None = None) -> Iterator[Connection]:
        """Yield `conn` unchanged (the caller owns the transaction) or open, commit and close a new one."""
        if conn is not None:
            yield conn
            return
        with self.guard(), self.engine.begin() as c:
            yield c

    @contextlib.contextmanager
    def read(self) -> Iterator[Connection]:
        """A connection for reads; its transaction is rolled back on exit."""
        with self.guard(), self.engine.connect() as c:
            yield c

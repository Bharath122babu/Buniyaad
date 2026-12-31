"""The v5 kernel: what makes concurrent agents safe (docs/V5_PLAN.md, sections 5 and 6).

A pure library over one SQLAlchemy engine (no web framework): the task tree with A2A states, budgets and
delegation laws; the per-run event log; leases with fencing, wait-die and a watchdog; per-agent mailboxes;
the versioned blackboard; the transactional outbox; saga undo records; and the stuck detector.

`Kernel` bundles them. Typical use by the agent runtime:

    kernel = Kernel.open("sqlite:///ff.db")          # or Kernel(engine) with an engine from ff.db.make_engine
    kernel.recover(alive_executors=())                # at start-up: reclaim leases, mark lost effects unknown
    run = kernel.open_run()
    root = kernel.tasks.create_root(run, "router", "the founder's goal")
    kernel.tasks.transition(root.id, "working")
    grant = kernel.leases.acquire(root.id, ["desktop:0"])        # Die / LeaseTimeout: abort the turn
    with kernel.transaction() as c:                               # one step, exactly once
        ev = kernel.events.append(run, "tool_started", task_id=root.id, data={...}, conn=c)
        kernel.outbox.stage(idem_key(run, root.id, ev.seq), "browser.click", {...}, run_id=run, conn=c)
"""
from __future__ import annotations

import contextlib
import threading
from dataclasses import dataclass, field
from typing import Any, Collection, Iterator

from sqlalchemy.engine import Connection, Engine

from ._db import Clock, Database
from .blackboard import Blackboard, Entry, parse_ref, ref
from .budget import Budget
from .bus import MailBus, Message
from .errors import (AlreadyRecorded, BudgetExceeded, DeadlockAbort, DelegationRefused, Die, IdempotencyConflict,
                     IllegalTransition, InvalidArgument, KernelConfigError, KernelError, LawsError, LeaseError,
                     LeaseLost, LeaseTimeout, NotFound, OutboxStateError, PayloadTooLarge, ResourceMismatch,
                     StaleFence, StaleReceipt, StaleWrite, TaskNotFound, TaskStateError, UnknownResource, UnknownRun)
from .events import Event, EventLog
from .laws import Laws
from .leases import FenceGate, Grant, LeaseManager, LeaseView, TickReport, WaitView
from .outbox import Outbox, OutboxItem, idem_key
from .saga import Saga, UndoRecord
from .schema import create_kernel_tables
from .stuck import MessageStep, StuckDetector, ToolStep, Verdict
from .tasks import LEGAL, STATES, TERMINAL, TaskTree, TaskView


@dataclass
class Recovery:
    """What `Kernel.recover()` found after a restart."""
    leases: TickReport
    unknown_effects: list[OutboxItem] = field(default_factory=list)


class Kernel:
    """Every kernel service over one engine, sharing one clock, one set of laws and one notifier."""

    def __init__(self, engine: Engine, *, laws: Laws | None = None, clock: Clock | None = None,
                 lock: threading.RLock | None = None):
        """`laws` default to `Laws.from_env()`; `clock` (naive UTC) to the wall clock; `lock` is the guard
        to share with other stores when the engine is a single shared in-memory connection."""
        self.db = Database(engine, clock=clock, lock=lock)
        self.laws = Laws.from_env() if laws is None else laws
        with self.db.guard():
            create_kernel_tables(engine)
        self.events = EventLog(self.db, self.laws)
        self.tasks = TaskTree(self.db, self.laws, self.events)
        self.leases = LeaseManager(self.db, self.laws, self.events)
        self.bus = MailBus(self.db, self.laws, self.events)
        self.board = Blackboard(self.db, self.laws)
        self.outbox = Outbox(self.db, self.laws, self.events)
        self.saga = Saga(self.db, self.laws)
        self._owned_engine: Engine | None = None

    @classmethod
    def open(cls, url: str, **kwargs: Any) -> "Kernel":
        """A kernel on a new engine made by `ff.db.make_engine` (WAL and BEGIN IMMEDIATE on SQLite);
        `close()` disposes of that engine."""
        from ..db import make_engine

        engine = make_engine(url)
        kernel = cls(engine, **kwargs)
        kernel._owned_engine = engine
        return kernel

    @property
    def engine(self) -> Engine:
        return self.db.engine

    @contextlib.contextmanager
    def transaction(self) -> Iterator[Connection]:
        """One transaction to pass as `conn` to several kernel writes, so they commit together or not at all.

        Inside it, make task changes before event appends (the order every kernel method uses itself), so
        Postgres row locks are always taken in one order and composed steps cannot deadlock each other."""
        with self.db.tx() as c:
            yield c

    def open_run(self, run_id: str | None = None, meta: dict[str, Any] | None = None) -> str:
        """Create (or reuse) a run and return its id."""
        return self.events.open_run(run_id, meta)

    def stuck_detector(self) -> StuckDetector:
        """A fresh stuck detector for one task, with these laws' thresholds."""
        return StuckDetector(self.laws)

    def finish(self, task_id: str, state: str, *, reason: str | None = None, result: Any = None) -> TaskView:
        """Move a task to a terminal state, then release its leases. If the process dies in between, the
        watchdog reaps leases of finished tasks."""
        if state not in TERMINAL:
            raise InvalidArgument(f"{state!r} is not a terminal state")
        view = self.tasks.transition(task_id, state, reason=reason, result=result)
        self.leases.release(task_id)
        return view

    def cancel(self, task_id: str, reason: str) -> list[str]:
        """Cancel a task and its unfinished descendants, then release all their leases; returns their ids."""
        canceled = self.tasks.cancel(task_id, reason)
        for tid in canceled:
            self.leases.release(tid)
        return canceled

    def recover(self, alive_executors: Collection[str] = ()) -> Recovery:
        """Start-up recovery: expire dead leases and break stale waits (one watchdog pass), and mark every
        outside effect claimed by an executor not in `alive_executors` as unknown (never replayed)."""
        return Recovery(self.leases.tick(), self.outbox.recover(alive_executors))

    def close(self) -> None:
        """Stop the watchdog and dispose of the engine if `open` made it."""
        self.leases.stop_watchdog()
        if self._owned_engine is not None:
            self._owned_engine.dispose()
            self._owned_engine = None


__all__ = [
    "LEGAL", "STATES", "TERMINAL", "AlreadyRecorded", "Blackboard", "Budget", "BudgetExceeded", "DeadlockAbort",
    "DelegationRefused", "Die", "Entry", "Event", "EventLog", "FenceGate", "Grant", "IdempotencyConflict",
    "IllegalTransition", "InvalidArgument", "Kernel", "KernelConfigError", "KernelError", "Laws", "LawsError",
    "LeaseError", "LeaseLost", "LeaseManager", "LeaseTimeout", "LeaseView", "MailBus", "Message", "MessageStep",
    "NotFound", "Outbox", "OutboxItem", "OutboxStateError", "PayloadTooLarge", "Recovery", "ResourceMismatch",
    "Saga", "StaleFence", "StaleReceipt", "StaleWrite", "StuckDetector", "TaskNotFound", "TaskStateError",
    "TaskTree", "TaskView", "TickReport", "ToolStep", "UndoRecord", "UnknownResource", "UnknownRun", "Verdict",
    "WaitView", "create_kernel_tables", "idem_key", "parse_ref", "ref",
]

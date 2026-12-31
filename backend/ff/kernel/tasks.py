"""The task tree: A2A states, delegation laws and budgets that roll up to every ancestor.

Invariants:
- States follow A2A (submitted, working, input_required, completed, failed, canceled, rejected); only the
  transitions in `LEGAL` happen, and the four terminal states never change again.
- A task's tree is fixed at birth: `path` lists its ancestors (root first) and `agents` their agents.
  Depth is at most `laws.max_depth` (the root is 0), a task creates at most `laws.max_children` children
  over its life, and no agent appears twice on a root-to-leaf chain, so delegation is a tree.
- `birth` comes from one global counter, so it is unique and orders every task by age (lower is older);
  wait-die uses it, and it never changes, so a retried task keeps its original timestamp.
- Budgets: a child's limit is at most the requested amount (or `laws.child_share` of the parent's
  remaining budget) and never more than what is left on the parent's whole chain. A charge adds to the
  task and every ancestor in one transaction, and is refused (BudgetExceeded, nothing charged) if any of
  them would go over its limit. So no task in the tree ever uses more than its limit.
- Every creation and state change appends an event in the same transaction.
- Rows are locked root first (by depth, then id) everywhere, so concurrent charges, spawns and cancels
  cannot deadlock each other on Postgres.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import insert, select, update
from sqlalchemy.engine import Connection

from . import schema as t
from ._db import Database, check_json, new_id
from .budget import DIMENSIONS, Budget
from .errors import (BudgetExceeded, DelegationRefused, IllegalTransition, InvalidArgument, TaskNotFound,
                     TaskStateError, UnknownRun)
from .events import EventLog
from .laws import Laws

SUBMITTED, WORKING, INPUT_REQUIRED = "submitted", "working", "input_required"
COMPLETED, FAILED, CANCELED, REJECTED = "completed", "failed", "canceled", "rejected"
STATES = (SUBMITTED, WORKING, INPUT_REQUIRED, COMPLETED, FAILED, CANCELED, REJECTED)
TERMINAL = frozenset({COMPLETED, FAILED, CANCELED, REJECTED})
LEGAL: dict[str, frozenset[str]] = {
    SUBMITTED: frozenset({WORKING, CANCELED, REJECTED, FAILED}),
    WORKING: frozenset({INPUT_REQUIRED, COMPLETED, FAILED, CANCELED}),
    INPUT_REQUIRED: frozenset({WORKING, CANCELED, FAILED}),
    COMPLETED: frozenset(), FAILED: frozenset(), CANCELED: frozenset(), REJECTED: frozenset(),
}

# Budget dimension -> (limit column, used column, stored unit of a Budget field)
_COLS = {"tokens": ("lim_tokens", "used_tokens"), "cost_micros": ("lim_cost_micros", "used_cost_micros"),
         "wall_seconds": ("lim_wall_ms", "used_wall_ms"), "tool_calls": ("lim_tool_calls", "used_tool_calls")}


def _stored(b: Budget) -> dict[str, int]:
    """A Budget in stored units (wall in ms), keyed by dimension."""
    return {"tokens": b.tokens, "cost_micros": b.cost_micros, "wall_seconds": b.wall_ms, "tool_calls": b.tool_calls}


def _budget(values: dict[str, int]) -> Budget:
    return Budget.from_ms(values["tokens"], values["cost_micros"], values["wall_seconds"], values["tool_calls"])


@dataclass(frozen=True)
class TaskView:
    id: str
    run_id: str
    parent_id: str | None
    path: tuple[str, ...]
    agents: tuple[str, ...]
    depth: int
    agent: str
    brief: str
    state: str
    state_reason: str | None
    result: Any
    birth: int
    child_count: int
    limit: Budget
    used: Budget
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None

    @property
    def terminal(self) -> bool:
        return self.state in TERMINAL


def _view(r: Any) -> TaskView:
    return TaskView(
        id=r.id, run_id=r.run_id, parent_id=r.parent_id, path=tuple(r.path), agents=tuple(r.agents), depth=r.depth,
        agent=r.agent, brief=r.brief, state=r.state, state_reason=r.state_reason, result=r.result, birth=r.birth,
        child_count=r.child_count,
        limit=Budget.from_ms(r.lim_tokens, r.lim_cost_micros, r.lim_wall_ms, r.lim_tool_calls),
        used=Budget.from_ms(r.used_tokens, r.used_cost_micros, r.used_wall_ms, r.used_tool_calls),
        created_at=r.created_at, updated_at=r.updated_at, finished_at=r.finished_at)


def _left(rows: list[Any]) -> dict[str, int]:
    """What is left on a chain in stored units: per dimension, the smallest limit minus used."""
    return {dim: min(getattr(r, lim) - getattr(r, used) for r in rows) for dim, (lim, used) in _COLS.items()}


class TaskTree:
    def __init__(self, db: Database, laws: Laws, events: EventLog):
        self.db, self.laws, self.events = db, laws, events

    # ---- reads ----------------------------------------------------------------------------------

    def get(self, task_id: str) -> TaskView:
        """The task as stored now. Raises TaskNotFound."""
        with self.db.read() as c:
            return _view(self._row(c, task_id))

    def children(self, task_id: str) -> list[TaskView]:
        """Direct children, oldest first."""
        with self.db.read() as c:
            rows = c.execute(select(t.tasks).where(t.tasks.c.parent_id == task_id).order_by(t.tasks.c.birth))
            return [_view(r) for r in rows]

    def run_tasks(self, run_id: str) -> list[TaskView]:
        """Every task of a run, oldest first (parents before their children)."""
        with self.db.read() as c:
            rows = c.execute(select(t.tasks).where(t.tasks.c.run_id == run_id).order_by(t.tasks.c.birth))
            return [_view(r) for r in rows]

    def remaining(self, task_id: str) -> Budget:
        """What the task may still spend: per dimension, the least left on the task and its ancestors."""
        with self.db.read() as c:
            return _budget(_left(self._chain(c, self._row(c, task_id), lock=False)))

    # ---- creation -------------------------------------------------------------------------------

    def create_root(self, run_id: str, agent: str, brief: str = "", *, budget: Budget | None = None,
                    conn: Connection | None = None) -> TaskView:
        """A new root task (depth 0, state submitted) of an opened run, with `budget` or the laws' root budget."""
        self._check_agent(agent)
        limit = budget or self.laws.root_budget
        with self.db.tx(conn) as c:
            if c.execute(select(t.runs.c.id).where(t.runs.c.id == run_id)).first() is None:
                raise UnknownRun(f"run {run_id} was never opened")
            row = self._insert(c, run_id=run_id, parent=None, agent=agent, brief=brief, limit=limit)
        self._notify(run_id, conn)
        return row

    def spawn(self, parent_id: str, agent: str, brief: str = "", *, budget: Budget | None = None,
              share: float | None = None, conn: Connection | None = None) -> TaskView:
        """Delegate: a child of a working parent. Invariant: refused with DelegationRefused (and nothing
        written) when the child would be deeper than max_depth, the parent already made max_children
        children, `agent` is the parent's agent or one of its ancestors' (reason cycle), the parent is not
        working, or the granted budget has no tokens or no wall time left. The child's limit is, per
        dimension, min(requested, left on the parent's chain); `share` asks for that fraction of what is
        left instead, and with neither the laws' child_share applies."""
        self._check_agent(agent)
        if budget is not None and share is not None:
            raise InvalidArgument("give a budget or a share, not both")
        if share is not None and not (0 < share <= 1):
            raise InvalidArgument(f"share must be in (0, 1], got {share!r}")
        with self.db.tx(conn) as c:
            parent_row = self._row(c, parent_id)
            chain = self._chain(c, parent_row, lock=True)
            parent = chain[-1]
            if parent.state != WORKING:
                raise DelegationRefused("parent_state", f"parent {parent_id} is {parent.state}, not working")
            if parent.depth + 1 > self.laws.max_depth:
                raise DelegationRefused("depth", f"a child of {parent_id} would be at depth {parent.depth + 1}; "
                                                 f"the law allows {self.laws.max_depth}")
            if parent.child_count >= self.laws.max_children:
                raise DelegationRefused("fan_out", f"{parent_id} already has {parent.child_count} children; "
                                                   f"the law allows {self.laws.max_children}")
            lineage = [*parent.agents, parent.agent]
            if agent in lineage:
                raise DelegationRefused("cycle", f"{agent} is already on the chain {' > '.join(lineage)}")
            left = {k: max(0, v) for k, v in _left(chain).items()}
            if budget is not None:
                asked = _stored(budget)
                grant = {k: min(asked[k], left[k]) for k in DIMENSIONS}
            else:
                frac = self.laws.child_share if share is None else share
                grant = {k: int(left[k] * frac) for k in DIMENSIONS}
            if grant["tokens"] <= 0 or grant["wall_seconds"] <= 0:
                raise DelegationRefused("budget", f"{parent_id} has no tokens or wall time left to give")
            res = c.execute(update(t.tasks).where(t.tasks.c.id == parent_id,
                                                  t.tasks.c.child_count < self.laws.max_children)
                            .values(child_count=t.tasks.c.child_count + 1, updated_at=self.db.now()))
            if res.rowcount != 1:   # cannot happen under the row lock; kept as the invariant's own check
                raise DelegationRefused("fan_out", f"{parent_id} reached {self.laws.max_children} children")
            row = self._insert(c, run_id=parent.run_id, parent=parent, agent=agent, brief=brief,
                               limit=_budget(grant))
        self._notify(row.run_id, conn)
        return row

    # ---- state ----------------------------------------------------------------------------------

    def transition(self, task_id: str, to: str, *, reason: str | None = None, result: Any = None,
                   conn: Connection | None = None) -> TaskView:
        """Move the task to `to`. Invariant: only LEGAL transitions happen (else IllegalTransition, nothing
        written); a terminal state sets finished_at; `result` (JSON) is stored when given."""
        if to not in LEGAL:
            raise InvalidArgument(f"unknown task state {to!r}")
        if result is not None:
            check_json(result, self.laws.event_data_max_bytes, "task result")
        with self.db.tx(conn) as c:
            row = c.execute(select(t.tasks).where(t.tasks.c.id == task_id).with_for_update()).first()
            if row is None:
                raise TaskNotFound(f"task {task_id} not found")
            if to not in LEGAL[row.state]:
                raise IllegalTransition(task_id, row.state, to)
            self._set_state(c, row, to, reason, result)
            view = _view(self._row(c, task_id))
        self._notify(view.run_id, conn)
        return view

    def cancel(self, task_id: str, reason: str, *, conn: Connection | None = None) -> list[str]:
        """Cancel the task and every unfinished descendant in one transaction; returns the canceled ids,
        the task first. Invariant: a task already in a terminal state cannot be canceled (IllegalTransition);
        finished descendants keep their state."""
        with self.db.tx(conn) as c:
            root = self._row(c, task_id)
            if root.state in TERMINAL:
                raise IllegalTransition(task_id, root.state, CANCELED)
            ids = [r.id for r in c.execute(select(t.tasks.c.id, t.tasks.c.path)
                                           .where(t.tasks.c.run_id == root.run_id))
                   if r.id == task_id or task_id in r.path]
            rows = list(c.execute(select(t.tasks).where(t.tasks.c.id.in_(ids))
                                  .order_by(t.tasks.c.depth, t.tasks.c.id).with_for_update()))
            canceled = []
            for r in rows:
                if r.state not in TERMINAL:
                    self._set_state(c, r, CANCELED, reason if r.id == task_id else f"ancestor {task_id} canceled: "
                                                                                    f"{reason}", None)
                    canceled.append(r.id)
        canceled.sort(key=lambda i: i != task_id)
        self._notify(root.run_id, conn)
        return canceled

    # ---- budgets --------------------------------------------------------------------------------

    def charge(self, task_id: str, *, tokens: int = 0, cost_micros: int = 0, wall_seconds: float = 0.0,
               tool_calls: int = 0, conn: Connection | None = None) -> Budget:
        """Add usage to the task and every ancestor atomically; return what is left on the chain.
        Invariant: if any of them would go over a limit in any dimension, BudgetExceeded is raised naming
        the first such task (root first) and nothing is charged; a finished task cannot be charged
        (TaskStateError). To spend an amount known only afterwards (model tokens), charge the upper bound
        first and `refund` the unused part."""
        delta = _stored(Budget(tokens, cost_micros, wall_seconds, tool_calls))
        with self.db.tx(conn) as c:
            chain = self._chain(c, self._row(c, task_id), lock=True)
            if chain[-1].state in TERMINAL:
                raise TaskStateError(f"task {task_id} is {chain[-1].state}; it cannot be charged")
            for r in chain:
                for dim, (lim, used) in _COLS.items():
                    if delta[dim] and getattr(r, used) + delta[dim] > getattr(r, lim):
                        scale = 1000 if dim == "wall_seconds" else 1
                        raise BudgetExceeded(r.id, dim, getattr(r, lim) / scale, getattr(r, used) / scale,
                                             delta[dim] / scale)
            if any(delta.values()):
                self._add(c, [r.id for r in chain], delta, +1)
            left = _left(chain)
        return _budget({k: v - delta[k] for k, v in left.items()})

    def refund(self, task_id: str, *, tokens: int = 0, cost_micros: int = 0, wall_seconds: float = 0.0,
               tool_calls: int = 0, conn: Connection | None = None) -> Budget:
        """Give back part of an earlier charge on the task and every ancestor (any task state). Invariant:
        a refund larger than what the task itself has used is refused (InvalidArgument) and nothing changes,
        so usage never goes negative anywhere on the chain (ancestors used at least as much)."""
        delta = _stored(Budget(tokens, cost_micros, wall_seconds, tool_calls))
        with self.db.tx(conn) as c:
            chain = self._chain(c, self._row(c, task_id), lock=True)
            me = chain[-1]
            for dim, (_, used) in _COLS.items():
                if delta[dim] > getattr(me, used):
                    raise InvalidArgument(f"refund of {dim} on {task_id} is more than it used")
            if any(delta.values()):
                self._add(c, [r.id for r in chain], delta, -1)
            left = _left(chain)
        return _budget({k: v + delta[k] for k, v in left.items()})

    def raise_limit(self, task_id: str, *, tokens: int = 0, tool_calls: int = 0,
                    conn: Connection | None = None) -> Budget:
        """Raise the task's limits and every ancestor's by the same amounts (the founder's yes after a budget ran
        out mid-task); what is left on the chain afterwards. Limits only grow here."""
        if tokens < 0 or tool_calls < 0:
            raise InvalidArgument("a limit can only be raised")
        with self.db.tx(conn) as c:
            chain = self._chain(c, self._row(c, task_id), lock=True)
            values: dict[str, Any] = {"updated_at": self.db.now()}
            if tokens:
                values["lim_tokens"] = t.tasks.c.lim_tokens + tokens
            if tool_calls:
                values["lim_tool_calls"] = t.tasks.c.lim_tool_calls + tool_calls
            c.execute(update(t.tasks).where(t.tasks.c.id.in_([r.id for r in chain])).values(**values))
            chain = self._chain(c, self._row(c, task_id), lock=False)
            return _budget(_left(chain))

    # ---- internals ------------------------------------------------------------------------------

    @staticmethod
    def _check_agent(agent: str) -> None:
        if not agent or len(agent) > 80:
            raise InvalidArgument("agent name must be 1-80 characters")

    @staticmethod
    def _row(c: Connection, task_id: str) -> Any:
        row = c.execute(select(t.tasks).where(t.tasks.c.id == task_id)).first()
        if row is None:
            raise TaskNotFound(f"task {task_id} not found")
        return row

    @staticmethod
    def _chain(c: Connection, row: Any, *, lock: bool) -> list[Any]:
        """The task and its ancestors, root first; with `lock`, row-locked in that order."""
        ids = [*row.path, row.id]
        q = select(t.tasks).where(t.tasks.c.id.in_(ids)).order_by(t.tasks.c.depth)
        return list(c.execute(q.with_for_update() if lock else q))

    def _add(self, c: Connection, ids: list[str], delta: dict[str, int], sign: int) -> None:
        values: dict[str, Any] = {"updated_at": self.db.now()}
        for dim, (_, used) in _COLS.items():
            if delta[dim]:
                values[used] = getattr(t.tasks.c, used) + sign * delta[dim]
        c.execute(update(t.tasks).where(t.tasks.c.id.in_(ids)).values(**values))

    def _insert(self, c: Connection, *, run_id: str, parent: Any, agent: str, brief: str,
                limit: Budget) -> TaskView:
        c.execute(update(t.counters).where(t.counters.c.name == "task_birth").values(value=t.counters.c.value + 1))
        birth = int(c.execute(select(t.counters.c.value).where(t.counters.c.name == "task_birth")).scalar_one())
        now = self.db.now()
        task_id = new_id("t")
        lim = _stored(limit)
        c.execute(insert(t.tasks).values(
            id=task_id, run_id=run_id, parent_id=parent.id if parent is not None else None,
            path=[*parent.path, parent.id] if parent is not None else [],
            agents=[*parent.agents, parent.agent] if parent is not None else [],
            depth=parent.depth + 1 if parent is not None else 0, agent=agent, brief=brief, state=SUBMITTED,
            birth=birth, child_count=0,
            lim_tokens=lim["tokens"], lim_cost_micros=lim["cost_micros"], lim_wall_ms=lim["wall_seconds"],
            lim_tool_calls=lim["tool_calls"], used_tokens=0, used_cost_micros=0, used_wall_ms=0, used_tool_calls=0,
            created_at=now, updated_at=now))
        self.events.append(run_id, "task_created", task_id=task_id, agent=agent, conn=c,
                           data={"parent_id": parent.id if parent is not None else None, "birth": birth,
                                 "depth": parent.depth + 1 if parent is not None else 0,
                                 "budget": limit.as_dict()})
        return _view(self._row(c, task_id))

    def _set_state(self, c: Connection, row: Any, to: str, reason: str | None, result: Any) -> None:
        now = self.db.now()
        values: dict[str, Any] = {"state": to, "state_reason": reason, "updated_at": now}
        if result is not None:
            values["result"] = result
        if to in TERMINAL:
            values["finished_at"] = now
        c.execute(update(t.tasks).where(t.tasks.c.id == row.id).values(**values))
        self.events.append(row.run_id, "task_state", task_id=row.id, agent=row.agent, conn=c,
                           data={"from": row.state, "to": to, "reason": reason})

    def _notify(self, run_id: str, conn: Connection | None) -> None:
        if conn is None:
            self.db.notifier.notify(EventLog.topic(run_id))

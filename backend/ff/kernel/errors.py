"""Typed errors of the kernel. Every refusal the kernel makes is one of these, never a bare ValueError.

The hierarchy lets the agent runtime handle a family at once: `LeaseError` covers everything a lease
acquisition can end in, and `Die` (with its subclass `DeadlockAbort`) means "abort this turn, release
nothing more (the kernel already did), and retry later with the same task".
"""
from __future__ import annotations

from typing import Any


class KernelError(Exception):
    """Base class of every kernel error."""


class KernelConfigError(KernelError):
    """The engine or the laws are set up in a way the kernel cannot run safely on."""


class LawsError(KernelConfigError, ValueError):
    """A law value (from code or the environment) is missing, malformed or out of range."""


class InvalidArgument(KernelError, ValueError):
    """An argument has the wrong shape or range (an empty name, a negative amount, an unknown state)."""


class AlreadyRecorded(KernelError):
    """The row the operation would create or finish already exists or is already finished
    (an undo recorded twice for one step, a compensation marked twice)."""


class PayloadTooLarge(KernelError, ValueError):
    """A JSON payload (event data, message body, blackboard value) is over its law limit or not JSON."""


# ---- not found ------------------------------------------------------------------------------------------

class NotFound(KernelError, LookupError):
    """A row the caller named does not exist."""


class UnknownRun(NotFound):
    """The run id was never opened with `open_run`."""


class TaskNotFound(NotFound):
    """No task with this id."""


class UnknownResource(NotFound):
    """A lease was asked for a resource that was never registered."""


# ---- tasks ----------------------------------------------------------------------------------------------

class IllegalTransition(KernelError):
    """The A2A state machine does not allow moving the task from its current state to the target."""

    def __init__(self, task_id: str, current: str, target: str):
        super().__init__(f"task {task_id}: {current} -> {target} is not a legal transition")
        self.task_id, self.current, self.target = task_id, current, target


class TaskStateError(KernelError):
    """The task is in a state where this operation is not allowed (e.g. charging a finished task)."""


class BudgetExceeded(KernelError):
    """A charge would take `task_id` (the task itself or one of its ancestors) over its limit.

    Nothing was charged anywhere in the chain."""

    def __init__(self, task_id: str, dimension: str, limit: float, used: float, requested: float):
        super().__init__(f"task {task_id}: {dimension} budget exceeded "
                         f"(limit {limit}, used {used}, requested {requested})")
        self.task_id, self.dimension = task_id, dimension
        self.limit, self.used, self.requested = limit, used, requested


class DelegationRefused(KernelError):
    """A delegation law refused a new child task. `reason` is one of
    depth, fan_out, cycle, parent_state, budget."""

    def __init__(self, reason: str, detail: str):
        super().__init__(f"delegation refused ({reason}): {detail}")
        self.reason, self.detail = reason, detail


# ---- leases ---------------------------------------------------------------------------------------------

class LeaseError(KernelError):
    """Base class of lease outcomes other than a grant."""


class ResourceMismatch(LeaseError):
    """A resource id was registered again with a different kind or rank."""


class Die(LeaseError):
    """Wait-die: the requester is younger than a holder, so it must abort its turn now.

    The kernel has already released every lease the task held, so older tasks waiting on them go on.
    The caller retries later with the same task (its original timestamp), so it ages into priority."""

    def __init__(self, task_id: str, resource_id: str, holder_task_id: str, detail: str | None = None):
        super().__init__(detail or f"task {task_id} dies: {resource_id} is held by older task {holder_task_id}")
        self.task_id, self.resource_id, self.holder_task_id = task_id, resource_id, holder_task_id


class DeadlockAbort(Die):
    """The watchdog found the task in a wait-for cycle and chose it (the youngest) as the victim."""

    def __init__(self, task_id: str, resource_id: str, holder_task_id: str, cycle: list[str]):
        super().__init__(task_id, resource_id, holder_task_id,
                         f"task {task_id} aborted by the watchdog to break the wait-for cycle {' -> '.join(cycle)}")
        self.cycle = cycle


class LeaseTimeout(LeaseError):
    """The requester was older than every holder and waited, but not within its bounded wait."""


class LeaseLost(LeaseError):
    """The task no longer holds a lease it tried to renew (expired, reaped, released or taken over)."""


class StaleFence(LeaseError):
    """A device command carried a fencing token older than the newest one the device has seen."""

    def __init__(self, resource_id: str, fence: int, newest: int):
        super().__init__(f"{resource_id}: fence {fence} is older than {newest}")
        self.resource_id, self.fence, self.newest = resource_id, fence, newest


# ---- blackboard, bus, outbox ----------------------------------------------------------------------------

class StaleWrite(KernelError):
    """A blackboard write named a version that is no longer the current one; re-read and retry."""

    def __init__(self, key: str, expected: int, actual: int):
        super().__init__(f"blackboard key {key!r}: expected version {expected}, current is {actual}")
        self.key, self.expected, self.actual = key, expected, actual


class StaleReceipt(KernelError):
    """An ack named a delivery that was superseded (redelivered after its visibility timeout) or finished."""


class IdempotencyConflict(KernelError):
    """An outbox idempotency key was staged again with a different tool or arguments."""

    def __init__(self, idem_key: str, existing: dict[str, Any]):
        super().__init__(f"idempotency key {idem_key!r} is already staged for {existing.get('tool')!r} "
                         f"with other arguments")
        self.idem_key, self.existing = idem_key, existing


class OutboxStateError(KernelError):
    """An outbox row is not in the state the operation needs (e.g. marking done a row another executor holds)."""

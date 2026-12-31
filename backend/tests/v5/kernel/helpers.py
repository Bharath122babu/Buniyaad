"""Shared helpers of the kernel tests."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta
from typing import Any, Callable

from ff.kernel import Kernel, Laws
from ff.kernel._db import utcnow


class SteppableClock:
    """Naive-UTC wall clock plus an offset the test can advance."""

    def __init__(self) -> None:
        self._offset = timedelta(0)
        self._lock = threading.Lock()

    def __call__(self) -> datetime:
        with self._lock:
            return utcnow() + self._offset

    def advance(self, seconds: float) -> None:
        with self._lock:
            self._offset += timedelta(seconds=seconds)


FAST = Laws(lease_wait_seconds=5.0, poll_max_seconds=0.02, wait_grace_seconds=1.0,
            mailbox_visibility_seconds=10.0, watchdog_interval_seconds=0.05)


def working_root(kernel: Kernel, run: str, agent: str = "router", **kw):
    root = kernel.tasks.create_root(run, agent, "goal", **kw)
    return kernel.tasks.transition(root.id, "working")


def working_child(kernel: Kernel, parent_id: str, agent: str, **kw):
    child = kernel.tasks.spawn(parent_id, agent, "brief", **kw)
    return kernel.tasks.transition(child.id, "working")


def wait_until(predicate: Callable[[], Any], timeout: float = 5.0) -> None:
    """Poll until `predicate()` is truthy; fail the test after `timeout` seconds."""
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        time.sleep(0.01)

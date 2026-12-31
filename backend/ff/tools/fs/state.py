"""Per-run file state shared by the file tools and the editor device.

- read stamps: which files this run has read and the sha256 of what it saw; ``fs.write`` refuses to
  overwrite a file the run has not read, or one whose bytes changed since (another agent, the founder, a
  formatter); ``fs.edit`` and ``fs.apply_patch`` refuse the second case.
- before-snapshots: the bytes of each file as it was before this run first changed it (None for a file
  the run created), so ``editor.diff`` can show what the agent changed.
- per-file locks, so one read-modify-write cannot interleave with another in this process (the runtime's
  leases serialise agents; these locks also cover direct callers).
- fences: the highest fencing token seen per resource id; a call carrying an older token than one already
  used comes from a lease that has since been taken over, and is refused.
"""
from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from ..spec import ToolContext, ToolError
from .truncate import ScratchSpace

SNAPSHOT_LIMIT = 5_000_000   # bytes kept per before-snapshot; for larger files only the fact of a change is kept


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Fences:
    """Monotonic fencing tokens per resource id."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._highest: dict[str, int] = {}

    def check(self, ctx: ToolContext, resource: str) -> None:
        token = ctx.fences.get(resource)
        if token is None:
            return
        with self._lock:
            seen = self._highest.get(resource)
            if seen is not None and token < seen:
                raise ToolError(f"stale lease on {resource}: fencing token {token} is older than {seen}; "
                                "another holder has taken this resource over")
            self._highest[resource] = token


@dataclass
class ReadStamp:
    digest: str
    at: float


@dataclass
class Snapshot:
    existed: bool
    data: bytes | None          # None when the file did not exist or exceeded SNAPSHOT_LIMIT


@dataclass
class _Run:
    reads: dict[str, ReadStamp] = field(default_factory=dict)
    before: dict[str, Snapshot] = field(default_factory=dict)


class FileState:
    def __init__(self, scratch: ScratchSpace | None = None):
        self.scratch = scratch if scratch is not None else ScratchSpace()
        self.fences = Fences()
        self._lock = threading.Lock()
        self._runs: dict[str, _Run] = {}
        self._file_locks: dict[str, threading.Lock] = {}

    def _run(self, run_id: str) -> _Run:
        with self._lock:
            return self._runs.setdefault(run_id, _Run())

    # -- locks ---------------------------------------------------------------------------------------
    @contextmanager
    def locked(self, rels: Iterable[str]) -> Iterator[None]:
        """Hold the locks of every path, taken in sorted order so two multi-file calls cannot deadlock."""
        names = sorted(set(rels))
        with self._lock:
            locks = [self._file_locks.setdefault(n, threading.Lock()) for n in names]
        taken = []
        try:
            for lock in locks:
                lock.acquire()
                taken.append(lock)
            yield
        finally:
            for lock in reversed(taken):
                lock.release()

    # -- read stamps ---------------------------------------------------------------------------------
    def record_read(self, run_id: str, rel: str, digest: str) -> None:
        run = self._run(run_id)
        with self._lock:
            run.reads[rel] = ReadStamp(digest, time.time())

    def forget_read(self, run_id: str, rel: str) -> None:
        run = self._run(run_id)
        with self._lock:
            run.reads.pop(rel, None)

    def last_read(self, run_id: str, rel: str) -> ReadStamp | None:
        with self._lock:
            run = self._runs.get(run_id)
            return run.reads.get(rel) if run else None

    def check_fresh(self, run_id: str, rel: str, current: bytes, *, require_read: bool) -> None:
        stamp = self.last_read(run_id, rel)
        if stamp is None:
            if require_read:
                raise ToolError(f"You must read {rel} with fs.read before overwriting it.")
            return
        if stamp.digest != sha256(current):
            when = time.strftime("%H:%M:%S", time.localtime(stamp.at))
            raise ToolError(f"File {rel} has been modified since it was last read (read at {when}). "
                            "Read it again with fs.read before changing it.")

    # -- before-snapshots ----------------------------------------------------------------------------
    def snapshot(self, run_id: str, rel: str, original: bytes | None) -> None:
        """Keep the pre-change bytes the first time this run changes ``rel``."""
        run = self._run(run_id)
        with self._lock:
            if rel in run.before:
                return
            if original is None:
                run.before[rel] = Snapshot(False, None)
            else:
                run.before[rel] = Snapshot(True, original if len(original) <= SNAPSHOT_LIMIT else None)

    def before(self, run_id: str, rel: str) -> Snapshot | None:
        with self._lock:
            run = self._runs.get(run_id)
            return run.before.get(rel) if run else None

    def changed_files(self, run_id: str) -> list[str]:
        with self._lock:
            run = self._runs.get(run_id)
            return sorted(run.before) if run else []

    def end_run(self, run_id: str) -> None:
        """Drop the run's stamps and snapshots and delete its scratch folder."""
        with self._lock:
            self._runs.pop(run_id, None)
        self.scratch.remove(run_id)

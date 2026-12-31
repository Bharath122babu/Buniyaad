"""One goal driver per database: an exclusive lock file held for the life of the process.

Why: on start the orchestrator reconciles goals another process left running
(it fails them, since nothing is replayed). Two server processes on one
database (for example `uvicorn --workers 2`) would each fail the other's live
goals, so the second process refuses to start instead.

Invariants:
- For a SQLite file the lock file sits next to the database
  (`<db file>.agents.lock`); for any other URL it is in the temp folder, named
  by a hash of the URL, so it only guards processes on the same host.
- An in-memory database needs no lock: no other process can see it.
- The lock is an OS advisory lock (`fcntl.flock`): it is released when the
  process exits, even after a crash, so a stale file never blocks a restart.
"""
from __future__ import annotations

import hashlib
import logging
import os
import tempfile
from pathlib import Path
from typing import IO

from sqlalchemy.engine import make_url

from .config import ConfigError

try:
    import fcntl
except ImportError:   # Windows uses a byte-range lock
    fcntl = None  # type: ignore[assignment]

log = logging.getLogger("ff.agentsys")


def lock_path(database_url: str) -> Path | None:
    """Where the driver lock for this database lives; None for an in-memory database."""
    url = make_url(database_url)
    if url.get_backend_name() == "sqlite":
        if url.database in (None, "", ":memory:"):
            return None
        db_file = Path(url.database).expanduser().resolve()   # a symlinked path locks the real file
        return db_file.with_name(db_file.name + ".agents.lock")
    digest = hashlib.sha256(url.render_as_string(hide_password=True).encode()).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"ff-agents-{digest}.lock"


class DriverLock:
    """Hold the driver lock of one database, or raise ConfigError if another process holds it."""

    def __init__(self, database_url: str):
        self.path = lock_path(database_url)
        self._file: IO[str] | None = None
        if self.path is None:
            return
        if fcntl is None and os.name != "nt":
            log.warning("cannot lock %s on this platform; run a single server process per database", self.path)
            return
        f = open(self.path, "a+")  # noqa: SIM115 - kept open for the life of the lock
        try:
            if os.name == "nt":
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            raise ConfigError(f"another Founders Factory server is already driving agent goals on this database "
                              f"(lock {self.path}); run one server process per database (no uvicorn --workers)"
                              ) from None
        f.seek(0)
        f.truncate()
        f.write(f"{os.getpid()}\n")
        f.flush()
        self._file = f

    def release(self) -> None:
        if self._file is not None:
            try:
                if os.name == "nt":
                    import msvcrt
                    self._file.seek(0)
                    msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
            finally:
                self._file.close()
                self._file = None

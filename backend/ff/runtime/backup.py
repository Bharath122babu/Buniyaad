"""Database backups and their rollback (docs/V1_01_PLAN.md section 12, "Database").

The database runs in WAL mode (ff.db). A backup is a consistent copy made with SQLite's online backup API, so it
can be taken while the server runs. Backups are written to FF_BACKUP_DIR (default: a `backups` folder next to the
database file) as `<db name>-<UTC time>-<reason>.sqlite`:

- one before every migration (ff.runtime.office_store.migrate);
- one a day while the server runs (`DailyBackups`, checked hourly; the last FF_BACKUP_KEEP=7 daily files are kept).

An in-memory database has nothing to back up. To roll back, stop the server and run
`scripts/db_rollback.sh [backup file]` (the newest backup when none is named): the current file is kept as
`<db>.before-rollback-<time>` first, then the backup is copied over it.

    python -m ff.runtime.backup list|now|restore [--file F] --db sqlite:///path.db [--yes]
"""
from __future__ import annotations

import argparse
import logging
import os
import shutil
import sqlite3
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

from sqlalchemy.engine import Engine

log = logging.getLogger("ff.runtime")
DAY_S = 86_400
CHECK_S = 3_600


def db_path(url: str) -> Path | None:
    """The file of a sqlite URL (None for memory or another database)."""
    if not url.startswith("sqlite:///") or url in ("sqlite:///:memory:",):
        return None
    return Path(url[len("sqlite:///"):])


def backup_dir(db: Path, env: Mapping[str, str] | None = None) -> Path:
    e = os.environ if env is None else env
    return Path(e["FF_BACKUP_DIR"]) if e.get("FF_BACKUP_DIR") else db.parent / "backups"


def backup_file(db: Path, dest_dir: Path, reason: str) -> Path:
    """Copy `db` (consistent, while it may be in use) to `dest_dir`; the new file's path."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in reason)[:40]
    dest = dest_dir / f"{db.stem}-{stamp}-{safe}.sqlite"
    src = sqlite3.connect(str(db))
    try:
        out = sqlite3.connect(str(dest))
        try:
            src.backup(out)
        finally:
            out.close()
    finally:
        src.close()
    return dest


def backups(dest_dir: Path, db: Path) -> list[Path]:
    """Backups of `db`, oldest first."""
    if not dest_dir.is_dir():
        return []
    return sorted(dest_dir.glob(f"{db.stem}-*.sqlite"), key=lambda p: p.name)


def restore(db: Path, source: Path) -> Path:
    """Put `source` in place of `db`, keeping the current file next to it first; the kept file's path."""
    if not source.is_file():
        raise FileNotFoundError(f"no backup file {source}")
    check = sqlite3.connect(str(source))
    try:
        if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError(f"{source} failed SQLite's integrity check; not restored")
    finally:
        check.close()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    kept = db.with_name(f"{db.name}.before-rollback-{stamp}")
    if db.exists():
        shutil.copy2(db, kept)
    for suffix in ("-wal", "-shm"):   # the old file's write-ahead log belongs to the old file
        side = db.with_name(db.name + suffix)
        if side.exists():
            side.unlink()
    shutil.copy2(source, db)
    return kept


class Backups:
    """Backups of the engine's database file; every method does nothing for an in-memory database."""

    def __init__(self, engine: Engine, env: Mapping[str, str] | None = None):
        e = os.environ if env is None else env
        self.db = db_path(str(engine.url))
        self.dir = backup_dir(self.db, e) if self.db is not None else None
        try:
            self.keep = max(1, int(e.get("FF_BACKUP_KEEP", "7")))
        except ValueError:
            self.keep = 7
        self._timer: threading.Timer | None = None
        self._stopped = threading.Event()

    def now(self, reason: str) -> Path | None:
        if self.db is None or self.dir is None or not self.db.exists():
            return None
        path = backup_file(self.db, self.dir, reason)
        log.info("database backup: %s", path)
        return path

    def daily_due(self, now: float | None = None) -> bool:
        if self.db is None or self.dir is None:
            return False
        daily = [p for p in backups(self.dir, self.db) if p.stem.endswith("-daily")]
        return not daily or (now or time.time()) - daily[-1].stat().st_mtime >= DAY_S

    def daily(self) -> Path | None:
        """Take the day's backup when none was taken in the last 24 hours, and prune old daily files."""
        if not self.daily_due():
            return None
        path = self.now("daily")
        assert self.dir is not None and self.db is not None
        daily = [p for p in backups(self.dir, self.db) if p.stem.endswith("-daily")]
        for old in daily[:-self.keep]:
            old.unlink(missing_ok=True)
        return path

    def start(self) -> None:
        """Check once now and then every hour, on a daemon timer, until `stop`."""
        if self.db is None:
            return

        def tick() -> None:
            if self._stopped.is_set():
                return
            try:
                self.daily()
            except Exception:  # noqa: BLE001 - a failed backup is logged; the server keeps running
                log.exception("daily backup failed")
            self._timer = threading.Timer(CHECK_S, tick)
            self._timer.daemon = True
            self._timer.start()
        tick()

    def stop(self) -> None:
        self._stopped.set()
        if self._timer is not None:
            self._timer.cancel()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m ff.runtime.backup", description="Founders Factory database backups")
    p.add_argument("action", choices=("list", "now", "restore"))
    p.add_argument("--db", default=os.environ.get("FF_DATABASE_URL", "sqlite:///./founders_factory.db"))
    p.add_argument("--file", help="the backup to restore (default: the newest)")
    p.add_argument("--yes", action="store_true", help="really restore (stop the server first)")
    a = p.parse_args(argv)
    db = db_path(a.db)
    if db is None:
        print("only a SQLite database file can be backed up or restored", file=sys.stderr)
        return 2
    where = backup_dir(db)
    if a.action == "list":
        for path in backups(where, db):
            print(path)
        return 0
    if a.action == "now":
        print(backup_file(db, where, "manual"))
        return 0
    found = backups(where, db)
    source = Path(a.file) if a.file else (found[-1] if found else None)
    if source is None:
        print(f"no backups in {where}", file=sys.stderr)
        return 1
    if not a.yes:
        print(f"would restore {source} over {db}; stop the server, then run again with --yes", file=sys.stderr)
        return 1
    kept = restore(db, source)
    print(f"restored {source}; the previous database is kept as {kept}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

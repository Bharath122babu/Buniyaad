"""A 24-hour result cache in front of any web search adapter, so a repeated query costs nothing.

``CachedSearch(adapter, path)`` has the adapter's shape (``name`` and ``search(query, limit, site)``), so it can
be handed to ``ff.tools.web.tools.specs`` (the runtime's DeviceHub takes it as its search adapter) wherever the
plain adapter went. Entries are keyed by provider, normalised query (case and spacing) and site. A miss asks the
adapter for 10 results (one page, whatever the limit) and serves smaller limits from them; failures are not
cached. Storage is a SQLite file when ``path`` is given (shared between processes, survives restarts), else this
process's memory. Approval is unchanged: ``web.search`` still asks the founder before each query, cached or not,
because the tool cannot know beforehand whether the answer will come from the cache.

``FF_WEB_SEARCH_CACHE``: a file path for the SQLite cache, ``off`` for no cache, unset for an in-memory cache.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from .search import SearchAdapter, adapter_from_env

TTL_SECONDS = 24 * 3600
FETCH_LIMIT = 10
MAX_ENTRIES = 5000


def cache_key(provider: str, query: str, site: str | None) -> str:
    normal = re.sub(r"\s+", " ", query or "").strip().casefold()
    return hashlib.sha256(f"{provider}\0{normal}\0{(site or '').strip().lower()}".encode()).hexdigest()


class CachedSearch:
    def __init__(self, adapter: SearchAdapter, path: str | Path | None = None, *, ttl: float = TTL_SECONDS,
                 clock: Callable[[], float] = time.time, max_entries: int = MAX_ENTRIES):
        self.adapter = adapter
        self.name = adapter.name
        self.ttl = ttl
        self.clock = clock
        self.max_entries = max_entries
        self.path = Path(path) if path else None
        self.stats = {"hits": 0, "misses": 0}
        self._memory: dict[str, tuple[float, list[dict[str, str]]]] = {}
        self._lock = threading.Lock()
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._db() as db:
                db.execute("CREATE TABLE IF NOT EXISTS results (key TEXT PRIMARY KEY, provider TEXT NOT NULL, "
                           "query TEXT NOT NULL, site TEXT, results TEXT NOT NULL, at REAL NOT NULL)")

    def _db(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.execute("PRAGMA journal_mode=WAL")
        return db

    def _get(self, key: str) -> list[dict[str, str]] | None:
        now = self.clock()
        if self.path is None:
            with self._lock:
                hit = self._memory.get(key)
            return hit[1] if hit and now - hit[0] < self.ttl else None
        db = self._db()
        try:
            row = db.execute("SELECT results, at FROM results WHERE key = ?", (key,)).fetchone()
        finally:
            db.close()
        if row is None or now - float(row[1]) >= self.ttl:
            return None
        try:
            return json.loads(row[0])
        except ValueError:
            return None

    def _put(self, key: str, query: str, site: str | None, results: list[dict[str, str]]) -> None:
        now = self.clock()
        if self.path is None:
            with self._lock:
                self._memory[key] = (now, results)
                if len(self._memory) > self.max_entries:
                    for old in sorted(self._memory, key=lambda k: self._memory[k][0])[:len(self._memory) // 10 + 1]:
                        del self._memory[old]
            return
        db = self._db()
        try:
            with db:
                db.execute("INSERT OR REPLACE INTO results (key, provider, query, site, results, at) "
                           "VALUES (?, ?, ?, ?, ?, ?)", (key, self.name, query[:500], site, json.dumps(results), now))
                db.execute("DELETE FROM results WHERE at < ?", (now - self.ttl,))
                db.execute("DELETE FROM results WHERE key IN (SELECT key FROM results ORDER BY at DESC "
                           "LIMIT -1 OFFSET ?)", (self.max_entries,))
        finally:
            db.close()

    def search(self, query: str, limit: int = 5, site: str | None = None) -> list[dict[str, str]]:
        key = cache_key(self.name, query, site)
        cached = self._get(key)
        if cached is not None:
            self.stats["hits"] += 1
            return cached[:max(1, limit)]
        self.stats["misses"] += 1
        results = self.adapter.search(query, FETCH_LIMIT, site)
        self._put(key, query, site, results)
        return results[:max(1, limit)]


def cached_adapter_from_env(env: Mapping[str, str] | None = None,
                            cache_path: str | Path | None = None) -> SearchAdapter | None:
    """The FF_WEB_SEARCH_PROVIDER adapter behind the FF_WEB_SEARCH_CACHE cache (None when search is off)."""
    e = os.environ if env is None else env
    adapter = adapter_from_env(e)
    if adapter is None:
        return None
    setting = str(cache_path) if cache_path else e.get("FF_WEB_SEARCH_CACHE", "").strip()
    if setting.lower() == "off":
        return adapter
    return CachedSearch(adapter, setting or None)

"""Job queue and build worker (design v3, B13).

Builds run off the request path. A build job loads the newest state,
compiles it with the prior run records, and writes each node event to
build_events, which the SSE endpoint streams. Between graph levels it
checks for a newer approved version; if there is one, the build is marked
superseded (finished nodes stay in the memo) and a fresh build is queued.
Only one build per business runs at a time.
"""
from __future__ import annotations

import secrets
import threading
import time
import traceback
from typing import Any

from sqlalchemy import func, select

from . import db
from .compiler import build
from .service import Services
from .store import SqlMemo

MAX_ATTEMPTS = 3
TERMINAL_EVENTS = ("build_done", "build_failed", "build_superseded")


def enqueue_build(svc: Services, business_id: str, mode: str = "incremental") -> str:
    version, _ = svc.store.get_state(business_id)
    build_id = svc.store.create_build(business_id, version, mode, status="queued")
    with svc.sessions.begin() as s:
        s.add(db.JobRow(id=f"j_{secrets.token_hex(8)}", kind="build", business_id=business_id,
                        payload={"build_id": build_id, "mode": mode}))
    return build_id


class Worker:
    def __init__(self, svc: Services, name: str | None = None, poll_s: float = 0.25):
        self.svc = svc
        self.name = name or f"worker-{secrets.token_hex(3)}"
        self.poll_s = poll_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- claiming ------------------------------------------------------------

    def _claim(self) -> db.JobRow | None:
        with self.svc.sessions.begin() as s:
            running = {b for (b,) in s.execute(select(db.JobRow.business_id).where(db.JobRow.status == "running"))}
            q = (select(db.JobRow).where(db.JobRow.status == "queued", db.JobRow.run_after <= db.utcnow())
                 .order_by(db.JobRow.created_at, db.JobRow.id))
            if s.bind.dialect.name == "postgresql":
                q = q.with_for_update(skip_locked=True)
            for job in s.scalars(q):
                if job.business_id in running:
                    continue  # one build per business
                job.status, job.locked_by, job.locked_at = "running", self.name, db.utcnow()
                job.attempts += 1
                s.flush()
                s.expunge(job)
                return job
        return None

    def run_once(self) -> bool:
        """Run one job if any is ready. Returns whether a job ran."""
        job = self._claim()
        if job is None:
            return False
        try:
            if job.kind == "build":
                self._run_build(job.payload["build_id"], job.payload.get("mode", "incremental"), job.business_id)
            else:
                raise ValueError(f"unknown job kind {job.kind}")
            self._finish(job.id, "done")
        except Exception as exc:
            retry = job.attempts < MAX_ATTEMPTS
            self._finish(job.id, "queued" if retry else "failed", f"{type(exc).__name__}: {exc}",
                         backoff_s=2 ** job.attempts if retry else 0)
            if not retry:
                self._event(job.payload.get("build_id"), "build_failed", {"error": type(exc).__name__})
                self.svc.store.set_build_status(job.payload["build_id"], "failed")
            traceback.print_exc()
        return True

    def drain(self, limit: int = 50) -> int:
        n = 0
        while n < limit and self.run_once():
            n += 1
        return n

    def _finish(self, job_id: str, status: str, error: str | None = None, backoff_s: float = 0) -> None:
        from datetime import timedelta
        with self.svc.sessions.begin() as s:
            job = s.get(db.JobRow, job_id)
            job.status, job.error, job.locked_by = status, error, None
            if status == "queued":
                job.run_after = db.utcnow() + timedelta(seconds=backoff_s)

    # ---- the build -----------------------------------------------------------

    def _event(self, build_id: str | None, type_: str, payload: dict[str, Any]) -> None:
        if build_id is None:
            return
        with self.svc.sessions.begin() as s:
            seq = (s.scalar(select(func.max(db.BuildEventRow.seq)).where(db.BuildEventRow.build_id == build_id)) or 0) + 1
            s.add(db.BuildEventRow(build_id=build_id, seq=seq, type=type_, payload=payload))

    def _run_build(self, build_id: str, mode: str, business_id: str) -> None:
        store = self.svc.store
        version, state = store.get_state(business_id)
        store.set_build_status(build_id, "running", version)
        self._event(build_id, "build_started", {"version": version, "mode": mode})

        def should_stop() -> bool:
            return store.get_state(business_id)[0] > version

        ctx = self.svc.context(emit=lambda t, p: self._event(build_id, t, p))
        uses_before = sum(self.svc.facts.uses.values())
        result = build(self.svc.graph, state, prior=store.prior_records(business_id),
                       memo=SqlMemo(self.svc.sessions, business_id), mode=mode, ctx=ctx, should_stop=should_stop)
        facts_reused = sum(self.svc.facts.uses.values()) - uses_before
        if result.superseded:
            store.finish_build(build_id, version, result, "superseded")
            enqueue_build(self.svc, business_id, mode)
            return
        full_tokens = _full_rerun_tokens(store, business_id, result)
        stats = result.stats | {"facts_reused": facts_reused, "tokens_full_rerun_estimate": full_tokens}
        result_stats = stats
        store.finish_build(build_id, version, result, "done")
        with self.svc.sessions.begin() as s:
            s.get(db.BuildRow, build_id).stats = result_stats
        self._event(build_id, "build_done", result_stats)

    # ---- background thread ------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return

        def loop() -> None:
            while not self._stop.is_set():
                try:
                    ran = self.run_once()
                except Exception:
                    traceback.print_exc()
                    ran = False
                if not ran:
                    self._stop.wait(self.poll_s)

        self._thread = threading.Thread(target=loop, name=self.name, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
            self._thread = None


def _full_rerun_tokens(store, business_id: str, result) -> int:
    """Tokens a full rerun would use: for each node, its tokens on the last run that actually ran it."""
    last_ran: dict[str, int] = {}
    with store._sessions() as s:
        rows = s.scalars(select(db.DerivationRunRow).where(db.DerivationRunRow.business_id == business_id,
                                                           db.DerivationRunRow.outcome.in_(("ran", "cutoff")))
                         .order_by(db.DerivationRunRow.id))
        for r in rows:
            last_ran[r.node_id] = r.tokens_in + r.tokens_out
    for rec in result.records.values():
        if rec.outcome.value in ("ran", "cutoff"):
            last_ran[rec.node_id] = rec.tokens_in + rec.tokens_out
    return sum(last_ran.values())


def wait_events(svc: Services, build_id: str, after_seq: int = 0, timeout_s: float = 120.0,
                poll_s: float = 0.25):
    """Yield build events after `after_seq` until a terminal event or the timeout."""
    deadline = time.monotonic() + timeout_s
    seq = after_seq
    while time.monotonic() < deadline:
        with svc.sessions() as s:
            rows = list(s.scalars(select(db.BuildEventRow).where(db.BuildEventRow.build_id == build_id,
                                                                 db.BuildEventRow.seq > seq)
                                  .order_by(db.BuildEventRow.seq)))
        for r in rows:
            seq = r.seq
            yield {"seq": r.seq, "type": r.type, "payload": r.payload}
            if r.type in TERMINAL_EVENTS:
                return
        time.sleep(poll_s)


def build_inline(svc: Services, business_id: str, mode: str = "incremental") -> dict[str, Any]:
    """Run a build now, in this thread (used by what-if compare, the demo seed and tests)."""
    version, _ = svc.store.get_state(business_id)
    build_id = svc.store.create_build(business_id, version, mode, status="queued")
    Worker(svc)._run_build(build_id, mode, business_id)
    return svc.store.get_build(build_id)

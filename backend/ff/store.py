"""State store and build store (design v3, B1, B2, B4).

Only this module writes the state tables. Every approved change is one
transaction that appends a hash-chained event, writes a new snapshot and
bumps the business version; nothing is ever rewritten.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from . import db
from .compiler import BuildResult, Outcome, RunRecord
from .hashing import sha256
from .state import invariants, patches, schema
from .state.invariants import Issue

CONSENT_VERSION = "2026-12-29"
PROPOSAL_TTL = timedelta(hours=24)
REVERT_WINDOW = timedelta(minutes=10)
PATCH_SOURCES = ("interviewer", "form", "test", "fork", "system")
GENESIS_HASH = "0" * 64


class StoreError(Exception):
    code = "store.error"
    status = 400

    def __init__(self, message: str, issues: list[Issue] | None = None):
        super().__init__(message)
        self.issues = issues or []


class NotFound(StoreError):
    code, status = "not_found", 404


class Forbidden(StoreError):
    code, status = "forbidden", 403


class InvalidPatch(StoreError):
    code, status = "patch.invalid", 422


class NeedsConfirmation(StoreError):
    code, status = "patch.needs_confirmation", 409


class Conflict(StoreError):
    code, status = "conflict", 409


def _id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


@dataclass
class PatchView:
    id: str
    business_id: str
    base_version: int
    ops: list[dict[str, Any]]
    source: str
    status: str
    applied_version: int | None
    warnings: list[dict[str, str]]

    @classmethod
    def of(cls, row: db.PatchRow, warnings: list[Issue] | None = None) -> "PatchView":
        return cls(row.id, row.business_id, row.base_version, row.ops, row.source, row.status,
                   row.applied_version, [w.as_dict() for w in warnings or []])


class Store:
    def __init__(self, sessions: sessionmaker):
        self._sessions = sessions

    # ---- founders and sessions ----------------------------------------

    def create_founder(self, language: str = "hi") -> tuple[str, str]:
        """Record consent and open a session. Returns (founder_id, session token)."""
        founder_id = _id("f")
        token = secrets.token_urlsafe(32)
        with self._sessions.begin() as s:
            s.add(db.FounderRow(id=founder_id, language=language, consent_version=CONSENT_VERSION))
            s.flush()
            s.add(db.SessionRow(token_hash=sha256("session", token), founder_id=founder_id))
        return founder_id, token

    def founder_exists(self, founder_id: str) -> bool:
        with self._sessions() as s:
            return s.get(db.FounderRow, founder_id) is not None

    def founder_for_token(self, token: str) -> str | None:
        with self._sessions() as s:
            row = s.get(db.SessionRow, sha256("session", token))
            return row.founder_id if row else None

    def delete_founder(self, founder_id: str) -> None:
        with self._sessions.begin() as s:
            row = s.get(db.FounderRow, founder_id)
            if row is None:
                raise NotFound("founder not found")
            business_ids = [b.id for b in s.scalars(select(db.BusinessRow).where(db.BusinessRow.founder_id == founder_id))]
            for bid in business_ids:
                for model in (db.MemoRow, db.DerivationRunRow):
                    for r in s.scalars(select(model).where(model.business_id == bid)):
                        s.delete(r)
            s.delete(row)  # cascades to sessions, businesses, events, snapshots, patches, builds

    # ---- businesses and state -----------------------------------------

    def create_business(self, founder_id: str, language: str = "hi") -> tuple[str, dict[str, Any]]:
        business_id = _id("b")
        state = schema.empty_state(business_id, language)  # type: ignore[arg-type]
        with self._sessions.begin() as s:
            biz = db.BusinessRow(id=business_id, founder_id=founder_id, head_version=0,
                                 last_event_hash=GENESIS_HASH, event_seq=0)
            s.add(biz)
            s.flush()
            self._append_event(s, biz, "business_created", {"language": language}, "founder")
            s.add(db.SnapshotRow(business_id=business_id, version=0, state=state, state_hash=sha256(state)))
        return business_id, state

    def launch(self, bid, raw_ops, mode, brief, stock, digest):
        """One confirmed launch, including stock, in one transaction."""
        from .ledger import today_local
        with self._sessions.begin() as s:
            biz = s.get(db.BusinessRow, bid, with_for_update=True)
            launch = s.get(db.LaunchRow, bid)
            if launch and launch.request_hash == digest:
                return
            if biz.head_version or launch:
                raise Conflict("This business already has a plan. Create another or open its plan.")
            base = s.get(db.SnapshotRow, (bid, 0)).state
            ops, inverse, issues = self._dry_run(base, raw_ops)
            state, _ = patches.apply(base, ops)
            if invariants.errors(issues) or schema.missing_required(state):
                raise InvalidPatch("Check business details.", issues)
            biz.head_version = state["version"] = 1
            pid = _id("p")
            s.add(db.PatchRow(id=pid, business_id=bid, base_version=0, ops=raw_ops,
                              inverse_ops=patches.dump_ops(inverse), source="form", status="approved",
                              applied_version=1, decided_at=db.utcnow(), rationale="Confirmed business setup"))
            self._append_event(s, biz, "patch_approved", {"patch_id": pid, "ops": raw_ops, "version": 1}, "founder")
            s.add(db.SnapshotRow(business_id=bid, version=1, state=state, state_hash=sha256(state)))
            s.add(db.LaunchRow(business_id=bid, mode=mode, brief=brief, request_hash=digest))
            if stock:
                s.add(db.StockRow(business_id=bid, product="first", available=stock))
                s.add(db.ShopAction(business_id=bid, key=_id("open"), date=today_local().isoformat(),
                                    data={"kind":"add","product":"first","qty":stock},
                                    label=state["products"][0]["name"]["en"]))

    def owner_of(self, business_id: str) -> str:
        with self._sessions() as s:
            biz = s.get(db.BusinessRow, business_id)
            if biz is None:
                raise NotFound("business not found")
            return biz.founder_id

    def authorize(self, founder_id: str, business_id: str) -> None:
        if self.owner_of(business_id) != founder_id:
            raise Forbidden("not your business")

    def get_state(self, business_id: str, version: int | None = None) -> tuple[int, dict[str, Any]]:
        with self._sessions() as s:
            biz = s.get(db.BusinessRow, business_id)
            if biz is None:
                raise NotFound("business not found")
            v = biz.head_version if version is None else version
            snap = s.get(db.SnapshotRow, (business_id, v))
            if snap is None:
                raise NotFound(f"version {v} not found")
            return v, snap.state

    # ---- patches -------------------------------------------------------

    def propose(self, business_id: str, base_version: int, raw_ops: list[dict[str, Any]], source: str,
                rationale: str | None = None, ref: str | None = None,
                assumption_id: str | None = None) -> PatchView:
        if source not in PATCH_SOURCES:
            raise InvalidPatch(f"unknown patch source {source!r}")
        _, base = self.get_state(business_id, base_version)
        ops, _, issues = self._dry_run(base, raw_ops)
        if invariants.errors(issues):
            raise InvalidPatch("patch breaks the state's rules", invariants.errors(issues))
        with self._sessions.begin() as s:
            if assumption_id:
                # One open proposal per assumption: a newer one replaces the older.
                for old in s.scalars(select(db.PatchRow).where(
                        db.PatchRow.business_id == business_id, db.PatchRow.assumption_id == assumption_id,
                        db.PatchRow.status == "proposed")):
                    old.status = "expired"
                    old.decided_at = db.utcnow()
            row = db.PatchRow(id=_id("p"), business_id=business_id, base_version=base_version,
                              ops=patches.dump_ops(ops), source=source, ref=ref,
                              assumption_id=assumption_id, rationale=rationale, status="proposed")
            s.add(row)
        return PatchView.of(row, invariants.warnings(issues))

    def open_proposal(self, business_id: str, assumption_id: str) -> PatchView | None:
        with self._sessions() as s:
            row = s.scalars(select(db.PatchRow).where(
                db.PatchRow.business_id == business_id, db.PatchRow.assumption_id == assumption_id,
                db.PatchRow.status == "proposed").order_by(db.PatchRow.created_at.desc())).first()
            if row is None or db.utcnow() - row.created_at > PROPOSAL_TTL:
                return None
            return PatchView.of(row)

    def get_patch(self, patch_id: str) -> PatchView:
        with self._sessions() as s:
            row = s.get(db.PatchRow, patch_id)
            if row is None:
                raise NotFound("patch not found")
            return PatchView.of(row)

    def decide(self, patch_id: str, decision: str, confirm_warnings: bool = False,
               edits: list[dict[str, Any]] | None = None) -> PatchView:
        """Approve or reject a proposed patch. Edits supersede it with a new patch, then approve that."""
        if decision not in ("approve", "reject"):
            raise InvalidPatch("decision must be approve or reject")
        if edits is not None:
            if decision != "approve":
                raise InvalidPatch("edits come with an approval")
            original = self.get_patch(patch_id)
            if original.status != "proposed":
                raise Conflict(f"patch is {original.status}")
            replacement = self.propose(original.business_id, original.base_version, edits, original.source)
            with self._sessions.begin() as s:
                row = s.get(db.PatchRow, patch_id)
                row.status, row.superseded_by, row.decided_at = "superseded", replacement.id, db.utcnow()
            patch_id = replacement.id

        self._expire_if_stale(patch_id)
        with self._sessions.begin() as s:
            row = s.get(db.PatchRow, patch_id)
            if row is None:
                raise NotFound("patch not found")
            if row.status != "proposed":
                raise Conflict(f"patch is {row.status}")
            if decision == "reject":
                row.status, row.decided_at = "rejected", db.utcnow()
                return PatchView.of(row)

            biz = s.get(db.BusinessRow, row.business_id, with_for_update=True)
            head = s.get(db.SnapshotRow, (biz.id, biz.head_version)).state
            try:
                ops, inverse, issues = self._dry_run(head, row.ops)
            except InvalidPatch as exc:
                # The patch was valid on its base version but no longer applies to the head.
                raise Conflict("patch no longer applies to the current version", exc.issues) from exc
            if invariants.errors(issues):
                raise InvalidPatch("patch breaks the state's rules", invariants.errors(issues))
            if invariants.warnings(issues) and not confirm_warnings:
                raise NeedsConfirmation("patch needs her confirmation", invariants.warnings(issues))

            new_state, _ = patches.apply(head, ops)
            version = biz.head_version + 1
            new_state["version"] = version
            self._append_event(s, biz, "patch_approved",
                               {"patch_id": row.id, "ops": row.ops, "version": version}, "founder")
            s.add(db.SnapshotRow(business_id=biz.id, version=version, state=new_state,
                                 state_hash=sha256(new_state)))
            biz.head_version = version
            row.status, row.applied_version, row.decided_at = "approved", version, db.utcnow()
            row.inverse_ops = patches.dump_ops(inverse)
            return PatchView.of(row, invariants.warnings(issues))

    def _expire_if_stale(self, patch_id: str) -> None:
        # Its own transaction, so the expiry is kept even though the caller then raises.
        with self._sessions.begin() as s:
            row = s.get(db.PatchRow, patch_id)
            if row is not None and row.status == "proposed" and db.utcnow() - row.created_at > PROPOSAL_TTL:
                row.status, row.decided_at = "expired", db.utcnow()

    def revert(self, patch_id: str) -> int:
        """Undo an approved patch within the revert window, as a new version."""
        with self._sessions.begin() as s:
            row = s.get(db.PatchRow, patch_id)
            if row is None:
                raise NotFound("patch not found")
            if row.status != "approved":
                raise Conflict(f"patch is {row.status}")
            if db.utcnow() - row.decided_at > REVERT_WINDOW:
                raise Conflict("revert window has passed")
            biz = s.get(db.BusinessRow, row.business_id, with_for_update=True)
            head = s.get(db.SnapshotRow, (biz.id, biz.head_version)).state
            try:
                inverse = patches.parse_ops(row.inverse_ops or [])
                new_state, _ = patches.apply(head, inverse)
            except (patches.PatchError, ValueError) as exc:
                raise Conflict("a later change touched the same fields; revert it first") from exc
            if invariants.errors(invariants.check({**new_state, "version": biz.head_version})):
                raise Conflict("reverting would break the state's rules")
            version = biz.head_version + 1
            new_state["version"] = version
            self._append_event(s, biz, "patch_reverted", {"patch_id": row.id, "version": version}, "founder")
            s.add(db.SnapshotRow(business_id=biz.id, version=version, state=new_state,
                                 state_hash=sha256(new_state)))
            biz.head_version = version
            row.status = "reverted"
            return version

    def _dry_run(self, doc: dict[str, Any], raw_ops: list[dict[str, Any]]):
        try:
            ops = patches.parse_ops(raw_ops)
            new_state, inverse = patches.apply(doc, ops)
        except patches.PatchError as exc:
            raise InvalidPatch(str(exc), [exc.issue()]) from exc
        except ValueError as exc:  # pydantic validation of op shapes
            raise InvalidPatch("malformed patch operation", [Issue("", "patch.malformed", "error", str(exc))]) from exc
        return ops, inverse, invariants.check(new_state)

    # ---- events --------------------------------------------------------

    def _append_event(self, s: Session, biz: db.BusinessRow, type_: str, payload: dict[str, Any], actor: str) -> None:
        seq = biz.event_seq + 1
        digest = sha256(biz.last_event_hash, biz.id, seq, type_, payload, actor)
        s.add(db.EventRow(business_id=biz.id, seq=seq, type=type_, payload=payload, actor=actor,
                          prev_hash=biz.last_event_hash, hash=digest))
        biz.event_seq, biz.last_event_hash = seq, digest

    def verify_chain(self, business_id: str) -> bool:
        with self._sessions() as s:
            prev = GENESIS_HASH
            for e in s.scalars(select(db.EventRow).where(db.EventRow.business_id == business_id)
                               .order_by(db.EventRow.seq)):
                if e.prev_hash != prev or e.hash != sha256(prev, business_id, e.seq, e.type, e.payload, e.actor):
                    return False
                prev = e.hash
            return True

    def events(self, business_id: str) -> list[dict[str, Any]]:
        with self._sessions() as s:
            return [{"seq": e.seq, "type": e.type, "payload": e.payload, "actor": e.actor,
                     "at": e.created_at.isoformat()}
                    for e in s.scalars(select(db.EventRow).where(db.EventRow.business_id == business_id)
                                       .order_by(db.EventRow.seq))]

    # ---- builds --------------------------------------------------------

    def prior_records(self, business_id: str) -> dict[str, RunRecord]:
        """Each node's latest run that produced an output, for incremental builds."""
        with self._sessions() as s:
            rows = s.scalars(select(db.DerivationRunRow).where(db.DerivationRunRow.business_id == business_id)
                             .order_by(db.DerivationRunRow.id))
            latest: dict[str, RunRecord] = {}
            for r in rows:
                rec = RunRecord(r.node_id, r.node_version, r.inputs_hash, Outcome(r.outcome),
                                r.output, r.output_hash, r.detail or {}, r.ms, r.tokens_in, r.tokens_out)
                if rec.outcome.has_output or r.node_id not in latest:
                    latest[r.node_id] = rec
            return latest

    def save_build(self, business_id: str, version: int, mode: str, result: BuildResult) -> str:
        """Record a build that already ran (used by tests and by inline callers)."""
        build_id = self.create_build(business_id, version, mode, status="running")
        self.finish_build(build_id, version, result, "superseded" if result.superseded else "done")
        return build_id

    def create_build(self, business_id: str, version: int, mode: str, status: str = "queued") -> str:
        build_id = _id("bd")
        with self._sessions.begin() as s:
            s.add(db.BuildRow(id=build_id, business_id=business_id, version=version, mode=mode,
                              status=status, derived={}, stats={}))
        return build_id

    def set_build_status(self, build_id: str, status: str, version: int | None = None) -> None:
        with self._sessions.begin() as s:
            row = s.get(db.BuildRow, build_id)
            row.status = status
            if version is not None:
                row.version = version

    def finish_build(self, build_id: str, version: int, result: BuildResult, status: str) -> None:
        with self._sessions.begin() as s:
            row = s.get(db.BuildRow, build_id)
            row.version, row.status, row.derived, row.stats = version, status, result.derived, result.stats
            for rec in result.records.values():
                s.add(db.DerivationRunRow(build_id=build_id, business_id=row.business_id, version=version,
                                          node_id=rec.node_id, node_version=rec.node_version,
                                          inputs_hash=rec.inputs_hash, output_hash=rec.output_hash,
                                          output=rec.output, outcome=rec.outcome.value, detail=rec.detail,
                                          ms=rec.ms, tokens_in=rec.tokens_in, tokens_out=rec.tokens_out))

    def get_build(self, build_id: str) -> dict[str, Any]:
        with self._sessions() as s:
            b = s.get(db.BuildRow, build_id)
            if b is None:
                raise NotFound("build not found")
            nodes = [{"node": r.node_id, "outcome": r.outcome, "inputs_hash": r.inputs_hash,
                      "output_hash": r.output_hash, "ms": r.ms, "detail": r.detail,
                      "tokens_in": r.tokens_in, "tokens_out": r.tokens_out}
                     for r in s.scalars(select(db.DerivationRunRow).where(db.DerivationRunRow.build_id == build_id)
                                        .order_by(db.DerivationRunRow.id))]
            return {"build_id": b.id, "business_id": b.business_id, "version": b.version, "mode": b.mode,
                    "status": b.status, "stats": b.stats, "derived": b.derived, "nodes": nodes}

    def latest_build(self, business_id: str, version: int | None = None) -> dict[str, Any] | None:
        with self._sessions() as s:
            q = select(db.BuildRow).where(db.BuildRow.business_id == business_id,
                                          db.BuildRow.status.in_(("done", "superseded")))
            if version is not None:
                q = q.where(db.BuildRow.version == version)
            b = s.scalars(q.order_by(db.BuildRow.created_at.desc(), db.BuildRow.id.desc())).first()
            return None if b is None else {"build_id": b.id, "version": b.version, "derived": b.derived,
                                           "stats": b.stats, "status": b.status}


    def built_versions(self, business_id: str) -> list[int]:
        """State versions that have a finished build, oldest first."""
        with self._sessions() as s:
            q = select(db.BuildRow.version).where(db.BuildRow.business_id == business_id,
                                                  db.BuildRow.status.in_(("done", "superseded"))).distinct()
            return sorted(s.scalars(q))


class SqlMemo:
    """Memo scoped to one business, so no founder's outputs are shared with another."""

    def __init__(self, sessions: sessionmaker, business_id: str):
        self._sessions, self._bid = sessions, business_id

    def get(self, key: str):
        with self._sessions() as s:
            row = s.get(db.MemoRow, (self._bid, key))
            return None if row is None else (row.output, row.output_hash)

    def put(self, key: str, output: Any, output_hash: str) -> None:
        with self._sessions.begin() as s:
            if s.get(db.MemoRow, (self._bid, key)) is None:
                s.add(db.MemoRow(business_id=self._bid, key=key, output=output, output_hash=output_hash))

"""What-if forks (design v3, F3 flow 5).

A fork is a business with a parent: a copy of her current plan that she can
change freely. Comparing builds both and lines up the key numbers. Adopting
turns the differences into one patch on her real business, which she then
approves like any other change.
"""
from __future__ import annotations

import copy
import secrets
from typing import Any

from sqlalchemy import select

from . import db
from .hashing import sha256
from .service import Services
from .store import Forbidden, NotFound, StoreError

SECTIONS = ("founder", "idea", "money", "products", "segments", "channels", "plan", "assumptions")
LABELS = {
    "rent_stall": {"hi": "ठेला या स्टॉल लगाएँ", "en": "Rent a stall"},
    "raise_price": {"hi": "दाम ₹5 बढ़ाएँ", "en": "Raise prices by Rs 5"},
    "add_product": {"hi": "एक और चीज़ जोड़ें", "en": "Add a product"},
    "small_loan": {"hi": "छोटा लोन लें", "en": "Take a small loan"},
    "custom": {"hi": "मेरा अपना बदलाव", "en": "My own change"},
}


def _guess(value: Any) -> dict[str, Any]:
    return {"value": value, "source": "guess"}


def template_ops(template: str, state: dict[str, Any]) -> list[dict[str, Any]]:
    """Starting changes for each what-if; every number is a labelled guess she can edit."""
    products = state.get("products", [])
    if template == "rent_stall":
        return [{"op": "replace", "path": "/idea/mode", "value": "stall"},
                {"op": "add", "path": "/plan/fixed_costs/-",
                 "value": {"item": "stall rent", "amount": _guess(300_000), "per": "month"}}]
    if template == "raise_price":
        return [{"op": "replace", "path": f"/products/{i}/price/value", "value": p["price"]["value"] + 500}
                for i, p in enumerate(products) if p.get("price")]
    if template == "add_product":
        pid = next(f"item{n}" for n in range(2, 99) if f"item{n}" not in {p["id"] for p in products})
        return [{"op": "add", "path": "/products/-", "value": {
                    "id": pid, "name": {"hi": "नई चीज़", "en": "New item"}, "unit": "piece",
                    "inputs": [{"item": "materials", "amount": _guess(1500), "per": "unit"}],
                    "price": _guess(3000), "prep_minutes": _guess(5)}},
                {"op": "add", "path": f"/plan/daily_units/{pid}", "value": _guess(10)}]
    if template == "small_loan":
        savings = state.get("money", {}).get("savings", {}).get("value", 0)
        return [{"op": "replace", "path": "/money/savings", "value": _guess(savings + 5_000_000)},
                {"op": "replace", "path": "/money/loan_need", "value": "small"}]
    raise StoreError(f"unknown what-if template {template!r}")


class Forks:
    def __init__(self, svc: Services):
        self.svc = svc

    def create(self, founder_id: str, business_id: str, template: str) -> dict[str, Any]:
        store = self.svc.store
        store.authorize(founder_id, business_id)
        version, state = store.get_state(business_id)
        ops = template_ops(template, state)
        fork_id = f"b_{secrets.token_hex(8)}"
        fork_state = copy.deepcopy(state)
        fork_state.update({"business_id": fork_id, "version": 0, "derived": {}})
        with self.svc.sessions.begin() as s:
            biz = db.BusinessRow(id=fork_id, founder_id=founder_id, head_version=0, last_event_hash="0" * 64,
                                 event_seq=0, parent_business_id=business_id, fork_label=template)
            s.add(biz)
            s.flush()
            store._append_event(s, biz, "fork_created", {"parent": business_id, "parent_version": version,
                                                         "template": template}, "founder")
            s.add(db.SnapshotRow(business_id=fork_id, version=0, state=fork_state, state_hash=sha256(fork_state)))
        if ops:
            self.patch(founder_id, fork_id, ops)
        return {"fork_id": fork_id, "parent_id": business_id, "template": template,
                "label": LABELS.get(template, LABELS["custom"])}

    def _fork_row(self, fork_id: str) -> db.BusinessRow:
        with self.svc.sessions() as s:
            row = s.get(db.BusinessRow, fork_id)
            if row is None or row.parent_business_id is None:
                raise NotFound("what-if not found")
            s.expunge(row)
            return row

    def patch(self, founder_id: str, fork_id: str, ops: list[dict[str, Any]]) -> int:
        """Her edits inside a what-if apply at once: nothing outside the what-if changes."""
        row = self._fork_row(fork_id)
        if row.founder_id != founder_id:
            raise Forbidden("not your what-if")
        version, _ = self.svc.store.get_state(fork_id)
        p = self.svc.store.propose(fork_id, version, ops, "fork")
        return self.svc.store.decide(p.id, "approve", confirm_warnings=True).applied_version or version

    def list(self, founder_id: str, business_id: str) -> list[dict[str, Any]]:
        with self.svc.sessions() as s:
            rows = s.scalars(select(db.BusinessRow).where(db.BusinessRow.parent_business_id == business_id,
                                                          db.BusinessRow.founder_id == founder_id))
            return [{"fork_id": r.id, "template": r.fork_label, "label": LABELS.get(r.fork_label or "custom",
                     LABELS["custom"])} for r in rows]

    def compare(self, founder_id: str, business_id: str, fork_id: str) -> dict[str, Any]:
        from .jobs import build_inline
        row = self._fork_row(fork_id)
        if row.founder_id != founder_id or row.parent_business_id != business_id:
            raise Forbidden("not your what-if")
        out = {}
        for key, bid in (("current", business_id), ("what_if", fork_id)):
            version, _ = self.svc.store.get_state(bid)
            b = self.svc.store.latest_build(bid, version) or build_inline(self.svc, bid)
            d = b["derived"]
            out[key] = {
                "version": version,
                "startup_total": (d.get("startup_budget") or {}).get("total"),
                "monthly_profit": (d.get("monthly_pnl") or {}).get("profit"),
                "breakeven_units": (d.get("breakeven") or {}).get("units_per_day"),
                "runway_months": (d.get("runway") or {}).get("months"),
                "self_sustaining": (d.get("runway") or {}).get("self_sustaining"),
            }
        out["deltas"] = {k: (out["what_if"][k] - out["current"][k])
                         if isinstance(out["what_if"][k], int) and isinstance(out["current"][k], int) else None
                         for k in ("startup_total", "monthly_profit", "breakeven_units", "runway_months")}
        out["label"] = LABELS.get(row.fork_label or "custom", LABELS["custom"])
        return out

    def adopt(self, founder_id: str, fork_id: str):
        """One patch on her real business with the what-if's changes; she approves it as usual."""
        row = self._fork_row(fork_id)
        if row.founder_id != founder_id:
            raise Forbidden("not your what-if")
        parent = row.parent_business_id
        version, main = self.svc.store.get_state(parent)
        _, fork = self.svc.store.get_state(fork_id)
        ops = []
        for key in SECTIONS:
            if main.get(key) != fork.get(key):
                if key in fork:
                    ops.append({"op": "add" if key not in main else "replace", "path": f"/{key}", "value": fork[key]})
        if not ops:
            raise StoreError("the what-if is the same as your plan")
        return self.svc.store.propose(parent, version, ops, "fork", rationale=f"what-if {row.fork_label}", ref=fork_id)

    def delete(self, founder_id: str, fork_id: str) -> None:
        row = self._fork_row(fork_id)
        if row.founder_id != founder_id:
            raise Forbidden("not your what-if")
        with self.svc.sessions.begin() as s:
            for model in (db.MemoRow, db.DerivationRunRow):
                for r in s.scalars(select(model).where(model.business_id == fork_id)):
                    s.delete(r)
            s.delete(s.get(db.BusinessRow, fork_id))

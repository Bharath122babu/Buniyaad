"""Daily ledger and Assumption CI (design v3, B9).

A sales entry is a draft until she hears it read back and confirms it.
Only confirmed entries feed the tests. Each test compares an observed
average over a window with the planned value. A red test proposes a
patch; it never changes her plan by itself. "Keep my number" snoozes that
test for 7 days.
"""
from __future__ import annotations

import os
import secrets
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select

from . import db, render
from .ai import AIError
from .service import Services
from .store import Conflict, NotFound, StoreError

EDIT_WINDOW_DAYS = 7
SNOOZE_DAYS = 7
SCALE_GREEN_DAYS = 14
SCALE_RUNWAY_MONTHS = 3


def today_local() -> date:
    return datetime.now(ZoneInfo(os.environ.get("FF_TZ", "Asia/Kolkata"))).date()


def _entry_json(r: db.LedgerEntryRow) -> dict[str, Any]:
    return {"entry_id": r.id, "date": r.date, "units": r.units, "sales_paise": r.sales_paise,
            "expenses_paise": r.expenses_paise, "via": r.via, "status": r.status, "confidence": r.confidence,
            "raw_text": r.raw_text}


class Ledger:
    def __init__(self, svc: Services):
        self.svc = svc

    # ---- entries -------------------------------------------------------------

    def _products(self, state: dict[str, Any]) -> list[dict[str, Any]]:
        return [{"id": p["id"], "name": p["name"], "price": (p.get("price") or {}).get("value")}
                for p in state.get("products", [])]

    def draft(self, business_id: str, *, text: str | None = None, audio: bytes | None = None,
              mime: str = "audio/webm", photo: bytes | None = None, fields: dict[str, Any] | None = None,
              entry_date: str | None = None, via: str | None = None) -> dict[str, Any]:
        _, state = self.svc.store.get_state(business_id)
        lang = state["founder"].get("language", "hi")
        products = self._products(state)
        raw_blob = None
        if fields is not None:
            units = {k: int(v) for k, v in (fields.get("units") or {}).items()}
            sales, expenses = fields.get("sales_paise"), fields.get("expenses_paise")
            confidence = {"all": 1.0}
            via = via or "keypad"
        else:
            try:
                if photo is not None:
                    raw_blob = self.svc.blobs.put(photo, "image/jpeg", business_id=business_id)
                    out = self.svc.ai.ledger_photo(photo, products, lang)
                    via = "photo"
                else:
                    if text is None:
                        heard = self.svc.speech.stt(audio or b"", mime, lang)  # type: ignore[arg-type]
                        text = heard.text
                    out = self.svc.ai.ledger_voice(text or "", products, lang)
                    via = via or "voice"
            except AIError:
                out = None
            units = dict(out.units) if out else {}
            sales = out.sales_paise if out else None
            expenses = out.expenses_paise if out else None
            confidence = dict(out.confidence) if out else {}
            if out and out.date == "yesterday" and entry_date is None:
                entry_date = (today_local() - timedelta(days=1)).isoformat()
        known = {p["id"] for p in products}
        units = {k: v for k, v in units.items() if k in known and v >= 0}
        if sales is None and units:
            prices = {p["id"]: p["price"] for p in products}
            if all(prices.get(k) is not None for k in units):
                sales = sum(n * prices[k] for k, n in units.items())
                confidence["sales_paise"] = 0.5  # calculated from her prices; she confirms it
        entry_date = entry_date or today_local().isoformat()
        date.fromisoformat(entry_date)
        row = db.LedgerEntryRow(id=f"l_{secrets.token_hex(6)}", business_id=business_id, date=entry_date,
                                units=units, sales_paise=sales, expenses_paise=expenses, via=via or "keypad",
                                raw_text=text, raw_blob=raw_blob, confidence=confidence, status="draft")
        with self.svc.sessions.begin() as s:
            s.add(row)
        said = self.readback(row, state, lang)
        from .conversation import Conversation
        entry = _entry_json(row)
        entry["readback"] = {"text": said, "audio_url": Conversation(self.svc).speak(said, lang, business_id)}
        entry["low_confidence"] = [k for k, c in confidence.items() if c < 0.6] or ([] if units or sales else ["all"])
        return entry

    def readback(self, row: db.LedgerEntryRow, state: dict[str, Any], lang: str) -> str:
        names = {p["id"]: (p["name"].get(lang) or next(iter(p["name"].values()))) for p in state.get("products", [])}
        bits = [f"{n} {names.get(pid, pid)}" for pid, n in row.units.items()]
        if row.sales_paise is not None:
            bits.append(("बिक्री " if lang == "hi" else "sales ") + render.money(row.sales_paise, lang))
        if row.expenses_paise:
            bits.append(("ख़र्चा " if lang == "hi" else "spent ") + render.money(row.expenses_paise, lang))
        day = "आज" if lang == "hi" else "Today"
        if row.date != today_local().isoformat():
            day = row.date
        if not bits:
            return "कुछ समझ नहीं आया, कृपया लिखकर बताएँ।" if lang == "hi" else "I couldn't read that; please type it."
        return f"{day}: {', '.join(bits)}। सही है?" if lang == "hi" else f"{day}: {', '.join(bits)}. Is that right?"

    def _get(self, s, entry_id: str) -> db.LedgerEntryRow:
        row = s.get(db.LedgerEntryRow, entry_id)
        if row is None:
            raise NotFound("ledger entry not found")
        return row

    def business_of(self, entry_id: str) -> str:
        with self.svc.sessions() as s:
            return self._get(s, entry_id).business_id

    def _apply_fields(self, row: db.LedgerEntryRow, fields: dict[str, Any], known: set[str]) -> None:
        if "units" in fields:
            units = {k: int(v) for k, v in fields["units"].items()}
            if any(k not in known or v < 0 for k, v in units.items()):
                raise StoreError("units refer to an unknown product or are negative")
            row.units = units
        for key in ("sales_paise", "expenses_paise"):
            if key in fields:
                value = fields[key]
                if value is not None and (not isinstance(value, int) or value < 0):
                    raise StoreError(f"{key} must be whole paise")
                setattr(row, key, value)
        if "date" in fields:
            date.fromisoformat(fields["date"])
            row.date = fields["date"]

    def confirm(self, entry_id: str, edits: dict[str, Any] | None = None) -> dict[str, Any]:
        business_id = self.business_of(entry_id)
        _, state = self.svc.store.get_state(business_id)
        known = {p["id"] for p in state.get("products", [])}
        with self.svc.sessions.begin() as s:
            row = self._get(s, entry_id)
            if row.status != "draft":
                raise Conflict(f"entry is {row.status}")
            if edits:
                self._apply_fields(row, edits, known)
            if not row.units and row.sales_paise is None:
                raise StoreError("an entry needs units or a sales amount")
            row.status, row.confirmed_at = "confirmed", db.utcnow()
            entry = _entry_json(row)
        return {"entry": entry} | self.run_tests(business_id)

    def update(self, entry_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        business_id = self.business_of(entry_id)
        _, state = self.svc.store.get_state(business_id)
        with self.svc.sessions.begin() as s:
            row = self._get(s, entry_id)
            if row.via == "orders":
                raise Conflict("This entry comes from Orders. Its totals are linked to the original transaction.")
            if row.status != "confirmed":
                raise Conflict("only confirmed entries can be corrected")
            if date.fromisoformat(row.date) < today_local() - timedelta(days=EDIT_WINDOW_DAYS):
                raise Conflict("entries older than 7 days cannot be changed")
            self._apply_fields(row, fields, {p["id"] for p in state.get("products", [])})
            entry = _entry_json(row)
        return {"entry": entry} | self.run_tests(business_id)

    def discard(self, entry_id: str) -> None:
        with self.svc.sessions.begin() as s:
            row = self._get(s, entry_id)
            if row.status != "draft":
                raise Conflict("only drafts can be discarded")
            row.status = "discarded"

    def history(self, business_id: str, days: int = 60) -> list[dict[str, Any]]:
        since = (today_local() - timedelta(days=days)).isoformat()
        with self.svc.sessions() as s:
            rows = s.scalars(select(db.LedgerEntryRow).where(
                db.LedgerEntryRow.business_id == business_id, db.LedgerEntryRow.status == "confirmed",
                db.LedgerEntryRow.date >= since).order_by(db.LedgerEntryRow.date.desc(), db.LedgerEntryRow.created_at.desc()))
            return [_entry_json(r) for r in rows]

    # ---- tests ---------------------------------------------------------------

    def _daily(self, business_id: str, start: date, end: date) -> dict[str, dict[str, Any]]:
        """Confirmed entries summed per day (the observed_daily projection, computed on read)."""
        with self.svc.sessions() as s:
            rows = s.scalars(select(db.LedgerEntryRow).where(
                db.LedgerEntryRow.business_id == business_id, db.LedgerEntryRow.status == "confirmed",
                db.LedgerEntryRow.date >= start.isoformat(), db.LedgerEntryRow.date <= end.isoformat()))
            days: dict[str, dict[str, Any]] = {}
            for r in rows:
                d = days.setdefault(r.date, {"units": {}, "sales": 0, "has_sales": False})
                for k, v in r.units.items():
                    d["units"][k] = d["units"].get(k, 0) + v
                if r.sales_paise is not None:
                    d["sales"] += r.sales_paise
                    d["has_sales"] = True
            return days

    def test_definitions(self, state: dict[str, Any], derived: dict[str, Any]) -> list[dict[str, Any]]:
        """Default tests from her plan, plus any explicit assumptions in the state."""
        lang = state["founder"].get("language", "hi")
        tests = []
        names = {p["id"]: (p["name"].get(lang) or next(iter(p["name"].values()))) for p in state.get("products", [])}
        for pid, units in state.get("plan", {}).get("daily_units", {}).items():
            tests.append({"assumption_id": f"units_{pid}", "metric": "avg_daily_units", "product_id": pid,
                          "op": ">=", "tolerance_pct": 10, "window_days": 7, "min_days": 5,
                          "planned": units["value"], "path": f"/plan/daily_units/{pid}/value",
                          "label": (f"रोज़ {names.get(pid, pid)} की बिक्री" if lang == "hi" else f"{names.get(pid, pid)} sold a day")})
        pnl = derived.get("monthly_pnl")
        if pnl and pnl.get("open_days"):
            tests.append({"assumption_id": "daily_sales", "metric": "avg_daily_sales", "product_id": None,
                          "op": ">=", "tolerance_pct": 10, "window_days": 14, "min_days": 5,
                          "planned": pnl["revenue"] // pnl["open_days"], "path": None,
                          "label": "रोज़ की कुल बिक्री" if lang == "hi" else "Sales a day"})
        for a in state.get("assumptions", []):
            t = a.get("test")
            if not t:
                continue
            from .state import pointer
            planned = pointer.get(state, a["path"])
            planned = planned["value"] if isinstance(planned, dict) else planned
            tests.append({"assumption_id": a["id"], **t, "planned": planned, "path": a["path"] + (
                "/value" if isinstance(pointer.get(state, a["path"]), dict) else ""),
                "label": a["label"].get(lang) or next(iter(a["label"].values()))})
        return tests

    def run_tests(self, business_id: str, today: date | None = None, record: bool = True) -> dict[str, Any]:
        today = today or today_local()
        version, state = self.svc.store.get_state(business_id)
        build = self.svc.store.latest_build(business_id)
        derived = build["derived"] if build else {}
        defs = self.test_definitions(state, derived)
        results, proposals = [], []
        with self.svc.sessions() as s:
            snoozed = {r.assumption_id: r.until for r in s.scalars(
                select(db.SnoozeRow).where(db.SnoozeRow.business_id == business_id)) if r.until > db.utcnow()}
        for t in defs:
            start = today - timedelta(days=t["window_days"] - 1)
            daily = self._daily(business_id, start, today)
            if t["metric"] == "avg_daily_units":
                days = [d for d in daily.values() if t["product_id"] in d["units"]]
                observed = (sum(d["units"][t["product_id"]] for d in days) / len(days)) if days else None
            elif t["metric"] == "avg_daily_sales":
                days = [d for d in daily.values() if d["has_sales"]]
                observed = (sum(d["sales"] for d in days) / len(days)) if days else None
            else:
                days, observed = [], None
            n = len(days)
            planned = t["planned"]
            if n < t["min_days"] or observed is None:
                status = "insufficient_data"
            else:
                tol = t["tolerance_pct"] / 100
                ok = observed >= planned * (1 - tol) if t["op"] == ">=" else observed <= planned * (1 + tol)
                status = "green" if ok else "red"
            result = {"assumption_id": t["assumption_id"], "label": t["label"], "metric": t["metric"],
                      "product_id": t["product_id"], "planned": planned,
                      "observed": None if observed is None else round(observed, 2), "status": status,
                      "days_of_data": n, "min_days": t["min_days"], "window_days": t["window_days"],
                      "snoozed_until": snoozed[t["assumption_id"]].isoformat() if t["assumption_id"] in snoozed else None,
                      "proposal_id": None, "series": [
                          {"date": d, "value": (daily[d]["units"].get(t["product_id"], 0) if t["product_id"]
                                                else daily[d]["sales"])} for d in sorted(daily)]}
            if status == "red" and t["path"] and t["assumption_id"] not in snoozed:
                value = int(round(observed))
                ops = [{"op": "replace", "path": t["path"], "value": value},
                       {"op": "replace", "path": t["path"].rsplit("/", 1)[0] + "/source", "value": "observed"},
                       {"op": "add", "path": t["path"].rsplit("/", 1)[0] + "/ref",
                        "value": f"window:{start.isoformat()}..{today.isoformat()}"}]
                existing = self.svc.store.open_proposal(business_id, t["assumption_id"])
                if existing is not None and existing.ops and existing.ops[0].get("value") == value \
                        and existing.base_version == version:
                    patch = existing
                else:
                    try:
                        patch = self.svc.store.propose(business_id, version, ops, "test",
                                                       rationale=f"{t['label']}: planned {planned}, observed {value}",
                                                       assumption_id=t["assumption_id"])
                    except StoreError:
                        patch = None
                if patch is not None:
                    result["proposal_id"] = patch.id
                    proposals.append({"patch_id": patch.id, "assumption_id": t["assumption_id"], "ops": patch.ops,
                                      "warnings": patch.warnings})
            results.append(result)
            if not record:
                continue
            with self.svc.sessions.begin() as s:
                s.add(db.TestRunRow(business_id=business_id, assumption_id=t["assumption_id"], as_of=today.isoformat(),
                                    observed=observed, planned=planned, status=status, days_of_data=n))
        return {"tests": results, "proposals": proposals, "scale": self._scale_gate(business_id, results, derived, today)}

    def _scale_gate(self, business_id: str, results: list[dict[str, Any]], derived: dict[str, Any],
                    today: date) -> dict[str, Any]:
        sales = next((r for r in results if r["assumption_id"] == "daily_sales"), None)
        profit = (derived.get("monthly_pnl") or {}).get("profit", 0)
        runway = derived.get("runway") or {}
        runway_ok = runway.get("self_sustaining") or (runway.get("months") or 0) >= SCALE_RUNWAY_MONTHS
        enough = sales is not None and sales["status"] == "green" and sales["days_of_data"] >= SCALE_GREEN_DAYS
        unlocked = bool(enough and profit > 0 and runway_ok)
        return {"unlocked": unlocked, "needs_green_days": SCALE_GREEN_DAYS,
                "green_days": sales["days_of_data"] if sales and sales["status"] == "green" else 0,
                "profit_positive": profit > 0, "runway_ok": bool(runway_ok)}

    def tests_view(self, business_id: str) -> dict[str, Any]:
        return self.run_tests(business_id, record=False)

    def snooze(self, business_id: str, assumption_id: str, reason: str | None) -> None:
        until = db.utcnow() + timedelta(days=SNOOZE_DAYS)
        with self.svc.sessions.begin() as s:
            row = s.get(db.SnoozeRow, (business_id, assumption_id))
            if row is None:
                s.add(db.SnoozeRow(business_id=business_id, assumption_id=assumption_id, until=until, reason=reason))
            else:
                row.until, row.reason = until, reason

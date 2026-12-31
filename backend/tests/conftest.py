"""Shared fixtures. `sunita_state` is the fictional demo founder from the design doc."""
from __future__ import annotations

import copy
from typing import Any

import pytest

from ff import db
from ff.store import Store


def said(value: Any) -> dict[str, Any]:
    return {"value": value, "source": "founder_said"}


def rupees(r: int) -> dict[str, Any]:
    return said(r * 100)


SUNITA: dict[str, Any] = {
    "schema_version": "3.0",
    "business_id": "b_test",
    "version": 0,
    "founder": {
        "alias": "Sunita",
        "language": "hi",
        "mode": "voice",
        "location": {"district": "Gwalior", "state": "Madhya Pradesh", "area_type": "urban"},
        "hours_per_day": said(4.0),
        "skills": ["home cooking"],
    },
    "idea": {"category": "FOOD_TIFFIN", "description": "Home tiffin for students and office workers", "mode": "home"},
    "money": {"savings": rupees(40000), "max_loss": rupees(10000), "loan_need": "none"},
    "products": [
        {
            "id": "thali",
            "name": {"hi": "थाली", "en": "Meal plate"},
            "unit": "plate",
            "inputs": [
                {"item": "rice, dal, sabzi, roti", "amount": rupees(20), "per": "unit"},
                {"item": "gas share", "amount": rupees(3), "per": "unit"},
            ],
            "price": rupees(60),
            "prep_minutes": said(6),
        }
    ],
    "segments": [],
    "channels": [],
    "plan": {
        "daily_units": {"thali": said(30)},
        "open_days_per_month": said(26),
        "fixed_costs": [
            {"item": "phone recharge", "amount": rupees(300), "per": "month"},
            {"item": "packaging", "amount": rupees(1500), "per": "month"},
        ],
        "one_time_costs": [
            {"item": "utensils", "amount": rupees(8000), "per": "once"},
            {"item": "tiffin boxes", "amount": rupees(6000), "per": "once"},
            {"item": "second stove", "amount": rupees(4000), "per": "once"},
        ],
    },
    "assumptions": [],
    "fact_refs": [],
    "decisions": [],
    "derived": {},
}


@pytest.fixture
def sunita_state() -> dict[str, Any]:
    return copy.deepcopy(SUNITA)


@pytest.fixture
def store() -> Store:
    engine = db.make_engine("sqlite://")
    db.create_all(engine)
    return Store(db.make_sessionmaker(engine))


def sunita_ops() -> list[dict[str, Any]]:
    """Ops that turn an empty state into Sunita's, as intake would."""
    s = copy.deepcopy(SUNITA)
    return [
        {"op": "replace", "path": "/founder", "value": s["founder"]},
        {"op": "add", "path": "/idea", "value": s["idea"]},
        {"op": "replace", "path": "/money", "value": s["money"]},
        {"op": "replace", "path": "/products", "value": s["products"]},
        {"op": "replace", "path": "/plan", "value": s["plan"]},
    ]


@pytest.fixture(autouse=True)
def isolated_inference_ledger(tmp_path, monkeypatch):
    from ff.agentsys import ledger
    original = ledger.Ledger
    monkeypatch.setattr(ledger, "Ledger", lambda: original(tmp_path / "test-usage.sqlite3"))

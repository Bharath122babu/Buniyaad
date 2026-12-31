"""Fictional demo founders and labelled demo sales (design v3, demo script and eval plan).

Everyone here is invented. The Studio and the eval harness label anything
loaded from this module as demo data.
"""
from __future__ import annotations

import copy
from datetime import timedelta
from typing import Any


def said(value: Any) -> dict[str, Any]:
    return {"value": value, "source": "founder_said"}


def rupees(r: int) -> dict[str, Any]:
    return said(r * 100)


def _base(alias: str, district: str, state: str, category: str, description: str, lang: str = "hi") -> dict[str, Any]:
    return {
        "founder": {"alias": alias, "language": lang, "mode": "voice",
                    "location": {"district": district, "state": state, "area_type": "urban"},
                    "hours_per_day": said(4.0), "skills": []},
        "idea": {"category": category, "description": description, "mode": "home"},
        "money": {"savings": rupees(40000), "max_loss": rupees(10000), "loan_need": "none"},
        "products": [], "channels": [],
        "plan": {"daily_units": {}, "open_days_per_month": said(26), "fixed_costs": [], "one_time_costs": []},
    }


def sunita() -> dict[str, Any]:
    s = _base("Sunita", "Gwalior", "Madhya Pradesh", "FOOD_TIFFIN", "घर का टिफ़िन, छात्रों और दफ़्तर वालों के लिए")
    s["products"] = [{
        "id": "thali", "name": {"hi": "थाली", "en": "Meal plate"}, "unit": "plate",
        "inputs": [{"item": "rice, dal, sabzi, roti", "amount": rupees(20), "per": "unit"},
                   {"item": "gas share", "amount": rupees(3), "per": "unit"}],
        "price": rupees(60), "prep_minutes": said(6)}]
    s["plan"]["daily_units"] = {"thali": said(30)}
    s["plan"]["fixed_costs"] = [{"item": "phone recharge", "amount": rupees(300), "per": "month"},
                                {"item": "packaging", "amount": rupees(1500), "per": "month"}]
    s["plan"]["one_time_costs"] = [{"item": "utensils", "amount": rupees(8000), "per": "once"},
                                   {"item": "tiffin boxes", "amount": rupees(6000), "per": "once"},
                                   {"item": "second stove", "amount": rupees(4000), "per": "once"}]
    return s


def meena() -> dict[str, Any]:
    s = _base("Meena", "Indore", "Madhya Pradesh", "TAILORING", "Blouse stitching from home", "en")
    s["founder"]["hours_per_day"] = said(6.0)
    s["money"] = {"savings": rupees(15000), "max_loss": rupees(5000), "loan_need": "small"}
    s["products"] = [{
        "id": "blouse", "name": {"hi": "ब्लाउज़", "en": "Blouse"}, "unit": "piece",
        "inputs": [{"item": "thread and lining", "amount": rupees(60), "per": "unit"}],
        "price": rupees(350), "prep_minutes": said(90)}]
    s["plan"]["daily_units"] = {"blouse": said(3)}
    s["plan"]["fixed_costs"] = [{"item": "electricity", "amount": rupees(400), "per": "month"}]
    s["plan"]["one_time_costs"] = [{"item": "sewing machine", "amount": rupees(12000), "per": "once"},
                                   {"item": "scissors and tools", "amount": rupees(1500), "per": "once"}]
    return s


def farida() -> dict[str, Any]:
    s = _base("Farida", "Lucknow", "Uttar Pradesh", "FOOD_SNACKS", "समोसे और नमकीन, ठेले पर")
    s["idea"]["mode"] = "stall"
    s["money"] = {"savings": rupees(20000), "max_loss": rupees(8000), "loan_need": "scheme"}
    s["products"] = [
        {"id": "samosa", "name": {"hi": "समोसा", "en": "Samosa"}, "unit": "piece",
         "inputs": [{"item": "dough, potato, oil", "amount": rupees(6), "per": "unit"}],
         "price": rupees(15), "prep_minutes": said(2)},
        {"id": "chai", "name": {"hi": "चाय", "en": "Tea"}, "unit": "cup",
         "inputs": [{"item": "milk, tea, sugar", "amount": rupees(4), "per": "unit"}],
         "price": rupees(10), "prep_minutes": said(1)}]
    s["plan"]["daily_units"] = {"samosa": said(80), "chai": said(60)}
    s["plan"]["fixed_costs"] = [{"item": "stall fee", "amount": rupees(1500), "per": "month"}]
    s["plan"]["one_time_costs"] = [{"item": "stall and kadhai", "amount": rupees(25000), "per": "once"}]
    return s


PERSONAS = {"sunita": sunita, "meena": meena, "farida": farida}


def persona_ops(name: str) -> list[dict[str, Any]]:
    s = PERSONAS[name]()
    return [{"op": "replace", "path": f"/{k}", "value": copy.deepcopy(v)} if k != "idea"
            else {"op": "add", "path": "/idea", "value": copy.deepcopy(v)} for k, v in s.items()]


def eval_founders() -> list[tuple[str, dict[str, Any]]]:
    """Fifteen fictional founders: each base persona at five savings and price levels."""
    out = []
    for name, make in PERSONAS.items():
        for i, (savings, price_shift) in enumerate([(10000, 0), (25000, 5), (40000, -5), (60000, 10), (90000, 0)]):
            s = make()
            s["money"]["savings"] = rupees(savings)
            for p in s["products"]:
                p["price"] = said(max(500, p["price"]["value"] + price_shift * 100))
            out.append((f"{name}_{i + 1}", s))
    return out


CHANGE_SCENARIOS = {
    "savings_down": lambda s: [{"op": "replace", "path": "/money/savings/value",
                                "value": max(0, s["money"]["savings"]["value"] - 1_500_000)}],
    "price_up": lambda s: [{"op": "replace", "path": "/products/0/price/value",
                            "value": s["products"][0]["price"]["value"] + 500}],
    "units_down": lambda s: [{"op": "replace", "path": f"/plan/daily_units/{s['products'][0]['id']}/value",
                              "value": max(1, s["plan"]["daily_units"][s["products"][0]["id"]]["value"] // 2)}],
}


def demo_ledger_days(state: dict[str, Any], days: int, pattern: str, today) -> list[dict[str, Any]]:
    """Labelled demo sales: 'below_plan' sells 60% of plan, 'on_plan' sells the plan."""
    share = {"below_plan": 0.6, "on_plan": 1.0, "above_plan": 1.2}[pattern]
    prices = {p["id"]: p["price"]["value"] for p in state["products"] if p.get("price")}
    out = []
    for back in range(days - 1, -1, -1):
        units = {pid: max(0, round(u["value"] * share) + (back % 3) - 1)
                 for pid, u in state["plan"]["daily_units"].items()}
        out.append({"date": (today - timedelta(days=back)).isoformat(), "units": units,
                    "sales_paise": sum(n * prices.get(pid, 0) for pid, n in units.items())})
    return out

"""D7 price check and D8 scheme matches (design v3, B5, B10). Rules only, no LLM.

The design allowed a short LLM note on each; code-written notes in both
languages are used instead, because they are exact and cost nothing.
"""
from __future__ import annotations

from typing import Any

from ..compiler import BuildContext, Node, TrackedState
from ..logic import evaluate, explain


def price_check(s: TrackedState, ctx: BuildContext) -> dict[str, Any]:
    """D7: where each price sits against local price facts for her district and category."""
    unit = s.get("/derived/unit_economics")
    category = s.get("/idea/category")
    district = s.get("/founder/location/district")
    facts = ctx.facts.for_scope(district, category)
    out: dict[str, Any] = {"products": {}, "fact_ids": [], "demo_data": False}
    for i in s.keys("/products"):
        pid = s.get(f"/products/{i}/id")
        if pid not in unit:
            continue
        fact = next((f for f in facts if f.get("kind") == "local_price_range"
                     and (not f.get("product_hint") or pid in f["product_hint"])), None)
        if fact is None:
            out["products"][pid] = {"position": "unknown", "fact_id": None}
            continue
        low, high = fact["value"]["low_paise"], fact["value"]["high_paise"]
        price = unit[pid]["price"]
        position = "below" if price < low else "above" if price > high else "within"
        out["products"][pid] = {"position": position, "low": low, "high": high, "fact_id": fact["id"]}
        out["fact_ids"].append(fact["id"])
        out["demo_data"] = out["demo_data"] or fact.get("status") == "demo"
    out["fact_ids"] = sorted(set(out["fact_ids"]))
    return out


def scheme_matches(s: TrackedState, ctx: BuildContext) -> dict[str, Any]:
    """D8: government schemes whose eligibility rules her plan meets."""
    data = {
        "category": s.get("/idea/category"),
        "mode": s.get("/idea/mode"),
        "loan_need": s.get("/money/loan_need"),
        "area_type": s.get("/founder/location/area_type"),
        "startup_gap_rupees": s.get("/derived/startup_budget")["gap"] // 100,
    }
    matches = []
    for scheme in ctx.schemes.schemes:
        if not evaluate(scheme["rule"], data):
            continue
        matches.append({
            "id": scheme["id"],
            "name": scheme["name"],
            "level": scheme["level"],
            "benefit": scheme["benefit"],
            "documents": scheme["documents"],
            "why": [c["rule"] for c in explain(scheme["rule"], data) if c["held"]],
            "source_name": scheme["source_name"],
            "source_url": scheme.get("source_url"),
            "verified": scheme.get("verified", False),
        })
    return {"matches": matches, "inputs": data}


MARKET_NODES: list[Node] = [
    Node("D7", "price_check", 1, (
        "/derived/unit_economics", "/idea/category", "/founder/location/district", "/products/*/id",
    ), price_check, ctx_inputs=("facts_version",)),
    Node("D8", "scheme_matches", 1, (
        "/idea/category", "/idea/mode", "/money/loan_need", "/founder/location/area_type",
        "/derived/startup_budget",
    ), scheme_matches, ctx_inputs=("schemes_version",)),
]

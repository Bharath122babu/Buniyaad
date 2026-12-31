"""Finance derivations D1 to D6 (design v3, B5). Pure integer arithmetic in paise.

Every number a founder sees comes from these functions, never from an
LLM. Ratios are basis points (1% = 100 bp) so no floats reach outputs.
Each function reads state only through the TrackedState it is given.
"""
from __future__ import annotations

from typing import Any

from ..compiler import Node, TrackedState


def _ceil_div(a: int, b: int) -> int:
    return -(-a // b)


def unit_economics(s: TrackedState) -> dict[str, Any]:
    """D1: cost, margin and margin share of one unit of each product."""
    out = {}
    for i in s.keys("/products"):
        pid = s.get(f"/products/{i}/id")
        price = s.get(f"/products/{i}/price/value")
        unit_cost = 0
        for j in s.keys(f"/products/{i}/inputs"):
            if s.get(f"/products/{i}/inputs/{j}/per") == "unit":
                unit_cost += s.get(f"/products/{i}/inputs/{j}/amount/value")
        margin = price - unit_cost
        out[pid] = {
            "price": price,
            "unit_cost": unit_cost,
            "margin": margin,
            "margin_bp": (margin * 10000 // price) if price > 0 else None,
        }
    if not out:
        raise _missing("/products/0")
    return out


def capacity(s: TrackedState) -> dict[str, Any]:
    """D2: minutes her planned units need each day against the minutes she has."""
    available = round(s.get("/founder/hours_per_day/value") * 60)
    prep = {}
    for i in s.keys("/products"):
        prep[s.get(f"/products/{i}/id")] = s.get(f"/products/{i}/prep_minutes/value")
    needed = 0
    for pid in s.keys("/plan/daily_units"):
        units = s.get(f"/plan/daily_units/{pid}/value")
        if pid not in prep:
            continue  # invariants reject unknown products; ignore defensively
        needed += units * prep[pid]
    return {
        "minutes_available": available,
        "minutes_needed": needed,
        "fits": needed <= available,
        "used_bp": (needed * 10000 // available) if available else None,
    }


def startup_budget(s: TrackedState) -> dict[str, Any]:
    """D3: one-time money needed to start, and the gap her savings leave."""
    total = 0
    for i in s.keys("/plan/one_time_costs"):
        total += s.get(f"/plan/one_time_costs/{i}/amount/value")
    for i in s.keys("/channels"):
        total += s.get(f"/channels/{i}/setup_cost/value")
    savings = s.get("/money/savings/value")
    return {"total": total, "gap": max(0, total - savings)}


def monthly_pnl(s: TrackedState) -> dict[str, Any]:
    """D4: a month's sales, costs and profit at her planned daily units."""
    unit = s.get("/derived/unit_economics")
    days = s.get("/plan/open_days_per_month/value")
    revenue_day = variable_day = units_day = 0
    for pid in s.keys("/plan/daily_units"):
        if pid not in unit:
            continue
        units = s.get(f"/plan/daily_units/{pid}/value")
        units_day += units
        revenue_day += units * unit[pid]["price"]
        variable_day += units * unit[pid]["unit_cost"]
    fixed = 0
    for i in s.keys("/plan/fixed_costs"):
        fixed += s.get(f"/plan/fixed_costs/{i}/amount/value")
    revenue = revenue_day * days
    variable = variable_day * days
    return {
        "open_days": days,
        "units_per_day": units_day,
        "revenue": revenue,
        "variable_costs": variable,
        "fixed_costs": fixed,
        "contribution_per_day": revenue_day - variable_day,
        "profit": revenue - variable - fixed,
    }


def breakeven(s: TrackedState) -> dict[str, Any]:
    """D5: units per day needed to cover fixed costs, at her planned product mix."""
    pnl = s.get("/derived/monthly_pnl")
    units, contribution = pnl["units_per_day"], pnl["contribution_per_day"]
    if units == 0 or contribution <= 0:
        return {"units_per_day": None, "reason": "no_positive_margin"}
    # Average margin per unit is contribution/units; units needed is fixed / (days * avg margin).
    needed = _ceil_div(pnl["fixed_costs"] * units, pnl["open_days"] * contribution)
    return {"units_per_day": needed, "planned_units_per_day": units, "covered": units >= needed}


def runway(s: TrackedState) -> dict[str, Any]:
    """D6: how long her savings last after starting, at the planned monthly profit."""
    savings = s.get("/money/savings/value")
    startup = s.get("/derived/startup_budget")
    profit = s.get("/derived/monthly_pnl")["profit"]
    cash_after_start = savings - startup["total"]
    if cash_after_start < 0:
        return {"cash_after_start": cash_after_start, "months": 0, "self_sustaining": False}
    if profit >= 0:
        return {"cash_after_start": cash_after_start, "months": None, "self_sustaining": True}
    return {"cash_after_start": cash_after_start, "months": cash_after_start // -profit, "self_sustaining": False}


def _missing(path: str) -> Exception:
    from ..compiler import MissingInput

    return MissingInput(path)


FINANCE_NODES: list[Node] = [
    Node("D1", "unit_economics", 1, (
        "/products/*/id",
        "/products/*/price/value",
        "/products/*/inputs/*/per",
        "/products/*/inputs/*/amount/value",
    ), unit_economics),
    Node("D2", "capacity", 1, (
        "/founder/hours_per_day/value",
        "/products/*/id",
        "/products/*/prep_minutes/value",
        "/plan/daily_units/*/value",
    ), capacity),
    Node("D3", "startup_budget", 1, (
        "/plan/one_time_costs/*/amount/value",
        "/channels/*/setup_cost/value",
        "/money/savings/value",
    ), startup_budget),
    Node("D4", "monthly_pnl", 1, (
        "/derived/unit_economics",
        "/plan/daily_units/*/value",
        "/plan/open_days_per_month/value",
        "/plan/fixed_costs/*/amount/value",
    ), monthly_pnl),
    Node("D5", "breakeven", 1, ("/derived/monthly_pnl",), breakeven),
    Node("D6", "runway", 1, (
        "/money/savings/value",
        "/derived/startup_budget",
        "/derived/monthly_pnl",
    ), runway),
]

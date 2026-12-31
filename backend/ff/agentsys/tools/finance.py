"""finance.calc: small business formulas computed in code, in whole paise.

Invariants: inputs and outputs are integers (paise, units, basis points);
the EMI uses exact rational arithmetic and rounds half up to the paisa
only at the end. No float ever reaches an output.
"""
from __future__ import annotations

import math
from fractions import Fraction
from typing import Any

from .registry import ToolContext, ToolDef, ToolError, ToolResult, obj

# GST registration thresholds on aggregate annual turnover (general rule; special category states are lower).
GST_THRESHOLDS = {("goods", False): 40_00_000_00, ("goods", True): 20_00_000_00,
                  ("services", False): 20_00_000_00, ("services", True): 10_00_000_00}
GST_NOTE = ("General registration thresholds (goods Rs 40 lakh, services Rs 20 lakh; lower in special category "
            "states). Some businesses must register at any turnover. Confirm with a GST practitioner.")
OPS = ("margin", "breakeven", "emi", "gst_threshold", "stock_days", "loan_affordable")


def _round_half_up(x: Fraction) -> int:
    return math.floor(x + Fraction(1, 2))


def _need(params: dict[str, Any], *names: str) -> list[int]:
    missing = [n for n in names if n not in params]
    if missing:
        raise ToolError(f"missing parameters: {', '.join(missing)}")
    values = [params[n] for n in names]
    if any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in values):
        raise ToolError("parameters must be whole numbers, zero or more")
    return values


def margin(price_paise: int, unit_cost_paise: int) -> dict[str, Any]:
    m = price_paise - unit_cost_paise
    return {"margin_paise": m, "margin_bp": (m * 10000 // price_paise) if price_paise else None}


def breakeven(fixed_costs_month_paise: int, margin_per_unit_paise: int, open_days: int) -> dict[str, Any]:
    if margin_per_unit_paise <= 0 or open_days <= 0:
        return {"units_per_day": None, "reason": "no_positive_margin"}
    return {"units_per_day": -(-fixed_costs_month_paise // (margin_per_unit_paise * open_days))}


def emi(principal_paise: int, annual_rate_bp: int, months: int) -> dict[str, Any]:
    if months <= 0 or months > 360:
        raise ToolError("months must be 1 to 360")
    if annual_rate_bp == 0:
        e = _round_half_up(Fraction(principal_paise, months))
    else:
        r = Fraction(annual_rate_bp, 12 * 10000)
        growth = (1 + r) ** months
        e = _round_half_up(principal_paise * r * growth / (growth - 1))
    return {"emi_paise": e, "total_paid_paise": e * months, "total_interest_paise": e * months - principal_paise,
            "annual_rate_bp": annual_rate_bp, "months": months}


def gst_threshold(annual_turnover_paise: int, supply: str, special_category_state: bool) -> dict[str, Any]:
    threshold = GST_THRESHOLDS[(supply, special_category_state)]
    return {"threshold_paise": threshold, "must_register": annual_turnover_paise > threshold, "note": GST_NOTE}


def stock_days(stock_units: int, daily_units: int) -> dict[str, Any]:
    if daily_units <= 0:
        return {"days": None, "reason": "no_daily_use"}
    return {"days": stock_units // daily_units}


def loan_affordable(emi_paise: int, monthly_profit_paise: int, max_share_bp: int = 4000) -> dict[str, Any]:
    """An EMI is affordable when it takes at most `max_share_bp` of the monthly profit (default 40%)."""
    if monthly_profit_paise <= 0:
        return {"affordable": False, "share_bp": None, "max_share_bp": max_share_bp, "reason": "no_profit"}
    share = emi_paise * 10000 // monthly_profit_paise
    return {"affordable": share <= max_share_bp, "share_bp": share, "max_share_bp": max_share_bp}


def calc(op: str, p: dict[str, Any]) -> dict[str, Any]:
    if op == "margin":
        return margin(*_need(p, "price_paise", "unit_cost_paise"))
    if op == "breakeven":
        return breakeven(*_need(p, "fixed_costs_month_paise", "margin_per_unit_paise", "open_days"))
    if op == "emi":
        return emi(*_need(p, "principal_paise", "annual_rate_bp", "months"))
    if op == "gst_threshold":
        (turnover,) = _need(p, "annual_turnover_paise")
        return gst_threshold(turnover, p.get("supply", "goods"), bool(p.get("special_category_state", False)))
    if op == "stock_days":
        return stock_days(*_need(p, "stock_units", "daily_units"))
    (e, profit) = _need(p, "emi_paise", "monthly_profit_paise")
    share = p.get("max_share_bp", 4000)
    return loan_affordable(e, profit, *_need({"max_share_bp": share}, "max_share_bp"))


def _handler(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    params = {k: v for k, v in args.items() if k != "op"}
    return ToolResult({"op": args["op"], "inputs": params, **calc(args["op"], params)})


_INT = {"type": "integer", "minimum": 0}
TOOLS = [ToolDef(
    "finance.calc", "finance", "T0",
    "Business arithmetic in paise: margin, breakeven, emi, gst_threshold, stock_days, loan_affordable. "
    "Pass op and that op's parameters.",
    obj({"op": {"type": "string", "enum": list(OPS)}, "price_paise": _INT, "unit_cost_paise": _INT,
         "fixed_costs_month_paise": _INT, "margin_per_unit_paise": _INT, "open_days": _INT, "principal_paise": _INT,
         "annual_rate_bp": _INT, "months": _INT, "annual_turnover_paise": _INT,
         "supply": {"type": "string", "enum": ["goods", "services"]}, "special_category_state": {"type": "boolean"},
         "stock_units": _INT, "daily_units": _INT, "emi_paise": _INT, "monthly_profit_paise": _INT,
         "max_share_bp": _INT}, ["op"]),
    _handler, ("Analyst", "Bookkeeper", "Sourcing", "Compliance"), needs_db=False)]

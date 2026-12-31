"""Placeholders, number formatting and asset rendering (design v3, B7).

The Builder never writes numbers. It writes {{placeholders}}; this module
fills them from the compiler's derived values, formatted for her language,
so every number in every asset is the computed one.
"""
from __future__ import annotations

import html
import re
from typing import Any

PLACEHOLDER = re.compile(r"\{\{\s*([a-z0-9_]+)\s*\}\}")
DIGITS = re.compile(r"[0-9\u0966-\u096f]")


def indian_grouping(n: int) -> str:
    s = str(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        head = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", head)
        s = f"{head},{tail}"
    return ("-" if n < 0 else "") + s


def money(paise: int, lang: str = "hi") -> str:
    rupees, rem = divmod(abs(paise), 100)
    sign = "-" if paise < 0 else ""
    out = f"{sign}₹{indian_grouping(rupees)}"
    return out + (f".{rem:02d}" if rem else "")


def placeholder_values(state: dict[str, Any], derived: dict[str, Any], lang: str) -> dict[str, tuple[str, Any]]:
    """name -> (formatted text, raw value) for every number an asset may mention."""
    v: dict[str, tuple[str, Any]] = {}

    def put_money(name: str, paise: int | None) -> None:
        if paise is not None:
            v[name] = (money(paise, lang), paise)

    def put_count(name: str, n: int | float | None) -> None:
        if n is not None:
            v[name] = (indian_grouping(int(n)) if float(n).is_integer() else f"{n:g}", n)

    sb = derived.get("startup_budget") or {}
    put_money("startup_total", sb.get("total"))
    put_money("startup_gap", sb.get("gap"))
    put_money("savings", state.get("money", {}).get("savings", {}).get("value"))
    pnl = derived.get("monthly_pnl") or {}
    put_money("monthly_revenue", pnl.get("revenue"))
    if pnl:
        put_money("monthly_costs", pnl["variable_costs"] + pnl["fixed_costs"])
    put_money("monthly_profit", pnl.get("profit"))
    put_count("planned_units", pnl.get("units_per_day"))
    put_count("open_days", pnl.get("open_days"))
    be = derived.get("breakeven") or {}
    put_count("breakeven_units", be.get("units_per_day"))
    rw = derived.get("runway") or {}
    put_count("runway_months", rw.get("months"))
    cap = derived.get("capacity") or {}
    put_count("minutes_needed", cap.get("minutes_needed"))
    put_count("minutes_available", cap.get("minutes_available"))
    put_count("hours_per_day", state.get("founder", {}).get("hours_per_day", {}).get("value"))
    for pid, ue in (derived.get("unit_economics") or {}).items():
        put_money(f"price_{pid}", ue["price"])
        put_money(f"unit_cost_{pid}", ue["unit_cost"])
        put_money(f"margin_{pid}", ue["margin"])
    return v


def used_placeholders(text: str) -> list[str]:
    return PLACEHOLDER.findall(text)


def strip_placeholders(text: str) -> str:
    return PLACEHOLDER.sub("", text)


def bare_digits(text: str) -> list[str]:
    """Digits outside placeholders; the Builder is not allowed to write any."""
    return DIGITS.findall(strip_placeholders(text))


def fill(text: str, values: dict[str, tuple[str, Any]]) -> str:
    return PLACEHOLDER.sub(lambda m: values[m.group(1)][0] if m.group(1) in values else m.group(0), text)


_CSS = """
body{font-family:system-ui,'Noto Sans Devanagari',sans-serif;max-width:720px;margin:24px auto;padding:0 16px;
line-height:1.6;color:#0f172a}h1{font-size:1.6rem;margin-bottom:.25rem}.headline{font-size:1.15rem;color:#115e59}
section{margin:1.25rem 0}h2{font-size:1.15rem;border-bottom:1px solid #e2e8f0}.n{font-weight:700}
.note{font-size:.85rem;color:#475569;border-top:1px solid #e2e8f0;margin-top:2rem;padding-top:.5rem}
@media print{body{margin:0}}
"""


def html_page(title: str, headline: str, sections: list[dict[str, str]], values: dict[str, tuple[str, Any]],
              lang: str, note: str | None = None, extra_html: str = "") -> str:
    """A printable page; every filled number is wrapped so the app can show where it came from."""
    def para(text: str) -> str:
        escaped = html.escape(text)
        return PLACEHOLDER.sub(
            lambda m: (f'<span class="n" data-ph="{m.group(1)}">{html.escape(values[m.group(1)][0])}</span>'
                       if m.group(1) in values else m.group(0)),
            escaped,
        )
    body = [f"<h1>{html.escape(title)}</h1>", f'<p class="headline">{para(headline)}</p>']
    for s in sections:
        body.append(f"<section><h2>{html.escape(s['heading'])}</h2><p>{para(s['body'])}</p></section>")
    body.append(extra_html)
    if note:
        body.append(f'<p class="note">{html.escape(note)}</p>')
    return (f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title>'
            f"<style>{_CSS}</style></head><body>{''.join(body)}</body></html>")


def price_board_svg(products: list[dict[str, Any]], values: dict[str, tuple[str, Any]], lang: str,
                    title: str) -> str:
    rows = [p for p in products if f"price_{p['id']}" in values]
    height = 140 + 70 * len(rows)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="600" height="{height}" viewBox="0 0 600 {height}">',
             '<rect width="600" height="100%" rx="24" fill="#fffbeb" stroke="#b45309" stroke-width="6"/>',
             f'<text x="300" y="80" font-size="44" font-weight="700" text-anchor="middle" fill="#7c2d12" '
             f'font-family="system-ui, Noto Sans Devanagari, sans-serif">{html.escape(title)}</text>']
    for i, p in enumerate(rows):
        y = 150 + 70 * i
        name = p["name"].get(lang) or next(iter(p["name"].values()))
        parts.append(f'<text x="48" y="{y}" font-size="36" fill="#1c1917" '
                     f'font-family="system-ui, Noto Sans Devanagari, sans-serif">{html.escape(name)}</text>')
        parts.append(f'<text x="552" y="{y}" font-size="40" font-weight="700" text-anchor="end" fill="#15803d" '
                     f'font-family="system-ui, sans-serif">{html.escape(values[f"price_{p["id"]}"][0])}</text>')
    parts.append("</svg>")
    return "".join(parts)


def ondc_catalog(state: dict[str, Any], derived: dict[str, Any], descriptions: dict[str, str]) -> dict[str, Any]:
    """A catalog in the shape of an ONDC retail on_search catalog. Not validated against the official schema."""
    founder = state.get("founder", {})
    items = []
    for pid, ue in (derived.get("unit_economics") or {}).items():
        product = next((p for p in state.get("products", []) if p["id"] == pid), None)
        if product is None:
            continue
        items.append({
            "id": pid,
            "descriptor": {"name": product["name"].get("en") or next(iter(product["name"].values())),
                           "short_desc": descriptions.get(pid, "")},
            "price": {"currency": "INR", "value": f"{ue['price'] / 100:.2f}"},
            "quantity": {"unitized": {"measure": {"unit": product.get("unit", "unit"), "value": "1"}}},
            "category_id": (state.get("idea") or {}).get("category", "OTHER"),
        })
    return {
        "x-note": "Shaped after the ONDC retail catalog (bpp/providers with items). Not validated against the official schema.",
        "bpp/descriptor": {"name": "Founders Factory catalog"},
        "bpp/providers": [{
            "id": state.get("business_id", ""),
            "descriptor": {"name": founder.get("alias", "")},
            "locations": [{"city": {"name": (founder.get("location") or {}).get("district", "")}}],
            "items": items,
        }],
    }


# Where each placeholder's number comes from, for "Why this number?" (design v3, F4 asset viewer).
PLACEHOLDER_SOURCES: dict[str, str] = {
    "startup_total": "/derived/startup_budget/total",
    "startup_gap": "/derived/startup_budget/gap",
    "savings": "/money/savings",
    "monthly_revenue": "/derived/monthly_pnl/revenue",
    "monthly_costs": "/derived/monthly_pnl",
    "monthly_profit": "/derived/monthly_pnl/profit",
    "planned_units": "/derived/monthly_pnl/units_per_day",
    "open_days": "/plan/open_days_per_month",
    "breakeven_units": "/derived/breakeven/units_per_day",
    "runway_months": "/derived/runway/months",
    "minutes_needed": "/derived/capacity/minutes_needed",
    "minutes_available": "/derived/capacity/minutes_available",
    "hours_per_day": "/founder/hours_per_day",
}

PLACEHOLDER_LABELS: dict[str, tuple[str, str]] = {
    "startup_total": ("शुरू करने का ख़र्चा", "Starting cost"),
    "startup_gap": ("पैसे की कमी", "Money gap"),
    "savings": ("बचत", "Savings"),
    "monthly_revenue": ("महीने की बिक्री", "Monthly sales"),
    "monthly_costs": ("महीने का ख़र्चा", "Monthly costs"),
    "monthly_profit": ("महीने का मुनाफ़ा", "Monthly profit"),
    "planned_units": ("रोज़ का लक्ष्य", "Daily target"),
    "breakeven_units": ("रोज़ कम से कम बिक्री", "Break-even per day"),
    "runway_months": ("बचत कितने महीने चलेगी", "Months savings last"),
    "minutes_needed": ("रोज़ लगने वाले मिनट", "Minutes needed a day"),
    "minutes_available": ("आपके पास मिनट", "Minutes you have"),
    "hours_per_day": ("रोज़ के घंटे", "Hours a day"),
}


def placeholder_source(name: str) -> str | None:
    if name in PLACEHOLDER_SOURCES:
        return PLACEHOLDER_SOURCES[name]
    for prefix, field in (("price_", "price"), ("unit_cost_", "unit_cost"), ("margin_", "margin")):
        if name.startswith(prefix):
            return f"/derived/unit_economics/{name[len(prefix):]}/{field}"
    return None


def placeholder_label(name: str, lang: str) -> str:
    idx = 0 if lang == "hi" else 1
    if name in PLACEHOLDER_LABELS:
        return PLACEHOLDER_LABELS[name][idx]
    for prefix, label in (("price_", ("दाम", "Price")), ("unit_cost_", ("एक की लागत", "Cost of one")),
                          ("margin_", ("एक पर बचत", "Margin on one"))):
        if name.startswith(prefix):
            return f"{label[idx]} ({name[len(prefix):]})"
    return name


_AMOUNT = re.compile(r"(?:₹|rs\.?\s*|rupees\s*)\s*([\d,]+(?:\.\d+)?)", re.IGNORECASE)


def money_amounts(text: str) -> list[int]:
    """Rupee amounts written in a text, in paise; used to measure consistency in the eval."""
    out = []
    for m in _AMOUNT.finditer(text):
        try:
            out.append(int(round(float(m.group(1).replace(",", "")) * 100)))
        except ValueError:
            pass
    return out

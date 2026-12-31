"""Assets A1 to A5 (design v3, B5): what she shares, prints, sends and hears.

Template assets (A1) are pure code. Text assets (A2 to A5) ask the Builder
for prose with {{placeholders}}, run the Checker, repair up to twice, then
fill the placeholders from computed values. An asset that still fails is
kept but marked needs_review, and assets built on it are blocked.
"""
from __future__ import annotations

from typing import Any

from .. import checker, render
from ..compiler import Blocked, BuildContext, Node, TrackedState

MAX_REPAIRS = 2

TITLES = {
    "price_board": {"hi": "आज का रेट", "en": "Today's prices"},
    "loan_note": {"hi": "यह रिपोर्ट उद्यमी के बताए आँकड़ों से बनी है। ये अनुमान हैं, पक्के नतीजे नहीं।",
                  "en": "This report uses the founder's own figures. They are estimates, not promised results."},
    "schemes_head": {"hi": "मिलती-जुलती योजनाएँ (सरकारी दफ़्तर से पुष्टि करें)",
                     "en": "Matching schemes (confirm with the official office)"},
    "demo_fact": {"hi": "डेमो डेटा", "en": "demo data"},
}


def _lang(s: TrackedState) -> str:
    return s.get_or("/founder/language", "hi")


def _derived(s: TrackedState, names: tuple[str, ...]) -> dict[str, Any]:
    return {n: s.get(f"/derived/{n}") for n in names}


def _unit_name(s: TrackedState, lang: str) -> str:
    unit = s.get_or("/products/0/unit", "")
    names = {"plate": ("थाली", "plates"), "box": ("डिब्बे", "boxes"), "piece": ("पीस", "pieces"),
             "cup": ("कप", "cups"), "jar": ("डिब्बे", "jars")}
    return names.get(unit, (unit, unit))[0 if lang == "hi" else 1]


def _write_text_asset(ctx: BuildContext, asset: str, lang: str, values: dict[str, tuple[str, Any]],
                      required: list[str], inputs: dict[str, Any], facts: list[dict[str, Any]]):
    """Builder -> Checker -> repair loop. Returns (AssetTextOut, check results, attempts)."""
    repair: list[str] | None = None
    for attempt in range(1, MAX_REPAIRS + 2):
        if repair:
            ctx.emit("repair_started", {"node": ctx.node_id, "attempt": attempt, "errors": repair})
        out = ctx.ai.builder(asset, lang, inputs, sorted(values), required, facts, repair, usage=ctx.add_usage)
        parts = [out.title, out.headline, *(x for sec in out.sections for x in (sec.heading, sec.body))]
        claims = None
        if facts:
            judged = ctx.ai.checker_judge("\n".join(parts), facts, usage=ctx.add_usage)
            claims = [c.model_dump() for c in judged.claims]
        results = checker.check_text(parts, set(values), lang, required, len(out.sections), claims)
        if checker.status_of(results) == "ready":
            return out, results, attempt
        ctx.emit("check_failed", {"node": ctx.node_id, "rules": [r.rule for r in checker.failures(results)]})
        repair = checker.repair_messages(results)
        if not repair:
            break  # only blocking failures; repairing will not help
    return out, results, attempt


def _text_output(kind: str, lang: str, out, results, attempts: int, values, extra_html: str = "",
                 note: str | None = None) -> dict[str, Any]:
    status = checker.status_of(results)
    sections = [{"heading": sec.heading, "body": sec.body} for sec in out.sections]
    page = render.html_page(out.title, out.headline, sections, values, lang, note, extra_html)
    return {
        "kind": kind, "lang": lang, "status": status, "attempts": attempts,
        "title": out.title, "headline_raw": out.headline,
        "headline": render.fill(out.headline, values),
        "sections_raw": sections,
        "text": render.fill("\n".join([out.headline, *(f"{s['heading']}: {s['body']}" for s in sections)]), values),
        "html": page if status != "blocked" else "",
        "placeholders": {k: values[k][1] for k in sorted(set(render.used_placeholders(
            " ".join([out.headline, *(s["body"] for s in sections)])))) if k in values},
        "checks": [r.as_dict() for r in results],
    }


# ---- A1 ------------------------------------------------------------------------

def price_board(s: TrackedState, ctx: BuildContext) -> dict[str, Any]:
    lang = _lang(s)
    unit = s.get("/derived/unit_economics")
    products = []
    for i in s.keys("/products"):
        products.append({"id": s.get(f"/products/{i}/id"), "name": s.get(f"/products/{i}/name")})
    values = {f"price_{pid}": (render.money(ue["price"], lang), ue["price"]) for pid, ue in unit.items()}
    title = TITLES["price_board"][lang]
    svg = render.price_board_svg(products, values, lang, title)
    lines = [f"{p['name'].get(lang) or next(iter(p['name'].values()))}: {values[f'price_{p['id']}'][0]}"
             for p in products if f"price_{p['id']}" in values]
    return {"kind": "price_board", "lang": lang, "status": "ready", "title": title, "svg": svg,
            "text": "\n".join([title, *lines]), "checks": []}


# ---- A2 ------------------------------------------------------------------------

def catalog(s: TrackedState, ctx: BuildContext) -> dict[str, Any]:
    lang = _lang(s)
    unit = s.get("/derived/unit_economics")
    products = []
    for i in s.keys("/products"):
        products.append({"id": s.get(f"/products/{i}/id"), "name": s.get(f"/products/{i}/name"),
                         "unit": s.get(f"/products/{i}/unit")})
    values = {f"price_{pid}": (render.money(ue["price"], lang), ue["price"]) for pid, ue in unit.items()}
    idea = s.get("/idea")
    repair = None
    for attempt in range(1, MAX_REPAIRS + 2):
        out = ctx.ai.catalog(lang, products, idea, repair, usage=ctx.add_usage)
        parts = [out.whatsapp_text, *(item.description for item in out.items)]
        results = checker.check_text(parts, set(values), lang)
        if checker.status_of(results) == "ready":
            break
        ctx.emit("check_failed", {"node": ctx.node_id, "rules": [r.rule for r in checker.failures(results)]})
        repair = checker.repair_messages(results) or None
        if repair is None:
            break
    descriptions = {item.product_id: item.description for item in out.items}
    state_view = {
        "business_id": s.get("/business_id"),
        "founder": {"alias": s.get_or("/founder/alias", ""),
                    "location": {"district": s.get_or("/founder/location/district", "")}},
        "idea": idea,
        "products": products,
    }
    status = checker.status_of(results)
    return {
        "kind": "catalog", "lang": lang, "status": status, "attempts": attempt,
        "whatsapp_text_raw": out.whatsapp_text,
        "whatsapp_text": render.fill(out.whatsapp_text, values) if status != "blocked" else "",
        "items": descriptions,
        "ondc": render.ondc_catalog(state_view, {"unit_economics": unit}, descriptions),
        "checks": [r.as_dict() for r in results],
    }


# ---- A3 ------------------------------------------------------------------------

PLAN_SECTIONS = ["week1", "week2", "week3", "week4", "daily"]


def plan_30_day(s: TrackedState, ctx: BuildContext) -> dict[str, Any]:
    lang = _lang(s)
    d = _derived(s, ("capacity", "startup_budget", "breakeven", "runway", "monthly_pnl"))
    state_view = {"founder": {"hours_per_day": {"value": s.get("/founder/hours_per_day/value")}}}
    values = render.placeholder_values(state_view, d, lang)
    values = {k: v for k, v in values.items() if k in {
        "startup_total", "planned_units", "breakeven_units", "monthly_profit", "minutes_needed",
        "minutes_available", "hours_per_day", "runway_months"}}
    channels = [s.get(f"/channels/{i}/kind") for i in s.keys("/channels")]
    inputs = {"unit_name": _unit_name(s, lang), "fits_in_her_time": d["capacity"]["fits"],
              "covers_costs": bool(d["breakeven"].get("covered")),
              "no_fixed_costs": d["breakeven"].get("units_per_day") == 0,
              "self_sustaining": d["runway"]["self_sustaining"], "channels": channels}
    out, results, attempts = _write_text_asset(ctx, "plan_30_day", lang, values, PLAN_SECTIONS, inputs, [])
    return _text_output("plan_30_day", lang, out, results, attempts, values)


# ---- A4 ------------------------------------------------------------------------

LOAN_SECTIONS = ["about", "money_needed", "monthly_plan", "schemes", "risks"]


def loan_report(s: TrackedState, ctx: BuildContext) -> dict[str, Any]:
    lang = _lang(s)
    d = _derived(s, ("startup_budget", "monthly_pnl", "breakeven", "runway", "scheme_matches", "price_check"))
    state_view = {"money": {"savings": {"value": s.get("/money/savings/value")}}}
    values = render.placeholder_values(state_view, d, lang)
    values = {k: v for k, v in values.items() if k in {
        "startup_total", "startup_gap", "savings", "monthly_revenue", "monthly_costs", "monthly_profit",
        "breakeven_units", "planned_units", "runway_months"}}
    facts = []
    for fid in d["price_check"]["fact_ids"]:
        fact = next((f for f in ctx.facts.facts if f["id"] == fid), None)
        if fact:
            facts.append({"id": fid, "claim": fact["claim"].get(lang), "source": fact["source_name"],
                          "status": fact.get("status")})
    idea = s.get("/idea")
    inputs = {"category": idea["category"], "mode": idea["mode"], "description": idea["description"],
              "district": s.get("/founder/location/district"), "loan_need": s.get("/money/loan_need"),
              "unit_name": _unit_name(s, lang),
              "scheme_names": [m["name"].get(lang) for m in d["scheme_matches"]["matches"]]}
    out, results, attempts = _write_text_asset(ctx, "loan_report", lang, values, LOAN_SECTIONS, inputs, facts)
    import html as _html
    items = "".join(
        f"<li><b>{_html.escape(m['name'].get(lang, ''))}</b>: {_html.escape(m['benefit'].get(lang, ''))} "
        f"<small>({_html.escape(m['source_name'])})</small></li>"
        for m in d["scheme_matches"]["matches"])
    extra = f"<section><h2>{_html.escape(TITLES['schemes_head'][lang])}</h2><ul>{items}</ul></section>" if items else ""
    if facts and any(f["status"] == "demo" for f in facts):
        extra += f"<p class=\"note\">{_html.escape(TITLES['demo_fact'][lang])}: " + \
                 ", ".join(_html.escape(f["claim"] or "") for f in facts) + "</p>"
    return _text_output("loan_report", lang, out, results, attempts, values, extra, TITLES["loan_note"][lang])


# ---- A5 ------------------------------------------------------------------------

def voice_summary(s: TrackedState, ctx: BuildContext) -> dict[str, Any]:
    lang = _lang(s)
    plan = s.get("/derived/plan_30_day")
    if plan["status"] != "ready":
        raise Blocked("the 30-day plan needs review")
    d = _derived(s, ("startup_budget", "monthly_pnl", "breakeven"))
    values = {k: v for k, v in render.placeholder_values({}, d, lang).items()
              if k in {"startup_total", "monthly_profit", "breakeven_units"}}
    inputs = {"unit_name": _unit_name(s, lang), "plan_headline": plan["headline"],
              "no_fixed_costs": d["breakeven"].get("units_per_day") == 0}
    out, results, attempts = _write_text_asset(ctx, "voice_summary", lang, values, ["summary"], inputs, [])
    result = _text_output("voice_summary", lang, out, results, attempts, values)
    speak = " ".join(render.fill(sec.body, values) for sec in out.sections)
    result["speech_text"] = speak
    if result["status"] == "ready":
        audio = ctx.speech.tts(speak, lang)
        result["audio_blob"] = ctx.blobs.put(audio.data, audio.mime, key=f"tts:{lang}:{speak}",
                                             business_id=s.get("/business_id"))
        result["audio_mime"] = audio.mime
    return result


ASSET_NODES: list[Node] = [
    Node("A1", "price_board", 1, (
        "/products/*/id", "/products/*/name", "/derived/unit_economics", "/founder/language",
    ), price_board, kind="template", is_asset=True),
    Node("A2", "catalog", 1, (
        "/products/*/id", "/products/*/name", "/products/*/unit", "/idea", "/derived/unit_economics",
        "/founder/language", "/founder/alias", "/founder/location/district", "/business_id",
    ), catalog, kind="llm", is_asset=True),
    Node("A3", "plan_30_day", 1, (
        "/derived/capacity", "/derived/startup_budget", "/derived/breakeven", "/derived/runway",
        "/derived/monthly_pnl", "/channels/*/kind", "/founder/hours_per_day/value", "/founder/language",
        "/products/0/unit",
    ), plan_30_day, kind="llm", is_asset=True),
    Node("A4", "loan_report", 1, (
        "/derived/startup_budget", "/derived/monthly_pnl", "/derived/breakeven", "/derived/runway",
        "/derived/scheme_matches", "/derived/price_check", "/idea", "/founder/location/district",
        "/founder/language", "/money/savings/value", "/money/loan_need", "/products/0/unit",
    ), loan_report, kind="llm", is_asset=True, ctx_inputs=("facts_version",)),
    Node("A5", "voice_summary", 1, (
        "/derived/plan_30_day", "/derived/startup_budget", "/derived/monthly_pnl", "/derived/breakeven",
        "/founder/language", "/products/0/unit", "/business_id",
    ), voice_summary, kind="llm", is_asset=True),
]

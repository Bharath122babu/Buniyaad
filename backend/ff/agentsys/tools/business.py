"""Tools over the business core: state, compiler, what-ifs, ledger, forecast, facts, schemes, documents.

Invariants: these wrap the existing modules (store, compiler, forks, ledger,
facts, render) and never write state directly. A state change is only ever a
proposed patch that the founder approves; a ledger entry is only ever a draft
until she confirms it.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from ...compiler import Graph, build, plan
from ...forks import LABELS, Forks, template_ops
from ...jobs import build_inline
from ...ledger import Ledger, today_local
from ...logic import evaluate, explain
from ...nodes.finance import FINANCE_NODES
from ...state import invariants, patches, pointer
from ...store import StoreError
from .registry import ApprovalSpec, ToolContext, ToolDef, ToolError, ToolResult, obj

STATE_ROOTS = ("founder", "idea", "money", "products", "segments", "channels", "plan", "assumptions", "derived")
ASSETS = ("price_board", "catalog", "plan_30_day", "loan_report", "voice_summary")
_FINANCE = Graph(FINANCE_NODES)


def lang_of(ctx: ToolContext) -> str:
    if "lang" not in ctx.extra:
        _, state = ctx.svc.store.get_state(ctx.business_id)
        ctx.extra["lang"] = state["founder"].get("language", "hi")
    return ctx.extra["lang"]


def say(ctx: ToolContext, hi: str, en: str) -> str:
    return hi if lang_of(ctx) == "hi" else en


def derived_now(ctx: ToolContext) -> dict[str, Any]:
    """Derived values for the head version; builds now if that version was never built."""
    version, _ = ctx.svc.store.get_state(ctx.business_id)
    b = ctx.svc.store.latest_build(ctx.business_id, version) or build_inline(ctx.svc, ctx.business_id)
    return b["derived"]


def key_numbers(derived: dict[str, Any]) -> dict[str, Any]:
    """The numbers a founder decides on, straight from the compiler's outputs."""
    pnl = derived.get("monthly_pnl") or {}
    return {
        "startup_total": (derived.get("startup_budget") or {}).get("total"),
        "monthly_revenue": pnl.get("revenue"),
        "monthly_costs": (pnl["variable_costs"] + pnl["fixed_costs"]) if pnl else None,
        "fixed_costs": pnl.get("fixed_costs"),
        "monthly_profit": pnl.get("profit"),
        "units_per_day": pnl.get("units_per_day"),
        "breakeven_units": (derived.get("breakeven") or {}).get("units_per_day"),
        "runway_months": (derived.get("runway") or {}).get("months"),
        "self_sustaining": (derived.get("runway") or {}).get("self_sustaining"),
    }


def _deltas(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    return {k: after[k] - before[k] if isinstance(after.get(k), int) and isinstance(before.get(k), int)
            and not isinstance(after[k], bool) else None for k in before}


# ---- state --------------------------------------------------------------------------

def _state_read(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    version, state = ctx.svc.store.get_state(ctx.business_id)
    doc = dict(state)
    if any(pointer.is_prefix("/derived", p) for p in args["paths"]):
        doc["derived"] = derived_now(ctx)
    values, missing = {}, []
    for path in args["paths"]:
        if pointer.parse(path)[0] not in STATE_ROOTS:
            raise ToolError(f"{path} is outside the business state")
        if pointer.exists(doc, path):
            values[path] = pointer.get(doc, path)
        else:
            missing.append(path)
    return ToolResult({"version": version, "values": values, "missing": missing})


def _describe_ops(ops: list[dict[str, Any]]) -> str:
    lines = []
    for op in ops:
        value = op.get("value")
        shown = value if not isinstance(value, (dict, list)) else "(new section)"
        lines.append(f"{op['op']} {op['path']}" + ("" if op["op"] == "remove" else f" = {shown}"))
    return "\n".join(lines)


def _propose_patch(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    version, _ = ctx.svc.store.get_state(ctx.business_id)
    try:
        p = ctx.svc.store.propose(ctx.business_id, version, args["ops"], "system",
                                  rationale=f"agent: {args['rationale']}"[:500], ref=ctx.goal_id)
    except StoreError as exc:
        raise ToolError(f"patch refused: {exc}; " + "; ".join(i.message for i in exc.issues[:3])) from None
    warnings = [w["message"] for w in p.warnings]
    detail = _describe_ops(p.ops) + ("\n\nWarnings:\n" + "\n".join(warnings) if warnings else "")
    spec = ApprovalSpec("apply_patch", say(ctx, "अपने प्लान में यह बदलाव करें?", "Apply this change to your plan?"),
                        f"{args['rationale']}\n\n{detail}",
                        {"patch_id": p.id, "base_version": version, "ops": p.ops, "warnings": p.warnings},
                        {"type": "patch", "patch_id": p.id})
    return ToolResult({"patch_id": p.id, "base_version": version, "warnings": warnings}, spec)


# ---- compiler -----------------------------------------------------------------------

def _dry_run(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    version, head = ctx.svc.store.get_state(ctx.business_id)
    try:
        new_state, _ = patches.apply(head, patches.parse_ops(args["ops"]))
    except (patches.PatchError, ValueError) as exc:
        return ToolResult({"valid": False, "errors": [str(exc)[:300]], "warnings": []})
    issues = invariants.check(new_state)
    errors = [i.message for i in invariants.errors(issues)]
    out: dict[str, Any] = {"valid": not errors, "errors": errors, "base_version": version,
                           "warnings": [i.message for i in invariants.warnings(issues)]}
    if not errors:
        names = {n.id: n.name for n in ctx.svc.graph.order()}
        rebuild = plan(ctx.svc.graph, head, new_state).as_dict()
        out["would_rebuild"] = [names[d["node"]] for d in rebuild["dirty"]] + [names[n] for n in rebuild["downstream_up_to"]]
        out["before"] = key_numbers(build(_FINANCE, head).derived)
        out["after"] = key_numbers(build(_FINANCE, new_state).derived)
        out["deltas"] = _deltas(out["before"], out["after"])
    return ToolResult(out)


def _what_if(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    template = args["template"]
    forks = Forks(ctx.svc)
    _, state = ctx.svc.store.get_state(ctx.business_id)
    ops = template_ops(template, state)
    try:
        fork = forks.create(ctx.founder_id, ctx.business_id, template)
        forks.compare(ctx.founder_id, ctx.business_id, fork["fork_id"])
    except StoreError as exc:
        raise ToolError(f"what-if failed: {exc}") from None
    current = key_numbers(ctx.svc.store.latest_build(ctx.business_id)["derived"])
    what_if = key_numbers(ctx.svc.store.latest_build(fork["fork_id"])["derived"])
    return ToolResult({"template": template, "label": LABELS[template], "fork_id": fork["fork_id"],
                       "current": current, "what_if": what_if, "deltas": _deltas(current, what_if), "ops": ops,
                       "note": "Every changed number is a labelled guess she can edit in the what-if."})


# ---- ledger -------------------------------------------------------------------------

def _ledger_query(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    ledger, days = Ledger(ctx.svc), args.get("days", 7)
    if args["kind"] == "tests":
        view = ledger.tests_view(ctx.business_id)
        tests = [{k: t[k] for k in ("assumption_id", "label", "status", "planned", "observed", "days_of_data")}
                 for t in view["tests"]]
        counts = {s: sum(t["status"] == s for t in tests) for s in ("green", "red", "insufficient_data")}
        return ToolResult({"kind": "tests", "tests": tests, "counts": counts, "scale_unlocked": view["scale"]["unlocked"]})
    entries = ledger.history(ctx.business_id, days=days - 1)
    if args["kind"] == "entries":
        return ToolResult({"kind": "entries", "days": days, "entries": entries[:30]})
    units: dict[str, int] = {}
    for e in entries:
        for pid, n in e["units"].items():
            units[pid] = units.get(pid, 0) + n
    per_day: dict[str, int] = {}
    for e in entries:
        per_day[e["date"]] = per_day.get(e["date"], 0) + (e["sales_paise"] or 0)
    best = max(per_day.items(), key=lambda kv: kv[1]) if per_day else None
    return ToolResult({"kind": "summary", "days": days, "entry_days": len(per_day), "entries": len(entries),
                       "sales_paise": sum(e["sales_paise"] or 0 for e in entries),
                       "expenses_paise": sum(e["expenses_paise"] or 0 for e in entries), "units": units,
                       "best_day": {"date": best[0], "sales_paise": best[1]} if best else None})


def _draft_entry(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    fields = {k: args[k] for k in ("units", "sales_paise", "expenses_paise") if k in args}
    if not fields.get("units") and fields.get("sales_paise") is None:
        raise ToolError("an entry needs units sold or a sales amount")
    if args.get("date"):
        _check_date(args["date"], back_days=7, ahead_days=0)
    _, state = ctx.svc.store.get_state(ctx.business_id)
    unknown = sorted(set(fields.get("units") or {}) - {p["id"] for p in state.get("products", [])})
    if unknown:
        raise ToolError(f"unknown product ids: {', '.join(unknown)}")
    entry = Ledger(ctx.svc).draft(ctx.business_id, fields=fields, entry_date=args.get("date"), via="agent")
    readback = entry["readback"]["text"]
    detail = readback + (f"\n({args['note']})" if args.get("note") else "")
    spec = ApprovalSpec("confirm_entry", say(ctx, "यह एंट्री पक्की करें?", "Confirm this ledger entry?"), detail,
                        {k: entry[k] for k in ("entry_id", "date", "units", "sales_paise", "expenses_paise")},
                        {"type": "ledger_confirm", "entry_id": entry["entry_id"]})
    return ToolResult({k: entry[k] for k in ("entry_id", "date", "units", "sales_paise", "expenses_paise", "status")}
                      | {"readback": readback}, spec)


def _check_date(value: str, back_days: int, ahead_days: int) -> date:
    try:
        d = date.fromisoformat(value)
    except ValueError:
        raise ToolError("date must be YYYY-MM-DD") from None
    today = today_local()
    if not today - timedelta(days=back_days) <= d <= today + timedelta(days=ahead_days):
        raise ToolError(f"date must be within {back_days} days before and {ahead_days} days after today")
    return d


def _forecast(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    per_day: dict[str, int] = {}
    for e in Ledger(ctx.svc).history(ctx.business_id, days=13):
        if e["sales_paise"] is not None:
            per_day[e["date"]] = per_day.get(e["date"], 0) + e["sales_paise"]
    n, ahead = len(per_day), args["days_ahead"]
    if n < 3:
        return ToolResult({"enough_data": False, "days_of_data": n, "needs_days": 3})
    values = sorted(per_day.values())
    avg = sum(values) // n
    return ToolResult({"enough_data": True, "days_of_data": n, "days_ahead": ahead, "avg_daily_paise": avg,
                       "expected_paise": avg * ahead, "low_paise": values[0] * ahead, "high_paise": values[-1] * ahead,
                       "label": "estimate", "method": "average, lowest and highest daily sales of her last 14 days"})


# ---- facts, schemes, documents ----------------------------------------------------------

def _facts(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    _, state = ctx.svc.store.get_state(ctx.business_id)
    district = args.get("district") or (state["founder"].get("location") or {}).get("district")
    category = args.get("category") or (state.get("idea") or {}).get("category")
    facts = ctx.svc.facts.for_scope(district, category)
    return ToolResult({"district": district, "category": category, "facts_version": ctx.svc.facts.version,
                       "facts": [{k: f.get(k) for k in ("id", "kind", "claim", "value", "unit", "source_name",
                                                         "retrieved_at", "status")} for f in facts]})


def _schemes(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    _, state = ctx.svc.store.get_state(ctx.business_id)
    derived = derived_now(ctx)
    data = {"category": (state.get("idea") or {}).get("category"), "mode": (state.get("idea") or {}).get("mode"),
            "loan_need": state["money"].get("loan_need"),
            "area_type": (state["founder"].get("location") or {}).get("area_type"),
            "startup_gap_rupees": ((derived.get("startup_budget") or {}).get("gap") or 0) // 100}
    lang = lang_of(ctx)
    matches = [{"id": s["id"], "name": s["name"].get(lang) or s["name"]["en"], "level": s["level"],
                "benefit": s["benefit"].get(lang) or s["benefit"]["en"],
                "documents": s["documents"].get(lang) or s["documents"]["en"],
                "why": [c["rule"] for c in explain(s["rule"], data) if c["held"]],
                "source_name": s["source_name"], "source_url": s.get("source_url"), "verified": s.get("verified", False)}
               for s in ctx.svc.schemes.schemes if evaluate(s["rule"], data)]
    return ToolResult({"matches": matches, "count": len(matches), "inputs": data,
                       "data_version": ctx.svc.schemes.version, "verified_all": all(m["verified"] for m in matches),
                       "note": "Scheme rules are a team draft; check each on the official page before applying."})


def _doc(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    derived = derived_now(ctx)
    asset = derived.get(args["kind"])
    if not asset:
        raise ToolError(f"{args['kind']} could not be built yet; the plan is missing inputs")
    fmt = {"price_board": "svg", "plan_30_day": "html", "loan_report": "html"}.get(args["kind"], "text")
    text = asset.get("text") or asset.get("whatsapp_text") or ""
    return ToolResult({"kind": args["kind"], "status": asset.get("status"), "title": asset.get("title"),
                       "lang": asset.get("lang"), "text": text[:3000], "truncated": len(text) > 3000,
                       "url": f"/v1/businesses/{ctx.business_id}/assets/{args['kind']}?format={fmt}"})


_PATH = {"type": "string", "pattern": "^/[A-Za-z0-9_~/*-]*$", "maxLength": 120}
_OPS = {"type": "array", "minItems": 1, "maxItems": 20, "items": {
    "type": "object", "required": ["op", "path"],
    "properties": {"op": {"type": "string", "enum": ["add", "replace", "remove"]}, "path": _PATH, "value": {}}}}
_DATE = {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"}
_READERS = ("Analyst", "Writer", "Compliance", "Sourcing", "Customer desk", "Planner")

TOOLS = [
    ToolDef("state.read", "state", "T0", "Read values from her business state by JSON pointer (derived values too).",
            obj({"paths": {"type": "array", "minItems": 1, "maxItems": 10, "items": _PATH}}, ["paths"]),
            _state_read, _READERS),
    ToolDef("state.propose_patch", "state", "T1",
            "Propose a change to her plan as a patch. It changes nothing until she approves it.",
            obj({"ops": _OPS, "rationale": {"type": "string", "minLength": 1, "maxLength": 300}}, ["ops", "rationale"]),
            _propose_patch, ("Analyst",), creates_approval=True),
    ToolDef("compiler.dry_run", "compiler", "T0",
            "Check patch ops against her current plan without saving: validity, what would rebuild, key numbers "
            "before and after.", obj({"ops": _OPS}, ["ops"]), _dry_run, ("Analyst", "Planner")),
    ToolDef("compiler.what_if", "compiler", "T1",
            "Create a what-if copy of her plan from a template and compare key numbers with her current plan.",
            obj({"template": {"type": "string", "enum": ["rent_stall", "raise_price", "add_product", "small_loan"]}},
                ["template"]), _what_if, ("Analyst",)),
    ToolDef("ledger.query", "ledger", "T0", "Her confirmed ledger: summary or entries over N days, or the plan tests.",
            obj({"kind": {"type": "string", "enum": ["summary", "entries", "tests"]},
                 "days": {"type": "integer", "minimum": 1, "maximum": 60}}, ["kind"]),
            _ledger_query, ("Bookkeeper", "Analyst", "Sourcing")),
    ToolDef("ledger.draft_entry", "ledger", "T1",
            "Draft a ledger entry (units per product id, sales and expenses in paise). It stays a draft until "
            "she confirms it.",
            obj({"units": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0, "maximum": 100000},
                           "maxProperties": 20},
                 "sales_paise": {"type": "integer", "minimum": 0}, "expenses_paise": {"type": "integer", "minimum": 0},
                 "date": _DATE, "note": {"type": "string", "maxLength": 200}}),
            _draft_entry, ("Bookkeeper",), creates_approval=True),
    ToolDef("forecast.sales", "ledger", "T0", "A labelled estimate of sales for the next days from her recent entries.",
            obj({"days_ahead": {"type": "integer", "minimum": 1, "maximum": 30}}, ["days_ahead"]),
            _forecast, ("Analyst", "Bookkeeper", "Sourcing")),
    ToolDef("facts.lookup", "facts", "T0", "Local market facts for her district and category, with source and status.",
            obj({"district": {"type": "string", "maxLength": 60}, "category": {"type": "string", "maxLength": 40}}),
            _facts, ("Analyst", "Compliance", "Sourcing")),
    ToolDef("schemes.match", "schemes", "T0",
            "Government schemes whose eligibility rules her plan meets, with why, documents and source.",
            obj({}), _schemes, ("Compliance",)),
    ToolDef("doc.generate", "docs", "T1", "Get one of her generated documents from the existing asset pipeline.",
            obj({"kind": {"type": "string", "enum": list(ASSETS)}}, ["kind"]), _doc,
            ("Writer", "Analyst", "Customer desk")),
]

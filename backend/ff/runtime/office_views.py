"""Read-only office views over the same figures used by Orders."""

from functools import partial

from ff import db, operations
from ff.tools.spec import Hints, ToolError, ToolSpec

VIEWS = {
    "sales.summary": "Read delivered sales in paise by recorded day for the past seven days, plus today's units. Missing days have no records.",
    "marketing.capacity": "Before drafting a promotion, check available stock and the gap to today's unit target. Stock is a ceiling, not a promise of capacity.",
    "operations.fulfillment": "Check pending orders, units reserved, current stock and additional units needed to meet today's target.",
    "finance.collections": "Reconcile today's sales, margin, expenses and net receipts by payment method with all outstanding delivered balances in paise.",
}


def read_view(rt, name, ctx, args):
    run = rt.store.run(ctx.run_id)
    if not run or not run.business_id:
        raise ToolError("Select a business before checking orders.")
    bid = run.business_id
    with rt.approvals.shared_guard(), rt.agents.svc.sessions() as session:
        business = session.get(db.BusinessRow, bid)
        if not business or business.founder_id != run.founder_id:
            raise ToolError("Business unavailable.")
        data = operations.board(
            session, bid, operations.catalog(session, bid), include_activity=False
        )

    out = {"day": data["day"]}
    products = data["products"]
    if name == "sales.summary":
        out["sales_paise_by_day"] = {r["day"]: r["sales"] for r in data["week"]}
        out["today_sales_paise"] = data["sales"]
        out["today_units"] = {p["product"]: p["sold"] for p in products}
    elif name == "marketing.capacity":
        out["products"] = []
        for p in products:
            gap = (
                None
                if p["target"] is None
                else max(0, p["target"] - p["sold"] - p["reserved"])
            )
            out["products"].append(
                {
                    "product": p["product"],
                    "available": p["available"],
                    "target_gap": gap,
                    "stock_toward_gap": None
                    if gap is None
                    else min(gap, p["available"]),
                }
            )
    elif name == "operations.fulfillment":
        out["pending_orders"] = sum(o["status"] == "reserved" for o in data["orders"])
        out["products"] = [
            {k: p[k] for k in ("product", "available", "reserved", "short", "target")}
            for p in products
        ]
    elif name == "finance.collections":
        out.update(
            currency="INR",
            unit="paise",
            today_sales=data["sales"],
            today_margin=data["margin"],
            today_spent=data["spent"],
            today_net_receipts=data["receipts"],
            all_delivered_due=data["due"],
            unpaid_orders=sum(o["status"] == "delivered" for o in data["orders"]),
        )
    else:
        raise ToolError("Unknown office view.")
    return out


def office_specs(rt):
    return [
        ToolSpec(
            name,
            "business",
            "T0",
            description,
            {
                "type": "object",
                "properties": {
                    "scope": {"type": "string", "enum": ["current_business"]}
                },
                "required": ["scope"],
                "additionalProperties": False,
            },
            partial(read_view, rt, name),
            Hints(read_only=True, destructive=False, idempotent=True, open_world=False),
        )
        for name, description in VIEWS.items()
    ]

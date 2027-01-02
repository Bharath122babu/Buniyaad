"""Explicit live model test with isolated synthetic orders. Never use a founder's database."""

import json
import os

import pytest
from fastapi.testclient import TestClient
from ff import db
from ff.api import create_app
from ff.runtime.models import V5OpenAIProvider
from ff.runtime.office_views import VIEWS
from ff.runtime.registry import Caller

from .test_api import session, setup_sunita

pytestmark = pytest.mark.skipif(
    os.getenv("FF_LIVE_OFFICE") != "1",
    reason="Live office calls require explicit opt-in",
)


def test_live_office(tmp_path):
    assert os.environ.get("FREELLMAPI_API_KEY"), "Set FREELLMAPI_API_KEY"
    model = V5OpenAIProvider(
        "http://127.0.0.1:31415/v1",
        {"small": "kilo:nvidia/nemotron-3.5-lightning:free"},
        ("127.0.0.1",),
        timeout_s=75,
        key_env="FREELLMAPI_API_KEY",
    )
    app = create_app(
        "sqlite:///" + (tmp_path / "orders.db").as_posix(),
        inline_jobs=True,
        runtime_options={"drive": False},
    )
    rt = app.state.runtime
    with TestClient(app) as client:
        headers = session(client)
        bid, _ = setup_sunita(client, headers)
        url = f"/v1/businesses/{bid}/operations"
        for key, action in [
            ("stock001", {"kind": "add", "product": "thali", "qty": 10}),
            (
                "order001",
                {
                    "kind": "order",
                    "product": "thali",
                    "qty": 3,
                    "price": 6000,
                    "customer": "PRIVATE_BUYER",
                },
            ),
            (
                "paid0001",
                {
                    "kind": "payment",
                    "order": "order001",
                    "amount": 3000,
                    "method": "UPI",
                },
            ),
            ("done0001", {"kind": "deliver", "order": "order001"}),
            (
                "order002",
                {
                    "kind": "order",
                    "product": "thali",
                    "qty": 2,
                    "price": 6000,
                    "customer": "PRIVATE_BUYER",
                },
            ),
        ]:
            client.post(
                url, headers=headers, json=dict(key=key, **action)
            ).raise_for_status()
        with app.state.svc.sessions() as s:
            owner = s.get(db.BusinessRow, bid).founder_id
        run = rt.kernel.open_run(meta={"founder_id": owner})
        with rt.kernel.transaction() as conn:
            root = rt.kernel.tasks.create_root(
                run, "Orchestrator", "Review orders", conn=conn
            )
            rt.store.create_run(
                run, owner, bid, "Review orders", None, root.id, conn=conn
            )
        for role, question, expected in [
            (
                "Marketing Lead",
                "How much stock can we promote against our target today?",
                "marketing.capacity",
            ),
            (
                "Finance Lead",
                "What is still owed for delivered orders and how much came through UPI?",
                "finance.collections",
            ),
            (
                "Operations Manager",
                "How many orders are awaiting handover and what units are reserved?",
                "operations.fulfillment",
            ),
            (
                "Market Researcher",
                "Get the last seven days of recorded sales.",
                "sales.summary",
            ),
        ]:
            allowed = frozenset(rt.defs[role].tools)
            caller = Caller(run, root.id, role, owner, bid, False, allowed)
            if role == "Marketing Lead":
                for name, args in [
                    ("finance.collections", {}),
                    (
                        "marketing.capacity",
                        {"scope": "current_business", "business_id": "other"},
                    ),
                ]:
                    assert (
                        rt.registry.execute(
                            caller,
                            {"id": "deny" + name, "name": name, "arguments": args},
                        ).status
                        == "error"
                    )
            result = model.complete(
                agent=role,
                tier="small",
                max_tokens=2200,
                tools=rt.registry.model_tools(
                    [name for name in VIEWS if name in allowed], False
                ),
                messages=[
                    {
                        "role": "system",
                        "content": "Call exactly one relevant function now. No text.",
                    },
                    {"role": "user", "content": question},
                ],
            )
            assert len(result.tool_calls) == 1
            call = result.tool_calls[0]
            assert call.name == expected
            outcome = rt.registry.execute(
                caller, {"id": call.id, "name": call.name, "arguments": call.arguments}
            )
            assert outcome.status == "ok", outcome.error
            data = outcome.result
            assert "PRIVATE_BUYER" not in str(data)
            if expected == "marketing.capacity":
                assert data["products"][0]["available"] == 5
            elif expected == "finance.collections":
                assert (
                    data["all_delivered_due"] == 15000
                    and data["today_net_receipts"]["UPI"] == 3000
                )
                answer = model.complete(
                    agent=role,
                    tier="small",
                    max_tokens=1800,
                    tools=[],
                    messages=[
                        {
                            "role": "system",
                            "content": "Use the tool result. Return only JSON with integer keys due_paise and upi_paise.",
                        },
                        {"role": "user", "content": question},
                        {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": call.id,
                                    "name": call.name,
                                    "arguments": call.arguments,
                                }
                            ],
                        },
                        {
                            "role": "tool",
                            "tool_call_id": call.id,
                            "content": json.dumps(data),
                        },
                    ],
                )
                text = (
                    (answer.content or "")
                    .strip()
                    .removeprefix("```json")
                    .removesuffix("```")
                    .strip()
                )
                assert json.loads(text) == {"due_paise": 15000, "upi_paise": 3000}
                print(
                    "Finance readback", answer.tokens_in, answer.tokens_out, flush=True
                )
            elif expected == "operations.fulfillment":
                assert (
                    data["pending_orders"] == 1 and data["products"][0]["reserved"] == 2
                )
            else:
                assert (
                    data["today_sales_paise"] == 18000
                    and data["today_units"]["thali"] == 3
                )
            print(role, expected, result.tokens_in, result.tokens_out, flush=True)

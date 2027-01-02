"""Run a two-call reconciliation through the configured local FreeLLMAPI gateway."""

import json
import os
import re
from datetime import UTC, datetime
from time import monotonic

from ff.runtime.models import ModelError, V5OpenAIProvider

MODEL = "openrouter:nvidia/nemotron-3.5-super-vl:free"


class ReconciliationProvider(V5OpenAIProvider):
    """Keep this timed gateway request focused on the final structured answer."""

    def _post(self, body, url=None):
        return super()._post(
            {
                **body,
                "reasoning": {"enabled": False},
                "chat_template_kwargs": {"enable_thinking": False},
            },
            url,
        )


TASKS = [
    """Shift A. 16 units in stock. 20 orders for one unit each, accept up to stock. Ignore retries. Everyone accepted deposits INR 15. Cancel and refund four, restoring stock. Deliver the rest at INR 60 each. Output integer JSON keys accepted, a_delivered, stock_left, a_sales, a_net_receipts, a_due, a_rejected.""",
    """Shift B. Collect all prior dues. Add 12 units to stock_left. 20 new single-unit orders, ignore retries. Deliver up to stock at INR 75 fully paid. Output integer JSON keys b_sales, b_receipts (include prior dues), total_sales (both shifts), delivered (both shifts), rejected_stock (both shifts), remaining_stock, total_contribution (total_sales minus INR 23 per delivered unit across both shifts), final_due.""",
]
SYSTEM = "Use concise arithmetic and return only a JSON object. No explanations."


def main():
    if not os.environ.get("FREELLMAPI_API_KEY"):
        raise SystemExit("FREELLMAPI_API_KEY is required. No request sent.")
    provider = ReconciliationProvider(
        "http://127.0.0.1:31415/v1",
        {"small": MODEL},
        ("127.0.0.1",),
        timeout_s=175,
        key_env="FREELLMAPI_API_KEY",
    )
    started = datetime.now(UTC).isoformat()
    start = monotonic()
    reply = {}
    calls = []
    for task in TASKS:
        context = (" Prior output " + json.dumps(reply)) if reply else ""
        mark = monotonic()
        try:
            result = provider.complete(
                agent="Operations analyst",
                tier="small",
                tools=[],
                max_tokens=4400,
                messages=[
                    {"role": "system", "content": SYSTEM},
                    {"role": "user", "content": task + context + " /no_think"},
                ],
            )
        except ModelError as exc:
            raise SystemExit(
                f"Live request failed ({type(exc).__name__}) after {monotonic() - start:.2f}s. No substitute result."
            ) from None
        text = re.sub(
            r"^\x60{3}(?:json)?\s*|\s*\x60{3}$", "", (result.content or "").strip()
        )
        try:
            data = json.loads(text)
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        if not data:
            raise SystemExit("No structured reply. Stopping.")
        calls.append(
            {
                "seconds": round(monotonic() - mark, 2),
                "input_tokens": result.tokens_in,
                "output_tokens": result.tokens_out,
            }
        )
        if not reply:
            reply = {
                k: data.get(k)
                for k in (
                    "accepted",
                    "a_delivered",
                    "stock_left",
                    "a_sales",
                    "a_net_receipts",
                    "a_due",
                    "a_rejected",
                )
                if type(data.get(k)) is int
            }
            if len(reply) != 7:
                raise SystemExit("Incomplete shift A. Stopping.")
        else:
            reply.update({k: v for k, v in data.items() if k not in reply})
    elapsed = round(monotonic() - start, 2)
    # Keep the reference values outside the prompt and provider context.
    expected = {
        "accepted": 16,
        "a_delivered": 12,
        "stock_left": 4,
        "a_rejected": 4,
        "a_sales": 720,
        "a_net_receipts": 180,
        "a_due": 540,
        "b_sales": 1200,
        "b_receipts": 1740,
        "total_sales": 1920,
        "delivered": 28,
        "rejected_stock": 8,
        "remaining_stock": 0,
        "total_contribution": 1276,
        "final_due": 0,
    }
    actual = {k: reply[k] if type(reply.get(k)) is int else None for k in expected}
    matched = sum(actual[k] == v for k, v in expected.items())
    report = {
        "started_utc": started,
        "requested_model": MODEL,
        "elapsed_seconds": elapsed,
        "calls": calls,
        "input_tokens": sum(x["input_tokens"] for x in calls),
        "output_tokens": sum(x["output_tokens"] for x in calls),
        "matched": matched,
        "fields": len(expected),
        "actual": actual,
        "expected": expected,
    }
    print(json.dumps(report, indent=2))
    if matched != len(expected):
        raise SystemExit(1)


if __name__ == "__main__":
    main()

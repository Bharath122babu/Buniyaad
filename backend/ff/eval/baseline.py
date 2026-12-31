"""Single-agent baseline (design v3, evaluation plan).

One prompt, one call: give a model the founder's plan and ask for all the
text assets at once, numbers included, the way a plain chatbot would. Then
measure what the compiler guarantees by construction: every rupee amount
written in the assets should be one of the computed values.

This only means something with a real model. With the offline fake there is
no model to compare, so the endpoint says so instead of inventing a result.
"""
from __future__ import annotations

from typing import Any

from pydantic import Field

from .. import render
from ..ai.prompts import COMMON
from ..ai.schemas import Out
from ..providers.fake_llm import FakeLLM
from ..service import Services
from ..store import Conflict, NotFound

PROMPT = COMMON + """
Task: you are a business assistant. From the founder's plan in DATA, write in `lang`: a 30-day plan, a short
business report for a loan officer, a WhatsApp catalog message, and a two-sentence spoken summary. Include the
key numbers (starting cost, monthly profit, units a day to cover costs, prices) in rupees.
"""


class BaselineOut(Out):
    plan_30_day: str = Field(min_length=1)
    loan_report: str = Field(min_length=1)
    whatsapp: str = Field(min_length=1)
    summary: str = Field(min_length=1)


def _consistency(texts: list[str], allowed: set[int]) -> dict[str, int]:
    amounts = [a for t in texts for a in render.money_amounts(t)]
    return {"amounts": len(amounts), "mismatches": sum(1 for a in amounts if a not in allowed)}


def run_baseline(svc: Services, business_id: str) -> dict[str, Any]:
    if isinstance(svc.llm, FakeLLM):
        raise Conflict("The single-agent baseline needs a real LLM client; the offline fake has nothing to compare.")
    _, state = svc.store.get_state(business_id)
    build = svc.store.latest_build(business_id)
    if build is None:
        raise NotFound("build the business first")
    derived = build["derived"]
    lang = state["founder"].get("language", "hi")
    allowed = {raw for _, raw in render.placeholder_values(state, derived, lang).values() if isinstance(raw, int)}
    usage = [0, 0]

    def add(i: int, o: int) -> None:
        usage[0] += i
        usage[1] += o

    data = {"lang": lang, "plan": {k: state.get(k) for k in ("founder", "idea", "money", "products", "plan")}}
    out = svc.ai.call("baseline.all_assets", "strong", PROMPT, data, BaselineOut, usage=add, max_output_tokens=4000)
    baseline_texts = [out.plan_30_day, out.loan_report, out.whatsapp, out.summary]
    ours = [derived.get(k, {}).get("text") or derived.get(k, {}).get("whatsapp_text") or ""
            for k in ("plan_30_day", "loan_report", "catalog", "voice_summary")]
    ours_tokens = (build["stats"].get("tokens_in") or 0) + (build["stats"].get("tokens_out") or 0)
    return {
        "baseline": {"tokens": usage[0] + usage[1], **_consistency(baseline_texts, allowed)},
        "founders_factory": {"tokens_last_build": ours_tokens,
                             "tokens_full_rerun_estimate": build["stats"].get("tokens_full_rerun_estimate"),
                             **_consistency(ours, allowed)},
        "note": "Mismatches count rupee amounts in the text that are not any of the plan's computed values.",
    }

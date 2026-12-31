"""Offline evaluation harness: python -m ff.eval.harness [--out results.md]

Runs the 15 fictional founders through a first build and three change
scenarios each, with whatever LLM client is configured (the offline fake by
default), and reports per scenario: nodes rebuilt and reused, tokens against
a full rerun, checker failures, and rupee amounts in the assets that do not
match the computed values. With the fake client, token counts are estimates
(characters / 4) and say nothing about model quality.
"""
from __future__ import annotations

import argparse
import statistics
from typing import Any

from .. import demo, render
from ..jobs import build_inline
from ..providers.fake_llm import FakeLLM
from ..service import make_services


def _mismatches(state: dict[str, Any], derived: dict[str, Any]) -> tuple[int, int]:
    lang = state["founder"].get("language", "hi")
    allowed = {raw for _, raw in render.placeholder_values(state, derived, lang).values() if isinstance(raw, int)}
    texts = [derived.get(k, {}).get("text") or derived.get(k, {}).get("whatsapp_text") or ""
             for k in ("plan_30_day", "loan_report", "catalog", "voice_summary")]
    amounts = [a for t in texts for a in render.money_amounts(t)]
    return len(amounts), sum(1 for a in amounts if a not in allowed)


def run(database_url: str = "sqlite://") -> list[dict[str, Any]]:
    svc = make_services(database_url)
    founder_id, _ = svc.store.create_founder("hi")
    rows = []
    for name, state in demo.eval_founders():
        bid, _ = svc.store.create_business(founder_id, state["founder"]["language"])
        ops = [{"op": "add" if k == "idea" else "replace", "path": f"/{k}", "value": v} for k, v in state.items()]
        p = svc.store.propose(bid, 0, ops, "form")
        svc.store.decide(p.id, "approve", confirm_warnings=True)
        first = build_inline(svc, bid)
        for scenario, make_ops in demo.CHANGE_SCENARIOS.items():
            v, current = svc.store.get_state(bid)
            p = svc.store.propose(bid, v, make_ops(current), "form")
            svc.store.decide(p.id, "approve", confirm_warnings=True)
            b = build_inline(svc, bid)
            _, after = svc.store.get_state(bid)
            st = b["stats"]
            tokens = st["tokens_in"] + st["tokens_out"]
            full = st.get("tokens_full_rerun_estimate") or tokens
            amounts, mismatches = _mismatches(after, b["derived"])
            rows.append({"founder": name, "scenario": scenario, "rebuilt": st["rebuilt"], "reused": st["reused"],
                         "tokens": tokens, "tokens_full": full,
                         "saved_pct": round(100 * (1 - tokens / full), 1) if full else 0.0,
                         "checker_failed_assets": sum(1 for k in ("catalog", "plan_30_day", "loan_report", "voice_summary")
                                                      if b["derived"].get(k, {}).get("status") not in (None, "ready")),
                         "amounts": amounts, "mismatches": mismatches,
                         "first_build_tokens": first["stats"]["tokens_in"] + first["stats"]["tokens_out"]})
            # put the plan back so every scenario starts from the same founder
            p = svc.store.propose(bid, svc.store.get_state(bid)[0],
                                  [{"op": "replace", "path": f"/{k}", "value": current[k]} for k in ("money", "products", "plan")], "form")
            svc.store.decide(p.id, "approve", confirm_warnings=True)
            build_inline(svc, bid)
    return rows


def to_markdown(rows: list[dict[str, Any]], offline: bool) -> str:
    lines = ["# Founders Factory evaluation", ""]
    if offline:
        lines += ["Run with the offline fake LLM: token counts are estimates (characters / 4).", ""]
    by = {}
    for r in rows:
        by.setdefault(r["scenario"], []).append(r)
    lines += ["| Scenario | Runs | Median nodes rebuilt | Median tokens saved vs full rerun | Assets failing checks | Amount mismatches |",
              "| --- | --- | --- | --- | --- | --- |"]
    for scenario, rs in by.items():
        lines.append(f"| {scenario} | {len(rs)} | {statistics.median(r['rebuilt'] for r in rs)} of 13 | "
                     f"{statistics.median(r['saved_pct'] for r in rs)}% | {sum(r['checker_failed_assets'] for r in rs)} | "
                     f"{sum(r['mismatches'] for r in rs)} of {sum(r['amounts'] for r in rs)} |")
    lines += ["", "| Founder | Scenario | Rebuilt | Reused | Tokens | Full rerun | Saved |", "| --- | --- | --- | --- | --- | --- | --- |"]
    for r in rows:
        lines.append(f"| {r['founder']} | {r['scenario']} | {r['rebuilt']} | {r['reused']} | {r['tokens']} | "
                     f"{r['tokens_full']} | {r['saved_pct']}% |")
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    svc_probe = make_services("sqlite://")
    rows = run()
    md = to_markdown(rows, isinstance(svc_probe.llm, FakeLLM))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(md)
    print(md)


if __name__ == "__main__":
    main()

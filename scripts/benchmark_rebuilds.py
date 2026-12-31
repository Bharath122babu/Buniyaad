"""Compare incremental rebuilds with actual full builds of the same version."""

import json
import platform
import statistics
from time import perf_counter_ns

from ff import demo
from ff.eval.harness import _mismatches
from ff.jobs import build_inline
from ff.providers.fake_llm import FakeLLM
from ff.providers.fake_speech import FakeSpeech
from ff.service import make_services


def benchmark():
    svc = make_services("sqlite://", llm=FakeLLM(), speech=FakeSpeech())
    owner, _ = svc.store.create_founder("en")
    rows = []

    def approve(bid, version, ops):
        patch = svc.store.propose(bid, version, ops, "form")
        svc.store.decide(patch.id, "approve", confirm_warnings=True)

    def measure(bid, mode):
        start = perf_counter_ns()
        result = build_inline(svc, bid, mode)
        ms = round((perf_counter_ns() - start) / 1e6, 3)
        st = result["stats"]
        if result["status"] != "done" or st["rebuilt"] + st["reused"] != 13:
            raise RuntimeError(f"Incomplete build: {st}")
        return result["derived"], st["rebuilt"], ms

    for name, state in demo.eval_founders():
        for case, change in demo.CHANGE_SCENARIOS.items():
            bid, _ = svc.store.create_business(owner, state["founder"]["language"])
            approve(
                bid,
                0,
                [
                    {
                        "op": "add" if k == "idea" else "replace",
                        "path": f"/{k}",
                        "value": v,
                    }
                    for k, v in state.items()
                ],
            )
            measure(bid, "full")
            version, before = svc.store.get_state(bid)
            approve(bid, version, change(before))
            _, after = svc.store.get_state(bid)
            # Full first would prime the memo with the edited version.
            inc, rebuilt, inc_ms = measure(bid, "incremental")
            full, baseline, full_ms = measure(bid, "full")
            amounts, mismatches = _mismatches(after, inc)
            rows.append(
                dict(
                    profile=name,
                    edit=case,
                    rebuilt=rebuilt,
                    full_nodes=baseline,
                    identical=inc == full,
                    incremental_ms=inc_ms,
                    full_ms=full_ms,
                    amounts=amounts,
                    unknown_amounts=mismatches,
                )
            )
    svc.sessions.kw["bind"].dispose()
    report = {}
    for case in [*demo.CHANGE_SCENARIOS, "all"]:
        selected = [r for r in rows if case == "all" or r["edit"] == case]
        report[case] = dict(
            pairs=len(selected),
            matches=sum(r["identical"] for r in selected),
            steps=sum(r["rebuilt"] for r in selected),
            full_steps=sum(r["full_nodes"] for r in selected),
            amounts=sum(r["amounts"] for r in selected),
            unknown=sum(r["unknown_amounts"] for r in selected),
            **{
                "median_" + k: statistics.median(r[k] for r in selected)
                for k in ("rebuilt", "incremental_ms", "full_ms")
            },
        )
    return dict(
        python=platform.python_version(),
        system=platform.system(),
        database="SQLite in memory",
        providers=["FakeLLM", "FakeSpeech"],
        summary=report,
        observations=rows,
    )


if __name__ == "__main__":
    print(json.dumps(benchmark(), indent=2))

import copy

import pytest

from ff import checker, render
from ff.compiler import Outcome, build
from ff.facts import load_schemes
from ff.logic import LogicError, evaluate, explain
from ff.service import make_services

from .conftest import SUNITA


def test_logic_operators():
    data = {"a": 5, "c": "x"}
    assert evaluate({"and": [{">": [{"var": "a"}, 3]}, {"in": [{"var": "c"}, ["x", "y"]]}]}, data)
    assert not evaluate({"or": [{"==": [{"var": "a"}, 1]}, {"!": [True]}]}, data)
    assert evaluate({"<=": [{"var": "missing"}, 3]}, data) is False
    with pytest.raises(LogicError):
        evaluate({"between": [1, 2]}, data)
    assert [c["held"] for c in explain({"and": [{"==": [1, 1]}, {"==": [1, 2]}]}, {})] == [True, False]


def test_schemes_file_is_valid_and_marked_unverified():
    book = load_schemes()
    assert book.schemes and all(s["verified"] is False for s in book.schemes)


def test_indian_money_format():
    assert render.money(4_000_000) == "₹40,000"
    assert render.money(12_500_050) == "₹1,25,000.50"
    assert render.money(-150_000) == "-₹1,500"


def test_checker_catches_each_rule():
    allowed = {"startup_total"}
    ok = checker.check_text(["शुरू करने का ख़र्चा {{startup_total}} है"], allowed, "hi")
    assert checker.status_of(ok) == "ready"
    bad = checker.check_text(["Starting costs are 18000 and {{unknown}}, guaranteed profit"], allowed, "hi", ["a"], 2)
    failed = {r.rule for r in checker.failures(bad)}
    assert failed == {"consistency.placeholders_known", "consistency.no_bare_numbers", "completeness.sections",
                      "language.script", "safety.no_promises"}
    assert checker.status_of(checker.check_text(["आधार 1234 5678 9012"], allowed, "hi")) == "blocked"
    claims = [{"text": "Tiffins sell well here", "verdict": "unsupported"}]
    assert not checker.check_text(["ठीक है"], allowed, "hi", judge_claims=claims)[-1].passed


@pytest.fixture(scope="module")
def svc():
    return make_services("sqlite://")


def test_full_graph_with_offline_ai(svc):
    r = build(svc.graph, copy.deepcopy(SUNITA), ctx=svc.context())
    assert all(rec.outcome == Outcome.RAN for rec in r.records.values())
    d = r.derived
    assert d["price_check"]["products"]["thali"]["position"] == "within" and d["price_check"]["demo_data"]
    assert [m["id"] for m in d["scheme_matches"]["matches"]] == ["udyam_registration", "pmfme"]
    for kind in ("catalog", "plan_30_day", "loan_report", "voice_summary"):
        assert d[kind]["status"] == "ready", (kind, d[kind]["checks"])
    assert "₹18,000" in d["plan_30_day"]["text"] and "₹27,060" in d["plan_30_day"]["text"]
    assert "₹60" in d["catalog"]["whatsapp_text"]
    assert d["catalog"]["ondc"]["bpp/providers"][0]["items"][0]["price"] == {"currency": "INR", "value": "60.00"}
    assert d["voice_summary"]["audio_blob"] and svc.blobs.get(d["voice_summary"]["audio_blob"])
    assert "<svg" in d["price_board"]["svg"] and "₹60" in d["price_board"]["svg"]
    # every rupee amount in the text assets is a computed value
    allowed = {raw for _, raw in render.placeholder_values(SUNITA, d, "hi").values()}
    for kind in ("plan_30_day", "loan_report", "voice_summary"):
        assert set(render.money_amounts(d[kind]["text"])) <= allowed


def test_asset_that_keeps_failing_is_marked_and_blocks_dependents(svc, monkeypatch):
    real = svc.ai.builder

    def bad_builder(asset, *a, **kw):
        out = real(asset, *a, **kw)
        if asset == "plan_30_day":
            out.headline = "रोज़ 99 थाली बेचें"  # a bare number, every time
        return out

    monkeypatch.setattr(svc.ai, "builder", bad_builder)
    events = []
    ctx = svc.context(emit=lambda t, p: events.append(t))
    r = build(svc.graph, copy.deepcopy(SUNITA), ctx=ctx)
    assert r.derived["plan_30_day"]["status"] == "needs_review" and r.derived["plan_30_day"]["attempts"] == 3
    assert r.records["A5"].outcome == Outcome.BLOCKED
    assert events.count("repair_started") == 2 and "node_blocked" in events


def test_changing_the_schemes_data_rebuilds_only_scheme_dependents(svc):
    first = build(svc.graph, copy.deepcopy(SUNITA), ctx=svc.context())
    ctx = svc.context()
    ctx.versions["schemes_version"] = "edited"
    second = build(svc.graph, copy.deepcopy(SUNITA), prior=first.records, ctx=ctx)
    changed = {nid for nid, rec in second.records.items() if rec.outcome != Outcome.CLEAN}
    assert changed == {"D8"}  # same matches, so the loan report is cut off and stays clean

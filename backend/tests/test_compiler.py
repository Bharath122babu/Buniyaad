import copy

import pytest

from ff.compiler import Graph, Node, Outcome, UndeclaredRead, build, plan
from ff.compiler.engine import DictMemo
from ff.compiler.graph import GraphError
from ff.nodes import finance_graph as default_graph

G = default_graph()


def outcomes(result):
    return {nid: r.outcome for nid, r in result.records.items()}


def test_graph_levels_follow_dependencies():
    assert G.levels == [["D1", "D2", "D3"], ["D4"], ["D5", "D6"]]
    assert G.descendants({"D1"}) == {"D4", "D5", "D6"}


def test_graph_rejects_cycles_unknown_outputs_and_self_reads():
    f = lambda s: 1  # noqa: E731
    with pytest.raises(GraphError):
        Graph([Node("A", "a", 1, ("/derived/b",), f), Node("B", "b", 1, ("/derived/a",), f)])
    with pytest.raises(GraphError):
        Graph([Node("A", "a", 1, ("/derived/missing",), f)])
    with pytest.raises(GraphError):
        Graph([Node("A", "a", 1, ("/derived/a",), f)])


def test_finance_golden_values(sunita_state):
    d = build(G, sunita_state).derived
    assert d["unit_economics"]["thali"] == {"price": 6000, "unit_cost": 2300, "margin": 3700, "margin_bp": 6166}
    assert d["capacity"] == {"minutes_available": 240, "minutes_needed": 180, "fits": True, "used_bp": 7500}
    assert d["startup_budget"] == {"total": 1_800_000, "gap": 0}
    assert d["monthly_pnl"] == {
        "open_days": 26, "units_per_day": 30, "revenue": 4_680_000, "variable_costs": 1_794_000,
        "fixed_costs": 180_000, "contribution_per_day": 111_000, "profit": 2_706_000,
    }
    assert d["breakeven"] == {"units_per_day": 2, "planned_units_per_day": 30, "covered": True}
    assert d["runway"] == {"cash_after_start": 2_200_000, "months": None, "self_sustaining": True}


def test_loss_making_plan_gives_finite_runway(sunita_state):
    sunita_state["plan"]["daily_units"]["thali"]["value"] = 1
    sunita_state["plan"]["fixed_costs"].append({"item": "rent", "amount": {"value": 600_000, "source": "founder_said"}, "per": "month"})
    d = build(G, sunita_state).derived
    assert d["monthly_pnl"]["profit"] == 26 * 3700 - 780_000
    assert d["runway"]["months"] == 2_200_000 // (780_000 - 26 * 3700)
    assert d["breakeven"]["covered"] is False


def test_first_build_runs_everything(sunita_state):
    assert set(outcomes(build(G, sunita_state)).values()) == {Outcome.RAN}


def test_no_change_rebuild_is_all_clean(sunita_state):
    first = build(G, sunita_state)
    second = build(G, sunita_state, prior=first.records)
    assert set(outcomes(second).values()) == {Outcome.CLEAN}
    assert second.derived == first.derived


def test_savings_change_worked_example(sunita_state):
    """Design v3, B5: savings 40,000 -> 25,000 with an 18,000 startup cost."""
    first = build(G, sunita_state)
    changed = copy.deepcopy(sunita_state)
    changed["money"]["savings"]["value"] = 2_500_000
    second = build(G, changed, prior=first.records)
    assert outcomes(second) == {
        "D1": Outcome.CLEAN, "D2": Outcome.CLEAN, "D3": Outcome.CUTOFF,
        "D4": Outcome.CLEAN, "D5": Outcome.CLEAN, "D6": Outcome.RAN,
    }
    assert second.derived["runway"]["cash_after_start"] == 700_000
    assert second.stats["rebuilt"] == 2 and second.stats["reused"] == 4


def test_price_change_cuts_off_where_outputs_stop_changing(sunita_state):
    first = build(G, sunita_state)
    changed = copy.deepcopy(sunita_state)
    changed["products"][0]["price"]["value"] = 6100
    o = outcomes(build(G, changed, prior=first.records))
    assert o["D1"] == Outcome.RAN and o["D4"] == Outcome.RAN
    assert o["D2"] == Outcome.CLEAN and o["D3"] == Outcome.CLEAN
    assert o["D5"] == Outcome.CUTOFF  # still 2 units a day


def test_full_mode_reruns_everything(sunita_state):
    first = build(G, sunita_state)
    second = build(G, sunita_state, prior=first.records, mode="full")
    assert set(outcomes(second).values()) == {Outcome.CUTOFF}


def test_memo_serves_a_state_seen_before(sunita_state):
    memo = DictMemo()
    a = build(G, sunita_state, memo=memo)
    changed = copy.deepcopy(sunita_state)
    changed["money"]["savings"]["value"] = 2_500_000
    b = build(G, changed, prior=a.records, memo=memo)
    back = build(G, sunita_state, prior=b.records, memo=memo)
    assert outcomes(back)["D6"] == Outcome.MEMO
    assert back.derived == a.derived


def test_missing_inputs_make_nodes_wait_and_dependents_wait_too(sunita_state):
    del sunita_state["founder"]["hours_per_day"]
    del sunita_state["plan"]["open_days_per_month"]
    o = outcomes(build(G, sunita_state))
    assert o["D2"] == Outcome.WAITING and o["D4"] == Outcome.WAITING
    assert o["D5"] == Outcome.WAITING and o["D6"] == Outcome.WAITING
    assert o["D1"] == Outcome.RAN and o["D3"] == Outcome.RAN


def test_waiting_node_runs_once_its_input_arrives(sunita_state):
    partial = copy.deepcopy(sunita_state)
    del partial["founder"]["hours_per_day"]
    first = build(G, partial)
    second = build(G, sunita_state, prior=first.records)
    assert outcomes(second)["D2"] == Outcome.RAN


def test_undeclared_read_is_a_loud_bug(sunita_state):
    sneaky = Node("X", "sneaky", 1, ("/money/savings/value",), lambda s: s.get("/money/max_loss/value"))
    with pytest.raises(UndeclaredRead):
        build(Graph([sneaky]), sunita_state)


def test_listing_children_needs_a_wildcard_pattern(sunita_state):
    peek = Node("X", "peek", 1, ("/plan/daily_units/thali/value",), lambda s: s.keys("/plan/daily_units"))
    with pytest.raises(UndeclaredRead):
        build(Graph([peek]), sunita_state)


def test_failing_node_is_recorded_not_raised(sunita_state):
    boom = Node("X", "boom", 1, ("/money/savings/value",), lambda s: 1 / 0)
    rec = build(Graph([boom]), sunita_state).records["X"]
    assert rec.outcome == Outcome.FAILED and rec.detail["error"] == "ZeroDivisionError"


def test_node_version_bump_forces_rerun(sunita_state):
    a = Node("X", "x", 1, ("/money/savings/value",), lambda s: s.get("/money/savings/value"))
    first = build(Graph([a]), sunita_state)
    b = Node("X", "x", 2, ("/money/savings/value",), lambda s: s.get("/money/savings/value"))
    assert build(Graph([b]), sunita_state, prior=first.records).records["X"].outcome == Outcome.RAN


def test_plan_for_savings_change(sunita_state):
    after = copy.deepcopy(sunita_state)
    after["money"]["savings"]["value"] = 2_500_000
    p = plan(G, sunita_state, after).as_dict()
    assert p["changed_paths"] == ["/money/savings/value"]
    assert p["dirty"] == [{"node": "D3", "because": ["/money/savings/value"]},
                          {"node": "D6", "because": ["/money/savings/value"]}]
    assert p["downstream_up_to"] == []
    assert p["reused"] == ["D1", "D2", "D4", "D5"]


def test_plan_ignores_fields_no_node_reads(sunita_state):
    after = copy.deepcopy(sunita_state)
    after["money"]["savings"]["source"] = "guess"
    after["founder"]["skills"] = ["tailoring"]
    assert plan(G, sunita_state, after).as_dict()["rebuild_up_to"] == 0


def test_plan_for_new_product(sunita_state):
    after = copy.deepcopy(sunita_state)
    after["products"].append({"id": "chai", "name": {"hi": "चाय"}, "unit": "cup",
                              "inputs": [{"item": "tea", "amount": {"value": 300, "source": "guess"}, "per": "unit"}],
                              "price": {"value": 1000, "source": "founder_said"},
                              "prep_minutes": {"value": 2, "source": "guess"}})
    p = plan(G, sunita_state, after).as_dict()
    assert [d["node"] for d in p["dirty"]] == ["D1", "D2"]
    assert p["downstream_up_to"] == ["D4", "D5", "D6"]

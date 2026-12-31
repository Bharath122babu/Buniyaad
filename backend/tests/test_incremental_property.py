"""Design v3, B16: for any sequence of changes, incremental build equals full rebuild."""
import copy

from hypothesis import given, settings
from hypothesis import strategies as st

from ff.compiler import Outcome, build
from ff.compiler.engine import DictMemo, inputs_hash
from ff.nodes import finance_graph as default_graph

from .conftest import SUNITA

G = default_graph()

paise = st.integers(min_value=0, max_value=5_000_000)


@st.composite
def edits(draw):
    """One random edit to the state, kept within the schema."""
    kind = draw(st.sampled_from([
        "savings", "price", "input", "units", "hours", "days", "fixed_add", "fixed_drop",
        "one_time", "prep", "new_product", "drop_product", "channel", "noise",
    ]))
    return kind, draw(paise), draw(st.integers(0, 60)), draw(st.floats(0.5, 16))


def apply_edit(state, edit):
    kind, money, small, hours = edit
    products = state["products"]
    v = lambda x: {"value": x, "source": "founder_said"}  # noqa: E731
    if kind == "savings":
        state["money"]["savings"] = v(money)
    elif kind == "price" and products:
        products[0]["price"] = v(money)
    elif kind == "input" and products:
        products[-1]["inputs"].append({"item": "extra", "amount": v(money % 5000), "per": "unit"})
    elif kind == "units" and products:
        state["plan"]["daily_units"][products[-1]["id"]] = v(small)
    elif kind == "hours":
        state["founder"]["hours_per_day"] = v(round(hours, 2))
    elif kind == "days":
        state["plan"]["open_days_per_month"] = v(max(1, small % 31))
    elif kind == "fixed_add":
        state["plan"]["fixed_costs"].append({"item": "f", "amount": v(money), "per": "month"})
    elif kind == "fixed_drop" and state["plan"]["fixed_costs"]:
        state["plan"]["fixed_costs"].pop(0)
    elif kind == "one_time":
        state["plan"]["one_time_costs"].append({"item": "o", "amount": v(money), "per": "once"})
    elif kind == "prep" and products:
        products[0]["prep_minutes"] = v(small)
    elif kind == "new_product" and len(products) < 4:
        pid = f"p{len(products)}"
        products.append({"id": pid, "name": {"en": pid}, "unit": "u",
                         "inputs": [{"item": "x", "amount": v(money % 3000), "per": "unit"}],
                         "price": v(money % 9000 + 1), "prep_minutes": v(small % 20)})
        state["plan"]["daily_units"][pid] = v(small)
    elif kind == "drop_product" and len(products) > 1:
        gone = products.pop()
        state["plan"]["daily_units"].pop(gone["id"], None)
    elif kind == "channel":
        state["channels"].append({"kind": "whatsapp", "setup_cost": v(money % 100_000)})
    elif kind == "noise":
        state["founder"]["skills"] = [f"skill{small}"]  # read by no node


@settings(max_examples=200, deadline=None)
@given(st.lists(edits(), min_size=1, max_size=12), st.booleans())
def test_incremental_equals_full(edit_list, use_memo):
    state = copy.deepcopy(SUNITA)
    memo = DictMemo() if use_memo else None
    prior = build(G, state, memo=memo).records
    for edit in edit_list:
        apply_edit(state, edit)
        incremental = build(G, state, prior=prior, memo=memo)
        full = build(G, state, mode="full")
        assert incremental.derived == full.derived
        # A clean node must really have had identical inputs to its previous run.
        for nid, rec in incremental.records.items():
            if rec.outcome is Outcome.CLEAN:
                assert rec.inputs_hash == prior[nid].inputs_hash
        prior = incremental.records


def test_inputs_hash_ignores_fields_a_node_does_not_read():
    state = copy.deepcopy(SUNITA)
    d3 = G.nodes["D3"]
    before = inputs_hash(d3, state)
    state["money"]["savings"]["source"] = "guess"
    state["founder"]["alias"] = "Sunita ji"
    assert inputs_hash(d3, state) == before
    state["money"]["savings"]["value"] += 1
    assert inputs_hash(d3, state) != before

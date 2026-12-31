from ff.state import invariants, schema


def codes(issues):
    return {i.code for i in issues}


def test_empty_state_is_valid_and_lists_required_fields_in_order():
    doc = schema.empty_state("b_x")
    assert invariants.check(doc) == []
    missing = schema.missing_required(doc)
    assert missing[:4] == ["/founder/alias", "/idea", "/founder/location", "/money/savings"]
    assert "/products/0" in missing


def test_complete_state_has_nothing_missing_and_no_issues(sunita_state):
    assert schema.missing_required(sunita_state) == []
    assert invariants.check(sunita_state) == []


def test_missing_required_expands_per_product(sunita_state):
    second = {"id": "chai", "name": {"hi": "चाय"}, "unit": "cup"}
    sunita_state["products"].append(second)
    missing = schema.missing_required(sunita_state)
    assert "/products/1/price" in missing and "/products/1/prep_minutes" in missing


def test_money_must_be_integer_paise(sunita_state):
    sunita_state["money"]["savings"]["value"] = 400.5
    assert "schema.int_type" in codes(invariants.check(sunita_state))
    sunita_state["money"]["savings"]["value"] = -1
    assert any(c.startswith("schema.") for c in codes(invariants.check(sunita_state)))


def test_unknown_fields_rejected(sunita_state):
    sunita_state["money"]["aadhaar"] = "x"
    assert "schema.extra_forbidden" in codes(invariants.check(sunita_state))


def test_pii_in_free_text_is_an_error(sunita_state):
    sunita_state["founder"]["skills"] = ["my aadhaar is 1234 5678 9012"]
    assert "privacy.aadhaar" in codes(invariants.check(sunita_state))
    sunita_state["founder"]["skills"] = ["pan ABCDE1234F"]
    assert "privacy.pan" in codes(invariants.check(sunita_state))
    sunita_state["founder"]["skills"] = ["call 9876543210"]  # a phone number is not a bank account
    assert invariants.check(sunita_state) == []


def test_price_at_or_below_cost_is_a_warning(sunita_state):
    sunita_state["products"][0]["price"]["value"] = 2300
    issues = invariants.check(sunita_state)
    assert codes(issues) == {"product.price_not_above_cost"}
    assert invariants.errors(issues) == []


def test_over_capacity_is_a_warning(sunita_state):
    sunita_state["plan"]["daily_units"]["thali"]["value"] = 41  # 41 x 6 min > 240 min
    assert codes(invariants.check(sunita_state)) == {"plan.over_capacity"}


def test_plan_rules(sunita_state):
    sunita_state["plan"]["daily_units"]["samosa"] = {"value": 5, "source": "founder_said"}
    sunita_state["plan"]["fixed_costs"][0]["per"] = "once"
    sunita_state["products"][0]["inputs"][0]["per"] = "month"
    found = codes(invariants.check(sunita_state))
    assert {"plan.unknown_product", "plan.fixed_not_monthly", "product.input_not_per_unit"} <= found


def test_assumption_must_point_at_existing_plan_field(sunita_state):
    sunita_state["assumptions"] = [{"id": "units", "path": "/plan/daily_units/thali", "label": {"en": "units"}}]
    assert invariants.check(sunita_state) == []
    sunita_state["assumptions"][0]["path"] = "/derived/breakeven"
    assert "assumption.bad_path" in codes(invariants.check(sunita_state))

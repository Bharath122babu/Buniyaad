"""Dynamic routing L0-L4 (docs/V1_01_PLAN.md section 4): every level is logged, preview starts nothing, past
requests teach L1, difficulty raises the tier, availability and pins move work, learning is off by default."""
from __future__ import annotations

from tests.v5.runtime.harness import runtime


def _levels(route):
    return [lv["level"] for lv in route.levels]


def test_preview_logs_every_level_and_starts_nothing(tmp_path):
    rt = runtime(tmp_path)
    route = rt.router.route("fix the bug in calc.py")
    assert _levels(route) == ["L0", "L1", "L2", "L3", "L4"]
    assert (route.team, route.agent, route.tier) == ("engineering", "Engineering Lead", "cheap")
    l4 = route.levels[-1]["detail"]
    assert {"team", "agent", "tier", "cascade_step"} <= set(l4) and l4["cascade_step"] == 0
    assert route.estimated_tokens > 0
    assert rt.store.active_runs() == []
    preview = rt.controls.route_preview(rt._founder, "/research tiffin prices")
    assert preview["agent"] == "Market Researcher" and [lv["level"] for lv in preview["levels"]][0] == "L0"


def test_l1_learns_from_past_requests_that_went_well(tmp_path):
    rt = runtime(tmp_path)
    text = "zorbify the quarterly widgets"
    assert rt.router.l1(text)["team"] is None
    for i in range(3):
        rt.office_store.record_route(f"run_{i}", "zorbify the quarterly widgets please", "operations",
                                     "Operations Manager", "cheap")
        rt.office_store.route_outcome(f"run_{i}", "pass", 100)
    l1 = rt.router.l1(text)
    assert l1["team"] == "operations" and l1["agent"] == "Operations Manager"


def test_l2_difficulty_moves_a_hard_request_up_one_tier(tmp_path):
    rt = runtime(tmp_path)
    easy, _ = rt.router.l2("fix calc.py", "Backend Builder")
    files = " ".join(f"m{i}.py" for i in range(5))
    hard, detail = rt.router.l2("refactor " + files + " " + "word " * 90, "Backend Builder")
    assert easy == "cheap" and hard == "strong" and detail["files"] == 5 and detail["difficulty"] >= 0.6
    for i in range(6):   # a history of failures for the agent raises the difficulty too
        rt.office_store.record_route(f"r{i}", "x", "engineering", "Backend Builder", "cheap")
        rt.office_store.route_outcome(f"r{i}", "fail", 10)
    assert rt.router.l2("fix calc.py", "Backend Builder")[1]["past_failure_rate"] == 1.0


def test_l3_a_paused_agent_hands_over_to_the_next_team_member(tmp_path):
    rt = runtime(tmp_path)
    assert rt.router.route("write an instagram post for diwali").agent == "Content Writer"
    rt.office_store.set_control("Content Writer", paused=True)
    route = rt.router.route("write an instagram post for diwali")
    l3 = route.levels[[lv["level"] for lv in route.levels].index("L3")]["detail"]
    assert route.agent != "Content Writer" and l3["tried"][0]["why"] == "paused"


def test_l3_a_pinned_agent_takes_only_its_pin(tmp_path):
    rt = runtime(tmp_path)
    rt.office_store.set_control("Customer Support", pinned_run="run_other", pinned_text="the refund")
    agent, detail = rt.router.l3("Customer Support", "run_mine")
    assert agent == "Customer Support" and detail["chosen"]["plan"] == "queue" and \
        detail["chosen"]["why"] == "pinned to other work"
    agent, detail = rt.router.l3("Customer Support", "run_other")
    assert detail["chosen"]["plan"] == "free copy" and detail["chosen"]["copy"] == 0


def test_l3_refuses_with_the_reason_when_a_device_or_permission_is_missing(tmp_path):
    rt = runtime(tmp_path, workspace=False)
    route = rt.router.route("/code fix it")
    assert route.refusal and "workspace" in route.refusal and route.levels[-1]["decision"] == "refused"
    (tmp_path / "b").mkdir()
    rt2 = runtime(tmp_path / "b", operators=())
    assert "only for operators" in rt2.router.route("/code fix it", operator=False).refusal


def test_learning_is_off_by_default_and_needs_fifty_runs(tmp_path):
    rt = runtime(tmp_path)
    assert rt.router.team_weights() == {}
    rt.router.learning = True
    for i in range(49):
        rt.office_store.record_route(f"r{i}", "x", "finance", "Finance Lead", "cheap")
        rt.office_store.route_outcome(f"r{i}", "fail", 1)
    assert rt.router.team_weights() == {}
    rt.office_store.record_route("r49", "x", "finance", "Finance Lead", "cheap")
    rt.office_store.route_outcome("r49", "fail", 1)
    w = rt.router.team_weights()
    assert w["finance"] < w["marketing"] and 0.5 <= w["finance"] <= 1.5


def test_embeddings_replace_tfidf_when_the_endpoint_offers_them(tmp_path):
    rt = runtime(tmp_path)

    def embed(texts):
        return [[1.0 if "Finance" in t or "thali" in t else 0.0, 1.0] for t in texts]
    rt.models.provider.embed = embed
    rt.models.provider.embed_model = "embed-small"
    rt.router._index = None
    assert rt.router.l1("thali")["method"] == "embeddings"

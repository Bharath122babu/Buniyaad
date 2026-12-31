from datetime import timedelta

import pytest

from ff import db
from ff.compiler import build
from ff.nodes import finance_graph as default_graph
from ff.store import Conflict, InvalidPatch, NeedsConfirmation, NotFound, SqlMemo

from .conftest import sunita_ops


def new_business(store):
    founder_id, token = store.create_founder("hi")
    business_id, state = store.create_business(founder_id, "hi")
    return founder_id, business_id


def approve(store, business_id, base, ops, **kw):
    p = store.propose(business_id, base, ops, "form")
    return store.decide(p.id, "approve", **kw)


def test_session_and_business_creation(store):
    founder_id, token = store.create_founder("hi")
    assert store.founder_for_token(token) == founder_id
    assert store.founder_for_token("wrong") is None
    business_id, state = store.create_business(founder_id)
    assert state["version"] == 0 and state["business_id"] == business_id
    assert store.get_state(business_id) == (0, state)


def test_approve_bumps_version_and_keeps_history(store):
    _, bid = new_business(store)
    approved = approve(store, bid, 0, sunita_ops())
    assert approved.status == "approved" and approved.applied_version == 1
    v, state = store.get_state(bid)
    assert v == 1 and state["version"] == 1 and state["founder"]["alias"] == "Sunita"
    assert store.get_state(bid, 0)[1]["founder"].get("alias") is None


def test_invalid_patches_are_refused_with_issues(store):
    _, bid = new_business(store)
    with pytest.raises(InvalidPatch) as err:
        store.propose(bid, 0, [{"op": "add", "path": "/money/savings", "value": {"value": -5, "source": "founder_said"}}], "form")
    assert err.value.issues
    with pytest.raises(InvalidPatch):
        store.propose(bid, 0, [{"op": "add", "path": "/derived/x", "value": 1}], "form")
    with pytest.raises(InvalidPatch):
        store.propose(bid, 0, [{"op": "add", "path": "/founder/skills", "value": ["1234 5678 9012"]}], "form")
    with pytest.raises(InvalidPatch):
        store.propose(bid, 0, [{"op": "replace", "path": "/x"}], "form")
    with pytest.raises(InvalidPatch):
        store.propose(bid, 0, [{"op": "add", "path": "/founder/alias", "value": "A"}], "made_up_source")


def test_reject_and_double_decision(store):
    _, bid = new_business(store)
    p = store.propose(bid, 0, [{"op": "add", "path": "/founder/alias", "value": "Sunita"}], "interviewer")
    assert store.decide(p.id, "reject").status == "rejected"
    with pytest.raises(Conflict):
        store.decide(p.id, "approve")
    assert store.get_state(bid)[0] == 0


def test_warnings_need_confirmation(store):
    _, bid = new_business(store)
    approve(store, bid, 0, sunita_ops())
    p = store.propose(bid, 1, [{"op": "replace", "path": "/plan/daily_units/thali/value", "value": 50}], "form")
    assert [w["code"] for w in p.warnings] == ["plan.over_capacity"]
    with pytest.raises(NeedsConfirmation):
        store.decide(p.id, "approve")
    assert store.decide(p.id, "approve", confirm_warnings=True).applied_version == 2


def test_edits_supersede_the_proposal(store):
    _, bid = new_business(store)
    p = store.propose(bid, 0, [{"op": "add", "path": "/founder/alias", "value": "Suneeta"}], "interviewer")
    done = store.decide(p.id, "approve", edits=[{"op": "add", "path": "/founder/alias", "value": "Sunita"}])
    assert done.id != p.id and done.status == "approved"
    assert store.get_patch(p.id).status == "superseded"
    assert store.get_state(bid)[1]["founder"]["alias"] == "Sunita"


def test_stale_patch_that_no_longer_applies_is_a_conflict(store):
    _, bid = new_business(store)
    approve(store, bid, 0, sunita_ops())
    stale = store.propose(bid, 1, [{"op": "remove", "path": "/plan/fixed_costs/1"}], "form")
    approve(store, bid, 1, [{"op": "remove", "path": "/plan/fixed_costs/1"}])
    with pytest.raises(Conflict):
        store.decide(stale.id, "approve")


def test_stale_patch_that_still_applies_goes_onto_head(store):
    _, bid = new_business(store)
    approve(store, bid, 0, sunita_ops())
    stale = store.propose(bid, 1, [{"op": "replace", "path": "/money/savings/value", "value": 2_500_000}], "form")
    approve(store, bid, 1, [{"op": "replace", "path": "/founder/alias", "value": "Sunita ji"}])
    assert store.decide(stale.id, "approve").applied_version == 3
    state = store.get_state(bid)[1]
    assert state["founder"]["alias"] == "Sunita ji" and state["money"]["savings"]["value"] == 2_500_000


def test_revert_within_window(store, monkeypatch):
    _, bid = new_business(store)
    approve(store, bid, 0, sunita_ops())
    p = approve(store, bid, 1, [{"op": "replace", "path": "/money/savings/value", "value": 2_500_000}])
    assert store.revert(p.id) == 3
    assert store.get_state(bid)[1]["money"]["savings"]["value"] == 4_000_000
    with pytest.raises(Conflict):
        store.revert(p.id)


def test_revert_after_window_is_refused(store, monkeypatch):
    _, bid = new_business(store)
    p = approve(store, bid, 0, sunita_ops())
    later = db.utcnow() + timedelta(minutes=11)
    monkeypatch.setattr(db, "utcnow", lambda: later)
    with pytest.raises(Conflict):
        store.revert(p.id)


def test_expired_proposal_cannot_be_approved(store, monkeypatch):
    _, bid = new_business(store)
    p = store.propose(bid, 0, [{"op": "add", "path": "/founder/alias", "value": "Sunita"}], "interviewer")
    later = db.utcnow() + timedelta(hours=25)
    monkeypatch.setattr(db, "utcnow", lambda: later)
    with pytest.raises(Conflict):
        store.decide(p.id, "approve")
    assert store.get_patch(p.id).status == "expired"


def test_one_open_proposal_per_assumption(store):
    _, bid = new_business(store)
    approve(store, bid, 0, sunita_ops())
    ops = lambda n: [{"op": "replace", "path": "/plan/daily_units/thali/value", "value": n}]  # noqa: E731
    first = store.propose(bid, 1, ops(20), "test", assumption_id="units")
    second = store.propose(bid, 1, ops(18), "test", assumption_id="units")
    assert store.get_patch(first.id).status == "expired"
    assert store.get_patch(second.id).status == "proposed"


def test_event_chain_verifies_and_detects_tampering(store):
    _, bid = new_business(store)
    approve(store, bid, 0, sunita_ops())
    assert store.verify_chain(bid)
    assert [e["type"] for e in store.events(bid)] == ["business_created", "patch_approved"]
    with store._sessions.begin() as s:
        row = s.query(db.EventRow).filter_by(business_id=bid, seq=2).one()
        row.payload = {**row.payload, "version": 99}
    assert not store.verify_chain(bid)


def test_builds_persist_records_for_incremental_rebuilds(store):
    _, bid = new_business(store)
    approve(store, bid, 0, sunita_ops())
    g = default_graph()
    v, state = store.get_state(bid)
    first = build(g, state, prior=store.prior_records(bid), memo=SqlMemo(store._sessions, bid))
    store.save_build(bid, v, "incremental", first)
    approve(store, bid, v, [{"op": "replace", "path": "/money/savings/value", "value": 2_500_000}])
    v2, state2 = store.get_state(bid)
    second = build(g, state2, prior=store.prior_records(bid), memo=SqlMemo(store._sessions, bid))
    build_id = store.save_build(bid, v2, "incremental", second)
    saved = store.get_build(build_id)
    assert saved["stats"]["rebuilt"] == 2 and saved["stats"]["reused"] == 4
    assert store.latest_build(bid)["version"] == v2


def test_delete_founder_erases_everything(store):
    founder_id, bid = new_business(store)
    approve(store, bid, 0, sunita_ops())
    store.delete_founder(founder_id)
    with pytest.raises(NotFound):
        store.get_state(bid)
    with store._sessions() as s:
        assert s.query(db.EventRow).count() == 0 and s.query(db.SnapshotRow).count() == 0
        assert s.query(db.SessionRow).count() == 0 and s.query(db.PatchRow).count() == 0

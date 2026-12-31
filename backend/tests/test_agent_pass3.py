"""Regressions for the pass-3 review (one block per finding; terminal findings 1, 2, 4 are in test_agent_pass2)."""
from __future__ import annotations

import os
import threading

import pytest

from ff.agentsys import AgentConfig, Orchestrator, ScriptedProvider
from ff.agentsys.checks import code_checks, dates, fill_answer, numbers
from ff.agentsys.config import ConfigError
from ff.agentsys.orchestrator import RESTART_ERROR
from ff.agentsys.providers import ChatResult
from ff.agentsys.runlock import DriverLock, lock_path
from ff.api import create_app

from .agent_helpers import ask, events, make_client, pending, seed, session, wait


def checked(summary: str, tool_result: dict, texts: list[str] | None = None, dates_: list[str] | None = None,
            data: dict | None = None) -> dict:
    evidence = {"tools": [{"tool": "t", "ok": True, "result": tool_result}], "approvals": [], "texts": texts or [],
                "dates": dates_ or []}
    return code_checks(["numbers_from_tools"], {"summary": summary, "data": data or {}}, evidence)[0]


# ---- 3. a decision whose result was saved before a crash resumes its step on restart -----------------------

def _decide_then_crash(agents: Orchestrator, approval_id: str, resumed: bool) -> None:
    """What decide() does, stopping where a crash would: after the result is saved (and, if `resumed`, after the
    step took it but before the goal was driven again, with the goal still reading waiting)."""
    claimed = agents.store.claim_approval(approval_id, "approved", None)
    agents.store.set_approval_result(approval_id, agents._apply(claimed, "approved"))
    if resumed:
        with agents._transitions:
            agents._resume_step(claimed, "approved", agents.store.approval(approval_id).result)
        agents.store.update_goal(claimed.goal_id, status="waiting")


@pytest.mark.parametrize("resumed", [False, True])
def test_a_waiting_goal_whose_decision_finished_before_a_crash_goes_on(resumed):
    client = make_client()
    auth = session(client)
    g = ask(client, auth, seed(client, auth), "aaj 25 thali biki")
    a = pending(client, auth, g["goal_id"])
    agents: Orchestrator = client.app.state.agents
    _decide_then_crash(agents, a["approval_id"], resumed)
    assert client.get(f"/v1/agents/goals/{g['goal_id']}", headers=auth).json()["status"] == "waiting"
    assert not [x for x in client.get("/v1/agents/approvals?status=pending", headers=auth).json()
                if x["goal_id"] == g["goal_id"]]                              # stranded: waiting on nothing
    Orchestrator(agents.svc, agents.config)                                   # a fresh process, same database
    g = wait(client, auth, g["goal_id"])
    assert g["status"] == "done", (g["status"], g["error"])
    decided = [e for e in events(client, auth, g["goal_id"]) if e["kind"] == "approval_decided"]
    assert len(decided) == 1 and decided[0]["data"]["recovered"] is True     # recorded once, not twice


# ---- 5. numbers: rupees for paise, dates, ranges, Unicode minus, lakh and crore ----------------------------

@pytest.mark.parametrize("summary, tool_result", [
    ("Sales were ₹2,500 this week.", {"sales_paise": 250000}),
    ("Sales were ₹2,500.50.", {"sales_paise": 250050}),
    ("Margin is 61.66%.", {"margin_bp": 6166}),
    ("Saved for 2026-12-28.", {"due_date": "2026-12-28"}),
    ("Saved for 28/12/2026.", {"due_date": "2026-12-28"}),
    ("She sells 5-7 thali a day.", {"low": 5, "high": 7}),
    ("Profit is −3000.", {"monthly_profit": -3000}),
    ("Profit is ₹1.5 lakh a year.", {"yearly_profit_paise": 15_000_000}),
    ("मुनाफ़ा 1.5 लाख है", {"yearly_profit_paise": 15_000_000}),
    ("Turnover 2 करोड़.", {"turnover": 20_000_000}),
    ("Turnover 2 crore.", {"turnover": 20_000_000}),
    ("२५ थाली बिकी", {"units": 25}),
    ("Sales ₹2,50,000.", {"sales": 250000}),
])
def test_numbers_written_the_way_people_write_them_pass(summary, tool_result):
    result = checked(summary, tool_result)
    assert result["passed"], result["detail"]


def test_today_and_the_goals_own_date_are_allowed():
    assert checked("Report for 2026-12-29.", {}, dates_=["2026-12-29"])["passed"]
    assert checked("Asked on 29/12/2026, due 2026-12-31.", {}, texts=["remind me on 2026-12-31"],
                   dates_=["2026-12-29"])["passed"]


@pytest.mark.parametrize("summary, tool_result, stray", [
    ("Sales were ₹4,500.", {"sales_paise": 250000}, "4500"),                # an invented number
    ("Profit is 3000.", {"monthly_profit": -3000}, "3000"),                  # a sign flip
    ("Profit is -3000.", {"monthly_profit": 3000}, "-3000"),
    ("Loss is −3000.", {"monthly_profit": 3000}, "-3000"),                  # Unicode minus keeps its sign
    ("Profit is ₹2 lakh.", {"yearly_profit_paise": 15_000_000}, "200000"),
    ("Profit is 1.5 lakh.", {"profit": 1.5}, "150000"),                     # 1.5 is not 1.5 lakh
    ("Sales were 2500.", {"sales": 250000}, "2500"),                        # only _paise fields scale
    ("Due 2027-01-05.", {"due_date": "2026-12-28"}, "2027-01-05"),          # an invented date
])
def test_invented_or_flipped_numbers_still_fail(summary, tool_result, stray):
    result = checked(summary, tool_result, dates_=["2026-12-29"])
    assert not result["passed"] and stray in result["detail"].replace(".0", "").replace("'", ""), result["detail"]


def test_dates_are_not_numbers():
    assert numbers("2026-12-28") == set() and dates("on 2026-12-28 and 28/12/2026") == {"2026-12-28"}
    assert numbers("5-7 thali") == {5.0, 7.0} and numbers("v-2") == {2.0} and numbers("1.5 lakh") == {150000.0}
    assert numbers("31/02/2026") == {31.0, 2.0, 2026.0}                       # not a real date: three numbers
    assert numbers("5 crates") == {5.0} and numbers("-3,000") == {-3000.0}


def test_the_answer_accepts_rupees_of_a_paise_source():
    out = {"text": "Sales {{s}}", "values": {"s": {"ref": "s1.data.sales", "format": "count"}}}
    assert fill_answer(out, {"s1": {"data": {"sales": 2500}}}, "en", sources=[{"sales_paise": 250000}])[1] == []


# ---- 6. identity numbers: only the link itself is skipped ----------------------------------------------------

@pytest.mark.parametrize("text", [
    "/v1/ note: Aadhaar 2345 6789 0123",
    "mailto:s@x.in?subject=Order&body=Aadhaar%202345%206789%200123",
    "https://wa.me/919876543210?text=PAN%20ABCDE1234F",
    "see /v1/businesses/b_1 and account 123456789012345",
])
def test_identity_numbers_beside_or_inside_a_link_are_found(text):
    result = code_checks(["no_identity_numbers"], {"summary": "ok", "data": {"link": text}},
                         {"tools": [], "approvals": [], "texts": []})[0]
    assert not result["passed"], text


@pytest.mark.parametrize("text", ["https://wa.me/919876543210?text=kal%20milte%20hain",
                                  "mailto:s@x.in?subject=Order&body=Hi", "/v1/businesses/b_1234567890ab/state"])
def test_plain_links_pass_the_identity_check(text):
    assert code_checks(["no_identity_numbers"], {"summary": "ok", "data": {"link": text}},
                       {"tools": [], "approvals": [], "texts": []})[0]["passed"]


def test_a_link_in_the_answer_is_checked_for_identity_numbers():
    out = {"text": "Send it: {{l}}", "values": {"l": {"ref": "s1.data.link", "format": "link"}}}
    bad = {"s1": {"data": {"link": "mailto:s@x.in?body=Aadhaar%202345%206789%200123"}}}
    assert any("identity" in p for p in fill_answer(out, bad, "en")[1])
    good = {"s1": {"data": {"link": "https://wa.me/919876543210?text=hi"}}}
    assert fill_answer(out, good, "en")[1] == []


# ---- 7. shutdown releases the driver lock only after its threads stopped -----------------------------------

class HeldRouter(ScriptedProvider):
    """The Router's model call blocks until released, like a slow model."""

    def __init__(self):
        self.entered, self.release = threading.Event(), threading.Event()

    def complete(self, *, messages, tools, tier, max_tokens, agent) -> ChatResult:  # noqa: ANN001
        if agent == "Router":
            self.entered.set()
            self.release.wait(10)
        return super().complete(messages=messages, tools=tools, tier=tier, max_tokens=max_tokens, agent=agent)


def _start_held_goal(tmp_path):  # noqa: ANN001, ANN202
    url = f"sqlite:///{tmp_path / 'ff.db'}"
    provider = HeldRouter()
    app = create_app(url, inline_jobs=True, agent_config=AgentConfig(), agent_provider=provider)
    from fastapi.testclient import TestClient
    client = TestClient(app)
    auth = session(client)
    bid = seed(client, auth)
    gid = client.post("/v1/agents/goals", json={"business_id": bid, "text": "should I raise price?"},
                      headers=auth).json()["goal_id"]
    assert provider.entered.wait(5)
    return url, provider, app.state.agents, client, auth, gid


def test_shutdown_keeps_the_lock_while_a_goal_thread_still_runs(tmp_path):
    url, provider, agents, *_ = _start_held_goal(tmp_path)
    try:
        assert agents.shutdown(timeout=0.2) is False
        with pytest.raises(ConfigError, match="one server process per database"):
            DriverLock(url)                                               # a new process cannot take over yet
    finally:
        provider.release.set()
    assert agents.shutdown(timeout=10) is True                            # once the thread ended, it is released
    DriverLock(url).release()


def test_shutdown_stops_drivers_and_fails_their_goals_as_a_restart_not_a_cancel(tmp_path):
    url, provider, agents, client, auth, gid = _start_held_goal(tmp_path)
    threading.Timer(0.3, provider.release.set).start()
    assert agents.shutdown(timeout=10) is True
    DriverLock(url).release()                                             # the lock was given up
    g = agents.store.goal(gid)
    assert g.status == "failed" and g.error == RESTART_ERROR and not g.cancel_requested


# ---- 9. the driver lock follows a symlinked database to the real file --------------------------------------

def test_the_lock_of_a_symlinked_database_is_the_real_files(tmp_path):
    real = tmp_path / "data" / "ff.db"
    real.parent.mkdir()
    real.touch()
    link = tmp_path / "link.db"
    os.symlink(real, link)
    assert lock_path(f"sqlite:///{link}") == real.resolve().with_name("ff.db.agents.lock")
    first = DriverLock(f"sqlite:///{real}")
    try:
        with pytest.raises(ConfigError):
            DriverLock(f"sqlite:///{link}")                               # the same database under another name
    finally:
        first.release()

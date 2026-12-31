"""API sweep: every route in the OpenAPI document is called with valid inputs and, when it needs a
session, without one.

How coverage is proved: every case below is registered with `@covers("METHOD /path", ...)`, and
every request goes through `Rec`, which matches it to its route template and records the status.
`test_zz_every_route_is_covered` (last in the file) then checks, against `app.openapi()`:

- statically, that every route has a registered case and every authed route a 401 case;
- dynamically (when the cases ran in this session), that every route answered 2xx at least once
  and every authed route answered 401 without a token and with a bad one.
"""
from __future__ import annotations

import io
import json
import re
import time
import zipfile
from collections import defaultdict
from typing import Any

import pytest
from fastapi.testclient import TestClient

from ff.agentsys import AgentConfig
from ff.api import create_app
from ff.providers.fake_llm import FakeLLM
from ff.providers.llm import LLMRequest, LLMResponse
from ff.service import make_services

from .conftest import sunita_ops

# ---- recording client ---------------------------------------------------------------------

DECLARED: dict[str, set[str]] = defaultdict(set)   # "METHOD /template" -> {"ok", "401"}
SEEN: dict[str, set[int]] = defaultdict(set)        # "METHOD /template" -> statuses seen
SEEN_NOAUTH: dict[str, set[int]] = defaultdict(set)  # same, for requests sent without a valid token


def covers(*routes: str, kind: str = "ok"):
    """Register the routes a case calls, so the coverage test can check them without running it."""
    for r in routes:
        DECLARED[r].add(kind)

    def deco(fn):
        return fn
    return deco


def _spec_routes(app) -> dict[str, dict[str, Any]]:
    return {f"{m.upper()} {p}": op for p, ops in app.openapi()["paths"].items() for m, op in ops.items()}


def _authed(op: dict[str, Any]) -> bool:
    return any(p.get("name") == "authorization" and p.get("in") == "header" for p in op.get("parameters", []))


def _matcher(app):
    pats = []
    for key in _spec_routes(app):
        method, path = key.split(" ", 1)
        rx = "^" + re.sub(r"\\\{[^}]+\\\}", "[^/]+", re.escape(path)) + "$"
        # literal routes beat templated ones (e.g. /events.json vs /events)
        pats.append((path.count("{"), method, re.compile(rx), key))
    pats.sort(key=lambda p: p[0])
    return pats


class Rec:
    """A TestClient that records which route template each request hit and with what status."""

    def __init__(self, client: TestClient):
        self.c = client
        self.pats = _matcher(client.app)

    def route(self, method: str, url: str) -> str | None:
        path = url.split("?", 1)[0]
        for _, m, rx, key in self.pats:
            if m == method.upper() and rx.match(path):
                return key
        return None

    def request(self, method: str, url: str, **kw):
        r = self.c.request(method, url, **kw)
        key = self.route(method, url)
        if key is not None:
            auth = (kw.get("headers") or {}).get("Authorization", "")
            (SEEN_NOAUTH if auth in ("", "Bearer nope") else SEEN)[key].add(r.status_code)
        return r

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)

    def patch(self, url, **kw):
        return self.request("PATCH", url, **kw)

    def delete(self, url, **kw):
        return self.request("DELETE", url, **kw)


def ok(r, status: int = 200):
    assert r.status_code == status, f"{r.request.method} {r.request.url} -> {r.status_code}: {r.text[:400]}"
    return r.json() if r.headers.get("content-type", "").startswith(("application/json", "application/problem+json")) else r


def keys_of(d: dict[str, Any], *names: str) -> None:
    missing = [n for n in names if n not in d]
    assert not missing, f"missing {missing} in {sorted(d)}"


# ---- fixtures ---------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def app(tmp_path_factory):
    ws = tmp_path_factory.mktemp("ws")
    (ws / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (ws / "test_calc.py").write_text("from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n")
    fixtures = __file__.replace("test_api_sweep.py", "v5/runtime/fixtures")
    env = {"FF_BROWSER_BACKEND": "node", "FF_BROWSER_FIXTURES": fixtures, "FF_BROWSER_ALLOW": "fixtures.test",
           "FF_DESKTOP_MODE": "dry_run", "FF_DESKTOP_ALLOWED_APPS": "xterm",
           "FF_DESKTOP_ALLOW_TERMINALS": "1"}
    return Rec(TestClient(create_app("sqlite://", inline_jobs=True,
                                     agent_config=AgentConfig(workspace=ws, operators=("*",)),
                                     runtime_options={"env": env})))


@pytest.fixture(scope="module")
def auth(app) -> dict[str, str]:
    r = ok(app.post("/v1/sessions", json={"language": "hi"}), 201)
    return {"Authorization": f"Bearer {r['token']}"}


@pytest.fixture(scope="module")
def bid(app, auth) -> str:
    """A seeded, built demo business; tests that change it build on each other in file order."""
    r = ok(app.post("/v1/dev/seed", json={"persona": "sunita"}, headers=auth), 201)
    keys_of(r, "business_id", "build_id", "demo")
    return r["business_id"]


# ---- meta, sessions ------------------------------------------------------------------------------

@covers("GET /healthz", "GET /v1/config", "GET /v1/graph")
def test_meta(app):
    assert ok(app.get("/healthz")) == {"status": "ok"}
    keys_of(ok(app.get("/v1/config")), "offline_ai", "speech", "env", "facts_version", "schemes_version", "demo_facts")
    g = ok(app.get("/v1/graph"))
    assert len(g["nodes"]) == 13 and g["levels"]


@covers("POST /v1/sessions", "POST /v1/sessions/pin")
def test_sessions_and_pin(app, auth):
    r = ok(app.post("/v1/sessions", json={"language": "en"}), 201)
    keys_of(r, "founder_id", "token")
    assert app.post("/v1/sessions/pin", json={"pin": "4321"}, headers=auth).status_code == 204


@covers("DELETE /v1/founders/me")
def test_delete_me(app):
    t = ok(app.post("/v1/sessions", json={}), 201)["token"]
    h = {"Authorization": f"Bearer {t}"}
    ok(app.post("/v1/dev/seed", json={}, headers=h), 201)
    assert app.delete("/v1/founders/me", headers=h).status_code == 204
    assert app.get("/v1/agents/status", headers=h).status_code == 401   # token is gone too


# ---- businesses, conversation, patches -----------------------------------------------------------------

@covers("POST /v1/businesses", "GET /v1/businesses/{business_id}", "GET /v1/businesses/{business_id}/next-question",
        "POST /v1/businesses/{business_id}/turns", "GET /v1/businesses/{business_id}/turns",
        "POST /v1/businesses/{business_id}/patches", "GET /v1/patches/{patch_id}",
        "POST /v1/patches/{patch_id}/decision", "POST /v1/patches/{patch_id}/revert",
        "GET /v1/businesses/{business_id}/events", "GET /v1/businesses/{business_id}/rebuild-plan")
def test_business_turns_patches(app, auth):
    b = ok(app.post("/v1/businesses", json={"language": "hi"}, headers=auth), 201)
    keys_of(b, "business_id", "version", "state", "missing_fields")
    nb = b["business_id"]
    q = ok(app.get(f"/v1/businesses/{nb}/next-question", headers=auth))
    keys_of(q, "path", "text", "audio_url", "missing_fields", "progress", "done")
    assert q["path"] == "/founder/alias" and q["done"] is False
    t = ok(app.post(f"/v1/businesses/{nb}/turns", data={"text": "मेरा नाम सुनीता है", "focus_path": q["path"],
                                                        "intent": "answer"}, headers=auth))
    assert t["understood"] and t["proposed_patch"]["patch_id"]
    turns = ok(app.get(f"/v1/businesses/{nb}/turns", headers=auth))["turns"]
    assert [x["role"] for x in turns][-1] in ("founder", "assistant") and turns
    # the rest of the plan as one form patch, then a decision, a read, a revert
    p = ok(app.post(f"/v1/businesses/{nb}/patches", json={"base_version": 0, "ops": sunita_ops()}, headers=auth), 201)
    keys_of(p, "patch_id", "business_id", "base_version", "ops", "status", "warnings")
    assert ok(app.get(f"/v1/patches/{p['patch_id']}", headers=auth))["status"] == "proposed"
    d = ok(app.post(f"/v1/patches/{p['patch_id']}/decision", json={"decision": "approve", "confirm_warnings": True},
                    headers=auth))
    assert d["patch"]["status"] == "approved" and d["new_version"] == 1 and d["rebuild_plan"]["rebuild_up_to"] == 13
    got = ok(app.get(f"/v1/businesses/{nb}", headers=auth))
    keys_of(got, "business_id", "version", "state", "missing_fields", "build", "latest_build", "building")
    assert got["version"] == 1 and got["missing_fields"] == []
    plan = ok(app.get(f"/v1/businesses/{nb}/rebuild-plan", headers=auth))
    keys_of(plan, "dirty", "from_version", "to_version", "assets_up_to", "assets_reused")
    s = ok(app.post(f"/v1/businesses/{nb}/patches", json={
        "base_version": 1, "ops": [{"op": "replace", "path": "/money/savings/value", "value": 2_500_000}]}, headers=auth), 201)
    ok(app.post(f"/v1/patches/{s['patch_id']}/decision", json={"decision": "approve"}, headers=auth))
    rv = ok(app.post(f"/v1/patches/{s['patch_id']}/revert", headers=auth))
    assert rv["new_version"] == 3 and "rebuild_plan" in rv
    ev = ok(app.get(f"/v1/businesses/{nb}/events", headers=auth))
    assert ev["chain_ok"] and len(ev["events"]) >= 3 and ev["patches"]


# ---- builds and assets -----------------------------------------------------------------------------------

@covers("POST /v1/businesses/{business_id}/builds", "GET /v1/builds/{build_id}", "GET /v1/builds/{build_id}/nodes",
        "GET /v1/builds/{build_id}/events")
def test_builds(app, auth, bid):
    b = ok(app.post(f"/v1/businesses/{bid}/builds", json={"mode": "full"}, headers=auth), 201)
    keys_of(b, "build_id", "status", "events_url")
    got = ok(app.get(f"/v1/builds/{b['build_id']}", headers=auth))
    assert got["status"] == "done" and got["stats"]["rebuilt"] == 13
    nodes = ok(app.get(f"/v1/builds/{b['build_id']}/nodes", headers=auth))["nodes"]
    assert len(nodes) == 13 and {"node", "outcome", "name", "deps"} <= set(nodes[0])
    sse = app.get(b["events_url"], headers=auth)
    assert sse.status_code == 200 and sse.headers["content-type"].startswith("text/event-stream")
    assert "event: build_done" in sse.text


@covers("GET /v1/businesses/{business_id}/assets", "GET /v1/businesses/{business_id}/assets/{kind}",
        "GET /v1/businesses/{business_id}/assets/{kind}/diff", "GET /v1/businesses/{business_id}/provenance",
        "GET /v1/audio/{blob_id}")
def test_assets_diff_provenance_audio(app, auth, bid):
    listed = ok(app.get(f"/v1/businesses/{bid}/assets", headers=auth))
    assert {a["kind"]: a["status"] for a in listed["assets"]} == dict.fromkeys(
        ["price_board", "catalog", "plan_30_day", "loan_report", "voice_summary"], "ready")
    get = lambda kind, **p: app.get(f"/v1/businesses/{bid}/assets/{kind}", params=p, headers=auth)  # noqa: E731
    for kind in ("price_board", "catalog", "plan_30_day", "loan_report", "voice_summary"):
        j = ok(get(kind))
        assert j["status"] == "ready" and "version" in j
        assert get(kind, format="text").status_code == 200
    assert get("price_board", format="svg").headers["content-type"].startswith("image/svg+xml")
    assert get("loan_report", format="html").text.startswith("<!doctype html>")
    assert ok(get("catalog", format="ondc"))["bpp/providers"]
    audio = get("voice_summary", format="audio")
    assert audio.status_code == 200 and audio.headers["content-type"].startswith("audio/")
    # a second build makes a diff possible
    p = ok(app.post(f"/v1/businesses/{bid}/patches", json={
        "base_version": ok(app.get(f"/v1/businesses/{bid}", headers=auth))["version"],
        "ops": [{"op": "replace", "path": "/money/savings/value", "value": 2_500_000}]}, headers=auth), 201)
    ok(app.post(f"/v1/patches/{p['patch_id']}/decision", json={"decision": "approve"}, headers=auth))
    ok(app.post(f"/v1/businesses/{bid}/builds", json={}, headers=auth), 201)
    d = ok(app.get(f"/v1/businesses/{bid}/assets/loan_report/diff", headers=auth))
    keys_of(d, "kind", "from_version", "to_version", "changed", "summary", "summary_audio_url")
    assert d["changed"] and d["summary_audio_url"].startswith("/v1/audio/")
    au = app.get(d["summary_audio_url"])
    assert au.status_code == 200 and au.headers["content-type"].startswith("audio/")
    prov = ok(app.get(f"/v1/businesses/{bid}/provenance", params={"path": "/money/savings"}, headers=auth))
    assert prov["kind"] == "input" and prov["value"]["value"] == 2_500_000
    calc = ok(app.get(f"/v1/businesses/{bid}/provenance", params={"placeholder": "startup_total"}, headers=auth))
    assert calc["kind"] == "computed" and calc["inputs"]


# ---- ledger, tests, forks, schemes -------------------------------------------------------------------------

@covers("POST /v1/businesses/{business_id}/ledger", "POST /v1/ledger/{entry_id}/confirm", "PATCH /v1/ledger/{entry_id}",
        "DELETE /v1/ledger/{entry_id}", "GET /v1/businesses/{business_id}/ledger", "GET /v1/businesses/{business_id}/tests",
        "POST /v1/dev/replay-ledger")
def test_ledger_and_tests(app, auth, bid):
    d = ok(app.post(f"/v1/businesses/{bid}/ledger", data={"text": "आज 18 थाली बिकी"}, headers=auth), 201)
    keys_of(d, "entry_id", "date", "units", "sales_paise", "status", "readback")
    c = ok(app.post(f"/v1/ledger/{d['entry_id']}/confirm", json={"edits": None}, headers=auth))
    assert c["entry"]["status"] == "confirmed"
    u = ok(app.patch(f"/v1/ledger/{d['entry_id']}", json={"units": {"thali": 17}}, headers=auth))
    assert u["entry"]["units"] == {"thali": 17}
    k = ok(app.post(f"/v1/businesses/{bid}/ledger", data={"fields": json.dumps({"units": {"thali": 3}})}, headers=auth), 201)
    assert app.delete(f"/v1/ledger/{k['entry_id']}", headers=auth).status_code == 204
    h = ok(app.get(f"/v1/businesses/{bid}/ledger", headers=auth))
    assert [e["entry_id"] for e in h["entries"]] == [d["entry_id"]] and h["today"]
    t = ok(app.get(f"/v1/businesses/{bid}/tests", headers=auth))
    keys_of(t, "tests", "proposals", "scale")
    r = ok(app.post("/v1/dev/replay-ledger", json={"business_id": bid, "days": 7, "pattern": "below_plan"}, headers=auth))
    assert r["demo"] is True and any(x["status"] == "red" for x in r["tests"])


@covers("POST /v1/businesses/{business_id}/forks", "GET /v1/businesses/{business_id}/forks",
        "GET /v1/businesses/{business_id}/compare/{fork_id}", "POST /v1/forks/{fork_id}/patches",
        "POST /v1/forks/{fork_id}/adopt", "DELETE /v1/forks/{fork_id}")
def test_forks(app, auth, bid):
    f = ok(app.post(f"/v1/businesses/{bid}/forks", json={"template": "raise_price"}, headers=auth), 201)
    keys_of(f, "fork_id", "parent_id", "template", "label")
    assert [x["fork_id"] for x in ok(app.get(f"/v1/businesses/{bid}/forks", headers=auth))["forks"]] == [f["fork_id"]]
    cmp = ok(app.get(f"/v1/businesses/{bid}/compare/{f['fork_id']}", headers=auth))
    keys_of(cmp, "current", "what_if", "deltas", "label")
    v = ok(app.post(f"/v1/forks/{f['fork_id']}/patches", json={
        "ops": [{"op": "replace", "path": "/plan/daily_units/thali/value", "value": 25}]}, headers=auth))
    assert v["version"] >= 1
    p = ok(app.post(f"/v1/forks/{f['fork_id']}/adopt", headers=auth))
    assert p["status"] == "proposed" and p["business_id"] == bid
    ok(app.post(f"/v1/patches/{p['patch_id']}/decision", json={"decision": "approve", "confirm_warnings": True}, headers=auth))
    assert app.delete(f"/v1/forks/{f['fork_id']}", headers=auth).status_code == 204
    assert ok(app.get(f"/v1/businesses/{bid}/forks", headers=auth))["forks"] == []


@covers("GET /v1/businesses/{business_id}/schemes", "POST /v1/businesses/{business_id}/schemes/{scheme_id}/dismiss",
        "POST /v1/speech/tts", "GET /v1/businesses/{business_id}/export", "GET /v1/metrics/summary",
        "GET /v1/metrics/export")
def test_schemes_speech_export_metrics(app, auth, bid):
    s = ok(app.get(f"/v1/businesses/{bid}/schemes", headers=auth))
    keys_of(s, "matches", "hidden", "data_version", "verified")
    first = s["matches"][0]["id"]
    assert app.post(f"/v1/businesses/{bid}/schemes/{first}/dismiss", headers=auth).status_code == 204
    assert first in ok(app.get(f"/v1/businesses/{bid}/schemes", headers=auth))["hidden"]
    url = ok(app.post("/v1/speech/tts", json={"text": "नमस्ते", "lang": "hi"}, headers=auth))["audio_url"]
    assert app.get(url).headers["content-type"].startswith("audio/")
    z = zipfile.ZipFile(io.BytesIO(app.get(f"/v1/businesses/{bid}/export", headers=auth).content))
    assert {"README.txt", "state.json", "events.json", "ledger.json", "turns.json"} <= set(z.namelist())
    m = ok(app.get("/v1/metrics/summary", params={"business_id": bid}, headers=auth))
    assert m["builds"] and m["offline_ai"] is True
    csv = app.get("/v1/metrics/export", params={"business_id": bid}, headers=auth)
    assert csv.status_code == 200 and csv.text.startswith("build_id,")


class _BaselineLLM:
    """Not the offline fake (so the baseline runs), but deterministic: delegates to it, except the baseline."""

    def __init__(self):
        self.fake = FakeLLM()

    def complete(self, request: LLMRequest) -> LLMResponse:
        if request.function == "baseline.all_assets":
            return LLMResponse(json.dumps({"plan_30_day": "Day 1: cook. Cost ₹18,000.", "loan_report": "Profit ₹27,060.",
                                           "whatsapp": "Thali ₹60", "summary": "Start with ₹18,000."}), 10, 20)
        return self.fake.complete(request)


@covers("POST /v1/eval/baseline", "POST /v1/dev/seed")
def test_eval_baseline(app, auth, bid):
    # Offline (the default), the server says the baseline needs a real model: 409 by design.
    r = app.post("/v1/eval/baseline", json={"business_id": bid}, headers=auth)
    assert r.status_code == 409 and r.json()["code"]
    # With a (stub) real client plugged in, it compares.
    other = Rec(TestClient(create_app(services=make_services("sqlite://", llm=_BaselineLLM()), inline_jobs=True)))
    t = ok(other.post("/v1/sessions", json={}), 201)["token"]
    h = {"Authorization": f"Bearer {t}"}
    b = ok(other.post("/v1/dev/seed", json={"persona": "meena"}, headers=h), 201)["business_id"]
    out = ok(other.post("/v1/eval/baseline", json={"business_id": b}, headers=h))
    keys_of(out, "baseline", "founders_factory", "note")
    assert out["baseline"]["amounts"] >= 1


# ---- agents ------------------------------------------------------------------------------------------------

SETTLED = ("done", "failed", "cancelled", "waiting")


def wait_goal(app, auth, goal_id: str, timeout: float = 20.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        g = ok(app.get(f"/v1/agents/goals/{goal_id}", headers=auth))
        if g["status"] in SETTLED:
            return g
        time.sleep(0.02)
    raise AssertionError(f"goal {goal_id} did not settle: {g['status']}")


def pending_for(app, auth, goal_id: str) -> dict[str, Any]:
    items = [a for a in ok(app.get("/v1/agents/approvals", headers=auth)) if a["goal_id"] == goal_id]
    assert len(items) == 1, items
    return items[0]


def decide(app, auth, approval_id: str, decision: str, answer: str | None = None) -> dict[str, Any]:
    body = {"decision": decision} | ({"answer": answer} if answer else {})
    return ok(app.post(f"/v1/agents/approvals/{approval_id}/decision", json=body, headers=auth))


GOAL_KEYS = ("goal_id", "business_id", "text", "status", "route", "plan", "answer", "approvals", "usage", "error",
             "created_at", "finished_at")


@covers("GET /v1/agents/status", "GET /v1/agents/profiles", "GET /v1/agents/tools")
def test_agent_system(app, auth, bid):
    s = ok(app.get("/v1/agents/status", params={"business_id": bid}, headers=auth))
    keys_of(s, "provider", "features", "budget", "mcp")
    assert s["provider"]["kind"] == "scripted" and s["features"]["workspace"] is True
    assert s["mcp"] == {"http_path": "/mcp", "stdio_command": "python -m ff.agentsys.mcp"}
    profiles = ok(app.get("/v1/agents/profiles", headers=auth))
    assert profiles and all({"name", "purpose", "tier", "tools", "max_tool_calls", "token_budget", "enabled"} <= set(p)
                            for p in profiles)
    tools = ok(app.get("/v1/agents/tools", headers=auth))
    assert {t["tier"] for t in tools} <= {"T0", "T1", "T2"} and {"T0", "T1", "T2"} <= {t["tier"] for t in tools}


# The five one-tap examples on the Ask screen (frontend EXAMPLE_GOALS), each driven to "done".
@pytest.mark.parametrize("text,steps", [
    ("Should I rent a stall at the weekly market?", []),
    ("Aaj 25 thali biki, 300 ka gas bhara", [("confirm_entry", "approve", None)]),
    ("Which schemes can I apply for?", []),
    ("Draft a reorder message to my supplier", [("question", "approve", "Ramesh 9876543210 ko bolo kal 10 kg aata bhejo"),
                                                ("send_message", "approve", None)]),
    ("How did this week go?", []),
])
@covers("POST /v1/agents/goals", "GET /v1/agents/goals/{goal_id}", "GET /v1/agents/approvals",
        "POST /v1/agents/approvals/{approval_id}/decision", "GET /v1/agents/goals")
def test_example_goals_to_done(app, auth, bid, text, steps):
    r = ok(app.post("/v1/agents/goals", json={"business_id": bid, "text": text}, headers=auth), 201)
    assert set(r) == {"goal_id", "status"} and r["status"] == "queued"
    g = wait_goal(app, auth, r["goal_id"])
    keys_of(g, *GOAL_KEYS)
    for kind, decision, answer in steps:
        assert g["status"] == "waiting", (text, g["status"], g["error"])
        a = pending_for(app, auth, g["goal_id"])
        keys_of(a, "approval_id", "goal_id", "step_id", "kind", "title", "detail", "status", "created_at")
        assert a["kind"] == kind, (text, a["kind"])
        decide(app, auth, a["approval_id"], decision, answer)
        g = wait_goal(app, auth, g["goal_id"])
    assert g["status"] == "done", (text, g["status"], g["error"])
    assert g["answer"]["text"] and g["finished_at"] and g["error"] is None
    listed = ok(app.get("/v1/agents/goals", params={"business_id": bid}, headers=auth))
    assert any(x["goal_id"] == g["goal_id"] and x["status"] == "done" for x in listed)


def test_scheme_question_is_answered_without_a_handoff(app, auth, bid):
    """BUG-8: a question about schemes is an eligibility check; only an explicit ask to apply is handed to her."""
    r = ok(app.post("/v1/agents/goals", json={"business_id": bid, "text": "Which schemes can I apply for?"}, headers=auth), 201)
    g = wait_goal(app, auth, r["goal_id"])
    assert g["status"] == "done" and g["approvals"] == [], (g["status"], g["approvals"])


@covers("GET /v1/agents/goals/{goal_id}/events.json", "GET /v1/agents/goals/{goal_id}/events")
def test_goal_events(app, auth, bid):
    gid = ok(app.post("/v1/agents/goals", json={"business_id": bid, "text": "should I raise price?"}, headers=auth), 201)["goal_id"]
    assert wait_goal(app, auth, gid)["status"] == "done"
    evs = ok(app.get(f"/v1/agents/goals/{gid}/events.json", params={"after": 0}, headers=auth))
    assert evs[0]["kind"] == "goal_started" and evs[-1]["kind"] == "goal_finished"
    assert all({"seq", "at", "kind", "step_id", "agent", "data"} <= set(e) for e in evs)
    assert ok(app.get(f"/v1/agents/goals/{gid}/events.json", params={"after": evs[-1]["seq"]}, headers=auth)) == []
    sse = app.get(f"/v1/agents/goals/{gid}/events", headers=auth)
    assert sse.status_code == 200 and sse.headers["content-type"].startswith("text/event-stream")
    assert sse.text.count("\nevent: ") + sse.text.startswith("event: ") >= 1 and "event: goal_finished" in sse.text


@covers("POST /v1/agents/goals/{goal_id}/cancel")
def test_cancel_and_reject(app, auth, bid):
    gid = ok(app.post("/v1/agents/goals", json={"business_id": bid, "text": "aaj 12 thali biki"}, headers=auth), 201)["goal_id"]
    assert wait_goal(app, auth, gid)["status"] == "waiting"
    assert ok(app.post(f"/v1/agents/goals/{gid}/cancel", headers=auth))["status"] == "cancelled"
    assert ok(app.get(f"/v1/agents/goals/{gid}", headers=auth))["status"] == "cancelled"
    assert not [a for a in ok(app.get("/v1/agents/approvals", headers=auth)) if a["goal_id"] == gid]
    # reject path
    g2 = ok(app.post("/v1/agents/goals", json={"business_id": bid, "text": "customer ko reply karo ki kal tiffin 1 baje aayega"},
                     headers=auth), 201)["goal_id"]
    assert wait_goal(app, auth, g2)["status"] == "waiting"
    decide(app, auth, pending_for(app, auth, g2)["approval_id"], "reject")
    assert wait_goal(app, auth, g2)["status"] == "done"
    rejected = ok(app.get("/v1/agents/approvals", params={"status": "rejected"}, headers=auth))
    assert any(a["goal_id"] == g2 for a in rejected)


def test_code_goal(app, auth, bid):
    g = ok(app.post("/v1/agents/goals", json={"business_id": bid,
                                               "text": 'fix the bug: replace "return a - b" with "return a + b" in calc.py'},
                    headers=auth), 201)
    g = wait_goal(app, auth, g["goal_id"], timeout=30)
    a = pending_for(app, auth, g["goal_id"])          # the test run after the edit waits for her
    assert g["status"] == "waiting" and a["kind"] == "run_command", g["error"]
    decide(app, auth, a["approval_id"], "approve")
    g = wait_goal(app, auth, g["goal_id"], timeout=30)
    assert g["status"] == "done", g["error"]
    assert g["answer"]["text"] == "Changed calc.py. Tests passed. Review verdict: approve."


@covers("POST /mcp")
def test_mcp(app, auth, bid):
    rpc = lambda method, params=None, id_=1: app.post("/mcp", headers=auth, json={  # noqa: E731
        "jsonrpc": "2.0", "id": id_, "method": method, **({"params": params} if params is not None else {})})
    init = ok(rpc("initialize", {}))["result"]
    assert init["serverInfo"]["name"] == "founders-factory"
    assert app.post("/mcp", headers=auth, json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
    assert ok(rpc("ping"))["result"] == {}
    tools = ok(rpc("tools/list"))["result"]["tools"]
    names = {t["name"] for t in tools}
    v5 = {"fs.read", "fs.glob", "fs.grep", "computer.screenshot", "web.search", "web.fetch"}   # run-free v5 tools
    assert "memory.write" in names and all("business_id" in t["inputSchema"]["required"] for t in tools
                                           if t["name"] not in v5)
    w = ok(rpc("tools/call", {"name": "memory.write", "arguments": {"business_id": bid, "key": "sweep", "value": "hi"}}))
    assert w["result"]["isError"] is False
    rd = ok(rpc("tools/call", {"name": "memory.read", "arguments": {"business_id": bid, "key": "sweep"}}))["result"]
    assert rd["isError"] is False and "hi" in rd["content"][0]["text"]


# ---- the v5 runtime (docs/V5_API.md) -----------------------------------------------------------------------

def _run_settled(app, auth, run_id: str, final: bool = False) -> dict[str, Any]:
    deadline = time.monotonic() + 60
    want = ("completed", "failed", "canceled") if final else ("completed", "failed", "canceled", "input_required")
    while True:
        v = ok(app.get(f"/v1/runs/{run_id}", headers=auth))
        if v["status"] in want:
            return v
        assert time.monotonic() < deadline, v["status"]
        time.sleep(0.03)


@covers("POST /v1/runs", "GET /v1/runs", "GET /v1/runs/{run_id}", "GET /v1/runs/{run_id}/events",
        "POST /v1/runs/{run_id}/cancel", "GET /v1/devices/terminal/{session_id}/output", "GET /v1/leases")
def test_v5_runs(app, auth):
    ws = app.c.app.state.agents.config.workspace   # earlier cases may have fixed the bug already: put it back
    (ws / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    r = ok(app.post("/v1/runs", json={"text": "/code fix the bug in calc.py"}, headers=auth), 201)
    keys_of(r, "run_id", "root_task_id", "status")
    v = _run_settled(app, auth, r["run_id"])
    assert v["status"] == "input_required"
    [a] = [x for x in ok(app.get("/v1/agents/approvals", headers=auth)) if x["run_id"] == r["run_id"]]
    assert a["kind"] == "terminal_command"
    decide(app, auth, a["approval_id"], "approve", None)
    v = _run_settled(app, auth, r["run_id"], final=True)
    assert v["status"] == "completed", v
    evs = ok(app.get(f"/v1/runs/{r['run_id']}/events", params={"after": 0, "limit": 500}, headers=auth))
    assert evs[0]["seq"] == 1 and evs[-1]["kind"] == "run_finished"
    assert any(x["run_id"] == r["run_id"] for x in ok(app.get("/v1/runs", params={"limit": 5}, headers=auth)))
    sessions = ok(app.get("/v1/devices", headers=auth))["terminal"]["sessions"]
    out = ok(app.get(f"/v1/devices/terminal/{sessions[0]['id']}/output", params={"after": 0}, headers=auth))
    keys_of(out, "text", "next")
    assert isinstance(ok(app.get("/v1/leases", headers=auth)), list)
    r2 = ok(app.post("/v1/runs", json={"text": "/code fix the bug in calc.py"}, headers=auth), 201)
    assert ok(app.post(f"/v1/runs/{r2['run_id']}/cancel", headers=auth))["status"] == "canceled"


@covers("GET /v1/devices", "GET /v1/devices/desktop/screenshot", "POST /v1/devices/desktop/pause",
        "POST /v1/devices/desktop/resume", "POST /v1/devices/desktop/stop", "POST /v1/devices/desktop/mode",
        "GET /v1/devices/browser/state", "GET /v1/catalog")
def test_v5_devices_and_catalog(app, auth):
    d = ok(app.get("/v1/devices", headers=auth))
    keys_of(d, "desktop", "browser", "terminal", "editor", "workspace")
    r = ok(app.post("/v1/runs", json={"text": "/computer open a terminal and type hello"}, headers=auth), 201)
    assert _run_settled(app, auth, r["run_id"])["status"] == "input_required"   # Return in xterm: her yes first
    [a] = [x for x in ok(app.get("/v1/agents/approvals", headers=auth)) if x["run_id"] == r["run_id"]]
    assert a["kind"] == "terminal_command" and a["payload"]["command"] == "hello"
    decide(app, auth, a["approval_id"], "approve", None)
    assert _run_settled(app, auth, r["run_id"], final=True)["status"] == "completed"
    shot = app.get("/v1/devices/desktop/screenshot", headers=auth)
    assert shot.status_code == 200 and shot.headers["content-type"] == "image/png"
    assert ok(app.post("/v1/devices/desktop/pause", headers=auth))["paused"] is True
    assert ok(app.post("/v1/devices/desktop/resume", headers=auth))["paused"] is False
    assert ok(app.post("/v1/devices/desktop/stop", headers=auth))["paused"] is True
    ok(app.post("/v1/devices/desktop/resume", headers=auth))
    assert ok(app.post("/v1/devices/desktop/mode", json={"mode": "dry_run"}, headers=auth)) == {"mode": "dry_run"}
    b = ok(app.post("/v1/runs", json={"text": "/browse what plans are listed on https://fixtures.test/plans.html"},
                    headers=auth), 201)
    assert _run_settled(app, auth, b["run_id"], final=True)["status"] == "completed"
    state = ok(app.get("/v1/devices/browser/state", headers=auth))
    keys_of(state, "url", "title", "tabs", "state_text")
    cat = ok(app.get("/v1/catalog", headers=auth))
    keys_of(cat, "pods", "agents", "tools")
    assert len(cat["agents"]) == 25   # the v1.01 roster


@covers("GET /v1/agents/live", "POST /v1/agents/{name}/pause", "POST /v1/agents/{name}/resume",
        "POST /v1/agents/{name}/flag", "POST /v1/agents/{name}/chat", "GET /v1/agents/{name}/availability",
        "POST /v1/commands", "GET /v1/route/preview", "GET /v1/cost", "GET /v1/reports",
        "GET /v1/reports/{report_id}", "POST /v1/reports/{report_id}/read", "GET /v1/voice",
        "POST /v1/voice/transcribe", "GET /v1/notify", "POST /v1/notify/test")
def test_v101_office_routes(app, auth, monkeypatch):
    rt = app.c.app.state.runtime
    live = ok(app.get("/v1/agents/live", headers=auth))
    assert len({r["agent"] for r in live}) == 25 and {"agent", "copy", "status", "run_id", "task_id", "goal",
                                                      "last_line"} <= set(live[0])
    name = "Content%20Writer"
    assert ok(app.get(f"/v1/agents/{name}/availability", headers=auth))["available"] is True
    assert ok(app.post(f"/v1/agents/{name}/pause", json={}, headers=auth)) == {"status": "paused"}
    assert ok(app.get(f"/v1/agents/{name}/availability", headers=auth))["reason"] == "paused"
    assert ok(app.post(f"/v1/agents/{name}/resume", json={}, headers=auth)) == {"status": "resumed"}
    flag = ok(app.post(f"/v1/agents/{name}/flag", json={"note": "too long"}, headers=auth))
    assert flag["status"] == "paused" and flag["flag_id"].startswith("flag")
    ok(app.post(f"/v1/agents/{name}/resume", json={}, headers=auth))
    chat = ok(app.post(f"/v1/agents/{name}/chat", json={"text": "what are you doing?"}, headers=auth))
    assert set(chat) == {"reply", "voice", "noted"} and chat["noted"] is False
    assert app.post("/v1/agents/Nobody/pause", json={}, headers=auth).status_code == 404
    cmd = ok(app.post("/v1/commands", json={"text": "/go Backend Builder"}, headers=auth))
    assert cmd["ok"] is True and cmd["kind"] == "go"
    assert ok(app.post("/v1/commands", json={"text": "/go Nobody"}, headers=auth))["ok"] is False
    prev = ok(app.get("/v1/route/preview", params={"text": "/code fix the bug"}, headers=auth))
    assert prev["agent"] == "Engineering Lead" and [lv["level"] for lv in prev["levels"]] == ["L0", "L2", "L3", "L4"]
    cost = ok(app.get("/v1/cost", headers=auth))
    keys_of(cost, "today", "by_agent", "limits")
    from ff.tools.docs import render_report
    # a report in this founder's inbox (agents drop them with comms.drop_report): her id from a run of hers
    r = ok(app.post("/v1/runs", json={"text": "/business how did the week go"}, headers=auth), 201)
    owner = rt.store.run(r["run_id"]).founder_id
    rid = rt.office_store.add_report(owner, None, "Scribe", "Week 12", "md",
                                     render_report({"title": "Week 12", "sections": [{"heading": "Sales"}]}, "md"))
    listed = ok(app.get("/v1/reports", headers=auth))
    assert listed[0]["id"] == rid and listed[0]["read"] is False
    f = app.get(f"/v1/reports/{rid}", headers=auth)
    assert f.status_code == 200 and f.headers["content-type"].startswith("text/markdown") and b"Week 12" in f.content
    assert ok(app.post(f"/v1/reports/{rid}/read", json={}, headers=auth))["read"] is True
    voice = ok(app.get("/v1/voice", headers=auth))
    assert voice["languages"] == ["en", "hi"]
    if not voice["whisper_available"]:
        assert app.post("/v1/voice/transcribe", files={"audio": ("a.wav", b"RIFF")}, headers=auth).status_code == 409
        from ff.devices import voice as voice_mod
        monkeypatch.setattr(voice_mod.WhisperTranscriber, "available", staticmethod(lambda: (True, None)))
        monkeypatch.setattr(voice_mod.WhisperTranscriber, "transcribe", lambda self, path, language=None: {"text": "namaste"})
    assert ok(app.post("/v1/voice/transcribe", files={"audio": ("a.wav", b"RIFF")}, data={"lang": "hi"},
                       headers=auth)) == {"text": "namaste"}
    info = ok(app.get("/v1/notify", headers=auth))
    assert set(info) == {"channel", "configured", "quiet_hours"}

    class Phone:
        name = "webhook"
        sent: list[str] = []

        def send(self, title, text, topic):
            self.sent.append(topic)

        def secrets(self):
            return ()
    monkeypatch.setattr(rt.v101.notifier, "channel", Phone())
    assert ok(app.post("/v1/notify/test", json={}, headers=auth)) == {"sent": True} and Phone.sent == ["needs_you"]


# ---- auth: every authed route refuses a missing or bad token -------------------------------------------------

def _all_routes():
    return sorted(_spec_routes(create_app("sqlite://", inline_jobs=True)).items())


AUTHED = [k for k, op in _all_routes() if _authed(op)]
for _k in AUTHED:
    DECLARED[_k].add("401")


@pytest.mark.parametrize("route", AUTHED)
def test_authed_route_needs_a_session(app, route):
    method, path = route.split(" ", 1)
    url = re.sub(r"\{[^}]+\}", "x_1", path)
    body = {"json": {}} if method in ("POST", "PATCH") else {}
    for headers in ({}, {"Authorization": "Bearer nope"}):
        r = app.request(method, url, headers=headers, **body)
        assert r.status_code == 401, (route, headers, r.status_code, r.text[:200])
        assert r.json()["code"] == "unauthorized"


def test_another_founder_is_refused(app, auth, bid):
    t = ok(app.post("/v1/sessions", json={}), 201)["token"]
    other = {"Authorization": f"Bearer {t}"}
    assert app.get(f"/v1/businesses/{bid}", headers=other).status_code == 403
    assert app.get(f"/v1/businesses/{bid}/ledger", headers=other).status_code == 403
    r = app.post("/v1/agents/goals", json={"business_id": bid, "text": "hello"}, headers=other)
    assert r.status_code in (403, 404), r.text


# ---- the coverage check (keep last) ------------------------------------------------------------------------

def test_zz_every_route_is_covered(app):
    spec = _spec_routes(app.c.app)
    with open(__file__.replace("tests/test_api_sweep.py", "openapi.json")) as f:
        disk = {f"{m.upper()} {p}" for p, ops in json.load(f)["paths"].items() for m in ops}
    assert set(spec) == disk, f"openapi.json is out of date: {sorted(set(spec) ^ disk)}"
    no_case = [k for k in spec if "ok" not in DECLARED.get(k, set())]
    no_401 = [k for k, op in spec.items() if _authed(op) and "401" not in DECLARED.get(k, set())]
    unknown = [k for k in DECLARED if k not in spec]
    assert not no_case and not no_401 and not unknown, {"no case": no_case, "no 401 case": no_401, "not in spec": unknown}
    if SEEN:  # the cases ran in this session: check what really happened
        never_2xx = [k for k in spec if not any(200 <= s < 300 for s in SEEN.get(k, set()) | SEEN_NOAUTH.get(k, set()))]
        never_401 = [k for k, op in spec.items() if _authed(op) and 401 not in SEEN_NOAUTH.get(k, ())]
        assert not never_2xx and not never_401, {"never answered 2xx": never_2xx, "never answered 401": never_401}

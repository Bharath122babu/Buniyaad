"""End-to-end flows from the design's demo script, over HTTP with the offline AI."""
import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

from ff.api import create_app


@pytest.fixture
def client():
    return TestClient(create_app("sqlite://", inline_jobs=True))


def session(client, lang="hi"):
    token = client.post("/v1/sessions", json={"language": lang}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def say(client, auth, bid, text, **form):
    r = client.post(f"/v1/businesses/{bid}/turns", data={"text": text, **form}, headers=auth)
    assert r.status_code == 200, r.text
    return r.json()


def approve(client, auth, patch_id, **kw):
    r = client.post(f"/v1/patches/{patch_id}/decision", json={"decision": "approve", **kw}, headers=auth)
    assert r.status_code == 200, r.text
    return r.json()


ANSWERS = {
    "/founder/alias": "मेरा नाम सुनीता है",
    "/idea": "घर से टिफ़िन का काम",
    "/founder/location": "ग्वालियर",
    "/money/savings": "चालीस हज़ार",
    "/founder/hours_per_day": "चार घंटे",
    "/products/0": "थाली",
    "/products/0/price": "साठ रुपये",
    "/products/0/inputs/0": "23 रुपये",
    "/products/0/prep_minutes": "6 मिनट",
    "/plan/daily_units": "30",
    "/plan/open_days_per_month": "26 दिन",
    "/plan/one_time_costs/0": "बर्तन और टिफ़िन डिब्बे, 18 हज़ार रुपये",
    "/plan/fixed_costs/0": "गैस 1800 रुपये महीना",
    "/money/loan_need": "नहीं चाहिए",
}


def intake(client, auth):
    bid = client.post("/v1/businesses", json={"language": "hi"}, headers=auth).json()["business_id"]
    for _ in range(30):
        q = client.get(f"/v1/businesses/{bid}/next-question", headers=auth).json()
        if q["done"]:
            return bid
        assert q["audio_url"].startswith("/v1/audio/")
        answer = ANSWERS.get(q["path"]) or ANSWERS[q["path"].replace("/products/0/inputs/0", "/products/0/inputs/0")]
        turn = say(client, auth, bid, answer, focus_path=q["path"], intent="answer")
        assert turn["understood"], (q["path"], turn)
        assert "सही है" in turn["proposed_patch"]["readback"]["text"]
        approve(client, auth, turn["proposed_patch"]["patch_id"], confirm_warnings=True)
    raise AssertionError("intake did not finish")


def test_voice_intake_to_kit(client):
    auth = session(client)
    bid = intake(client, auth)
    biz = client.get(f"/v1/businesses/{bid}", headers=auth).json()
    assert biz["missing_fields"] == [] and biz["state"]["money"]["savings"]["value"] == 4_000_000
    assert biz["state"]["products"][0]["price"]["ref"].startswith("t_")
    b = client.post(f"/v1/businesses/{bid}/builds", json={"mode": "incremental"}, headers=auth).json()
    assert b["status"] == "done"
    assets = client.get(f"/v1/businesses/{bid}/assets", headers=auth).json()["assets"]
    assert {a["kind"]: a["status"] for a in assets} == {
        "price_board": "ready", "catalog": "ready", "plan_30_day": "ready", "loan_report": "ready",
        "voice_summary": "ready"}
    # "Why this number?": a price traces back to the turn where she said it
    prov = client.get(f"/v1/businesses/{bid}/provenance", params={"path": "/products/0/price"}, headers=auth).json()
    assert prov["source"] == "founder_said" and prov["said"]["text"] == "साठ रुपये"
    calc = client.get(f"/v1/businesses/{bid}/provenance", params={"placeholder": "startup_total"}, headers=auth).json()
    assert calc["node"] == "D3" and calc["kind"] == "computed"


def test_audio_turn_and_low_confidence(client):
    auth = session(client)
    bid = client.post("/v1/businesses", json={}, headers=auth).json()["business_id"]
    r = client.post(f"/v1/businesses/{bid}/turns", files={"audio": ("a.webm", "मेरा नाम सुनीता है".encode(), "audio/webm")},
                    data={"focus_path": "/founder/alias", "intent": "answer"}, headers=auth).json()
    assert r["understood"] and r["transcript"] == "मेरा नाम सुनीता है"
    r = client.post(f"/v1/businesses/{bid}/turns", files={"audio": ("a.webm", b"\xff\xfe\x00", "audio/webm")},
                    headers=auth).json()
    assert r["understood"] is False and "समझ नहीं" in r["reply"]["text"]


def test_skip_uses_a_labelled_guess_and_required_fields_cannot_be_skipped(client):
    auth = session(client)
    bid = client.post("/v1/businesses", json={}, headers=auth).json()["business_id"]
    r = client.post(f"/v1/businesses/{bid}/turns", data={"skip": "/founder/hours_per_day"}, headers=auth).json()
    assert r["proposed_patch"]["ops"][0]["value"] == {"value": 4.0, "source": "guess"}
    r = client.post(f"/v1/businesses/{bid}/turns", data={"skip": "/money/savings"}, headers=auth).json()
    assert r["understood"] is False


@pytest.fixture
def seeded(client):
    auth = session(client)
    out = client.post("/v1/dev/seed", json={"persona": "sunita"}, headers=auth).json()
    return auth, out["business_id"]


def test_change_by_voice_then_diff_and_revert(client, seeded):
    auth, bid = seeded
    turn = say(client, auth, bid, "अब मेरे पास पच्चीस हज़ार हैं", intent="change")
    assert turn["proposed_patch"]["ops"][0]["path"] == "/money/savings"
    d = approve(client, auth, turn["proposed_patch"]["patch_id"])
    # an upper bound: A3 and A5 sit downstream of D6; the build then cuts them off
    assert set(d["rebuild_plan"]["assets_up_to"]) == {"A3", "A4", "A5"} and "A1" in d["rebuild_plan"]["assets_reused"]
    b = client.post(f"/v1/businesses/{bid}/builds", json={"mode": "incremental"}, headers=auth).json()
    events = client.get(f"/v1/builds/{b['build_id']}/events", headers=auth)
    assert events.headers["content-type"].startswith("text/event-stream")
    assert "event: build_done" in events.text and "event: node_skipped" in events.text
    diff = client.get(f"/v1/businesses/{bid}/assets/loan_report/diff", params={"from_version": 1}, headers=auth).json()
    assert {c["placeholder"] for c in diff["changed"]} == {"savings"}
    assert "₹40,000 → ₹25,000" in diff["summary"]
    r = client.post(f"/v1/patches/{turn['proposed_patch']['patch_id']}/revert", headers=auth).json()
    assert r["new_version"] == 3


def test_ledger_red_test_proposes_and_update_my_plan(client, seeded):
    auth, bid = seeded
    tests = client.get(f"/v1/businesses/{bid}/tests", headers=auth).json()
    assert {t["status"] for t in tests["tests"]} == {"insufficient_data"}
    out = client.post("/v1/dev/replay-ledger", json={"business_id": bid, "days": 7, "pattern": "below_plan"},
                      headers=auth).json()
    units = next(t for t in out["tests"] if t["assumption_id"] == "units_thali")
    assert units["status"] == "red" and 16 <= units["observed"] <= 20 and units["proposal_id"]
    again = client.get(f"/v1/businesses/{bid}/tests", headers=auth).json()
    assert next(t for t in again["tests"] if t["assumption_id"] == "units_thali")["proposal_id"] == units["proposal_id"]
    d = approve(client, auth, units["proposal_id"])
    state = client.get(f"/v1/businesses/{bid}", headers=auth).json()["state"]
    assert state["plan"]["daily_units"]["thali"]["source"] == "observed"
    assert d["rebuild_plan"]["rebuild_up_to"] > 0


def test_keep_my_number_snoozes(client, seeded):
    auth, bid = seeded
    out = client.post("/v1/dev/replay-ledger", json={"business_id": bid, "days": 7}, headers=auth).json()
    pid = next(t for t in out["tests"] if t["assumption_id"] == "units_thali")["proposal_id"]
    r = client.post(f"/v1/patches/{pid}/decision", json={"decision": "reject", "reason": "festival week"}, headers=auth)
    assert r.status_code == 200
    t = next(t for t in client.get(f"/v1/businesses/{bid}/tests", headers=auth).json()["tests"]
             if t["assumption_id"] == "units_thali")
    assert t["snoozed_until"] and t["proposal_id"] is None


def test_ledger_by_voice_keypad_photo_and_corrections(client, seeded):
    auth, bid = seeded
    d = client.post(f"/v1/businesses/{bid}/ledger", data={"text": "आज 18 थाली बिकी"}, headers=auth).json()
    assert d["units"] == {"thali": 18} and d["sales_paise"] == 108_000 and "सही है" in d["readback"]["text"]
    c = client.post(f"/v1/ledger/{d['entry_id']}/confirm", json={"edits": {"sales_paise": 100_000}}, headers=auth).json()
    assert c["entry"]["status"] == "confirmed" and c["entry"]["sales_paise"] == 100_000
    k = client.post(f"/v1/businesses/{bid}/ledger", data={"fields": json.dumps({"units": {"thali": 20}})},
                    headers=auth).json()
    assert k["via"] == "keypad"
    assert client.delete(f"/v1/ledger/{k['entry_id']}", headers=auth).status_code == 204
    p = client.post(f"/v1/businesses/{bid}/ledger", files={"photo": ("k.jpg", "22 थाली".encode(), "image/jpeg")},
                    headers=auth).json()
    assert p["via"] == "photo" and p["units"] == {"thali": 22}
    u = client.patch(f"/v1/ledger/{d['entry_id']}", json={"units": {"thali": 17}}, headers=auth)
    assert u.status_code == 200 and u.json()["entry"]["units"] == {"thali": 17}
    hist = client.get(f"/v1/businesses/{bid}/ledger", headers=auth).json()["entries"]
    assert [e["entry_id"] for e in hist] == [d["entry_id"]]
    bad = client.post(f"/v1/businesses/{bid}/ledger", data={"fields": json.dumps({"units": {"ghost": 1}})},
                      headers=auth).json()
    assert bad["units"] == {}


def test_what_if_compare_and_adopt(client, seeded):
    auth, bid = seeded
    f = client.post(f"/v1/businesses/{bid}/forks", json={"template": "raise_price"}, headers=auth).json()
    cmp = client.get(f"/v1/businesses/{bid}/compare/{f['fork_id']}", headers=auth).json()
    assert cmp["deltas"]["monthly_profit"] == 26 * 30 * 500
    assert client.post(f"/v1/forks/{f['fork_id']}/patches", headers=auth, json={
        "ops": [{"op": "replace", "path": "/plan/daily_units/thali/value", "value": 25}]}).status_code == 200
    patch = client.post(f"/v1/forks/{f['fork_id']}/adopt", headers=auth).json()
    approve(client, auth, patch["patch_id"])
    state = client.get(f"/v1/businesses/{bid}", headers=auth).json()["state"]
    assert state["products"][0]["price"]["value"] == 6500 and state["plan"]["daily_units"]["thali"]["value"] == 25
    assert client.delete(f"/v1/forks/{f['fork_id']}", headers=auth).status_code == 204
    assert client.get(f"/v1/businesses/{bid}/forks", headers=auth).json()["forks"] == []


def test_assets_formats_schemes_export_metrics(client, seeded):
    auth, bid = seeded
    get = lambda path, **p: client.get(f"/v1/businesses/{bid}{path}", params=p, headers=auth)  # noqa: E731
    assert get("/assets/price_board", format="svg").headers["content-type"].startswith("image/svg+xml")
    assert "Today&#x27;s prices" in get("/assets/price_board", format="svg", lang="en").text
    assert get("/assets/loan_report", format="html").text.startswith("<!doctype html>")
    assert get("/assets/catalog", format="ondc").json()["bpp/providers"][0]["items"][0]["id"] == "thali"
    assert get("/assets/voice_summary", format="audio").headers["content-type"] == "audio/wav"
    tr = get("/assets/plan_30_day", lang="en").json()
    assert tr["translation"]["note"]  # offline: says no translator
    assert get("/assets/nope").status_code == 404
    schemes = get("/schemes").json()
    assert [m["id"] for m in schemes["matches"]] == ["udyam_registration", "pmfme"] and schemes["verified"] is False
    assert client.post(f"/v1/businesses/{bid}/schemes/pmfme/dismiss", headers=auth).status_code == 204
    assert [m["id"] for m in get("/schemes").json()["matches"]] == ["udyam_registration"]
    z = zipfile.ZipFile(io.BytesIO(get("/export").content))
    assert {"state.json", "events.json", "ledger.json", "assets/loan_report.html"} <= set(z.namelist())
    m = client.get("/v1/metrics/summary", params={"business_id": bid}, headers=auth).json()
    assert m["offline_ai"] and m["builds"][0]["rebuilt"] == 13
    assert client.get("/v1/metrics/export", params={"business_id": bid}, headers=auth).text.startswith("build_id")
    assert client.post("/v1/eval/baseline", json={"business_id": bid}, headers=auth).status_code == 409
    cfg = client.get("/v1/config").json()
    assert cfg["offline_ai"] and cfg["demo_facts"]
    g = client.get("/v1/graph").json()
    assert len(g["nodes"]) == 13 and g["levels"][0] == ["D1", "D2", "D3"]


def test_tts_and_audio(client):
    auth = session(client)
    url = client.post("/v1/speech/tts", json={"text": "नमस्ते", "lang": "hi"}, headers=auth).json()["audio_url"]
    assert client.get(url).headers["content-type"] == "audio/wav"
    assert client.get("/v1/audio/not-a-real-id").status_code == 404


def test_pin_and_dev_guard(client, monkeypatch):
    auth = session(client)
    assert client.post("/v1/sessions/pin", json={"pin": "1234"}, headers=auth).status_code == 204
    assert client.post("/v1/sessions/pin", json={"pin": "12a4"}, headers=auth).status_code == 422
    client.app.state.svc.env = "production"
    assert client.post("/v1/dev/seed", json={}, headers=auth).status_code == 404


def test_intake_asks_for_costs_and_nothing_is_an_answer(client):
    auth = session(client, "en")
    bid = client.post("/v1/businesses", json={"language": "en"}, headers=auth).json()["business_id"]
    answers = {**ANSWERS, "/plan/one_time_costs/0": "nothing", "/plan/fixed_costs/0": "rent 2000 a month"}
    asked = []
    for _ in range(30):
        q = client.get(f"/v1/businesses/{bid}/next-question", headers=auth).json()
        if q["done"]:
            break
        asked.append(q["path"])
        r = client.post(f"/v1/businesses/{bid}/turns", data={"text": answers[q["path"]], "focus_path": q["path"]},
                        headers=auth).json()
        client.post(f"/v1/patches/{r['proposed_patch']['patch_id']}/decision",
                    json={"decision": "approve", "confirm_warnings": True}, headers=auth)
    assert "/plan/one_time_costs/0" in asked and "/plan/fixed_costs/0" in asked
    state = client.get(f"/v1/businesses/{bid}", headers=auth).json()["state"]
    assert state["plan"]["one_time_costs"][0]["amount"]["value"] == 0
    assert state["plan"]["fixed_costs"][0] == {"item": "rent", "amount": state["plan"]["fixed_costs"][0]["amount"], "per": "month"}
    assert state["plan"]["fixed_costs"][0]["amount"]["value"] == 200_000


def test_skipping_a_cost_records_a_zero_guess(client):
    auth = session(client)
    bid = intake_until(client, auth, "/plan/one_time_costs/0")
    r = client.post(f"/v1/businesses/{bid}/turns", data={"skip": "/plan/one_time_costs/0"}, headers=auth).json()
    assert r["proposed_patch"]["ops"][0]["path"] == "/plan/one_time_costs/-"
    assert r["proposed_patch"]["ops"][0]["value"]["amount"] == {"value": 0, "source": "guess"}


def intake_until(client, auth, stop_at):
    bid = client.post("/v1/businesses", json={"language": "hi"}, headers=auth).json()["business_id"]
    for _ in range(30):
        q = client.get(f"/v1/businesses/{bid}/next-question", headers=auth).json()
        if q["path"] == stop_at:
            assert q["skippable"] is True
            return bid
        r = client.post(f"/v1/businesses/{bid}/turns", data={"text": ANSWERS[q["path"]], "focus_path": q["path"]},
                        headers=auth).json()
        client.post(f"/v1/patches/{r['proposed_patch']['patch_id']}/decision",
                    json={"decision": "approve", "confirm_warnings": True}, headers=auth)
    raise AssertionError("never reached " + stop_at)


def test_no_fixed_costs_reads_plainly(client):
    auth = session(client)
    bid = client.post("/v1/businesses", json={"language": "hi"}, headers=auth).json()["business_id"]
    answers = {**ANSWERS, "/plan/fixed_costs/0": "कुछ नहीं"}
    for _ in range(30):
        q = client.get(f"/v1/businesses/{bid}/next-question", headers=auth).json()
        if q["done"]:
            break
        r = say(client, auth, bid, answers[q["path"]], focus_path=q["path"])
        approve(client, auth, r["proposed_patch"]["patch_id"], confirm_warnings=True)
    client.post(f"/v1/businesses/{bid}/builds", json={"mode": "incremental"}, headers=auth)
    plan = client.get(f"/v1/businesses/{bid}/assets/plan_30_day", headers=auth).json()
    assert plan["status"] == "ready"
    assert "कम से कम 0" not in plan["text"] and "पक्का ख़र्चा नहीं" in plan["text"]


def test_serves_the_built_frontend(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("<!doctype html><div id=root></div>")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "app.js").write_text("console.log(1)")
    (tmp_path.parent / "secret.txt").write_text("no")
    monkeypatch.setenv("FF_STATIC_DIR", str(tmp_path))
    c = TestClient(create_app("sqlite://", inline_jobs=True))
    assert c.get("/healthz").json() == {"status": "ok"}
    assert "id=root" in c.get("/talk").text            # client-side route falls back to index.html
    assert c.get("/assets/app.js").text == "console.log(1)"
    assert "id=root" in c.get("/../secret.txt").text   # never leaves the folder
    assert c.get("/v1/nope").status_code == 404


def test_diff_defaults_to_the_build_before(client):
    auth = session(client)
    bid = intake(client, auth)
    client.post(f"/v1/businesses/{bid}/builds", json={"mode": "incremental"}, headers=auth)
    first = client.get(f"/v1/businesses/{bid}/assets/loan_report/diff", headers=auth)
    assert first.status_code == 404  # only one build so far
    turn = say(client, auth, bid, "मेरी बचत अब 25 हज़ार है", intent="change")
    approve(client, auth, turn["proposed_patch"]["patch_id"], confirm_warnings=True)
    client.post(f"/v1/businesses/{bid}/builds", json={"mode": "incremental"}, headers=auth)
    d = client.get(f"/v1/businesses/{bid}/assets/loan_report/diff", headers=auth).json()
    assert d["from_version"] < d["to_version"]
    assert "₹40,000 → ₹25,000" in d["summary"]
    # A from_version falls back to the nearest build at or before it; with none, there is nothing to compare.
    same = client.get(f"/v1/businesses/{bid}/assets/loan_report/diff", params={"from_version": d["to_version"] - 1}, headers=auth)
    assert same.json()["from_version"] == d["from_version"]
    assert client.get(f"/v1/businesses/{bid}/assets/loan_report/diff", params={"from_version": 1}, headers=auth).status_code == 404

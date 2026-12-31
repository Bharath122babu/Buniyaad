from tests.v5.runtime.helpers import (
    agents_of,
    client,
    decide,
    make_app,
    pending,
    session,
    start,
    wait,
)
from ff.runtime.assembly import STATIONS


def test_real_line(tmp_path):
    c = client(make_app(tmp_path))
    auth = session(c)
    rid = start(c, auth, "/assemble fix the bug in calc.py")
    v = wait(c, auth, rid)
    assert v["status"] == "input_required", (v["error"], v["tasks"])
    assert agents_of(v) == ["Conductor", *STATIONS[:3]]
    decide(c, auth, pending(c, auth, rid)[0])
    v = wait(c, auth, rid)
    assert v["status"] == "completed", (v["error"], v["tasks"])
    assert agents_of(v) == ["Conductor", *STATIONS]
    message = c.get("/v1/correspondence", headers=auth).json()[0]
    assert message["run_id"] == rid and message["kind"] == "Assembly · completed"
    assert c.get("/v1/correspondence", headers=session(c)).json() == []


def test_reject_stops_line(tmp_path):
    c = client(make_app(tmp_path))
    auth = session(c)
    rid = start(c, auth, "/assemble fix the bug in calc.py")
    assert wait(c, auth, rid)["status"] == "input_required"
    decide(c, auth, pending(c, auth, rid)[0], "reject")
    v = wait(c, auth, rid)
    assert v["status"] == "failed"
    assert agents_of(v) == ["Conductor", *STATIONS[:3]]


def test_failed_test_returns_to_builder(tmp_path):
    c = client(make_app(tmp_path))
    (tmp_path / "ws" / "test_calc.py").write_text("def test_wrong(): assert False\n")
    auth = session(c)
    rid = start(c, auth, "/assemble fix the bug in calc.py")
    assert wait(c, auth, rid)["status"] == "input_required"
    decide(c, auth, pending(c, auth, rid)[0])
    v = wait(c, auth, rid)
    assert v["status"] == "failed", v
    assert agents_of(v) == ["Conductor", *STATIONS[:3], STATIONS[1]]


def test_build_route_and_offline_boundary(tmp_path):
    c = client(make_app(tmp_path))
    auth = session(c)
    rid = start(c, auth, "Build an inventory dashboard")
    v = wait(c, auth, rid)
    assert v["status"] == "failed" and "configured model" in v["error"]
    assert agents_of(v) == ["Conductor", STATIONS[0]]
    assert "Assembly line" in [entry["decision"] for entry in v["route"]]
    assert "a - b" in (tmp_path / "ws" / "calc.py").read_text()

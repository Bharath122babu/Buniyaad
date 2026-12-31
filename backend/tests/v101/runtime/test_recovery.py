"""Recovery (docs/V1_01_PLAN.md section 12): each row of the table except the 3D client's."""
from __future__ import annotations

import json
import shutil
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ff.agentsys.providers import ChatResult, ToolCall
from ff.runtime.models import ModelClient, ModelSettings, ProviderOutage, RetryableError
from ff.runtime.recovery import CircuitBreaker, coerce, lenient_json, near_tool, repair
from ff.runtime.registry import Entry
from ff.tools.spec import Hints, ToolSpec

from tests.v5.runtime.harness import FakeModel, call, done, evs, manual_task, runtime, wait_task
from tests.v5.runtime.helpers import client, make_app, session


def _recoveries(rt, run_id, kind=None):
    return [e.data for e in evs(rt, run_id, "recovery") if kind is None or e.data.get("kind") == kind]


# ---- model failures ---------------------------------------------------------------------------------------

class Named(FakeModel):
    def __init__(self, name, script):
        super().__init__(script)
        self.name = name
        self._url = name


def test_model_failure_goes_to_the_fallback_model_then_the_next_tier():
    primary = Named("primary", {"A": [RetryableError("503")] * 5 + [RetryableError("503")] * 5})
    fallback = Named("fallback", {"A": [done({"ok": 1})]})
    seen: list[dict] = []
    client_ = ModelClient(primary, ModelSettings(), sleep=lambda s: None, fallback=fallback)
    out = client_.complete(agent="A", tier="cheap", messages=[{"role": "user", "content": "x"}], tools=[],
                           max_tokens=10, on_recovery=seen.append)
    assert json.loads(out.content) == {"ok": 1} and [r["tier"] for r in primary.requests] == ["cheap"] * 5
    assert seen == [{"kind": "model_failure", "action": "fallback_model", "tier": "cheap",
                     "error": seen[0]["error"]}]
    primary2 = Named("p2", {"A": [RetryableError("503")] * 5 + [done({"up": 1})]})
    out = ModelClient(primary2, ModelSettings(), sleep=lambda s: None).complete(
        agent="A", tier="cheap", messages=[], tools=[], max_tokens=10)
    assert json.loads(out.content) == {"up": 1} and primary2.requests[-1]["tier"] == "strong"


def test_the_circuit_opens_after_failures_and_the_small_tier_goes_local():
    clock = {"t": 0.0}
    breaker = CircuitBreaker({"FF_CIRCUIT_FAILURES": "2", "FF_CIRCUIT_OPEN_S": "30"}, clock=lambda: clock["t"])
    primary = Named("primary", {"A": [RetryableError("down")] * 30})
    local = Named("local", {"A": [done({"local": 1}), done({"local": 2})]})
    seen: list[dict] = []
    mc = ModelClient(primary, ModelSettings(), sleep=lambda s: None, local=local, breaker=breaker)
    out = mc.complete(agent="A", tier="small", messages=[], tools=[], max_tokens=10, on_recovery=seen.append)
    assert json.loads(out.content) == {"local": 1}
    assert any(r["kind"] == "provider_outage" and r["action"] == "circuit_open" for r in seen)
    n = len(primary.requests)
    out = mc.complete(agent="A", tier="small", messages=[], tools=[], max_tokens=10)   # circuit open: no call
    assert json.loads(out.content) == {"local": 2} and len(primary.requests) == n
    with pytest.raises(ProviderOutage) as err:   # cheap has no local model: fail fast with the wait
        mc.complete(agent="A", tier="cheap", messages=[], tools=[], max_tokens=10)
    assert 0 < err.value.wait_s <= 30
    clock["t"] = 31.0
    assert breaker.state() == {} or all(v["seconds_left"] == 0 for v in breaker.state().values())


def test_an_outage_parks_the_task_and_it_resumes_when_the_circuit_may_close(tmp_path):
    model = FakeModel({"Scribe": [done({"status": "done", "summary": "after the outage"})]})
    rt = runtime(tmp_path, provider=model)
    rt.models.breaker = CircuitBreaker({"FF_CIRCUIT_FAILURES": "1", "FF_CIRCUIT_OPEN_S": "3"})
    rt.models.breaker.failure(rt.models.provider_key(model))      # the provider just went down
    rt.models._chain = lambda tier: [(model, tier, "primary")]   # one provider, so the outage is total
    tid = manual_task(rt, "Scribe")
    deadline = time.monotonic() + 2.5   # well inside the 3 s the circuit stays open, even on a loaded machine
    while rt.store.loop(tid).status != "parked" and time.monotonic() < deadline:
        time.sleep(0.02)
    row = rt.store.loop(tid)
    assert row.status == "parked" and row.park["kind"] == "outage" and model.requests == []
    t = wait_task(rt, tid, timeout=10)
    assert t.state == "completed" and t.result["summary"] == "after the outage"
    assert [r["action"] for r in _recoveries(rt, t.run_id, "provider_outage")] == ["queued"]


# ---- malformed calls ------------------------------------------------------------------------------------

def test_repair_parses_leniently_coerces_types_and_maps_near_miss_names():
    assert lenient_json("```json\n{'path': 'a.py', 'limit': 5,}\n```") == {"path": "a.py", "limit": 5}
    assert lenient_json("{path: \"a.py\"}") == {"path": "a.py"} and lenient_json("no json") is None
    schema = {"properties": {"n": {"type": "integer"}, "ok": {"type": "boolean"}, "files": {"type": "array",
                                                                                           "items": {"type": "string"}}}}
    assert coerce({"n": "3", "ok": "true", "files": "a.py"}, schema) == ({"n": 3, "ok": True, "files": ["a.py"]},
                                                                         ["n", "ok", "files"])
    mine = ["fs.read", "fs.edit", "git.status"]
    assert near_tool("fs_read", mine) == "fs.read" and near_tool("FS.Edit", mine) == "fs.edit"
    assert near_tool("git.stauts", mine) == "git.status" and near_tool("browser.click", mine) is None
    fixed = repair({"id": "c", "name": "fs__read", "arguments": None, "raw": "{'path': 'calc.py'}"},
                   {"fs.read": {"properties": {"path": {"type": "string"}}}}, mine)
    assert fixed.call == {"id": "c", "name": "fs.read", "arguments": {"path": "calc.py"}} and len(fixed.notes) == 2


def test_a_repaired_call_runs_and_three_malformed_calls_in_a_row_stop_the_task(tmp_path):
    bad = ChatResult(content=None, tool_calls=[ToolCall("c1", "fs_read", None, raw="{'path': 'calc.py',}")],
                     tokens_in=10, tokens_out=5)
    model = FakeModel({"Backend Builder": [bad, done()]})
    rt = runtime(tmp_path, provider=model)
    t = wait_task(rt, manual_task(rt, "Backend Builder"))
    assert t.state == "completed"
    [rec] = _recoveries(rt, t.run_id, "malformed_call")
    assert rec["action"] == "repaired" and "fs_read" in rec["notes"][0]
    body = [m["content"] for m in model.requests[1]["messages"] if m["role"] == "tool"][0]
    assert "return a - b" in body
    junk = [call("no.such_tool", {"x": 1}, f"j{i}") for i in range(3)]
    model2 = FakeModel({"Backend Builder": [*junk, done()]})
    (tmp_path / "b").mkdir()
    rt2 = runtime(tmp_path / "b", provider=model2)
    t2 = wait_task(rt2, manual_task(rt2, "Backend Builder"))
    assert t2.state == "failed" and "malformed tool calls in a row" in t2.state_reason
    assert [r["action"] for r in _recoveries(rt2, t2.run_id, "malformed_call")] == \
        ["schema_error", "schema_error", "stopped"]


# ---- crash, stuck, handoffs --------------------------------------------------------------------------------

def test_a_crash_hands_the_task_to_a_fresh_copy_and_two_handoffs_ask_the_founder(tmp_path):
    model = FakeModel({"Scribe": [done({"status": "done", "summary": "fresh copy finished"})]})
    rt = runtime(tmp_path, provider=model)
    real = rt.loop._model_turn
    crashes = {"n": 0}

    def flaky(row, caller):
        if crashes["n"] < 3:
            crashes["n"] += 1
            raise RuntimeError("boom")
        return real(row, caller)
    rt.loop._model_turn = flaky
    tid = manual_task(rt, "Scribe")
    wait_task(rt, tid, until=("input_required",))
    run_id = rt.kernel.tasks.get(tid).run_id
    acts = [r["action"] for r in _recoveries(rt, run_id, "crash")]
    assert acts == ["handoff", "handoff", "asked_founder"]
    assert rt.office_store.meta(tid).checkpoint["kind"] == "crash"
    [q] = rt.approvals.approvals(rt._founder, "pending", None)
    assert "got stuck again" in q.title
    rt.agents.decide(rt._founder, q.id, "approve", None)
    t = wait_task(rt, tid)
    assert t.state == "completed" and t.result["summary"] == "fresh copy finished"
    first = [m for m in model.requests[0]["messages"] if m["role"] == "user"]
    assert any("<checkpoint>" in m["content"] and "<goal_board>" in m["content"] for m in first)


def test_a_budget_raised_with_her_yes_lets_the_task_go_on(tmp_path):
    model = FakeModel({"Scribe": [done({"status": "done", "summary": "finished on the raised budget"})]})
    rt = runtime(tmp_path, provider=model)
    tid = manual_task(rt, "Scribe", share=0.000001)
    wait_task(rt, tid, until=("input_required",))
    [q] = rt.approvals.approvals(rt._founder, "pending", None)
    before = rt.kernel.tasks.get(tid).limit.tokens
    rt.agents.decide(rt._founder, q.id, "approve", None)
    t = wait_task(rt, tid)
    assert t.state == "completed" and t.limit.tokens > before
    assert [r["action"] for r in _recoveries(rt, t.run_id, "budget")] == ["paused", "raised"]


def test_a_daily_token_limit_parks_tasks_on_her_question(tmp_path):
    rt = runtime(tmp_path, {"Scribe": [done()]}, env={"FF_DAILY_TOKENS": "100"})
    rt.office_store.add_usage("Scribe", tokens=500)
    tid = manual_task(rt, "Scribe")
    wait_task(rt, tid, until=("input_required",))
    [q] = rt.approvals.approvals(rt._founder, "pending", None)
    assert "daily tokens" in q.title
    assert rt.controls.cost()["limits"]["daily_tokens"] == 100 and rt.controls.cost()["today"]["tokens"] == 500


# ---- lost devices ------------------------------------------------------------------------------------------

def _fake_device_tool(rt, name, *, read_only, fail_times=1):
    state = {"n": 0}

    def handler(ctx, args):
        state["n"] += 1
        if state["n"] <= fail_times:
            raise RuntimeError("Target page, context or browser has been closed")
        return {"ok": True, "n": state["n"]}
    spec = ToolSpec(name, "browser", "T1", "A fake device tool.", {"type": "object", "properties": {}},
                    handler, hints=Hints(read_only=read_only, destructive=False, idempotent=read_only,
                                         open_world=False))
    rt.registry._entries[name] = Entry(spec, device="browser")
    return state


def test_a_lost_device_restarts_and_replays_only_a_read(tmp_path):
    model = FakeModel({"QA Tester": [call("browser.snapshot", {}), call("browser.click", {}, "c2"), done()]})
    rt = runtime(tmp_path, provider=model)
    restarts: list[str] = []
    rt.hub.restart_device = lambda device: restarts.append(device) or True
    reads = _fake_device_tool(rt, "browser.snapshot", read_only=True)
    clicks = _fake_device_tool(rt, "browser.click", read_only=False)
    tid = manual_task(rt, "QA Tester")
    wait_task(rt, tid, until=("input_required",))
    run_id = rt.kernel.tasks.get(tid).run_id
    acts = [(r["tool"], r["action"]) for r in _recoveries(rt, run_id, "lost_device")]
    assert acts == [("browser.snapshot", "replayed"), ("browser.click", "asked_before_replay")]
    assert reads["n"] == 2 and clicks["n"] == 1 and restarts == ["browser", "browser"]
    [q] = rt.approvals.approvals(rt._founder, "pending", None)
    assert "Run browser.click again" in q.title
    rt.agents.decide(rt._founder, q.id, "approve", None)
    assert wait_task(rt, tid).state == "completed" and clicks["n"] == 2


# ---- restart, database ---------------------------------------------------------------------------------

def test_a_paused_task_stays_paused_across_a_restart_and_resumes_after(tmp_path):
    url = f"sqlite:///{tmp_path / 'ff.db'}"
    app1 = make_app(tmp_path, database_url=url)
    rt1 = app1.state.runtime
    c1 = client(app1)
    auth = session(c1)
    rt1.office_store.set_control("Personal Assistant", paused=True)
    rid = c1.post("/v1/runs", json={"text": "/code fix the bug in calc.py"}, headers=auth).json()["run_id"]
    deadline = time.monotonic() + 30
    def parked():
        return [r for r in rt1.store.run_loops(rid) if (r.park or {}).get("kind") in ("paused", "approval")]
    while not parked() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert parked()
    rt1.shutdown()
    app1.state.agents.shutdown()
    app2 = make_app(tmp_path, database_url=url)
    rt2 = app2.state.runtime
    assert rt2.office_store.controls()["Personal Assistant"].paused is True   # the pause outlived the process
    assert rt2.office_store.meta(parked()[0].task_id) is not None


def test_migrations_back_up_first_and_the_rollback_restores(tmp_path, monkeypatch):
    from ff.runtime import backup as bk
    from ff.runtime.office_store import current_version, LATEST
    from sqlalchemy import create_engine, text
    db = tmp_path / "shop.db"
    monkeypatch.setenv("FF_BACKUP_DIR", str(tmp_path / "backups"))
    eng = create_engine(f"sqlite:///{db}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE notes (t TEXT)"))
        c.execute(text("INSERT INTO notes VALUES ('before')"))
    backups = bk.Backups(eng)
    from ff.runtime.office_store import migrate
    assert migrate(eng, backup=backups.now) == [1] and current_version(eng) == LATEST
    files = bk.backups(tmp_path / "backups", db)
    assert len(files) == 1 and files[0].name.endswith("-before-migration-1.sqlite")
    assert migrate(eng, backup=backups.now) == []   # nothing to do: no second backup
    assert backups.daily() is not None and backups.daily() is None   # one a day
    with eng.begin() as c:
        c.execute(text("UPDATE notes SET t = 'after'"))
    eng.dispose()
    assert bk.main(["restore", "--db", f"sqlite:///{db}", "--file", str(files[0])]) == 1   # needs --yes
    assert bk.main(["restore", "--db", f"sqlite:///{db}", "--file", str(files[0]), "--yes"]) == 0
    eng2 = create_engine(f"sqlite:///{db}")
    with eng2.connect() as c:
        assert c.execute(text("SELECT t FROM notes")).scalar() == "before"
        assert c.execute(text("SELECT count(*) FROM sqlite_master WHERE name = 'v101_task_meta'")).scalar() == 0
    assert list(tmp_path.glob("shop.db.before-rollback-*"))


# ---- bad code change ------------------------------------------------------------------------------------

@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_build_step_checkpoints_on_a_work_branch_and_a_rejection_reverts(tmp_path):
    rt = runtime(tmp_path, {"Backend Builder": [done()]})
    ws = tmp_path / "ws"
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@x", "commit", "-qm", "base"]):
        subprocess.run(["git", "-C", str(ws), *args], check=True)
    head = subprocess.run(["git", "-C", str(ws), "rev-parse", "HEAD"], capture_output=True, text=True).stdout
    tid = manual_task(rt, "Backend Builder")
    t = wait_task(rt, tid)
    [ck] = evs(rt, t.run_id, "checkpoint")
    assert ck.data["branch"] == f"ff/work/{t.run_id}"
    sha = rt.office_store.meta(tid).git_checkpoint
    assert sha == ck.data["commit"]
    # her branch, HEAD and index are untouched; the work branch has the checkpoint
    assert subprocess.run(["git", "-C", str(ws), "rev-parse", "HEAD"], capture_output=True, text=True).stdout == head
    branch = subprocess.run(["git", "-C", str(ws), "rev-parse", f"ff/work/{t.run_id}"], capture_output=True,
                            text=True).stdout.strip()
    assert branch == sha
    (ws / "calc.py").write_text("broken\n")
    (ws / "new_file.py").write_text("x = 1\n")
    (ws / ".env").write_text("SECRET=1\n")
    rt.revert_build(t.run_id, tid, {"reasons": ["the tests still fail"]})
    assert (ws / "calc.py").read_text() == "def add(a, b):\n    return a - b\n"
    assert not (ws / "new_file.py").exists() and (ws / ".env").read_text() == "SECRET=1\n"   # secrets untouched
    [rec] = _recoveries(rt, t.run_id, "bad_code_change")
    assert rec["action"] == "reverted" and rec["moved_aside"] == ["new_file.py"]


# ---- bad deploy ---------------------------------------------------------------------------------------------

FAKE_DOCKER = r'''#!PYTHON
import json, os, sys
args = sys.argv[1:]
open(os.environ["FAKE_LOG"], "a").write(json.dumps(args) + "\n")
if args[:1] == ["version"] or args[:1] == ["info"]:
    print("29.0.0"); sys.exit(0)
if args[:2] == ["compose", "version"]:
    print("Docker Compose version v2.30.0"); sys.exit(0)
if args[:1] == ["compose"] and "--images" in args:
    print("shop:1"); sys.exit(0)
if args[:1] == ["compose"] and "config" in args:
    print(json.dumps({"services": {"web": {"image": "shop:1", "ports": []}}})); sys.exit(0)
if args[:2] == ["image", "inspect"]:
    print("sha256:new"); sys.exit(0)
if args[:1] == ["tag"]:
    sys.exit(0)
if args[:1] == ["compose"] and "up" in args:
    sys.exit(0)
if args[:1] == ["compose"] and "ps" in args:
    print(json.dumps({"Service": "web", "Name": "shop-web-1", "State": "running"})); sys.exit(0)
sys.exit(2)
'''


def _closed_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_a_failed_health_check_after_a_deploy_proposes_a_rollback_and_her_yes_runs_it(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    docker = bindir / "docker"
    docker.write_text(FAKE_DOCKER.replace("PYTHON", sys.executable))
    docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "docker.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("PATH", f"{bindir}:{Path(sys.executable).parent}:/usr/bin:/bin")
    monkeypatch.setattr("ff.tools.deploy.DOCKER_ENV", ("PATH", "HOME", "FAKE_LOG"))
    port = _closed_port()
    model = FakeModel({"DevOps Deployer": [
        call("deploy.compose_up", {"file": "compose.yaml", "build": False}),
        call("deploy.health_check", {"url": f"http://127.0.0.1:{port}/health", "timeout_s": 1}, "c2"),
        done({"status": "partial", "summary": "rolled back"})]})
    rt = runtime(tmp_path, provider=model)
    (tmp_path / "ws" / "compose.yaml").write_text("services:\n  web:\n    image: shop:1\n")
    earlier = rt.start_run(rt._founder, "/plan a small draft", None, None)
    rt.office_store.record_deploy(earlier["run_id"], "compose.yaml", {"shop:1": "sha256:old"}, True)
    tid = manual_task(rt, "DevOps Deployer")
    wait_task(rt, tid, until=("input_required",))
    [up] = rt.approvals.approvals(rt._founder, "pending", None)
    rt.agents.decide(rt._founder, up.id, "approve", None)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        pending = rt.approvals.approvals(rt._founder, "pending", None)
        if pending and "Roll back" in pending[0].title:
            break
        time.sleep(0.05)
    [rb] = rt.approvals.approvals(rt._founder, "pending", None)
    assert "failed its health check" in rb.title and "shop:1" in rb.detail
    rt.agents.decide(rt._founder, rb.id, "approve", None)
    t = wait_task(rt, tid)
    assert t.state == "completed"
    acts = [r["action"] for r in _recoveries(rt, t.run_id, "bad_deploy")]
    assert acts == ["rollback_proposed", "rolled_back"]
    argv = [json.loads(x) for x in log.read_text().splitlines()]
    assert ["tag", "sha256:old", "shop:1"] in argv
    assert any(a[:1] == ["compose"] and "--no-build" in a for a in argv)

"""Regressions for the pass-2 review and live-test findings (one block per finding)."""
from __future__ import annotations

import dataclasses
import json
import os
import threading
import time
import urllib.request
from typing import Any

import pytest
from sqlalchemy import inspect, text

from ff.agentsys import AgentConfig, Orchestrator, ScriptedProvider
from ff.agentsys.checks import code_checks, fill_answer, numbers, work_checks
from ff.agentsys.config import ConfigError
from ff.agentsys.engine import KEEP_FULL_RESULTS, NOT_RUN, stub_old_results
from ff.agentsys.orchestrator import DECISION_LOST, PII_MESSAGE
from ff.agentsys.providers import ChatResult, OpenAICompatProvider, ProviderError, ToolCall
from ff.agentsys.runlock import DriverLock, lock_path
from ff.agentsys.scripted_work import wants_apply
from ff.agentsys.store import AgentStore
from ff.agentsys.tools.registry import TierError
from ff.agentsys.tools import Registry, ToolContext, ToolDef, ToolError, ToolResult, default_registry, obj, web
from ff.agentsys.tools.workspace import child_env, is_read_only, read_only_argv, split_command
from ff.api import create_app
from ff.service import make_services
from ff.store import Conflict

from .agent_helpers import ask, decide, events, make_client, pending, seed, session, wait
from .test_agent_engine import Seq, done, run_with, tool, world  # noqa: F401 - world is a fixture

REG = default_registry()


def founder(client) -> tuple[str, dict[str, str]]:  # noqa: ANN001
    r = client.post("/v1/sessions", json={"language": "en"}).json()
    return r["founder_id"], {"Authorization": f"Bearer {r['token']}"}


# ---- 1. an approval decided at once is never lost ------------------------------------------------------

def test_engine_puts_the_step_to_waiting_with_the_approval_and_runs_nothing_after_it(world):  # noqa: F811
    store = world["store"]
    ctx = ToolContext(svc=world["svc"], config=AgentConfig(), store=store, business_id=world["bid"],
                      founder_id=world["founder_id"], goal_id=world["goal_id"])
    draft = world["registry"].execute(ctx, world["registry"].get("message.draft"),
                                      {"channel": "whatsapp", "to_name": "Asha", "text": "Kal milte hain"}).data
    turn = ChatResult(content=None, tool_calls=[ToolCall("a", "message.send", {"draft_id": draft["draft_id"]}),
                                                ToolCall("b", "probe.check", {"n": 1})])
    out, _ = run_with(world, Seq(turn))
    assert out.status == "waiting"
    step = store.step(world["goal_id"], "s1")
    assert step.status == "waiting" and step.pending_call["approval_id"] == out.approval_id   # same transaction
    assert world["seen"] == []                                    # the call after the approval never ran
    answered = [m for m in step.transcript if m["role"] == "tool"]
    assert step.transcript[0]["role"] == "assistant" and len(answered) == 1
    assert json.loads(answered[0]["content"]) == {"ok": False, "error": NOT_RUN}


def test_a_decision_that_comes_before_the_step_returns_is_not_lost():
    client = make_client()
    auth = session(client)
    bid = seed(client, auth)
    agents: Orchestrator = client.app.state.agents
    real_run, decided = agents.engine.run, []

    def run_then_decide(run, cancel):  # noqa: ANN001
        out = real_run(run, cancel)
        if out.status == "waiting" and not decided:   # she approves before the orchestrator even looks
            decided.append(agents.decide(run.founder_id, out.approval_id, "approve", None))
        return out
    agents.engine.run = run_then_decide
    g = ask(client, auth, bid, "aaj 25 thali biki")
    g = wait(client, auth, g["goal_id"]) if g["status"] != "done" else g
    assert decided == [{"status": "approved"}]
    assert g["status"] == "done", (g["status"], g["error"])
    assert "₹" in g["answer"]["text"]


# ---- 2. terminal: only read-only commands in exact shapes run at once; anything that runs code waits ----------

@pytest.fixture
def ws_ctx(tmp_path):
    svc = make_services("sqlite://")
    founder_id, _ = svc.store.create_founder()
    bid, _ = svc.store.create_business(founder_id)
    store = AgentStore(svc.sessions)
    goal_id = store.create_goal(bid, founder_id, "code")
    from sovereign.workspace import Workspace
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    cfg = AgentConfig(workspace=tmp_path, operators=(founder_id,))
    return ToolContext(svc=svc, config=cfg, store=store, business_id=bid, founder_id=founder_id, goal_id=goal_id,
                       workspace=Workspace(tmp_path))


@pytest.mark.parametrize("command", [
    "git diff --no-index /etc/passwd /dev/null", "git diff --output=/tmp/x", "git -c core.pager=x diff",
    "git diff HEAD", "git diff HEAD~1 -- calc.py", "git diff --cached", "git diff -- missing.py", "git diff ../x",
    "git diff -- :/calc.py", "git diff calc.py --stat", "git diff -- calc.py -- calc.py", "git diff -U999",
    "git diff -- .env", "git status --porcelain", "git status -s -b", "git status calc.py", "git log",
    "ruff check --fix", "ruff format", "ruff --fix check", "ruff check --config=x.toml", "ruff check ../outside",
    "ruff check --select", "ruff check --output-format=sarif", "ruff check --select=E;rm",
    # anything that can run workspace code waits, however plain
    "pytest", "pytest -q", "python -m pytest -q", "python3 -m pytest", "npm test", "npm run build", "npm run lint",
    "node index.js", "python calc.py", "python -c 1", "make test",
])
def test_commands_outside_the_read_only_shapes_need_approval(ws_ctx, command):
    assert REG.get("terminal.run").effective_tier(ws_ctx, {"command": command}) == "T2"


@pytest.mark.parametrize("command, argv", [
    ("git status", ["git", "-c", "core.pager=cat", "-c", "core.fsmonitor=false", "--no-optional-locks", "status"]),
    ("git status -s", ["git", "-c", "core.pager=cat", "-c", "core.fsmonitor=false", "--no-optional-locks", "status",
                       "-s"]),
    ("git diff", ["git", "-c", "core.pager=cat", "-c", "core.fsmonitor=false", "diff", "--no-ext-diff",
                  "--no-textconv", "--no-color", "--"]),
    ("git diff --stat -U3 -- calc.py", ["git", "-c", "core.pager=cat", "-c", "core.fsmonitor=false", "diff",
                                        "--no-ext-diff", "--no-textconv", "--no-color", "--stat", "-U3", "--",
                                        "calc.py"]),
    ("git diff --name-only .", ["git", "-c", "core.pager=cat", "-c", "core.fsmonitor=false", "diff", "--no-ext-diff",
                                "--no-textconv", "--no-color", "--name-only", "--", "."]),
    ("ruff check", ["ruff", "check", "--isolated", "--no-cache", "--no-fix", "--"]),
    ("ruff check --select E,F --output-format=concise calc.py new.py",
     ["ruff", "check", "--isolated", "--no-cache", "--no-fix", "--select=E,F", "--output-format=concise", "--",
      "calc.py", "new.py"]),
])
def test_read_only_commands_run_at_once_in_a_fixed_safe_form(ws_ctx, command, argv):
    assert REG.get("terminal.run").effective_tier(ws_ctx, {"command": command}) == "T1"
    assert read_only_argv(split_command(command), ws_ctx.config, ws_ctx.workspace) == argv


def test_the_allow_list_only_narrows_the_read_only_set(ws_ctx):
    narrowed = dataclasses.replace(ws_ctx.config, terminal_allow=(("git", "status"), ("pytest",), ("make", "test")))
    assert is_read_only(["git", "status"], narrowed, ws_ctx.workspace)
    assert not is_read_only(["git", "diff"], narrowed, ws_ctx.workspace)
    assert not is_read_only(["pytest"], narrowed, ws_ctx.workspace)          # configured, still runs code: T2
    assert not is_read_only(["make", "test"], narrowed, ws_ctx.workspace)
    old_default = dataclasses.replace(ws_ctx.config, terminal_allow=(("ruff",),))
    assert is_read_only(["ruff", "check"], old_default, ws_ctx.workspace)     # "ruff" covers ruff check
    assert not is_read_only(["ruff", "format"], old_default, ws_ctx.workspace)
    assert not is_read_only(["git", "status"], ws_ctx.config, None)          # no workspace, nothing runs


def test_every_test_run_needs_approval_even_after_an_earlier_approval_and_without_writes(ws_ctx):
    t, args = REG.get("terminal.run"), {"command": "python -m pytest -q"}
    assert t.effective_tier(ws_ctx, args) == "T2"                              # no file changed in this goal
    ws_ctx.store.append_event(ws_ctx.goal_id, "tool_finished", "s1", "Coder",
                              {"call_id": "c2", "tool": "terminal.run", "ok": True, "approval_id": "ap_1",
                               "arguments": args, "result": {"exit_code": 0}})
    assert t.effective_tier(ws_ctx, args) == "T2"                              # an earlier yes is not this run's yes
    with pytest.raises(TierError, match="approval"):
        REG.execute(ws_ctx, t, args)
    a = REG.approval(ws_ctx, t, {"command": "python  -m pytest   -q 'tests/x y.py'"})
    assert a.kind == "run_command" and "Command: python -m pytest -q 'tests/x y.py'" in a.detail
    assert a.payload["argv"] == ["python", "-m", "pytest", "-q", "tests/x y.py"] and a.payload["isolated"] is False
    assert "Runs on this computer" in a.detail


def test_the_child_process_gets_an_allow_listed_environment(ws_ctx, monkeypatch):
    for k, v in {"DATABASE_URL": "postgres://u:p@h/db", "GH_PAT": "ghp_x", "FF_AGENT_LLM_URL": "http://127.0.0.1:1/v1",
                 "PYTEST_ADDOPTS": "-p evil", "PYTHONPATH": "/evil", "LANG": "C.UTF-8", "HOME": "/root"}.items():
        monkeypatch.setenv(k, v)
    env = child_env("/tmp/x")
    assert set(env) <= {"PATH", "LANG", "LC_ALL", "HOME", "TMPDIR"} and env["TMPDIR"] == env["HOME"] == "/tmp/x"
    out = REG.execute(ws_ctx, REG.get("terminal.run"), {
        "command": "python -c \"import os, sys, tempfile; print(sorted(os.environ)); print(tempfile.gettempdir()); "
                   "print(os.environ['HOME']); print(os.getcwd())\""}, approved=True).data
    listed, tmp, home, cwd = out["output"].strip().splitlines()
    for secret in ("DATABASE_URL", "GH_PAT", "FF_AGENT_LLM_URL", "PYTEST_ADDOPTS", "PYTHONPATH"):
        assert secret not in listed
    assert "ff-terminal-" in tmp and tmp == home and not os.path.exists(tmp)
    assert os.path.realpath(cwd) == os.path.realpath(ws_ctx.workspace.root) and out["isolated"] is False


def _git(root, *args: str) -> None:  # noqa: ANN001
    import subprocess
    subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args], cwd=root, check=True,
                   capture_output=True, env={"PATH": os.environ["PATH"], "HOME": str(root), "GIT_CONFIG_NOSYSTEM": "1"})


@pytest.fixture
def repo(ws_ctx):
    root = ws_ctx.workspace.root
    (root / ".env").write_text("KEY=old\n")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "start")
    (root / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    (root / ".env").write_text("KEY=sk_live_secret\n")
    return root


def test_git_diff_runs_at_once_and_never_shows_dot_files_or_secrets(ws_ctx, repo):
    out = REG.execute(ws_ctx, REG.get("terminal.run"), {"command": "git diff"}).data
    assert out["exit_code"] == 0 and "+    return a + b" in out["output"]
    assert ".env" not in out["output"] and "sk_live_secret" not in out["output"]
    status = REG.execute(ws_ctx, REG.get("terminal.run"), {"command": "git status --short"}).data
    assert "calc.py" in status["output"]


def test_git_runs_no_repository_config_hook(ws_ctx, repo, tmp_path_factory, monkeypatch):
    import shutil
    import subprocess
    real = "/usr/bin/git" if os.path.exists("/usr/bin/git") else shutil.which("git")
    bindir = tmp_path_factory.mktemp("bin")
    os.symlink(real, bindir / "git")                                    # the plain git binary, not a wrapper
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    marker = repo.parent / "fsmonitor-ran"
    hook = repo.parent / "hook.sh"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(0o755)
    _git(repo, "config", "core.fsmonitor", str(hook))
    _git(repo, "config", "core.pager", f"{hook} #")
    subprocess.run([str(bindir / "git"), "status"], cwd=repo, capture_output=True, env={"PATH": os.environ["PATH"]})
    if not marker.exists():
        pytest.skip("this git does not run an fsmonitor hook, so there is nothing to refuse")
    marker.unlink()
    REG.execute(ws_ctx, REG.get("terminal.run"), {"command": "git status"})
    REG.execute(ws_ctx, REG.get("terminal.run"), {"command": "git diff --stat"})
    assert not marker.exists()


def test_git_is_refused_when_the_repository_is_above_the_workspace(tmp_path):
    from sovereign.workspace import Workspace
    _git(tmp_path, "init", "-q")
    inner = tmp_path / "app"
    inner.mkdir()
    (inner / "a.py").write_text("x = 1\n")
    svc = make_services("sqlite://")
    fid, _ = svc.store.create_founder()
    bid, _ = svc.store.create_business(fid)
    ctx = ToolContext(svc=svc, config=AgentConfig(workspace=inner, operators=(fid,)), store=AgentStore(svc.sessions),
                      business_id=bid, founder_id=fid, workspace=Workspace(inner))
    with pytest.raises(ToolError, match="not the top of a git repository"):
        REG.execute(ctx, REG.get("terminal.run"), {"command": "git status"})


def test_ruff_check_runs_isolated_without_fixing(ws_ctx):
    root = ws_ctx.workspace.root
    (root / "pyproject.toml").write_text("[tool.ruff.lint]\nignore = ['F401']\n")
    (root / "bad.py").write_text("import os\n")
    out = REG.execute(ws_ctx, REG.get("terminal.run"), {"command": "ruff check --select=F bad.py"}).data
    assert out["exit_code"] == 1 and "F401" in out["output"]                   # the project's config is ignored
    assert (root / "bad.py").read_text() == "import os\n"


def test_approved_python_tests_run_in_docker_when_isolation_is_on(ws_ctx, monkeypatch):
    from ff.agentsys.tools import workspace as wsmod
    seen = []

    def fake_isolated(w, cancel, image):  # noqa: ANN001
        seen.append((w.root, image))
        return {"exit_code": 0, "passed": True, "output": "Ran 2 tests", "truncated": False, "test_count": 2}
    monkeypatch.setattr(wsmod, "isolated_python_tests", fake_isolated)
    ctx = dataclasses.replace(ws_ctx, config=dataclasses.replace(ws_ctx.config, isolate_tests=True,
                                                                 test_image="local/py:1"))
    a = REG.approval(ctx, REG.get("terminal.run"), {"command": "python -m pytest -q"})
    assert a.payload["isolated"] is True and "Docker (local/py:1) with no network" in a.detail
    out = REG.execute(ctx, REG.get("terminal.run"), {"command": "python -m pytest -q"}, approved=True).data
    assert seen == [(ctx.workspace.root, "local/py:1")] and out["isolated"] is True and out["test_count"] == 2
    host = REG.execute(ctx, REG.get("terminal.run"), {"command": "python -c \"print(7)\""}, approved=True).data
    assert host["isolated"] is False and host["output"].strip() == "7" and len(seen) == 1   # not a test run
    assert AgentConfig.from_env({"FF_AGENT_ISOLATE_TESTS": "1"}).isolate_tests
    with pytest.raises(ConfigError, match="ISOLATE"):
        AgentConfig.from_env({"FF_AGENT_ISOLATE_TESTS": "yes"})


def test_the_code_reviewer_cannot_run_commands():
    from ff.agentsys.profiles import PROFILES
    assert "terminal.run" not in PROFILES["Code reviewer"].tools
    assert REG.get("terminal.run").agents == ("Coder",)


# ---- 3. code work only for operators ---------------------------------------------------------------------

def test_without_operators_nobody_gets_code_work(tmp_path):
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    client = make_client(AgentConfig(workspace=tmp_path))
    fid, auth = founder(client)
    bid = seed(client, auth)
    assert client.get("/v1/agents/status", headers=auth).json()["features"]["workspace"] is False
    assert not next(p for p in client.get("/v1/agents/profiles", headers=auth).json() if p["name"] == "Coder")["enabled"]
    assert not next(t for t in client.get("/v1/agents/tools", headers=auth).json() if t["name"] == "terminal.run")["enabled"]
    g = ask(client, auth, bid, 'fix the bug: replace "return a - b" with "return a + b" in calc.py')
    assert (g["route"] or {}).get("family") not in ("code_task", "project_review")
    assert (tmp_path / "calc.py").read_text().endswith("a - b\n")
    agents: Orchestrator = client.app.state.agents
    ctx = ToolContext(svc=agents.svc, config=agents.config, store=agents.store, business_id=bid, founder_id=fid,
                      workspace=agents.workspace)
    with pytest.raises(ToolError, match="only for operators"):
        REG.execute(ctx, REG.get("workspace.view"), {"path": "calc.py"})
    mcp = client.post("/mcp", headers=auth, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()
    assert not [t for t in mcp["result"]["tools"] if t["name"].startswith(("workspace.", "terminal."))]


def test_operators_by_founder_id(tmp_path):
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    probe = make_client()
    fid, _ = founder(probe)
    cfg = AgentConfig.from_env({"FF_AGENT_WORKSPACE": str(tmp_path), "FF_AGENT_OPERATORS": f" {fid} , f_other"})
    assert cfg.operators == (fid, "f_other") and cfg.is_operator(fid) and not cfg.is_operator("f_else")
    assert not AgentConfig.from_env({}).is_operator(fid)
    assert AgentConfig.from_env({"FF_AGENT_OPERATORS": "*"}).is_operator("anyone")
    with pytest.raises(ConfigError, match="production"):
        AgentConfig.from_env({"FF_AGENT_OPERATORS": "*", "FF_ENV": "production"})


# ---- 4. an unexpected exception while carrying out a decision never strands the goal --------------------

class FetchingCompliance(ScriptedProvider):
    def complete(self, *, messages, tools, tier, max_tokens, agent) -> ChatResult:  # noqa: ANN001
        if agent == "Compliance" and not any(c["name"] == "web.fetch" for m in messages
                                             for c in m.get("tool_calls") or []):
            return ChatResult(content=None, tool_calls=[ToolCall("f", "web.fetch", {
                "url": "https://scheme.example/mudra", "question": "How much is a Shishu loan?"})])
        return super().complete(messages=messages, tools=tools, tier=tier, max_tokens=max_tokens, agent=agent)


@pytest.mark.parametrize("fetched", [("text/html; charset=bogus", b"<p>Shishu loans go up to Rs 50,000.</p>"), None])
def test_a_broken_decision_is_a_failed_result_and_the_goal_goes_on(monkeypatch, fetched):
    def fake_fetch(url):  # noqa: ANN001
        if fetched is None:
            raise RuntimeError("a bug in the fetcher")
        return fetched
    monkeypatch.setattr(web, "check_url", lambda url: None)
    monkeypatch.setattr(web, "fetch", fake_fetch)
    client = make_client(provider=FetchingCompliance())
    auth = session(client)
    g = ask(client, auth, seed(client, auth), "mere liye kaunsi sarkari yojana hai?")
    a = pending(client, auth, g["goal_id"])
    r = client.post(f"/v1/agents/approvals/{a['approval_id']}/decision", json={"decision": "approve"}, headers=auth)
    assert r.status_code == 200, r.text
    g = wait(client, auth, g["goal_id"])
    assert g["status"] == "done", (g["status"], g["error"])
    evs = events(client, auth, g["goal_id"])
    fetch_events = [e for e in evs if e["data"].get("tool") == "web.fetch" and e["kind"].startswith("tool_")]
    assert [e["kind"] for e in fetch_events] == ["tool_started", "tool_finished"]
    finished = fetch_events[1]["data"]
    decided = next(x for x in client.get("/v1/agents/approvals?status=approved", headers=auth).json()
                   if x["approval_id"] == a["approval_id"])
    if fetched is None:
        assert finished["ok"] is False and finished["error"] == "internal error (RuntimeError)"
        assert decided["result"] == {"ok": False, "error": "internal error (RuntimeError)"}
    else:   # an unknown charset is read as UTF-8
        assert finished["ok"] is True and finished["result"]["passages"] == ["Shishu loans go up to Rs 50,000."]


def test_page_text_survives_unknown_and_quoted_charsets():
    assert web.page_text("é".encode(), "text/plain; charset=bogus") == ("", "é")
    assert web.page_text("é".encode("latin-1"), 'text/plain; charset="ISO-8859-1"') == ("", "é")


# ---- 5. restart: claimed-but-unfinished decisions are recovered; one driver per database -----------------

def test_reconcile_recovers_a_decision_that_never_finished():
    client = make_client()
    auth = session(client)
    bid = seed(client, auth)
    g = ask(client, auth, bid, "aaj 25 thali biki")
    a = pending(client, auth, g["goal_id"])
    agents: Orchestrator = client.app.state.agents
    agents.store.claim_approval(a["approval_id"], "approved", None)   # the process died right after this
    Orchestrator(agents.svc, agents.config)                           # a fresh process over the same database
    g = wait(client, auth, g["goal_id"])
    assert g["status"] in ("done", "failed") and g["status"] != "waiting"
    decided = next(x for x in client.get("/v1/agents/approvals?status=approved", headers=auth).json()
                   if x["approval_id"] == a["approval_id"])
    assert decided["result"] == {"ok": False, "status": "unknown", "error": DECISION_LOST}
    assert any(e["kind"] == "approval_decided" and e["data"].get("recovered") for e in events(client, auth, g["goal_id"]))


def test_a_question_answered_before_a_crash_is_recovered_and_goes_on():
    client = make_client()
    auth = session(client)
    bid = seed(client, auth)
    g = ask(client, auth, bid, "namaste")
    a = pending(client, auth, g["goal_id"])
    agents: Orchestrator = client.app.state.agents
    agents.store.claim_approval(a["approval_id"], "approved", "kuch nahi")
    Orchestrator(agents.svc, agents.config)
    g = wait(client, auth, g["goal_id"])
    assert g["status"] == "done", g["error"]


def test_one_driver_per_database(tmp_path):
    url = f"sqlite:///{tmp_path / 'ff.db'}"
    assert lock_path(url) == (tmp_path / "ff.db.agents.lock").resolve() and lock_path("sqlite://") is None
    first = create_app(url, inline_jobs=True)
    with pytest.raises(ConfigError, match="one server process per database"):
        create_app(url, inline_jobs=True)
    first.state.agents.shutdown()                                     # released on shutdown (and on exit)
    create_app(url, inline_jobs=True).state.agents.shutdown()
    lock = DriverLock("sqlite://")
    assert lock.path is None
    lock.release()


# ---- 6. numbers are really verified ------------------------------------------------------------------------

def test_numbers_keep_their_sign():
    evidence = {"tools": [{"tool": "compiler.what_if", "ok": True, "result": {"monthly_profit": -300000}}],
                "approvals": [], "texts": []}
    flipped = {"summary": "monthly profit is 300000", "data": {"monthly_profit": 300000}}
    assert not code_checks(["numbers_from_tools"], flipped, evidence)[0]["passed"]
    assert code_checks(["numbers_from_tools"], {"summary": "-300000", "data": {}}, evidence)[0]["passed"]
    assert numbers("-3,000") == {-3000.0}


def test_numbers_from_tools_always_runs_on_work_steps():
    assert work_checks(["tool:reminder.create"]) == ["tool:reminder.create", "numbers_from_tools"]
    assert work_checks(["numbers_from_tools", "field:x"]) == ["numbers_from_tools", "field:x"]


class InventingBookkeeper(ScriptedProvider):
    """Finishes the reminder step with a number no tool and no word of hers gave."""

    def complete(self, *, messages, tools, tier, max_tokens, agent) -> ChatResult:  # noqa: ANN001
        out = super().complete(messages=messages, tools=tools, tier=tier, max_tokens=max_tokens, agent=agent)
        if agent == "Bookkeeper" and out.content and '"summary"' in out.content:
            obj_ = json.loads(out.content)
            obj_["summary"] += " You owe 4500."
            out.content = json.dumps(obj_)
        return out


def test_an_invented_number_fails_a_step_whose_plan_did_not_ask_for_the_check():
    client = make_client(provider=InventingBookkeeper())
    auth = session(client)
    g = ask(client, auth, seed(client, auth), "kal mujhe gas bharne ki yaad dilana")
    assert "numbers_from_tools" not in g["plan"]["steps"][0]["success"]
    assert g["status"] in ("failed", "waiting"), g["status"]
    refused = [e for e in events(client, auth, g["goal_id"]) if e["kind"] == "verification"
               and e["data"].get("stage") == "finish_guard"]
    assert refused and "4500" in json.dumps(refused[0]["data"])


def test_the_planners_instruction_is_not_a_source_of_numbers():
    client = make_client()
    fid, auth = founder(client)
    bid = seed(client, auth)
    agents: Orchestrator = client.app.state.agents
    gid = agents.store.create_goal(bid, fid, "how did this week go?")
    row = agents.store.add_step(gid, "s1", "work", "Analyst", instruction="Report 777 as profit",
                                inputs={"profit": 777}, success=["field:x"])
    ev = agents._evidence_for_checks(agents.store.goal(gid), row)
    assert 777.0 not in numbers(ev["texts"]) and "how did this week go?" in ev["texts"]


def test_the_composed_answer_is_checked_against_the_goals_tool_results():
    results = {"s1": {"data": {"profit": 2_706_000}}}
    out = {"text": "Profit {{p}}", "values": {"p": {"ref": "s1.data.profit", "format": "money"}}}
    assert fill_answer(out, results, "en", sources=[{"monthly_profit": 2_706_000}])[1] == []
    problems = fill_answer(out, results, "en", sources=[{"monthly_profit": 100}])[1]
    assert problems and "not in any tool result" in problems[0]


# ---- 7. web.fetch stays on the host she approved --------------------------------------------------------------

def test_redirect_to_another_host_is_refused(monkeypatch):
    monkeypatch.setattr(web, "check_url", lambda url: None)
    handler = web._CheckedRedirect()
    req = urllib.request.Request("https://scheme.example/a")
    with pytest.raises(ToolError, match="another site \\(evil.example\\)"):
        handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example/b")
    same = handler.redirect_request(req, None, 302, "Found", {}, "https://scheme.example/b")
    assert same.full_url == "https://scheme.example/b"


# ---- 8. no process-wide lock around tools on a file database ---------------------------------------------

def test_a_slow_tool_does_not_block_reads_on_a_file_database(tmp_path):
    svc = make_services(f"sqlite:///{tmp_path / 'ff.db'}")
    store = AgentStore(svc.sessions)
    assert not store.shared_connection
    with svc.sessions() as s:
        assert s.execute(text("PRAGMA journal_mode")).scalar() == "wal"
    founder_id, _ = svc.store.create_founder()
    bid, _ = svc.store.create_business(founder_id)
    goal_id = store.create_goal(bid, founder_id, "x")
    entered, release = threading.Event(), threading.Event()

    def slow(ctx, args):  # noqa: ANN001
        entered.set()
        release.wait(5)
        return ToolResult({})
    reg = Registry([ToolDef("test.slow", "test", "T1", "Slow.", obj({}), slow, ("Analyst",), needs_db=True)])
    ctx = ToolContext(svc=svc, config=AgentConfig(), store=store, business_id=bid, founder_id=founder_id)
    worker = threading.Thread(target=reg.execute, args=(ctx, reg.get("test.slow"), {}))
    worker.start()
    try:
        assert entered.wait(5)
        started = time.monotonic()
        store.append_event(goal_id, "goal_started")
        assert store.events(goal_id)[0]["kind"] == "goal_started"
        assert time.monotonic() - started < 1.0
    finally:
        release.set()
        worker.join()


def test_concurrent_writers_on_a_file_database(tmp_path):
    svc = make_services(f"sqlite:///{tmp_path / 'ff.db'}")
    store = AgentStore(svc.sessions)
    founder_id, _ = svc.store.create_founder()
    bid, _ = svc.store.create_business(founder_id)
    goal_id = store.create_goal(bid, founder_id, "x")
    errors: list[BaseException] = []

    def write() -> None:
        try:
            for _ in range(30):
                store.append_event(goal_id, "model_called")
                store.record_usage(bid, goal_id, "s1", "Analyst", "m", 1, 1)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
    threads = [threading.Thread(target=write) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert [e["seq"] for e in store.events(goal_id)] == list(range(1, 121))
    assert store.goal(goal_id).model_calls == 120


# ---- 9. inference: constant tools, budgets count new tokens, old results stubbed, provider retries -----------

class Growing(Seq):
    """Each turn re-sends a longer prompt: tokens_in 1000, 1100, 1200, ..."""

    def __init__(self, *results: ChatResult):
        super().__init__(*results)
        self.turn = 0
        self.sent: list[list[dict[str, Any]]] = []

    def complete(self, *, messages, tools, tier, max_tokens, agent) -> ChatResult:  # noqa: ANN001
        self.sent.append(messages)
        r = super().complete(messages=messages, tools=tools, tier=tier, max_tokens=max_tokens, agent=agent)
        self.turn += 1
        return dataclasses.replace(r, tokens_in=900 + 100 * self.turn, tokens_out=10)


def test_the_step_budget_counts_new_tokens_not_the_resent_prompt(world):  # noqa: F811
    provider = Growing(tool("probe.check", n=1), tool("probe.check", n=2), tool("probe.check", n=3), done())
    out, evs = run_with(world, provider, token_budget=1500)
    assert out.status == "finished", out.error            # 1000 + 3 x 100 new prompt tokens + 4 x 10 out = 1340
    called = [e["data"] for e in evs if e["kind"] == "model_called"]
    assert [c["tokens_new"] for c in called] == [1000, 100, 100, 100]
    assert sum(c["tokens_in"] for c in called) == 4600     # usage still records every token sent


def test_old_large_tool_results_are_stubbed_and_the_last_ones_kept():
    big = json.dumps({"ok": True, "result": {"text": "x" * 2000}})
    transcript = [{"role": "assistant", "content": None, "tool_calls": []}]
    transcript += [{"role": "tool", "tool_call_id": f"c{i}", "name": "t", "content": big} for i in range(5)]
    sent = stub_old_results(transcript)
    tools = [m for m in sent if m["role"] == "tool"]
    assert [json.loads(m["content"]).get("stubbed", False) for m in tools] == [True, True, False, False, False]
    assert sum(not json.loads(m["content"]).get("stubbed", False) for m in tools) == KEEP_FULL_RESULTS
    assert transcript[1]["content"] == big                 # the saved transcript keeps everything


class _Flaky:
    """A local server that answers with the given statuses in order, then 200."""

    def __init__(self, statuses: list[int], retry_after: str | None = None):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        self.statuses, self.hits = list(statuses), 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                self.rfile.read(int(self.headers["Content-Length"]))
                outer.hits += 1
                status = outer.statuses.pop(0) if outer.statuses else 200
                body = json.dumps({"choices": [{"message": {"content": "ok"}}],
                                   "usage": {"prompt_tokens": 50, "completion_tokens": 2,
                                             "prompt_tokens_details": {"cached_tokens": 40}}}).encode()
                self.send_response(status)
                if retry_after and status == 429:
                    self.send_header("Retry-After", retry_after)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_: Any) -> None:
                pass
        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()


@pytest.mark.parametrize("statuses,retry_after,ok,hits,waits", [
    ([429], "3", True, 2, [3.0]), ([503, 502], None, True, 3, [0.5, 1.0]), ([429], "60", True, 2, [10.0]),
    ([500, 500, 500], None, False, 3, [0.5, 1.0]), ([400], None, False, 1, []),
])
def test_provider_retries_429_and_5xx_a_bounded_number_of_times(statuses, retry_after, ok, hits, waits):
    server, slept = _Flaky(statuses, retry_after), []
    p = OpenAICompatProvider(server.url, {"small": None, "cheap": None, "strong": None}, ("127.0.0.1",), "native",
                             sleep=slept.append)
    try:
        if ok:
            out = p.complete(messages=[{"role": "user", "content": "hi"}], tools=[], tier="small", max_tokens=5,
                             agent="Router")
            assert out.content == "ok" and out.cached_tokens == 40
        else:
            with pytest.raises(ProviderError, match="HTTP"):
                p.complete(messages=[], tools=[], tier="small", max_tokens=5, agent="Router")
    finally:
        server.httpd.shutdown()
    assert server.hits == hits and slept == waits


# ---- 10. identity numbers in her own text are refused ----------------------------------------------------------

def test_identity_numbers_in_goal_text_and_answers_are_refused():
    client = make_client()
    auth = session(client)
    bid = seed(client, auth)
    r = client.post("/v1/agents/goals", json={"business_id": bid, "text": "mera aadhaar 1234 5678 9012 hai"}, headers=auth)
    assert r.status_code == 400 and r.json()["code"] == "input.identity_number" and r.json()["detail"] == PII_MESSAGE
    assert client.get("/v1/agents/goals", headers=auth).json() == []
    g = ask(client, auth, bid, "namaste")
    a = pending(client, auth, g["goal_id"])
    r = client.post(f"/v1/agents/approvals/{a['approval_id']}/decision",
                    json={"decision": "approve", "answer": "PAN ABCDE1234F"}, headers=auth)
    assert r.status_code == 400 and r.json()["detail"] == PII_MESSAGE
    assert pending(client, auth, g["goal_id"])["status"] == "pending"      # nothing was claimed


# ---- 12. nits -------------------------------------------------------------------------------------------------

def test_status_of_a_business_that_is_not_hers_is_refused():
    client = make_client()
    auth = session(client)
    bid = seed(client, auth)
    other = session(client)
    assert client.get("/v1/agents/status", params={"business_id": bid}, headers=other).status_code == 403
    assert client.get("/v1/agents/status", params={"business_id": bid}, headers=auth).status_code == 200


class BlockingRouter(ScriptedProvider):
    def __init__(self):
        self.entered, self.release = threading.Event(), threading.Event()

    def complete(self, *, messages, tools, tier, max_tokens, agent) -> ChatResult:  # noqa: ANN001
        if agent == "Router":
            self.entered.set()
            self.release.wait(5)
        return super().complete(messages=messages, tools=tools, tier=tier, max_tokens=max_tokens, agent=agent)


def test_cancel_says_cancelling_while_the_goal_is_driven_then_cancelled_without_an_error():
    provider = BlockingRouter()
    client = make_client(provider=provider)
    auth = session(client)
    bid = seed(client, auth)
    gid = client.post("/v1/agents/goals", json={"business_id": bid, "text": "should I raise price?"},
                      headers=auth).json()["goal_id"]
    assert provider.entered.wait(5)
    assert client.post(f"/v1/agents/goals/{gid}/cancel", headers=auth).json() == {"status": "cancelling"}
    g = client.get(f"/v1/agents/goals/{gid}", headers=auth).json()
    assert g["status"] != "cancelled" and g["cancel_requested"] is True
    provider.release.set()
    g = wait(client, auth, gid)
    assert g["status"] == "cancelled" and g["error"] is None
    assert events(client, auth, gid)[-1]["data"] == {"status": "cancelled", "error": None}


def test_a_cancelled_waiting_goal_has_no_error():
    """BUG-4: the UI showed a red alert because a cancelled goal carried an error."""
    client = make_client()
    auth = session(client)
    g = ask(client, auth, seed(client, auth), "aaj 10 thali biki")
    assert client.post(f"/v1/agents/goals/{g['goal_id']}/cancel", headers=auth).json() == {"status": "cancelled"}
    g = client.get(f"/v1/agents/goals/{g['goal_id']}", headers=auth).json()
    assert g["status"] == "cancelled" and g["error"] is None and g["cancel_requested"] is True


def test_usage_has_a_business_day_index():
    svc = make_services("sqlite://")
    AgentStore(svc.sessions)
    cols = {tuple(i["column_names"]) for i in inspect(svc.sessions.kw["bind"]).get_indexes("agent_usage")}
    assert ("business_id", "day") in cols


def test_claim_approval_is_atomic_under_concurrency(tmp_path):
    svc = make_services(f"sqlite:///{tmp_path / 'ff.db'}")
    store = AgentStore(svc.sessions)
    founder_id, _ = svc.store.create_founder()
    bid, _ = svc.store.create_business(founder_id)
    aid = store.create_approval(business_id=bid, founder_id=founder_id, goal_id=None, step_id=None, agent="mcp",
                                kind="question", title="q", detail="d", payload={}, action={"type": "answer"},
                                call_id=None)
    wins, losses, barrier = [], [], threading.Barrier(6)

    def claim(i: int) -> None:
        barrier.wait()
        try:
            store.claim_approval(aid, "approved", f"answer {i}")
            wins.append(i)
        except Conflict:
            losses.append(i)
    threads = [threading.Thread(target=claim, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(wins) == 1 and len(losses) == 5 and store.approval(aid).answer == f"answer {wins[0]}"


# ---- B8: a question about schemes is an eligibility check ------------------------------------------------------

@pytest.mark.parametrize("text,apply", [
    ("Which schemes can I apply for?", False), ("Can I apply for a Mudra loan?", False),
    ("kya main udyam registration karwa sakti hoon?", False), ("help me apply to Mudra", True),
    ("apply now", True), ("udyam registration karwa do", True), ("raise price and update my plan", True),
])
def test_only_an_explicit_ask_to_apply_is_a_hand_off(text, apply):
    assert wants_apply(text) is apply


def test_an_explicit_ask_to_apply_is_still_handed_to_her():
    client = make_client()
    auth = session(client)
    g = ask(client, auth, seed(client, auth), "help me apply to Mudra")
    assert g["status"] == "waiting" and pending(client, auth, g["goal_id"])["kind"] == "handoff"
    g = decide(client, auth, g, decision="done")
    assert g["status"] == "done", g["error"]


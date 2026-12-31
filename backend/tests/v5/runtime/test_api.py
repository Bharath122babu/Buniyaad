"""The v5 HTTP API matches docs/V5_API.md: runs, events, cancel, devices, catalogue, leases, and the MCP tools."""
from __future__ import annotations

import re

import pytest

from .helpers import FakeSearch, client, decide, events, make_app, pending, session, start, wait

RUN_KEYS = {"run_id", "text", "status", "pod", "created_at", "finished_at", "route", "tasks", "answer", "error",
            "approvals"}
TASK_KEYS = {"task_id", "parent_id", "agent", "pod", "state", "brief", "result", "budget", "spent", "model_tier"}
EVENT_KEYS = {"seq", "at", "kind", "task_id", "agent", "cause_seq", "data"}
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")


def test_run_shapes(tmp_path):
    c = client(make_app(tmp_path))
    auth = session(c)
    rid = start(c, auth, "/code fix the bug in calc.py")
    v = wait(c, auth, rid)
    assert set(v) == RUN_KEYS and v["status"] == "input_required" and v["pod"] == "engineering"
    assert ISO.match(v["created_at"]) and v["finished_at"] is None
    for t in v["tasks"]:
        assert set(t) == TASK_KEYS
        assert set(t["budget"]) == {"tokens", "tool_calls"} and set(t["spent"]) == {"tokens", "tool_calls"}
        assert t["state"] in ("submitted", "working", "input_required", "completed", "failed", "canceled", "rejected")
    assert all(set(r) == {"level", "decision", "detail"} for r in v["route"])
    assert len(v["approvals"]) == 1
    evs = c.get(f"/v1/runs/{rid}/events", params={"after": 0, "limit": 5}, headers=auth).json()
    assert len(evs) == 5 and all(set(e) == EVENT_KEYS for e in evs) and ISO.match(evs[0]["at"])
    more = c.get(f"/v1/runs/{rid}/events", params={"after": 5}, headers=auth).json()
    assert more[0]["seq"] == 6
    listed = c.get("/v1/runs", params={"limit": 20}, headers=auth).json()
    assert set(listed[0]) == {"run_id", "text", "status", "pod", "created_at", "finished_at", "answer_preview"}
    # another founder sees nothing of it
    other = session(c)
    assert c.get(f"/v1/runs/{rid}", headers=other).status_code == 403
    assert c.get("/v1/runs", headers=other).json() == []
    assert c.get("/v1/runs/run_nope", headers=auth).status_code == 404
    assert c.post("/v1/runs", json={"text": "x", "pod": "kitchen"}, headers=auth).status_code == 422


def test_cancel_stops_the_run_and_its_approvals(tmp_path):
    app = make_app(tmp_path)
    c = client(app)
    auth = session(c)
    rid = start(c, auth, "/code fix the bug in calc.py")
    wait(c, auth, rid)
    assert c.post(f"/v1/runs/{rid}/cancel", headers=auth).json() == {"status": "canceled"}
    v = c.get(f"/v1/runs/{rid}", headers=auth).json()
    assert v["status"] == "canceled" and all(t["state"] in ("canceled", "completed") for t in v["tasks"])
    [a] = [x for x in c.get("/v1/agents/approvals", params={"status": "cancelled"}, headers=auth).json()
           if x["run_id"] == rid]
    assert a["status"] == "cancelled"
    assert events(c, auth, rid)[-1]["kind"] == "run_finished"
    assert c.post(f"/v1/runs/{rid}/cancel", headers=auth).json() == {"status": "canceled"}
    assert app.state.runtime.kernel.leases.leases() == []


def test_devices_shape_and_controls(tmp_path):
    c = client(make_app(tmp_path, env={"FF_DESKTOP_ALLOWED_APPS": "xterm", "FF_DESKTOP_ALLOW_TERMINALS": "1"}))
    auth = session(c)
    d = c.get("/v1/devices", headers=auth).json()
    assert set(d) == {"operator", "desktop", "browser", "terminal", "editor", "workspace"}
    assert d["operator"] is True   # make_app opens code work to every founder (FF_AGENT_OPERATORS=*)
    assert set(d["desktop"]) == {"available", "mode", "paused", "screen", "drive_allowed", "reason"}
    assert d["desktop"] == {"available": True, "mode": "dry_run", "paused": False,
                            "screen": {"width": 1280, "height": 800}, "drive_allowed": False, "reason": None}
    assert set(d["browser"]) == {"available", "reason", "profile", "url"} and d["browser"]["available"] is False
    assert set(d["terminal"]) == {"available", "sessions"} and d["terminal"]["available"] is True
    assert set(d["editor"]) == {"available", "command", "reason"}
    assert d["workspace"] == {"enabled": True, "root_name": "ws"}
    # Pause holds before any agent has used the desktop (it does not start one), until Resume
    assert c.post("/v1/devices/desktop/pause", headers=auth).json() == {"paused": True, "mode": "dry_run"}
    assert c.get("/v1/devices", headers=auth).json()["desktop"]["paused"] is True
    assert c.post("/v1/devices/desktop/resume", headers=auth).json() == {"paused": False, "mode": "dry_run"}
    rid = start(c, auth, "/computer open a terminal and type hello")
    v = wait(c, auth, rid, until=("completed", "failed", "input_required"))
    assert v["status"] == "input_required"   # Return in the terminal waits for her yes on the line "hello"
    [a] = pending(c, auth, rid)
    assert a["kind"] == "terminal_command" and a["payload"]["command"] == "hello"
    assert c.post("/v1/devices/desktop/pause", headers=auth).json() == {"paused": True, "mode": "dry_run"}
    assert c.get("/v1/devices", headers=auth).json()["desktop"]["paused"] is True
    assert c.post("/v1/devices/desktop/resume", headers=auth).json() == {"paused": False, "mode": "dry_run"}
    assert c.post("/v1/devices/desktop/stop", headers=auth).json()["paused"] is True
    c.post("/v1/devices/desktop/resume", headers=auth)
    shot = c.get("/v1/devices/desktop/screenshot", headers=auth)
    assert shot.status_code == 200 and shot.content[:4] == b"\x89PNG"
    assert c.post("/v1/devices/desktop/mode", json={"mode": "drive"}, headers=auth).status_code == 409
    assert c.post("/v1/devices/desktop/mode", json={"mode": "sandbox"}, headers=auth).json() == {"mode": "sandbox"}
    assert c.post("/v1/devices/desktop/mode", json={"mode": "dry_run"}, headers=auth).json() == {"mode": "dry_run"}
    assert c.post("/v1/devices/desktop/mode", json={"mode": "moon"}, headers=auth).status_code == 422


def test_terminal_output_and_operator_gates(tmp_path):
    c = client(make_app(tmp_path))
    auth = session(c)
    rid = start(c, auth, "/code fix the bug in calc.py")
    wait(c, auth, rid)
    [a] = pending(c, auth, rid)
    decide(c, auth, a)
    wait(c, auth, rid, until=("completed", "failed"))
    sid = next(x for x in c.get("/v1/devices", headers=auth).json()["terminal"]["sessions"]
               if x["name"].startswith("coder-"))   # the Coder's own session, kept for the UI after the run
    assert set(sid) == {"id", "name", "alive", "cwd"}
    out = c.get(f"/v1/devices/terminal/{sid['id']}/output", params={"after": 0}, headers=auth).json()
    assert set(out) == {"text", "next"} and "1 passed" in out["text"] and out["next"] > 0
    assert c.get(f"/v1/devices/terminal/{sid['id']}/output", params={"after": out["next"]}, headers=auth).json()["text"] == ""
    assert c.get("/v1/devices/terminal/t99/output", headers=auth).status_code == 404


def test_device_views_are_for_operators(tmp_path):
    c = client(make_app(tmp_path, operators=()))
    auth = session(c)
    assert c.get("/v1/devices/terminal/t1/output", headers=auth).status_code == 403
    assert c.get("/v1/devices/browser/state", headers=auth).status_code == 403
    assert c.post("/v1/devices/desktop/mode", json={"mode": "sandbox"}, headers=auth).status_code == 403
    assert c.post("/v1/devices/desktop/stop", headers=auth).status_code == 200   # stopping never needs a permission


def test_catalog_and_leases(tmp_path):
    app = make_app(tmp_path)
    c = client(app)
    auth = session(c)
    cat = c.get("/v1/catalog", headers=auth).json()
    assert set(cat) == {"rooms", "teams", "pods", "agents", "comms", "tools"}
    # v1.01: the pods are the teams, for one release
    assert {p["id"] for p in cat["pods"]} == {"front", "engineering", "marketing", "finance", "operations"}
    assert all(set(p) == {"id", "name", "lead", "agents"} for p in cat["pods"])
    agent = next(a for a in cat["agents"] if a["name"] == "Backend Builder")
    assert {"name", "team", "pod", "room", "bay", "role", "description", "tier", "tools", "max_steps", "token_budget",
            "max_copies", "prompt"} <= set(agent)
    assert "## Role" in agent["prompt"] and "## Your tools (exact signatures)" in agent["prompt"]
    tool = next(t for t in cat["tools"] if t["name"] == "computer.click")
    assert {"name", "group", "tier", "description", "hints", "input_schema", "available"} <= set(tool)
    assert set(tool["hints"]) == {"read_only", "destructive", "idempotent", "open_world"} and tool["available"]
    names = {t["name"] for t in cat["tools"]}
    assert {"task.spawn", "task.wait", "board.read", "business.goal", "code.diff", "fs.edit", "terminal.run",
            "browser.navigate", "web.search", "editor.diff"} <= names
    assert next(t for t in cat["tools"] if t["name"] == "browser.navigate")["available"] is False
    assert c.get("/v1/leases", headers=auth).json() == []
    rt = app.state.runtime
    run_id = rt.kernel.open_run()
    t = rt.kernel.tasks.create_root(run_id, "Backend Builder", "x")
    rt.kernel.tasks.transition(t.id, "working")
    rt.kernel.leases.register_resource("file:calc.py", "file", 20)
    rt.kernel.leases.acquire(t.id, ["file:calc.py"])
    [lease] = c.get("/v1/leases", headers=auth).json()
    assert set(lease) == {"resource", "holder_task", "agent", "fence", "expires_at"}
    assert lease["resource"] == "file:calc.py" and lease["agent"] == "Backend Builder" and ISO.match(lease["expires_at"])


def test_mcp_lists_and_runs_v5_tools(tmp_path):
    search = FakeSearch()
    c = client(make_app(tmp_path, search=search))
    auth = session(c)

    def rpc(method, params=None):
        return c.post("/mcp", headers=auth, json={"jsonrpc": "2.0", "id": 1, "method": method,
                                                  **({"params": params} if params is not None else {})}).json()
    tools = {t["name"]: t for t in rpc("tools/list")["result"]["tools"]}
    assert {"fs.read", "fs.glob", "fs.grep", "computer.screenshot", "web.search", "web.fetch"} <= set(tools)
    assert "terminal.run" not in tools and "fs.edit" not in tools
    assert "business_id" not in tools["fs.read"]["inputSchema"].get("required", [])
    read = rpc("tools/call", {"name": "fs.read", "arguments": {"path": "calc.py"}})["result"]
    assert read["isError"] is False and "return a - b" in read["structuredContent"]["content"]
    shot = rpc("tools/call", {"name": "computer.screenshot", "arguments": {}})["result"]
    assert shot["isError"] is False and shot["structuredContent"]["mode"] == "dry_run"
    bad = rpc("tools/call", {"name": "fs.read", "arguments": {"nope": 1}})["result"]
    assert bad["isError"] is True and "invalid arguments" in bad["content"][0]["text"]
    ask = rpc("tools/call", {"name": "web.search", "arguments": {"query": "pmegp"}})["result"]
    assert ask["isError"] is False and ask["structuredContent"]["approval_status"] == "pending" and search.queries == []
    [a] = [x for x in c.get("/v1/agents/approvals", headers=auth).json() if x["approval_id"] ==
           ask["structuredContent"]["approval_id"]]
    assert a["kind"] == "web_request" and a["payload"] == {"tool": "web.search", "args": {"query": "pmegp"}}
    decide(c, auth, a)
    done = next(x for x in c.get("/v1/agents/approvals", params={"status": "approved"}, headers=auth).json()
                if x["approval_id"] == a["approval_id"])
    assert done["result"]["ok"] is True and search.queries == ["pmegp"]
    assert done["result"]["result"]["results"][0]["url"].startswith("https://kviconline")


def test_mcp_file_tools_need_an_operator(tmp_path):
    c = client(make_app(tmp_path, operators=()))
    auth = session(c)
    tools = {t["name"] for t in c.post("/mcp", headers=auth, json={"jsonrpc": "2.0", "id": 1,
                                                                    "method": "tools/list"}).json()["result"]["tools"]}
    assert "fs.read" not in tools and "computer.screenshot" not in tools   # runtime state: operators only
    assert {"web.search", "web.fetch"} <= tools   # her own approvals: any founder over HTTP
    call = c.post("/mcp", headers=auth, json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                               "params": {"name": "computer.screenshot", "arguments": {}}}).json()
    assert "error" in call or call["result"]["isError"] is True   # refused: not offered to her


# ---- review fixes: who may see and change the devices (findings 7 and 9), MCP over stdio (finding 10) -------

def test_runtime_state_is_for_operators_and_stopping_is_for_everyone(tmp_path):
    c = client(make_app(tmp_path, operators=()))
    auth = session(c)
    rt = c.app.state.runtime
    rt.hub.desktop().screenshot()   # another founder's run looked at the screen: there is a picture now
    assert c.get("/v1/devices", headers=auth).json()["operator"] is False   # the Workbench hides what would 403
    assert c.get("/v1/devices/desktop/screenshot", headers=auth).status_code == 403   # dry run too
    assert c.get("/v1/leases", headers=auth).status_code == 403
    assert c.get("/v1/devices/browser/state", headers=auth).status_code == 403
    assert c.get("/v1/devices/terminal/t1/output", headers=auth).status_code == 403
    d = c.get("/v1/devices", headers=auth).json()
    assert d["browser"]["url"] is None and d["terminal"]["sessions"] == []
    assert c.post("/v1/devices/desktop/pause", headers=auth).json()["paused"] is True    # safety: anyone
    assert c.post("/v1/devices/desktop/stop", headers=auth).json()["paused"] is True
    assert c.post("/v1/devices/desktop/resume", headers=auth).status_code == 403         # acting again: operators
    assert c.post("/v1/devices/desktop/mode", json={"mode": "sandbox"}, headers=auth).status_code == 403
    assert c.get("/v1/devices", headers=auth).json()["desktop"]["paused"] is True


def test_a_pause_survives_a_mode_change_and_never_starts_the_desktop(tmp_path, monkeypatch):
    from ff.devices.desktop import DesktopActor
    from ff.tools.spec import ToolError
    c = client(make_app(tmp_path))
    auth = session(c)
    hub = c.app.state.runtime.hub
    assert c.post("/v1/devices/desktop/pause", headers=auth).json() == {"paused": True, "mode": "dry_run"}
    assert hub.desktop_started() is None   # pressing Pause starts nothing
    assert c.post("/v1/devices/desktop/mode", json={"mode": "sandbox"}, headers=auth).json() == {"mode": "sandbox"}
    assert c.get("/v1/devices", headers=auth).json()["desktop"]["paused"] is True
    # a sandbox that cannot start: Pause and Stop still answer, and never 500
    def broken(*a, **kw):
        raise RuntimeError("Xvfb failed to start")
    monkeypatch.setattr(DesktopActor, "in_sandbox", classmethod(lambda cls, *a, **kw: broken()))
    assert c.post("/v1/devices/desktop/pause", headers=auth).status_code == 200
    assert c.post("/v1/devices/desktop/stop", headers=auth).status_code == 200
    with pytest.raises(ToolError):
        hub.desktop()
    assert c.post("/v1/devices/desktop/mode", json={"mode": "dry_run"}, headers=auth).json() == {"mode": "dry_run"}
    # the new actor starts paused: nothing an agent does runs until her Resume
    actor = hub.desktop()
    assert actor.paused and c.get("/v1/devices", headers=auth).json()["desktop"]["paused"] is True
    # an actor that paused itself (her own mouse moved) carries the pause into the next mode too
    assert c.post("/v1/devices/desktop/resume", headers=auth).json() == {"paused": False, "mode": "dry_run"}
    actor.guard.pause("the mouse moved")
    assert c.post("/v1/devices/desktop/mode", json={"mode": "dry_run"}, headers=auth).json() == {"mode": "dry_run"}
    assert hub.desktop().paused
    # a device error is her 409 with its reason, not a 500
    monkeypatch.setattr(hub, "set_desktop_mode", lambda mode: (_ for _ in ()).throw(ToolError("no display here")))
    r = c.post("/v1/devices/desktop/mode", json={"mode": "sandbox"}, headers=auth)
    assert r.status_code == 409 and "no display here" in r.text


def test_mcp_over_stdio_lists_approvals_only_for_a_named_founder(tmp_path):
    from ff.agentsys.mcp import McpServer
    from ff.runtime.mcp_tools import V5McpTools
    search = FakeSearch()
    c = client(make_app(tmp_path, search=search))
    auth = session(c)
    me = c.get("/v1/agents/status", headers=auth)
    assert me.status_code == 200
    rt = c.app.state.runtime
    founder = rt.agents.svc.store.founder_for_token(auth["Authorization"].split()[1])

    def tools(env):
        server = McpServer(rt.agents, V5McpTools(rt, env=env))
        listed = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, None)["result"]["tools"]
        return server, {t["name"] for t in listed}
    # no founder named (or one that does not exist): approvals nobody could see are never made
    for env in ({}, {"FF_MCP_FOUNDER_ID": "f_nobody"}):
        server, names = tools(env)
        assert "web.search" not in names and "fs.read" in names
        out = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                             "params": {"name": "web.search", "arguments": {"query": "x"}}}, None)
        assert "error" in out or out["result"]["isError"] is True
        assert V5McpTools(rt, env=env).call("web.search", {"query": "x"}, None)[0] is False
    # a real founder: the approval is hers, listed in her inbox and decidable, with the arguments redacted
    server, names = tools({"FF_MCP_FOUNDER_ID": founder})
    assert {"web.search", "web.fetch"} <= names
    out = server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
        "name": "web.search", "arguments": {"query": "pan card 2345 6789 0123 status"}}}, None)["result"]
    assert out["isError"] is False and search.queries == []
    [a] = [x for x in c.get("/v1/agents/approvals", headers=auth).json()
           if x["approval_id"] == out["structuredContent"]["approval_id"]]
    assert "2345 6789 0123" not in a["detail"] and "2345 6789 0123" not in str(a["payload"])
    assert a["payload"]["args"]["query"].startswith("[redacted")
    decide(c, auth, a)
    assert search.queries == ["pan card 2345 6789 0123 status"]   # her yes ran the call as asked

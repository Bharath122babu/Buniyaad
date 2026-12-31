"""MCP server: JSON-RPC over HTTP POST /mcp (session auth) and over stdio (python -m ff.agentsys.mcp)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from ff import demo
from ff.agentsys import AgentConfig
from ff.agentsys.mcp import McpServer
from ff.agentsys.orchestrator import Orchestrator
from ff.agentsys.tools import Registry, ToolDef, obj
from ff.service import make_services

from .agent_helpers import make_client, seed, session

BACKEND = Path(__file__).resolve().parents[1]


def rpc(client, auth, method, params=None, id_=1):  # noqa: ANN001
    body = {"jsonrpc": "2.0", "id": id_, "method": method} | ({"params": params} if params is not None else {})
    r = client.post("/mcp", json=body, headers=auth)
    assert r.status_code == 200, r.text
    return r.json()


def test_http_mcp_lists_and_calls_tools():
    client = make_client()
    auth = session(client)
    bid = seed(client, auth)
    init = rpc(client, auth, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                            "clientInfo": {"name": "t", "version": "1"}})["result"]
    assert init["protocolVersion"] == "2025-06-18" and init["capabilities"]["tools"] == {"listChanged": False}
    assert client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                       headers=auth).status_code == 202
    assert rpc(client, auth, "ping")["result"] == {}
    tools = {t["name"]: t for t in rpc(client, auth, "tools/list")["result"]["tools"]}
    assert "finance.calc" in tools and "ledger.query" in tools
    assert "message.send" not in tools and "plan.submit" not in tools and "workspace.view" not in tools
    assert tools["ledger.query"]["inputSchema"]["required"][0] == "business_id"

    calc = rpc(client, auth, "tools/call", {"name": "finance.calc", "arguments": {
        "business_id": bid, "op": "margin", "price_paise": 6000, "unit_cost_paise": 2300}})["result"]
    assert calc["isError"] is False and calc["structuredContent"]["margin_paise"] == 3700
    assert json.loads(calc["content"][0]["text"])["margin_bp"] == 6166

    bad = rpc(client, auth, "tools/call", {"name": "ledger.query", "arguments": {"business_id": bid, "kind": "all"}})
    assert bad["result"]["isError"] is True and "invalid" in bad["result"]["content"][0]["text"]
    assert rpc(client, auth, "tools/call", {"name": "ledger.query", "arguments": {}})["result"]["isError"] is True
    assert rpc(client, auth, "tools/call", {"name": "nope", "arguments": {}})["error"]["code"] == -32602
    assert rpc(client, auth, "resources/list")["error"]["code"] == -32601


def test_http_mcp_approvals_run_nothing_until_decided():
    client = make_client()
    auth = session(client)
    bid = seed(client, auth)
    draft = rpc(client, auth, "tools/call", {"name": "message.draft", "arguments": {
        "business_id": bid, "channel": "whatsapp", "to_name": "Asha", "text": "Kal tiffin taiyaar hai"}})["result"]
    draft_id = draft["structuredContent"]["draft_id"]
    sent = rpc(client, auth, "tools/call", {"name": "message.send", "arguments": {"business_id": bid,
                                                                                 "draft_id": draft_id}})["result"]
    approval_id = sent["structuredContent"]["approval_id"]
    assert sent["isError"] is False and sent["structuredContent"]["approval_status"] == "pending"
    entry = rpc(client, auth, "tools/call", {"name": "ledger.draft_entry", "arguments": {
        "business_id": bid, "units": {"thali": 9}}})["result"]["structuredContent"]
    assert entry["status"] == "draft" and entry["approval_id"]
    listed = {a["approval_id"]: a for a in client.get("/v1/agents/approvals", headers=auth).json()}
    assert listed[approval_id]["kind"] == "send_message" and listed[approval_id]["goal_id"] is None
    r = client.post(f"/v1/agents/approvals/{approval_id}/decision", json={"decision": "approve"}, headers=auth)
    assert r.json() == {"status": "approved"}
    r = client.post(f"/v1/agents/approvals/{entry['approval_id']}/decision", json={"decision": "approve"}, headers=auth)
    assert r.json() == {"status": "approved"}
    assert client.get(f"/v1/businesses/{bid}/ledger", headers=auth).json()["entries"][0]["units"] == {"thali": 9}


def test_http_mcp_needs_a_session_and_owns_businesses():
    client = make_client()
    auth = session(client)
    bid = seed(client, auth)
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    assert client.post("/mcp", json=body).status_code == 401
    other = session(client)
    out = rpc(client, other, "tools/call", {"name": "ledger.query", "arguments": {"business_id": bid, "kind": "summary"}})
    assert out["result"]["isError"] is True and "not your business" in out["result"]["content"][0]["text"]
    assert client.post("/mcp", content=b"{nope", headers=auth).json()["error"]["code"] == -32700
    assert client.post("/mcp", json=[body], headers=auth).json()["error"]["code"] == -32600


def test_http_mcp_never_exposes_workspace_or_terminal(tmp_path):
    # Any founder with a session can reach /mcp; the workspace is the operator's machine, so its tools stay off.
    client = make_client(AgentConfig(workspace=tmp_path, operators=("*",)))
    auth = session(client)
    bid = seed(client, auth)
    (tmp_path / "a.txt").write_text("hello\n")
    tools = {t["name"] for t in rpc(client, auth, "tools/list")["result"]["tools"]}
    assert not {n for n in tools if n.startswith(("workspace.", "terminal."))}
    for name, args in (("terminal.run", {"command": "python -c \"print(1)\""}), ("workspace.view", {"path": "a.txt"}),
                       ("workspace.write", {"path": "b.txt", "expected_revision": "new", "content": "x"})):
        out = rpc(client, auth, "tools/call", {"name": name, "arguments": {"business_id": bid, **args}})
        assert out["error"]["code"] == -32602, out
    assert client.get("/v1/agents/approvals", headers=auth).json() == [] and not (tmp_path / "b.txt").exists()


def test_mcp_bug_is_an_error_result_not_a_500(monkeypatch):
    svc = make_services("sqlite://")
    founder_id, _ = svc.store.create_founder()
    bid, _ = svc.store.create_business(founder_id)

    def boom(ctx, args):  # noqa: ANN001
        raise LookupError("a bug")
    registry = Registry([ToolDef("test.boom", "test", "T0", "Always fails.", obj({}), boom, ("Analyst",))])
    server = McpServer(Orchestrator(svc, AgentConfig(), registry=registry, reconcile_on_start=False))
    out = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                         "params": {"name": "test.boom", "arguments": {"business_id": bid}}}, founder_id)
    assert out["result"]["isError"] is True and "internal error (LookupError)" in out["result"]["content"][0]["text"]
    monkeypatch.setattr(server, "exposed", lambda: 1 / 0)
    out = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, founder_id)
    assert out["error"]["code"] == -32603 and "ZeroDivisionError" in out["error"]["message"]


def test_stdio_mcp_server(tmp_path):
    url = f"sqlite:///{tmp_path / 'ff.db'}"
    svc = make_services(url)
    founder_id, _ = svc.store.create_founder()
    bid, _ = svc.store.create_business(founder_id)
    p = svc.store.propose(bid, 0, demo.persona_ops("sunita"), "form")
    svc.store.decide(p.id, "approve", confirm_warnings=True)
    lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
             {"jsonrpc": "2.0", "method": "notifications/initialized"},
             {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
             {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "state.read", "arguments": {
                 "business_id": bid, "paths": ["/money/savings/value"]}}},
             {"jsonrpc": "2.0", "id": 4, "method": "ping"}]
    env = {k: v for k, v in os.environ.items() if not k.startswith("FF_")} | {"FF_DATABASE_URL": url}
    proc = subprocess.run([sys.executable, "-m", "ff.agentsys.mcp"], cwd=BACKEND, env=env, timeout=60,
                          input="\n".join(json.dumps(x) for x in lines) + "\nnot json\n", capture_output=True, text=True)
    out = [json.loads(line) for line in proc.stdout.splitlines()]
    assert [o.get("id") for o in out] == [1, 2, 3, 4, None], proc.stderr
    assert out[0]["result"]["serverInfo"]["name"] == "founders-factory"
    assert "schemes.match" in {t["name"] for t in out[1]["result"]["tools"]}
    assert out[2]["result"]["structuredContent"]["values"] == {"/money/savings/value": 4_000_000}
    assert out[3]["result"] == {} and out[4]["error"]["code"] == -32700

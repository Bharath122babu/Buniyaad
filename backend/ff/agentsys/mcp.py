"""MCP server over the agent tool registry: stdio (`python -m ff.agentsys.mcp`) and HTTP `POST /mcp`.

Invariants:
- Only enabled T0/T1 tools that make sense outside a goal are listed; each
  takes a required `business_id` besides its own arguments.
- A T2 call (or a tool that needs her approval) creates an approval and runs
  nothing; the founder decides it in the approvals API.
- Over HTTP the caller is the founder of the Bearer session and may only
  touch her own businesses. Over stdio the caller is the local operator of
  this database (stdio is a local, trusted channel); calls act as the
  business's owner.
- Tool errors are results with isError true, never JSON-RPC errors; an
  unexpected exception in a tool is an isError result too, and in any other
  method a JSON-RPC internal error (-32603), never an HTTP 500.
- Workspace and terminal tools are never exposed here (see tools/workspace).
- With the v5 runtime, its run-free tools are listed too (ff.runtime.mcp_tools: file reads and the sandbox or
  dry-run screenshot for operators, web search and fetch as approvals); they take no business_id. Over stdio
  the v5 approvals belong to the founder FF_MCP_FOUNDER_ID names (an existing founder); without it they are
  not offered.
"""
from __future__ import annotations

import copy
import json
import logging
import sys
from typing import Any, Callable

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..store import StoreError
from .config import AgentConfig
from .orchestrator import Orchestrator
from .tools import ToolContext, ToolDef, ToolError, ToolRefused

PROTOCOL = "2025-06-18"
SERVER_INFO = {"name": "founders-factory", "version": "4.0.0"}
log = logging.getLogger("ff.agentsys.mcp")


class RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def _error(id_: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


class McpServer:
    def __init__(self, agents: Orchestrator, v5: Any = None):
        self.agents = agents
        self.v5 = v5   # ff.runtime.mcp_tools.V5McpTools, or None

    def exposed(self) -> list[ToolDef]:
        return [t for t in self.agents.registry.enabled(self.agents.config) if t.mcp and t.tier in ("T0", "T1")]

    def callable(self) -> dict[str, ToolDef]:
        """Listed tools plus enabled T2 tools, which only ever create an approval."""
        return {t.name: t for t in self.agents.registry.enabled(self.agents.config) if t.mcp}

    def handle(self, msg: Any, founder_id: str | None) -> dict[str, Any] | None:
        """One JSON-RPC message in, one response out (None for notifications)."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            return _error(msg.get("id") if isinstance(msg, dict) else None, -32600, "invalid request")
        method, id_, notify = msg["method"], msg.get("id"), "id" not in msg
        if method.startswith("notifications/"):
            return None
        try:
            result = self._dispatch(method, msg.get("params") or {}, founder_id)
        except RpcError as exc:
            return None if notify else _error(id_, exc.code, str(exc))
        except Exception as exc:  # never a 500 for a JSON-RPC client
            log.exception("MCP %s failed", method)
            return None if notify else _error(id_, -32603, f"internal error ({type(exc).__name__})")
        return None if notify else {"jsonrpc": "2.0", "id": id_, "result": result}

    def _dispatch(self, method: str, params: Any, founder_id: str | None) -> dict[str, Any]:
        if not isinstance(params, dict):
            raise RpcError(-32602, "params must be an object")
        if method == "initialize":
            return {"protocolVersion": PROTOCOL, "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": SERVER_INFO,
                    "instructions": "Founders Factory business tools. Every call needs business_id. Tools that "
                                    "others would see return an approval id; the founder decides it in the app."}
        if method == "ping":
            return {}
        if method == "tools/list":
            mine = set(self._v5_names(founder_id))
            extra = [t for t in self.v5.describe(founder_id) if t["name"] in mine] if self.v5 is not None else []
            return {"tools": [self._describe(t) for t in self.exposed()] + extra}
        if method == "tools/call":
            return self._call(params, founder_id)
        raise RpcError(-32601, f"method not found: {method}")

    def _v5_names(self, founder_id: str | None) -> list[str]:
        """v5's run-free tools, minus any name a v4 tool already answers to (v4 keeps its own web tools)."""
        if self.v5 is None:
            return []
        v4 = set(self.callable())
        return [n for n in self.v5.names(founder_id) if n not in v4]

    def _describe(self, t: ToolDef) -> dict[str, Any]:
        schema = copy.deepcopy(t.input_schema)
        schema["properties"] = {"business_id": {"type": "string", "description": "The business to act on."},
                                **schema.get("properties", {})}
        schema["required"] = ["business_id", *schema.get("required", [])]
        return {"name": t.name, "description": t.description, "inputSchema": schema,
                "annotations": {"readOnlyHint": t.tier == "T0"}}

    def _call(self, params: dict[str, Any], founder_id: str | None) -> dict[str, Any]:
        name, args = params.get("name"), params.get("arguments")
        if isinstance(name, str) and name in self._v5_names(founder_id):
            if not isinstance(args, dict):
                return _tool_error("arguments must be an object")
            try:
                ok, data = self.v5.call(name, args, founder_id)
            except Exception as exc:  # a bug in a v5 tool is the caller's isError result, not an HTTP 500
                log.exception("MCP v5 tool %s failed", name)
                return _tool_error(f"internal error ({type(exc).__name__})")
            return _tool_ok(data) if ok and isinstance(data, dict) else _tool_error(str(data))
        tool = self.callable().get(name) if isinstance(name, str) else None
        if tool is None:
            raise RpcError(-32602, f"unknown tool: {name}")
        if not isinstance(args, dict) or not isinstance(args.get("business_id"), str):
            return _tool_error("business_id is required")
        args = dict(args)
        business_id = args.pop("business_id")
        try:
            owner = self._owner(business_id, founder_id)
            ctx = ToolContext(svc=self.agents.svc, config=self.agents.config, store=self.agents.store,
                              business_id=business_id, founder_id=owner, agent="mcp", runtime=self.agents,
                              workspace=self.agents.workspace)
            self.agents.registry.check(tool.name, args, {tool.name}, self.agents.config)
            if tool.effective_tier(ctx, args) == "T2":
                return self._approval(ctx, self.agents.registry.approval(ctx, tool, args))
            result = self.agents.registry.execute(ctx, tool, args)
        except (ToolRefused, ToolError, StoreError) as exc:
            return _tool_error(str(exc))
        except Exception as exc:  # a bug in a handler is the caller's isError result, not an HTTP 500
            log.exception("MCP tool %s failed", tool.name)
            return _tool_error(f"internal error ({type(exc).__name__})")
        if result.approval is not None:
            return self._approval(ctx, result.approval, result.data)
        return _tool_ok(result.data)

    def _owner(self, business_id: str, founder_id: str | None) -> str:
        with self.agents.store.shared_guard():
            if founder_id is not None:
                self.agents.svc.store.authorize(founder_id, business_id)
                return founder_id
            return self.agents.svc.store.owner_of(business_id)

    def _approval(self, ctx: ToolContext, spec, data: dict[str, Any] | None = None) -> dict[str, Any]:  # noqa: ANN001
        approval_id = self.agents.store.create_approval(
            business_id=ctx.business_id, founder_id=ctx.founder_id, goal_id=None, step_id=None, agent="mcp",
            kind=spec.kind, title=spec.title, detail=spec.detail, payload=spec.payload, action=spec.action, call_id=None)
        return _tool_ok({**(data or {}), "approval_id": approval_id, "approval_status": "pending",
                         "note": "Nothing ran yet; the founder approves or rejects this in the app."})


def _tool_ok(data: dict[str, Any]) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, default=str)}],
            "structuredContent": data, "isError": False}


def _tool_error(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "isError": True}


def make_router(agents: Orchestrator, founder: Callable[..., str], v5: Any = None) -> APIRouter:
    server = McpServer(agents, v5)
    r = APIRouter(tags=["mcp"])

    @r.post("/mcp")
    async def mcp(request: Request, founder_id: str = Depends(founder)) -> Response:
        try:
            msg = json.loads(await request.body())
        except ValueError:
            return JSONResponse(_error(None, -32700, "parse error"))
        if isinstance(msg, list):
            return JSONResponse(_error(None, -32600, "batches are not supported"))
        reply = await run_in_threadpool(server.handle, msg, founder_id)
        return Response(status_code=202) if reply is None else JSONResponse(reply)

    return r


def serve_stdio(server: McpServer, stdin=sys.stdin, stdout=sys.stdout) -> None:  # noqa: ANN001
    """Newline-delimited JSON-RPC on stdin/stdout; logs go to stderr only."""
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
            reply = server.handle(msg, None) if not isinstance(msg, list) else \
                _error(None, -32600, "batches are not supported")
        except ValueError:
            reply = _error(None, -32700, "parse error")
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()


def main() -> None:
    from ..service import make_services
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    from ..runtime import Runtime
    from ..runtime.mcp_tools import V5McpTools
    agents = Orchestrator(make_services(), AgentConfig.from_env(), reconcile_on_start=False)
    runtime = Runtime(agents, drive=False)   # lists and runs run-free v5 tools; never drives runs
    try:
        serve_stdio(McpServer(agents, V5McpTools(runtime)))
    finally:
        runtime.shutdown()
        agents.shutdown()


if __name__ == "__main__":
    main()

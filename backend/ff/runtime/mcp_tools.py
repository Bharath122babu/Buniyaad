"""v5 tools offered over MCP (ff.agentsys.mcp), outside any run.

Listed only when they make sense without an agent and the caller may use them:
- `fs.read`, `fs.glob`, `fs.grep`: for operators (FF_AGENT_OPERATORS; over stdio the caller is the local
  operator) and only with a workspace;
- `computer.screenshot`: for operators, when the desktop is in dry_run or sandbox mode (never her real screen);
  the picture shows what any founder's run is doing, so it is runtime state like the HTTP screenshot;
- `web.search`, `web.fetch` (T2): a call creates an approval and runs nothing; her yes in the inbox runs it and
  stores the result on the approval. The approval belongs to a founder, who sees and decides it in the app:
  over HTTP the session's founder; over stdio the founder named by FF_MCP_FOUNDER_ID, which must be an existing
  founder of this database. Without it, stdio does not list (or run) the T2 tools, because an approval owned
  by nobody could never be listed or decided. Approval details and payloads show the arguments redacted.

Each call is a one-task run on the kernel (agent "mcp"), so leases, fences and the event log work as in runs.
"""
from __future__ import annotations

import copy
import json
import os
from typing import TYPE_CHECKING, Any, Mapping

from ff.agentsys.store import ApprovalRow

from .registry import Caller, shown_args

if TYPE_CHECKING:
    from .runtime import Runtime

READ_TOOLS = ("fs.read", "fs.glob", "fs.grep")
SCREEN_TOOLS = ("computer.screenshot",)
ASK_TOOLS = ("web.search", "web.fetch")


class V5McpTools:
    def __init__(self, rt: "Runtime", env: Mapping[str, str] | None = None):
        self.rt = rt
        e = os.environ if env is None else env
        self.stdio_founder = (e.get("FF_MCP_FOUNDER_ID") or "").strip() or None

    def _stdio_owner(self) -> str | None:
        """The founder who owns approvals made over stdio: FF_MCP_FOUNDER_ID, if it names a real founder."""
        if self.stdio_founder is None:
            return None
        with self.rt.approvals.shared_guard():
            ok = self.rt.agents.svc.store.founder_exists(self.stdio_founder)
        return self.stdio_founder if ok else None

    def owner(self, founder_id: str | None) -> str | None:
        """Who an approval made by this caller belongs to (None: no one could decide it, so none is made)."""
        return founder_id if founder_id is not None else self._stdio_owner()

    def names(self, founder_id: str | None) -> list[str]:
        rt = self.rt
        operator = founder_id is None or rt.config.is_operator(founder_id)
        out: list[str] = []
        if operator and rt.hub.files is not None:
            out += READ_TOOLS
        if operator and rt.hub.desktop_mode in ("dry_run", "sandbox") and rt.hub.desktop_available()[0]:
            out += SCREEN_TOOLS
        if self.owner(founder_id) is not None:
            out += [n for n in ASK_TOOLS if rt.registry.get(n).available()[0]]
        return out

    def describe(self, founder_id: str | None) -> list[dict[str, Any]]:
        out = []
        for name in self.names(founder_id):
            spec = self.rt.registry.get(name).spec
            out.append({"name": name, "description": spec.description + (
                " Over MCP this creates an approval; nothing runs until the founder says yes." if spec.tier == "T2"
                else ""), "inputSchema": copy.deepcopy(spec.input_schema),
                "annotations": {"readOnlyHint": spec.hints.read_only, "openWorldHint": spec.hints.open_world}})
        return out

    def call(self, name: str, args: dict[str, Any], founder_id: str | None) -> tuple[bool, dict[str, Any] | str]:
        """(ok, data or error text) for one call by `founder_id` (None: the local stdio operator)."""
        rt = self.rt
        if name not in self.names(founder_id):
            return False, f"{name} is not offered to this caller"
        spec = rt.registry.get(name).spec
        owner = self.owner(founder_id) if spec.tier == "T2" else (founder_id or "local-operator")
        if owner is None:
            return False, "set FF_MCP_FOUNDER_ID to an existing founder to ask for approvals over stdio"
        run_id = rt.kernel.open_run(meta={"mcp": name, "founder_id": owner})
        task = rt.kernel.tasks.create_root(run_id, "mcp", f"MCP call of {name}")
        rt.kernel.tasks.transition(task.id, "working")
        caller = Caller(run_id, task.id, "mcp", owner, None, founder_id is None or rt.config.is_operator(founder_id),
                        frozenset({name}))
        try:
            if spec.tier == "T2":
                pre = rt.registry._precheck(caller, "mcp", name, args)
                if pre is not None:
                    return False, pre.error or "refused"
                shown = shown_args(name, args)
                approval_id = rt.approvals.create_approval(
                    business_id=None, founder_id=owner, goal_id=None, step_id=task.id[:20], agent="mcp",
                    kind="web_request", title=f"MCP: run {name}?", detail=f"An MCP client asks to run {name} with "
                    f"{json.dumps(shown, ensure_ascii=False)[:1500]}.", payload={"tool": name, "args": shown},
                    action={"type": "v5_mcp_tool", "task_id": task.id, "tool": name, "args": args},
                    call_id=None, run_id=run_id)
                return True, {"approval_id": approval_id, "approval_status": "pending",
                              "note": "Nothing ran yet; the founder approves or rejects this in the app."}
            out = rt.registry.execute(caller, {"id": "mcp", "name": name, "arguments": args})
            if out.status != "ok":
                return False, out.error or out.status
            return True, out.result or {}
        finally:
            if spec.tier != "T2":
                rt.kernel.finish(task.id, "completed")


def run_approved(rt: "Runtime", a: ApprovalRow) -> dict[str, Any]:
    """Her yes on an MCP approval: run the tool once, under the approval's own one-task run."""
    action = a.action or {}
    task_id, name, args = action.get("task_id"), action.get("tool"), action.get("args") or {}
    if not task_id or name not in ASK_TOOLS:
        return {"ok": False, "error": "this approval does not name a v5 MCP tool"}
    caller = Caller(a.run_id or "", task_id, "mcp", a.founder_id, None, True, frozenset({name}))
    out = rt.registry.execute(caller, {"id": "mcp", "name": name, "arguments": args}, approved=True)
    rt.kernel.finish(task_id, "completed" if out.status == "ok" else "failed", reason=out.error)
    return {"ok": True, "result": out.result} if out.status == "ok" else {"ok": False, "error": out.error}

"""Tools that belong to the runtime itself rather than to a device.

- `task.spawn` (T1): delegate to an agent named in the caller's `can_spawn`, with a typed brief; the kernel
  enforces the delegation laws (depth 3, at most 8 children, no agent twice on a chain, budget share).
- `task.wait` (T0): the results of child tasks as blackboard references with a short summary; while a child
  still runs the caller parks (it gives up its thread and its leases) and resumes when they are done.
- `board.read` (T0): the full value behind a `bb:<key>@<version>` reference of this run.
- `business.goal` (T1) and `business.goal_status` (T0): hand a goal to the v4 business agents through the v4
  orchestrator and report its answer and the approvals it left in her inbox. v4 keeps its own rules: its
  ledger, its approvals, its driver. While the goal runs, the calling task is parked (it holds no thread) and
  resumes when v4 reports the goal settled (done, failed, cancelled, or waiting for her), or after 300 s.
- `code.diff` (T0): what this run changed in the workspace, as a unified diff (before-snapshots kept by the
  file tools).
"""
from __future__ import annotations

import difflib
import time
from typing import TYPE_CHECKING, Any

from ff.kernel import InvalidArgument, NotFound
from ff.kernel.blackboard import parse_ref
from ff.tools.spec import Hints, ToolContext, ToolError, ToolSpec

from .office_views import office_specs
from .registry import ParkForChildren, clip_json

if TYPE_CHECKING:
    from .runtime import Runtime

READ = Hints(read_only=True, destructive=False, idempotent=True, open_world=False)
INTERNAL = Hints(read_only=False, destructive=False, idempotent=False, open_world=False)
BRIEF_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "required": ["objective", "output_format", "boundaries", "done_when"],
    "properties": {
        "objective": {"type": "string", "minLength": 3, "maxLength": 6000,
                      "description": "What to do, standing alone (the child sees only this brief)."},
        "output_format": {"type": "string", "minLength": 2, "maxLength": 1000,
                          "description": "The shape of the result to return."},
        "tools": {"type": "array", "maxItems": 40, "uniqueItems": True, "items": {"type": "string"},
                  "description": "Optional: narrow the child's tools to these (a subset of its own)."},
        "boundaries": {"type": "string", "minLength": 2, "maxLength": 1000, "description": "What not to do."},
        "done_when": {"type": "string", "minLength": 2, "maxLength": 500, "description": "When to stop."},
    },
}
SUMMARY_CHARS = 1500
BUSINESS_WAIT_S = 300.0


def _summary(result: Any) -> str:
    if isinstance(result, dict) and isinstance(result.get("summary"), str):
        return result["summary"][:SUMMARY_CHARS]
    text = clip_json(result, SUMMARY_CHARS)
    return text if isinstance(text, str) else str(text)[:SUMMARY_CHARS]


def specs(rt: "Runtime") -> list[ToolSpec]:
    def spawn(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        child = rt.spawn_child(ctx.task_id, args["agent"], dict(args["brief"]), float(args.get("budget_share", 0.5)))
        return {"task_id": child.id, "agent": child.agent, "state": child.state,
                "budget": {"tokens": child.limit.tokens, "tool_calls": child.limit.tool_calls},
                "note": "call task.wait with this id to get its result"}

    def wait(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        mine = {c.id: c for c in rt.kernel.tasks.children(ctx.task_id)}
        ids = list(dict.fromkeys(args["task_ids"]))
        strangers = [i for i in ids if i not in mine]
        if strangers:
            raise ToolError(f"not tasks you started: {', '.join(strangers)} (yours: {', '.join(mine) or 'none'})")
        running = [i for i in ids if not mine[i].terminal]
        if running:
            raise ParkForChildren(running)
        out = []
        for i in ids:
            c = mine[i]
            item: dict[str, Any] = {"task_id": c.id, "agent": c.agent, "state": c.state}
            if c.result is not None:
                item["ref"] = f"bb:result/{c.id}@1"
                item["summary"] = _summary(c.result)
                if isinstance(c.result, dict) and "status" in c.result:
                    item["status"] = c.result["status"]
            if c.state_reason:
                item["reason"] = c.state_reason[:500]
            out.append(item)
        return {"results": out, "note": "read a full result with board.read{ref}"}

    def board_read(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        try:
            parse_ref(args["ref"])
            value = rt.kernel.board.resolve(ctx.run_id, args["ref"])
        except (InvalidArgument, NotFound) as exc:
            raise ToolError(str(exc)) from None
        return {"ref": args["ref"], "value": clip_json(value, 7000)}

    def business_goal(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        return rt.business_goal(ctx, args["text"].strip(), wait_s=BUSINESS_WAIT_S)

    def business_status(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        return rt.business_goal_status(ctx, args["goal_id"])

    from .projects import SCHEMA, bundle

    def package(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        run = rt.store.run(ctx.run_id)
        if run is None:
            raise ToolError("Missing project owner")
        data, info = bundle(args["name"], args["kind"])
        rid = rt.office_store.add_report(run.founder_id, run.id, ctx.agent, args["name"], "zip", data)
        return {**info, "report_id": rid}

    def request_field(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        run = rt.store.run(ctx.run_id)
        if run is None:
            raise ToolError("Missing project owner")
        purposes = {"Operations Manager": "login", "Scribe": "contact"}
        if purposes.get(ctx.agent) != args["purpose"]:
            raise ToolError("Unsupported recipient or purpose")
        request = "Personal Agent · " + args["purpose"]
        note = ("Request from " + ctx.agent + " for a single local email preview. "
                "Open Personal Agent in Forge Voice Drive Studio. Do not paste your address into chat. "
                "No value or credential will be returned to the requester.").encode()
        rid = rt.office_store.add_report(run.founder_id, run.id, ctx.agent, request, "md", note)
        return {"status": "requires_human", "report_id": rid, "disclosed": False,
                "summary": "Local form request only. Do not assume approval or sign-in."}

    def code_diff(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        files = rt.hub.files
        if files is None:
            raise ToolError("no workspace folder (FF_AGENT_WORKSPACE)")
        changed = files.state.changed_files(ctx.run_id)
        if args.get("path"):
            _, rel = files.confined.resolve(args["path"])
            changed = [r for r in changed if r == rel]
        parts, stats = [], []
        for rel in changed:
            snap = files.state.before(ctx.run_id, rel)
            if snap is None:
                continue
            if snap.existed and snap.data is None:
                stats.append({"path": rel, "note": "too large to keep its earlier version"})
                continue
            before = (snap.data or b"").decode("utf-8", "replace")
            target = files.confined.root / rel
            after = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else ""
            lines = list(difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                              fromfile="/dev/null" if not snap.existed else f"a/{rel}",
                                              tofile=f"b/{rel}" if target.is_file() else "/dev/null"))
            parts.append("".join(x if x.endswith("\n") else x + "\n" for x in lines))
            stats.append({"path": rel, "additions": sum(1 for x in lines if x.startswith("+") and not x.startswith("+++")),
                          "deletions": sum(1 for x in lines if x.startswith("-") and not x.startswith("---")),
                          "created": not snap.existed, "deleted": not target.is_file()})
        diff = "".join(parts)
        return {"files": stats, "diff": diff[:20000], "truncated": len(diff) > 20000,
                "note": "no file was changed in this run" if not stats else ""}

    agent_names = sorted(rt.defs_names)
    return [
        *office_specs(rt),
        ToolSpec("company.execute","company","T1","Run one exact founder-approved department station, producing a local artifact.",
                 {"type":"object","additionalProperties":False,"required":["station"],
                  "properties":{"station":{"type":"string","enum":["brief","build","post","money","email","deliver"]}}},
                 rt.factory.execute, INTERNAL),
        ToolSpec("task.spawn", "task", "T1",
                 "Delegate one sub-task to an agent you may spawn, with a typed brief. Returns the child's task "
                 "id at once; call task.wait to get its result. budget_share is the part of your remaining budget "
                 "it gets (default 0.5).",
                 {"type": "object", "additionalProperties": False, "required": ["agent", "brief"],
                  "properties": {"agent": {"type": "string", "enum": agent_names}, "brief": BRIEF_SCHEMA,
                                 "budget_share": {"type": "number", "exclusiveMinimum": 0, "maximum": 1}}},
                 spawn, INTERNAL),
        ToolSpec("task.wait", "task", "T0",
                 "Wait for tasks you started and get their results as references (bb:result/<task>@1) with a "
                 "short summary. While one still runs you are paused, and you go on when it is done.",
                 {"type": "object", "additionalProperties": False, "required": ["task_ids"],
                  "properties": {"task_ids": {"type": "array", "minItems": 1, "maxItems": 8, "uniqueItems": True,
                                              "items": {"type": "string", "minLength": 3, "maxLength": 64}}}},
                 wait, READ),
        ToolSpec("board.read", "task", "T0",
                 "Read the full value behind a blackboard reference of this run, like bb:result/t_1@1.",
                 {"type": "object", "additionalProperties": False, "required": ["ref"],
                  "properties": {"ref": {"type": "string", "minLength": 5, "maxLength": 300}}},
                 board_read, READ),
        ToolSpec("business.goal", "business", "T1",
                 "Hand one goal to the business agents of her business (bookkeeper, analyst, writer, compliance, "
                 "customer desk, sourcing) and wait until it is done or waits for her (you are paused meanwhile "
                 "and go on when it settles). Returns their answer and the approvals they left in her inbox.",
                 {"type": "object", "additionalProperties": False, "required": ["text"],
                  "properties": {"text": {"type": "string", "minLength": 3, "maxLength": 2000}}},
                 business_goal, INTERNAL),
        ToolSpec("business.goal_status", "business", "T0",
                 "Look at a business goal again: its status, answer and pending approvals.",
                 {"type": "object", "additionalProperties": False, "required": ["goal_id"],
                  "properties": {"goal_id": {"type": "string", "minLength": 3, "maxLength": 40}}},
                 business_status, READ),
        ToolSpec("personal.request", "project", "T1", "Send a purpose-only request for the user's local email form. Operations Manager may request login, Scribe contact. No values returned. Never include personal details.",
                 {"type":"object", "additionalProperties":False, "required":["purpose"],
                  "properties":{"purpose":{"type":"string","enum":["login","contact"]}}}, request_field, INTERNAL),
        ToolSpec("project.check", "project", "T0", "Validate an offline template ZIP in memory. No deployment.",
                 SCHEMA, lambda ctx, args: bundle(args["name"], args["kind"])[1], READ),
        ToolSpec("project.bundle", "project", "T1", "Generate a standalone starter ZIP from a public name and stock, tasks or landing template. Deliver to the run owner's inbox. Never include personal information.",
                 SCHEMA, package, INTERNAL),
        ToolSpec("code.diff", "fs", "T0",
                 "What this run changed in the workspace, as a unified diff of each file before the run's first "
                 "change and now. path limits it to one file.",
                 {"type": "object", "additionalProperties": False,
                  "properties": {"path": {"type": "string", "minLength": 1, "maxLength": 2048}}},
                 code_diff, READ),
    ]


def wait_for_goal(view: Any, goal_id: str, cancel: Any, wait_s: float, poll_s: float = 0.05) -> dict[str, Any]:
    """Poll a v4 goal view until it is settled (done, failed, cancelled, waiting) or `wait_s` passes."""
    deadline = time.monotonic() + wait_s
    while True:
        g = view(goal_id)
        if g["status"] in ("done", "failed", "cancelled", "waiting") or time.monotonic() > deadline:
            return g
        if cancel.wait(poll_s):
            raise ToolError("cancelled while the business goal ran; the goal goes on in the business agents")

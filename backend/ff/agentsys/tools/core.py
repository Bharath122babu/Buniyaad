"""Agent-system tools: planning, evidence, delegation, memory, questions, hand-offs, reminders.

Invariants: founder.ask and handoff.to_founder never resolve themselves;
the step waits until she answers in the approvals API. Delegation is one
level deep and children never get tools that wait on her.
"""
from __future__ import annotations

import re
from typing import Any

from ...state.invariants import find_pii
from .business import _check_date, say
from .registry import ApprovalSpec, ToolContext, ToolDef, ToolError, ToolResult, obj

MEMORY_KEY = {"type": "string", "pattern": "^[a-z0-9_.:-]{1,60}$"}
STEP_ID = {"type": "string", "pattern": "^s[1-9][0-9]?$"}
_PLAN_STEP = {
    "type": "object", "additionalProperties": False,
    "required": ["id", "agent", "instruction", "depends_on", "success"],
    "properties": {
        "id": STEP_ID, "agent": {"type": "string", "maxLength": 30},
        "instruction": {"type": "string", "minLength": 1, "maxLength": 1000},
        "depends_on": {"type": "array", "items": STEP_ID, "maxItems": 8},
        "success": {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 200},
                    "minItems": 1, "maxItems": 6},
        "reads": {"type": "array", "items": {"type": "string", "maxLength": 120}, "maxItems": 10},
        "tools": {"type": "array", "items": {"type": "string", "maxLength": 40}, "maxItems": 20},
        "inputs": {"type": "object"},
    }}


def asks_for_secret(text: str) -> bool:
    """Words that mean an OTP, password or bank detail is wanted; agents never ask for those."""
    return bool(re.search(r"\b(otp|password|pin|cvv|aadhaar|aadhar|pan card|account number)\b", text, re.I))


def _runtime(ctx: ToolContext):
    if ctx.runtime is None or ctx.goal_id is None:
        raise ToolError("this tool works only inside a goal")
    return ctx.runtime


def _plan_submit(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    errors = _runtime(ctx).submit_plan(ctx.goal_id, args)
    return ToolResult({"accepted": not errors, "errors": errors, "step_count": len(args["steps"])})


def _plan_todo(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    if ctx.goal_id is None or ctx.step_id is None:
        raise ToolError("this tool works only inside a goal")
    ctx.store.update_step(ctx.goal_id, ctx.step_id, todo=args["items"])
    return ToolResult({"items": args["items"], "open": sum(not i["done"] for i in args["items"])})


def _evidence(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    return ToolResult(_runtime(ctx).evidence(ctx.goal_id, args["step_id"]))


def _delegate(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    if ctx.depth >= 1:
        raise ToolError("delegation is one level deep; a delegated agent cannot delegate")
    out = _runtime(ctx).delegate(ctx, args["agent"], args["instruction"], args.get("tools"),
                                 args.get("max_tool_calls"), args.get("inputs") or {})
    return ToolResult(out)


def _memory_read(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    if "key" in args:
        return ToolResult({"key": args["key"], "value": ctx.store.memory_get(ctx.business_id, args["key"])})
    return ToolResult({"entries": ctx.store.memory_list(ctx.business_id)})


def _memory_write(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    if find_pii(args["value"]):
        raise ToolError("memory must not hold identity or bank numbers")
    ctx.store.memory_put(ctx.business_id, args["key"], args["value"])
    return ToolResult({"key": args["key"], "saved": True})


def _ask(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    if asks_for_secret(args["question"]):
        raise ToolError("agents never ask for OTPs, passwords, PINs or identity and bank numbers")
    options = args.get("options") or []
    detail = args["question"] + ("\n\n" + "\n".join(f"- {o}" for o in options) if options else "")
    spec = ApprovalSpec("question", say(ctx, "आपसे एक सवाल", "A question for you"), detail,
                        {"question": args["question"], "options": options}, {"type": "answer"})
    return ToolResult({"asked": True}, spec)


def _handoff(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    steps = "\n".join(f"{i}. {s}" for i, s in enumerate(args["steps"], 1))
    spec = ApprovalSpec("handoff", args["title"], f"{args['reason']}\n\n{steps}",
                        {"steps": args["steps"], "reason": args["reason"]}, {"type": "handoff"})
    return ToolResult({"handed_off": True}, spec)


def _reminder_create(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    if find_pii(args["text"]):
        raise ToolError("a reminder must not hold identity or bank numbers")
    _check_date(args["due_date"], back_days=0, ahead_days=366)
    row = ctx.store.reminder_add(ctx.business_id, ctx.goal_id, args["text"], args["due_date"])
    return ToolResult({"reminder_id": row.id, "text": row.text, "due_date": row.due_date, "status": row.status})


def _reminder_list(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    return ToolResult({"reminders": ctx.store.reminders(ctx.business_id)})


_ASKERS = ("Router", "Bookkeeper", "Analyst", "Writer", "Customer desk", "Compliance", "Sourcing", "Coder")
TOOLS = [
    ToolDef("plan.submit", "plan", "T1", "Submit the plan for this goal: at most 8 steps, each for one agent.",
            obj({"summary": {"type": "string", "maxLength": 300},
                 "steps": {"type": "array", "minItems": 1, "maxItems": 20, "items": _PLAN_STEP}}, ["steps"]),
            _plan_submit, ("Planner",), mcp=False),
    ToolDef("plan.todo", "plan", "T1", "Keep a short checklist for this step.",
            obj({"items": {"type": "array", "minItems": 1, "maxItems": 12, "items": obj(
                {"text": {"type": "string", "minLength": 1, "maxLength": 160}, "done": {"type": "boolean"}},
                ["text", "done"])}}, ["items"]),
            _plan_todo, ("Coder", "Code reviewer", "Project reviewer", "Analyst"), mcp=False),
    ToolDef("evidence.get", "plan", "T0", "The tool calls and result of one step of this goal.",
            obj({"step_id": STEP_ID}, ["step_id"]), _evidence, ("Verifier", "Composer"), mcp=False),
    ToolDef("agent.delegate", "plan", "T1",
            "Run a child step with another agent and narrower tools; it returns that agent's output.",
            obj({"agent": {"type": "string", "maxLength": 30},
                 "instruction": {"type": "string", "minLength": 1, "maxLength": 600},
                 "tools": {"type": "array", "items": {"type": "string"}, "maxItems": 10},
                 "max_tool_calls": {"type": "integer", "minimum": 1, "maximum": 8},
                 "inputs": {"type": "object"}}, ["agent", "instruction"]),
            _delegate, ("Analyst",), needs_db=False, mcp=False),
    ToolDef("memory.read", "memory", "T0", "Read a remembered note by key, or list recent notes.",
            obj({"key": MEMORY_KEY}), _memory_read,
            ("Writer", "Customer desk", "Analyst", "Bookkeeper", "Sourcing", "Researcher")),
    ToolDef("memory.write", "memory", "T1", "Remember a short note for this business (no identity numbers).",
            obj({"key": MEMORY_KEY, "value": {"type": "string", "minLength": 1, "maxLength": 500}}, ["key", "value"]),
            _memory_write, ("Writer", "Customer desk", "Bookkeeper", "Sourcing")),
    ToolDef("founder.ask", "founder", "T1", "Ask her one short question; the step waits for her answer.",
            obj({"question": {"type": "string", "minLength": 1, "maxLength": 300},
                 "options": {"type": "array", "items": {"type": "string", "maxLength": 80}, "maxItems": 5}},
                ["question"]), _ask, _ASKERS, creates_approval=True, mcp=False),
    ToolDef("handoff.to_founder", "founder", "T1",
            "Hand her a task only she may do (apply, sign, pay, submit); the step waits until she marks it done.",
            obj({"title": {"type": "string", "minLength": 1, "maxLength": 120},
                 "steps": {"type": "array", "minItems": 1, "maxItems": 8,
                           "items": {"type": "string", "minLength": 1, "maxLength": 200}},
                 "reason": {"type": "string", "minLength": 1, "maxLength": 300}}, ["title", "steps", "reason"]),
            _handoff, ("Compliance", "Writer", "Customer desk", "Coder"), creates_approval=True, mcp=False),
    ToolDef("reminder.create", "reminder", "T1", "Save a reminder for her for a date (shown in her reminders).",
            obj({"text": {"type": "string", "minLength": 1, "maxLength": 200},
                 "due_date": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"}}, ["text", "due_date"]),
            _reminder_create, ("Bookkeeper", "Customer desk", "Writer")),
    ToolDef("reminder.list", "reminder", "T0", "Her open reminders, soonest first.", obj({}), _reminder_list,
            ("Bookkeeper", "Customer desk", "Writer")),
]

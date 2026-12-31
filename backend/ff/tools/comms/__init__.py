"""Comms tools every agent has: send a message along an allowed edge, drop a report in the founder's inbox, ask
the founder a question, and update the agent's own goal board.

This package defines the tools' names, input schemas and descriptions, and the :class:`CommsPort` interface
their handlers call; the runtime implements the port (the mailbox that enforces ``comms.yaml``, the inbox, the
founder's questions, the goal boards and the office animation). The handlers add nothing of their own beyond
shaping the call: the sender is always ``ctx.agent`` (an agent cannot speak as another), the port's answer is
returned as the tool result, and a port that refuses (a blocked edge, an unknown agent, a goal step that
drifts) raises :class:`~ff.tools.spec.ToolError` with the reason, which the model reads.

All four are T1: they change only the factory's own state. None leaves the machine; the phone is a separate
tool (``phone.notify``) that only the Personal Assistant has.
"""
from __future__ import annotations

from typing import Any, Literal, Protocol, runtime_checkable

from ff.tools.docs.model import FORMATS, REPORT_SCHEMA
from ff.tools.spec import Hints, ToolContext, ToolError, ToolSpec

MessageKind = Literal["handoff", "question", "answer", "bug", "report"]
KINDS: tuple[str, ...] = ("handoff", "question", "answer", "bug", "report")
INTERNAL = Hints(read_only=False, destructive=False, idempotent=False, open_world=False)


@runtime_checkable
class CommsPort(Protocol):
    """What the runtime provides. Each method returns a JSON-safe dict (the tool's result) or raises ToolError.

    ``ctx`` carries the run, task and agent; ``sender`` is ``ctx.agent``, passed separately for clarity."""

    def send_message(self, ctx: ToolContext, sender: str, to: str, kind: MessageKind, summary: str,
                     body: str) -> dict[str, Any]:
        """Deliver a message to agent ``to`` if the edge sender -> to is allowed; e.g. {"message_id", "delivered"}."""
        ...

    def drop_report(self, ctx: ToolContext, sender: str, title: str, fmt: str,
                    report: dict[str, Any]) -> dict[str, Any]:
        """Render ``report`` (a REPORT_SCHEMA dict) as ``fmt`` and put it in the founder's inbox; e.g. {"report_id"}."""
        ...

    def ask_founder(self, ctx: ToolContext, sender: str, question: str, options: list[str]) -> dict[str, Any]:
        """Ask the founder; ``options`` may be empty (free answer). E.g. {"question_id", "status": "asked"}."""
        ...

    def update_goal(self, ctx: ToolContext, sender: str, step: str,
                    done_criteria_met: list[str]) -> dict[str, Any]:
        """Record the current step and which done-criteria are met; e.g. {"drift": "ok", "done": False}."""
        ...


def _call(fn: Any, *args: Any) -> dict[str, Any]:
    result = fn(*args)
    if not isinstance(result, dict):
        raise ToolError("internal: the comms port returned no result")
    return result


def specs(port: CommsPort, *, agent_names: list[str] | None = None) -> list[ToolSpec]:
    """The four comms tools over ``port``. ``agent_names``, when given, becomes the enum of ``to``, so the model
    can only name real agents (the port still decides which edges are allowed)."""
    to_schema: dict[str, Any] = {"type": "string", "minLength": 1, "maxLength": 80,
                                 "description": "The agent to send to (an allowed contact of yours)."}
    if agent_names:
        to_schema["enum"] = sorted(set(agent_names))

    def send(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        if args["to"] == ctx.agent:
            raise ToolError("you cannot send a message to yourself")
        return _call(port.send_message, ctx, ctx.agent, args["to"], args["kind"], args["summary"].strip(),
                     args.get("body", "").strip())

    def drop(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        return _call(port.drop_report, ctx, ctx.agent, args["title"].strip(), args["format"], args["report"])

    def ask(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        options = [o.strip() for o in args.get("options", []) if o.strip()]
        if len({o.casefold() for o in options}) != len(options):
            raise ToolError("the options must be different from each other")
        return _call(port.ask_founder, ctx, ctx.agent, args["question"].strip(), options)

    def goal(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        return _call(port.update_goal, ctx, ctx.agent, args["step"].strip(),
                     [c.strip() for c in args.get("done_criteria_met", []) if c.strip()])

    return [
        ToolSpec("comms.send_message", "comms", "T1",
                 "Send a message to another agent you are allowed to contact (your lead, the next bay, the Verifier "
                 "and so on; others are refused with the reason). kind: handoff (pass work on, with what is done and "
                 "what is next), question, answer, bug (to a builder: what fails and how to see it), report. summary "
                 "is one line; body holds the details and references, not whole files.",
                 {"type": "object", "additionalProperties": False, "required": ["to", "kind", "summary"],
                  "properties": {"to": to_schema, "kind": {"type": "string", "enum": list(KINDS)},
                                 "summary": {"type": "string", "minLength": 3, "maxLength": 200},
                                 "body": {"type": "string", "maxLength": 8000}}},
                 send, INTERNAL),
        ToolSpec("comms.drop_report", "comms", "T1",
                 "Put a finished report in the founder's inbox, rendered as format (md, pdf, docx, xlsx, csv or "
                 "pptx). Use it for results she should read, not for progress notes.",
                 {"type": "object", "additionalProperties": False, "required": ["title", "format", "report"],
                  "properties": {"title": {"type": "string", "minLength": 3, "maxLength": 200},
                                 "format": {"type": "string", "enum": list(FORMATS)}, "report": REPORT_SCHEMA}},
                 drop, INTERNAL),
        ToolSpec("comms.ask_founder", "comms", "T1",
                 "Ask the founder a question you cannot answer yourself and that blocks your work. Give up to 6 "
                 "short options when the answer is a choice; leave options out for a free answer. Your task waits "
                 "for her answer.",
                 {"type": "object", "additionalProperties": False, "required": ["question"],
                  "properties": {"question": {"type": "string", "minLength": 5, "maxLength": 1000},
                                 "options": {"type": "array", "maxItems": 6,
                                             "items": {"type": "string", "minLength": 1, "maxLength": 120}}}},
                 ask, INTERNAL),
        ToolSpec("comms.update_goal", "comms", "T1",
                 "Update your goal board: the step you are on now, and which of your goal's done-criteria are met "
                 "(copy their text). The board checks the step against your goal; if you have drifted it tells you, "
                 "and you stop and get back on course.",
                 {"type": "object", "additionalProperties": False, "required": ["step"],
                  "properties": {"step": {"type": "string", "minLength": 3, "maxLength": 300},
                                 "done_criteria_met": {"type": "array", "maxItems": 20,
                                                       "items": {"type": "string", "minLength": 1,
                                                                 "maxLength": 300}}}},
                 goal, INTERNAL),
    ]


tools = specs

__all__ = ["KINDS", "CommsPort", "MessageKind", "specs", "tools"]

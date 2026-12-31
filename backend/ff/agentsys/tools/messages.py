"""message.draft and message.send.

Invariants: nothing is ever sent by the system. "Sending" (T2, after her
approval of the exact text and recipient) records the message in the outbox
and returns a wa.me or mailto link that she opens to send it herself.
Drafts with identity or bank numbers, or with promises, are refused.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from ... import db
from ...checker import BANNED
from ...state.invariants import find_pii
from .business import say
from .registry import ApprovalSpec, ToolContext, ToolDef, ToolError, ToolResult, obj

PHONE = re.compile(r"^\+?\d{10,13}$")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def check_text(text: str) -> None:
    """Raise if a text the founder would send carries identity numbers or promises."""
    if find_pii(text):
        raise ToolError("the text contains what looks like an identity or bank number; remove it")
    low = text.lower()
    banned = [b for b in BANNED if b in low]
    if banned:
        raise ToolError(f"the text makes promises ({', '.join(banned)}); rewrite without them")


def share_link(channel: str, contact: str | None, subject: str | None, text: str) -> str:
    if channel == "email":
        query = f"subject={quote(subject or '')}&body={quote(text)}"
        return f"mailto:{quote(contact or '', safe='@.+')}?{query}"
    digits = re.sub(r"\D", "", contact or "")
    if len(digits) == 10:
        digits = "91" + digits
    return f"https://wa.me/{digits}?text={quote(text)}" if digits else f"https://wa.me/?text={quote(text)}"


def _draft(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    contact = args.get("to_contact")
    if contact and not (EMAIL.match(contact) if args["channel"] == "email" else PHONE.match(contact)):
        raise ToolError("to_contact must be a phone number for WhatsApp or an email address for email")
    check_text(args["text"] + " " + args.get("subject", ""))
    row = ctx.store.outbox_add(business_id=ctx.business_id, goal_id=ctx.goal_id, channel=args["channel"],
                               to_name=args["to_name"], to_contact=contact, subject=args.get("subject"),
                               text=args["text"], status="draft")
    return ToolResult({"draft_id": row.id, "channel": row.channel, "to_name": row.to_name,
                       "to_contact": row.to_contact, "text": row.text, "chars": len(row.text)})


def _send_approval(ctx: ToolContext, args: dict[str, Any]) -> ApprovalSpec:
    d = ctx.store.outbox_get(ctx.business_id, args["draft_id"])
    if d.status != "draft":
        raise ToolError(f"draft is {d.status}")
    where = {"whatsapp": "WhatsApp", "email": "email"}[d.channel]
    to = f"{d.to_name} ({where}{' ' + d.to_contact if d.to_contact else ''})"
    title = say(ctx, f"{d.to_name} को संदेश भेजें?", f"Send this message to {d.to_name}?")
    detail = f"To: {to}\n" + (f"Subject: {d.subject}\n" if d.subject else "") + f"\n{d.text}"
    return ApprovalSpec("send_message", title, detail,
                        {"draft_id": d.id, "channel": d.channel, "to_name": d.to_name, "to_contact": d.to_contact,
                         "subject": d.subject, "text": d.text}, {})


def _send(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    d = ctx.store.outbox_get(ctx.business_id, args["draft_id"])
    if d.status != "draft":
        raise ToolError(f"draft is {d.status}")
    link = share_link(d.channel, d.to_contact, d.subject, d.text)
    ctx.store.outbox_set(d.id, status="ready", link=link, decided_at=db.utcnow())
    return ToolResult({"draft_id": d.id, "status": "ready_to_send", "channel": d.channel, "link": link,
                       "note": "Nothing was sent. She opens the link to send it from her own app."})


def _send_rejected(ctx: ToolContext, args: dict[str, Any]) -> None:
    ctx.store.outbox_set(args["draft_id"], status="rejected", decided_at=db.utcnow())


_WRITERS = ("Writer", "Customer desk", "Sourcing")
TOOLS = [
    ToolDef("message.draft", "message", "T1", "Save a message draft for a customer or supplier (not sent).",
            obj({"channel": {"type": "string", "enum": ["whatsapp", "email"]},
                 "to_name": {"type": "string", "minLength": 1, "maxLength": 80},
                 "to_contact": {"type": "string", "maxLength": 120},
                 "subject": {"type": "string", "maxLength": 150},
                 "text": {"type": "string", "minLength": 1, "maxLength": 1500}}, ["channel", "to_name", "text"]),
            _draft, _WRITERS),
    ToolDef("message.send", "message", "T2",
            "Ask her to approve sending a saved draft. After approval it returns a link she opens to send it.",
            obj({"draft_id": {"type": "string", "pattern": "^m_[0-9a-f]{16}$"}}, ["draft_id"]),
            _send, _WRITERS, approval_for=_send_approval, on_reject=_send_rejected),
]

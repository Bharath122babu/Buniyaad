"""Who may talk to whom (comms.yaml), and the mailbox that enforces it (ff.tools.comms.CommsPort).

The graph is data: `both` pairs may message each other, `one_way` pairs only forward; a name in a pair may be a
group from `groups`. The founder reaches every agent, every agent may drop a report in her inbox, and only the
`phone_senders` may use phone.notify. The runtime checks the graph in three places: `comms.send_message` (here),
every delegation (`task.spawn`, Runtime.spawn_child) and the loader (every `can_spawn` is an edge).

A refused message is a `message_refused {from, to, reason: "edge_not_allowed"}` event and a ToolError naming the
sender's contacts; a delivered one is a `message_sent {from, to, kind, summary}` event and a note in the
recipient's task in the same run (read at its next step, fenced as untrusted text). Internal helpers (the Reader)
are not on the graph.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable

import yaml

from ff.tools.spec import NeedsApproval, ToolContext, ToolError

if TYPE_CHECKING:
    from .runtime import Runtime

COMMS_PATH = Path(__file__).with_name("comms.yaml")
KEYS = {"founder_can_reach_all", "inbox_from_all", "phone_senders", "groups", "both", "one_way"}


class CommsError(ValueError):
    """comms.yaml is invalid; the message says where."""


@dataclass(frozen=True)
class CommsGraph:
    edges: frozenset[tuple[str, str]]          # (sender, recipient), directed
    phone_senders: tuple[str, ...]
    founder_can_reach_all: bool = True
    inbox_from_all: bool = True

    @classmethod
    def load(cls, names: Iterable[str], path: Path = COMMS_PATH) -> "CommsGraph":
        known = set(names)
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise CommsError(f"{path.name}: not valid YAML: {exc}") from None
        if not isinstance(data, dict):
            raise CommsError(f"{path.name}: the top level must be a mapping")
        unknown = set(data) - KEYS
        if unknown:
            raise CommsError(f"{path.name}: unknown key(s) {', '.join(sorted(unknown))}")
        groups: dict[str, list[str]] = {}
        for g, members in (data.get("groups") or {}).items():
            if g in known:
                raise CommsError(f"{path.name}: group {g!r} has an agent's name")
            if not isinstance(members, list) or not members:
                raise CommsError(f"{path.name}: group {g!r} must be a non-empty list")
            groups[str(g)] = [str(m) for m in members]

        def expand(item: Any, where: str) -> list[str]:
            name = str(item)
            out = groups.get(name, [name])
            bad = [n for n in out if n not in known]
            if bad:
                raise CommsError(f"{path.name}: {where} names {', '.join(bad)}, which is not an agent or a group")
            return out

        edges: set[tuple[str, str]] = set()
        for key, two_way in (("both", True), ("one_way", False)):
            for n, pair in enumerate(data.get(key) or [], start=1):
                if not isinstance(pair, list) or len(pair) != 2:
                    raise CommsError(f"{path.name}: {key}[{n}] must be a pair [A, B]")
                for a in expand(pair[0], f"{key}[{n}]"):
                    for b in expand(pair[1], f"{key}[{n}]"):
                        if a == b:
                            continue
                        edges.add((a, b))
                        if two_way:
                            edges.add((b, a))
        phone = tuple(str(p) for p in data.get("phone_senders") or [])
        bad = [p for p in phone if p not in known]
        if bad:
            raise CommsError(f"{path.name}: phone_senders names {', '.join(bad)}, which is not an agent")
        return cls(frozenset(edges), phone, bool(data.get("founder_can_reach_all", True)),
                   bool(data.get("inbox_from_all", True)))

    def allowed(self, sender: str, recipient: str) -> bool:
        return (sender, recipient) in self.edges

    def contacts(self, agent: str) -> list[str]:
        return sorted(b for a, b in self.edges if a == agent)

    def describe(self) -> dict[str, Any]:
        """The catalogue's `comms` (docs/V1_01_API.md): directed edges, sorted."""
        return {"edges": [list(e) for e in sorted(self.edges)], "founder_can_reach_all": self.founder_can_reach_all,
                "inbox_from_all": self.inbox_from_all, "phone_senders": list(self.phone_senders)}


class Mailbox:
    """The runtime's CommsPort: messages along allowed edges, reports, questions to the founder, goal boards."""

    def __init__(self, rt: "Runtime"):
        self.rt = rt

    def _event(self, ctx: ToolContext, kind: str, data: dict[str, Any]) -> None:
        self.rt.kernel.events.append(ctx.run_id, kind, task_id=ctx.task_id, agent=ctx.agent, data=data)

    def refuse(self, run_id: str, task_id: str | None, sender: str, recipient: str) -> str:
        """Record a refused edge; the reason the sender reads."""
        self.rt.kernel.events.append(run_id, "message_refused", task_id=task_id, agent=sender,
                                     data={"from": sender, "to": recipient, "reason": "edge_not_allowed"})
        mine = ", ".join(self.rt.comms.contacts(sender)) or "none"
        return f"{sender} may not message {recipient} (no such edge in comms.yaml); your contacts: {mine}"

    def send_message(self, ctx: ToolContext, sender: str, to: str, kind: str, summary: str,
                     body: str) -> dict[str, Any]:
        defs = self.rt.defs
        if to not in defs or defs[to].system:
            raise ToolError(f"there is no agent called {to!r}")
        if not self.rt.comms.allowed(sender, to):
            raise ToolError(self.refuse(ctx.run_id, ctx.task_id, sender, to))
        target = next((r.task_id for r in self.rt.store.run_loops(ctx.run_id)
                       if r.agent == to and r.status != "done" and r.task_id != ctx.task_id), None)
        if target is not None:
            self.rt.office_store.add_note(target, {"kind": "message", "from": sender, "message_kind": kind,
                                                   "summary": summary[:200], "body": body[:8000]})
        mid = self.rt.office_store.add_message(ctx.run_id, ctx.task_id, sender, to, kind, summary, body, target)
        self._event(ctx, "message_sent", {"from": sender, "to": to, "kind": kind, "summary": summary[:200],
                                          "message_id": mid, "delivered": target is not None})
        return {"message_id": mid, "to": to, "delivered": target is not None,
                "note": "it reaches their next step" if target else
                        f"{to} has no task in this run now; the message is kept for the record"}

    def drop_report(self, ctx: ToolContext, sender: str, title: str, fmt: str, report: dict[str, Any]) -> dict[str, Any]:
        from ff.tools.docs import render_report
        run = self.rt.store.run(ctx.run_id)
        if run is None:
            raise ToolError("unknown run")
        content = render_report(report, fmt)
        rid = self.rt.office_store.add_report(run.founder_id, ctx.run_id, sender, title, fmt, content)
        self._event(ctx, "report_dropped", {"document_id": rid, "format": fmt, "title": title[:200]})
        return {"report_id": rid, "format": fmt, "bytes": len(content), "note": "it is in her inbox"}

    def ask_founder(self, ctx: ToolContext, sender: str, question: str, options: list[str]) -> dict[str, Any]:
        if not ctx.approved:
            detail = f"{sender} asks you: {question}"
            if options:
                detail += "\nChoices: " + " / ".join(options)
            raise NeedsApproval(question[:200], detail, kind="question",
                                payload={"options": options, "asked_by": sender})
        return {"status": "answered", "answer": ctx.answer or "yes"}

    def update_goal(self, ctx: ToolContext, sender: str, step: str, done_criteria_met: list[str]) -> dict[str, Any]:
        return self.rt.goals.update(ctx.run_id, ctx.task_id, sender, step, done_criteria_met)

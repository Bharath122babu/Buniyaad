"""Prompt assembly in cached-prefix order.

Every model request of a task is::

    [system]  laws | role | tools | examples          <- identical on every turn of every task of this agent
    [user]    <brief> ... </brief>                    <- identical on every turn of this task
    ...       the task's transcript (assistant turns and tool results, oldest first)
    [user]    <state> <blackboard> <observations>     <- rebuilt each turn, never stored in the transcript

so a provider with prompt caching re-reads only the transcript's new tail and the short per-turn block. The
system part comes from the agent's Markdown file: the body up to its "## Examples" heading is the role, then a
generated tool list, then the examples.

Untrusted text (page text, screen text, terminal output, file contents, search snippets, child task results
and blackboard values, business answers, and the conductor's `context` and verifier `feedback` in a brief) is
put inside `<untrusted source="...">` fences. A fence cannot be closed early from inside: every `<` that starts
something that reads as an `untrusted` tag, in any case and with any spaces (`</ UNTRUSTED >`), becomes `&lt;`.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable, Mapping

from .agents import AgentDef

LAWS_PATH = Path(__file__).with_name("laws.md")
#: Tool groups whose results carry text from outside (pages, screens, files, commands, search results).
#: `task` (task.wait summaries, board.read values) and `business` (v4 answers) carry text other agents took from
#: outside, so they are fenced too.
UNTRUSTED_GROUPS = frozenset({"browser", "web", "computer", "terminal", "fs", "editor", "task", "business",
                              "git", "tests", "deploy", "docs", "ocr"})
#: Brief fields that the conductor fills from other agents' results: shown fenced, after the brief.
FENCED_BRIEF_FIELDS = ("context", "feedback")
BRIEF_TAG, STATE_TAG = "<brief>", "<state>"
#: `<` that opens anything that reads as an untrusted tag: `<untrusted`, `</untrusted`, `< / Untrusted`, ...
_TAG_LIKE = re.compile(r"<(?=\s*/?\s*untrusted)", re.IGNORECASE)


def laws_text() -> str:
    return LAWS_PATH.read_text(encoding="utf-8").strip()


def fence(text: str, source: str) -> str:
    """Untrusted text inside a fence it cannot close."""
    safe_source = "".join(ch for ch in source if ch.isalnum() or ch in "._:-/ ")[:80]
    body = _TAG_LIKE.sub("&lt;", text)
    return f'<untrusted source="{safe_source}">\n{body}\n</untrusted>'


def split_role(prompt: str) -> tuple[str, str]:
    """(role part, examples part) of an agent's prompt body; the loader guarantees an Examples section."""
    marker = "\n## Examples"
    i = prompt.find(marker)
    if i < 0:
        return prompt.strip(), ""
    return prompt[:i].strip(), prompt[i:].strip()


def _type(schema: Mapping[str, Any]) -> str:
    if "enum" in schema:
        return "|".join(json.dumps(v) for v in schema["enum"][:8]) + ("|..." if len(schema["enum"]) > 8 else "")
    kind = schema.get("type", "any")
    if isinstance(kind, list):
        return "|".join(str(k) for k in kind)
    if kind == "array":
        items = schema.get("items")
        return f"{_type(items) if isinstance(items, Mapping) else 'any'}[]"
    return str(kind)


def signature(name: str, schema: Mapping[str, Any]) -> str:
    """`name(arg: type, opt?: type = default)` from a tool's JSON Schema: required arguments first."""
    props = schema.get("properties") or {}
    required = list(schema.get("required") or [])
    parts = []
    for key in [*required, *(k for k in props if k not in required)]:
        sub = props.get(key) or {}
        part = f"{key}{'' if key in required else '?'}: {_type(sub)}"
        if "default" in sub:
            part += f" = {json.dumps(sub['default'], ensure_ascii=False)}"
        parts.append(part)
    return f"{name}({', '.join(parts)})"


def tools_section(tools: Iterable[Mapping[str, Any]]) -> str:
    """Every tool this agent has, with its exact signature (generated from the tool's schema, so it never goes
    stale); the full schemas also go in the request's tools field."""
    lines = ["## Your tools (exact signatures)"]
    any_tool = False
    for t in tools:
        any_tool = True
        note = "" if t.get("available", True) else " (NOT AVAILABLE: " + str(t.get("reason") or "off") + ")"
        sig = signature(str(t["name"]), t.get("input_schema") or {})
        lines.append(f"- `{sig}` [{t['tier']}]{note}: {str(t['description']).split('. ')[0].rstrip('.')}.")
    if not any_tool:
        lines.append("- none: answer from your brief.")
    lines.append("T0 reads; T1 acts and is logged; T2 waits for her yes before it runs. `?` marks an optional "
                 "argument.")
    return "\n".join(lines)


def contacts_section(contacts: Iterable[str], delegates: Iterable[str]) -> str:
    """Who this agent may message (comms.yaml) and delegate to (its can_spawn): the runtime refuses anyone else."""
    people = sorted(contacts)
    lines = ["## Who you may message",
             "- The founder: drop a report in her inbox (`comms.drop_report`) or ask her (`comms.ask_founder`).",
             f"- Agents (`comms.send_message`): {', '.join(people) if people else 'none; work only through your brief'}."]
    down = sorted(delegates)
    if down:
        lines.append(f"- You delegate (`task.spawn`) to: {', '.join(down)}.")
    lines.append("A message to anyone else is refused.")
    return "\n".join(lines)


def system_prompt(agent: AgentDef, tools: Iterable[Mapping[str, Any]], contacts: Iterable[str] | None = None) -> str:
    """laws, role, contacts, tools, examples: the cached prefix of every request this agent makes."""
    role, examples = split_role(agent.prompt)
    parts = [f"# Agent: {agent.name}", laws_text(), role]
    if contacts is not None:
        parts.append(contacts_section(contacts, agent.can_spawn))
    parts.append(tools_section(tools))
    if examples:
        parts.append(examples)
    return "\n\n".join(parts)


def brief_message(brief: Mapping[str, Any]) -> dict[str, Any]:
    """The task's brief: the first user message, stable for the task's life. The brief's own fields are the
    instruction; `context` and `feedback` (results of other agents, which carry text from outside) follow it,
    each in its own fence, as data: `<brief>{...}</brief>` then `<context>` fence `</context>`."""
    own = {k: v for k, v in brief.items() if k not in FENCED_BRIEF_FIELDS}
    parts = [f"{BRIEF_TAG}\n{json.dumps(own, ensure_ascii=False, indent=1)}\n</brief>"]
    for key in FENCED_BRIEF_FIELDS:
        if key in brief and brief[key] is not None:
            body = json.dumps(brief[key], ensure_ascii=False, indent=1, default=str)
            parts.append(f"<{key}>\n{fence(body, f'brief:{key}')}\n</{key}>")
    return {"role": "user", "content": "\n".join(parts)}


def unfence(text: str) -> str:
    """The body of a fence built by `fence` (for scripted policies and tests); other text as it is."""
    if not text.startswith("<untrusted"):
        return text
    body = text.split("\n", 1)[1] if "\n" in text else ""
    body = body.rsplit("\n</untrusted>", 1)[0]
    return re.sub(r"&lt;(?=\s*/?\s*untrusted)", "<", body, flags=re.IGNORECASE)


def parse_fenced_json(content: str, tag: str) -> Any:
    """The JSON value inside `<tag>` fence `</tag>` of a brief message we built, or None."""
    open_tag, close_tag = f"<{tag}>\n", f"\n</{tag}>"
    i = content.find(open_tag)
    j = content.rfind(close_tag)
    if i < 0 or j < i:
        return None
    try:
        return json.loads(unfence(content[i + len(open_tag):j]))
    except ValueError:
        return None


def turn_message(state: Mapping[str, Any], board_refs: list[dict[str, Any]],
                 observations: list[dict[str, Any]]) -> dict[str, Any]:
    """The per-turn block: where the task stands, what the run's blackboard holds, the latest device views."""
    parts = [f"{STATE_TAG}\n{json.dumps(dict(state), ensure_ascii=False)}\n</state>"]
    if board_refs:
        parts.append("<blackboard>\n" + "\n".join(
            f"- {r['ref']}: {r.get('note', '')}".rstrip(": ") for r in board_refs) + "\n</blackboard>")
    for obs in observations:
        parts.append("<observation>\n" + fence(obs["text"], obs["source"]) + "\n</observation>")
    return {"role": "user", "content": "\n".join(parts)}


def parse_tagged_json(content: str, tag: str) -> dict[str, Any] | None:
    """The JSON object inside `<tag>...</tag>` of a message we built (for scripted policies and tests)."""
    open_tag, close_tag = f"<{tag}>", f"</{tag}>"
    i, j = content.find(open_tag), content.find(close_tag)
    if i < 0 or j < 0:
        return None
    try:
        value = json.loads(content[i + len(open_tag):j])
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def tool_result_content(name: str, group: str, body: Mapping[str, Any]) -> str:
    """A tool result as the model sees it: JSON, fenced when the tool brings outside text in."""
    text = json.dumps(dict(body), ensure_ascii=False, default=str)
    return fence(text, f"tool:{name}") if group in UNTRUSTED_GROUPS else text


def goal_board_text(goal: Mapping[str, Any] | None) -> str:
    """The goal board as a block for a compacted or handed-off transcript, so the goal survives either."""
    if not goal:
        return ""
    met = set(goal.get("met") or [])
    lines = [f"Goal: {goal.get('text', '')}", "Done when:"]
    lines += [f"- [{'x' if c in met else ' '}] {c}" for c in goal.get("done_criteria") or []]
    if goal.get("step"):
        lines.append(f"Last step: {goal['step']}")
    return "<goal_board>\n" + "\n".join(lines) + "\n</goal_board>\n"

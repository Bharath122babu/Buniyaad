"""Tool definitions, validation and tier enforcement (contract: "Tiers of tools").

Invariants:
- Every call is validated with `sovereign.harness.validate` against the
  tool's input schema before its handler runs.
- A T2 tool's handler runs only through `execute(..., approved=True)`, which
  only the approval decision path passes. Anything else raises TierError.
- A tool is enabled only if its feature flag is on; disabled tools are never
  offered to a model, listed on MCP, or executed.
- `needs_db` handlers run under the store guard, which is a real lock only
  when every thread shares one in-memory SQLite connection.
"""
from __future__ import annotations

import contextlib
import json
import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Literal, Protocol

from sovereign.harness import validate
from sovereign.runtime import RuntimeFault, ToolFault

from ..config import AgentConfig

if TYPE_CHECKING:
    from sovereign.workspace import Workspace

    from ...service import Services
    from ..store import AgentStore

Tier = Literal["T0", "T1", "T2"]
ApprovalKind = Literal["send_message", "apply_patch", "run_command", "handoff", "question", "confirm_entry",
                       "web_request"]


class ToolError(Exception):
    """The tool ran and failed; the message goes back to the model."""


class ToolRefused(Exception):
    """The call was not allowed to run (unknown tool, wrong agent, bad arguments, cap)."""


class TierError(ToolRefused):
    """A T2 tool was asked to run without an approval."""


@dataclass(frozen=True)
class ApprovalSpec:
    kind: ApprovalKind
    title: str
    detail: str                      # human-readable exact item (the draft, the command, the ops)
    payload: dict[str, Any]
    action: dict[str, Any]           # what the decision path runs; see orchestrator.decide


@dataclass
class ToolResult:
    data: dict[str, Any]
    approval: ApprovalSpec | None = None


class Runtime(Protocol):
    """What tools may ask of the orchestrator."""

    def delegate(self, ctx: "ToolContext", agent: str, instruction: str, tools: list[str] | None,
                 max_tool_calls: int | None, inputs: dict[str, Any]) -> dict[str, Any]: ...

    def read_fetched(self, ctx: "ToolContext", question: str, url: str, text: str) -> dict[str, Any]: ...

    def evidence(self, goal_id: str, step_key: str) -> dict[str, Any]: ...

    def submit_plan(self, goal_id: str, plan: dict[str, Any]) -> list[str]: ...


@dataclass
class ToolContext:
    svc: "Services"
    config: AgentConfig
    store: "AgentStore"
    business_id: str
    founder_id: str
    goal_id: str | None = None
    step_id: str | None = None
    agent: str = "mcp"
    goal_text: str = ""
    depth: int = 0
    cancel: threading.Event = field(default_factory=threading.Event)
    runtime: Runtime | None = None
    workspace: "Workspace | None" = None
    extra: dict[str, Any] = field(default_factory=dict)


Handler = Callable[[ToolContext, dict[str, Any]], ToolResult]


@dataclass(frozen=True)
class ToolDef:
    name: str
    group: str
    tier: Tier
    description: str
    input_schema: dict[str, Any]
    handler: Handler
    agents: tuple[str, ...]
    feature: str | None = None           # "workspace" or "web_search"; None means always on
    needs_db: bool = True                 # run under the store guard (a lock only for a shared connection)
    creates_approval: bool = False        # may return an ApprovalSpec (never offered to delegated children)
    mcp: bool = True                      # exposed on the MCP server
    tier_for: Callable[[ToolContext, dict[str, Any]], Tier] | None = None
    approval_for: Callable[[ToolContext, dict[str, Any]], ApprovalSpec] | None = None
    on_reject: Callable[[ToolContext, dict[str, Any]], None] | None = None

    def enabled(self, config: AgentConfig) -> bool:
        if self.feature == "workspace":
            return config.workspace_enabled
        if self.feature == "web_search":
            return config.web_search_enabled
        return True

    def effective_tier(self, ctx: ToolContext, args: dict[str, Any]) -> Tier:
        """The tier of this call; may depend on the arguments and on what the goal did so far."""
        return self.tier_for(ctx, args) if self.tier_for else self.tier

    def describe(self, config: AgentConfig) -> dict[str, Any]:
        return {"name": self.name, "group": self.group, "tier": self.tier, "description": self.description,
                "agents": list(self.agents), "input_schema": self.input_schema, "enabled": self.enabled(config)}


def obj(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    """A closed JSON Schema object."""
    return {"type": "object", "properties": properties, "required": required or [], "additionalProperties": False}


class Registry:
    def __init__(self, tools: list[ToolDef]):
        names = [t.name for t in tools]
        if len(names) != len(set(names)):
            raise ValueError("duplicate tool names")
        self._tools = {t.name: t for t in tools}

    def all(self) -> list[ToolDef]:
        return list(self._tools.values())

    def get(self, name: str) -> ToolDef:
        if name not in self._tools:
            raise ToolRefused(f"unknown tool {name!r}")
        return self._tools[name]

    def enabled(self, config: AgentConfig) -> list[ToolDef]:
        return [t for t in self._tools.values() if t.enabled(config)]

    def check(self, name: str, args: dict[str, Any] | None, allowed: set[str], config: AgentConfig) -> ToolDef:
        """Refuse unless the tool exists, is enabled, is allowed here and the arguments validate."""
        tool = self.get(name)
        if not tool.enabled(config):
            raise ToolRefused(f"{name} is turned off in this build")
        if name not in allowed:
            raise ToolRefused(f"{name} is not one of this step's tools")
        if args is None:
            raise ToolRefused("arguments must be a JSON object")
        try:
            json.dumps(args, allow_nan=False)
            validate(tool.input_schema, args)
        except (TypeError, ValueError, ToolFault) as exc:
            raise ToolRefused(f"arguments for {name} are invalid: {exc}") from None
        return tool

    def approval(self, ctx: ToolContext, tool: ToolDef, args: dict[str, Any]) -> ApprovalSpec:
        """The approval a T2 call needs. The action re-runs this exact tool with these exact arguments."""
        if tool.approval_for is None:
            raise TierError(f"{tool.name} has no approval description")
        spec = tool.approval_for(ctx, args)
        return ApprovalSpec(spec.kind, spec.title, spec.detail, spec.payload,
                            {"type": "tool", "tool": tool.name, "arguments": args})

    def execute(self, ctx: ToolContext, tool: ToolDef, args: dict[str, Any], *, approved: bool = False) -> ToolResult:
        """Run the handler. T2 runs only when `approved`; runtime faults become ToolError."""
        if tool.effective_tier(ctx, args) == "T2" and not approved:
            raise TierError(f"{tool.name} needs the founder's approval first")
        guard = ctx.store.guard() if tool.needs_db else contextlib.nullcontext()
        try:
            with guard:
                result = tool.handler(ctx, args)
        except RuntimeFault as exc:   # ToolFault, Cancelled and friends from the vendored runtime
            raise ToolError(str(exc)) from None
        if not isinstance(result, ToolResult):
            raise TypeError(f"{tool.name} handler must return ToolResult")
        return result


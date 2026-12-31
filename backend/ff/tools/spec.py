"""The shared shape of a v5 tool: what every device and tool family exports.

A family module exposes ``specs(...) -> list[ToolSpec]``. The agent runtime (``ff.agentsys``) turns
these into registry entries: it validates arguments against ``input_schema`` before calling the
handler, enforces the tier, takes the leases named by ``resources``, and records the call in the
event log. Handlers therefore trust their arguments' shape, but must still enforce their own safety
rules (paths inside the workspace, refused controls, dry-run mode), because those depend on state
the schema cannot see.

Tiers: T0 reads; T1 reversible internal writes, logged; T2 seen by others, leaves the machine or runs
code: the runtime asks the founder first and calls the handler with ``ctx.approved=True``. There is no
T3: paying, signing, submitting forms, OTPs and identity numbers have no tool.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

Tier = Literal["T0", "T1", "T2"]


class ToolError(Exception):
    """A tool call that failed in a way the model can read and correct (bad path, refused control)."""


class NeedsApproval(Exception):
    """Raised by a handler that finds, at run time, that this particular call must be approved.

    The runtime turns it into a T2 approval showing ``title`` and ``detail``, and calls the handler
    again with ``ctx.approved=True`` once the founder says yes. ``kind`` overrides the approval kind the
    runtime would pick from the tool's group (e.g. ``terminal_command`` for Enter in a desktop terminal), and
    ``payload`` adds fields to the approval's payload (e.g. the exact ``command`` she approves).
    """

    def __init__(self, title: str, detail: str, *, kind: str | None = None,
                 payload: dict[str, Any] | None = None):
        super().__init__(title)
        self.title = title
        self.detail = detail
        self.kind = kind
        self.payload = dict(payload or {})


@dataclass(frozen=True)
class Hints:
    """MCP tool annotations (the MCP spec's defaults are the pessimistic ones)."""

    read_only: bool = False
    destructive: bool = True
    idempotent: bool = False
    open_world: bool = True


@dataclass
class ToolContext:
    run_id: str
    task_id: str
    agent: str
    approved: bool = False
    #: Fencing tokens of the leases the runtime took for this call, by resource id.
    fences: dict[str, int] = field(default_factory=dict)
    cancel: threading.Event = field(default_factory=threading.Event)
    #: Report progress or an observation into the run's event log: emit(kind, data).
    emit: Callable[[str, dict[str, Any]], None] = lambda kind, data: None
    #: Her words with the yes this call runs under (a `comms.ask_founder` answer), when she gave any.
    answer: str | None = None


@dataclass(frozen=True)
class ToolSpec:
    name: str
    group: str
    tier: Tier
    description: str
    input_schema: dict[str, Any]
    handler: Callable[[ToolContext, dict[str, Any]], dict[str, Any]]
    hints: Hints = Hints()
    #: Resource ids the runtime must lease before the call (e.g. "desktop:0", "browser:default").
    #: A callable gets the arguments and returns the ids (e.g. one file path).
    resources: tuple[str, ...] | Callable[[dict[str, Any]], tuple[str, ...]] = ()

    def resource_ids(self, args: dict[str, Any]) -> tuple[str, ...]:
        return self.resources(args) if callable(self.resources) else self.resources

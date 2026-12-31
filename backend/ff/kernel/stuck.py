"""Stuck detection for one task's agent loop: OpenHands' four rules plus OpenCode's doom loop.

Feed every step to `record()`: a `ToolStep` for each tool call and its observation, a `MessageStep` for an
agent turn that called no tool. The verdict looks only at the most recent steps (after the last `reset()`,
which the loop calls when a person answers, as OpenHands does after a user message). Rules, checked in this
order, with thresholds from the laws:

- `repeat` (stop): the same call with the same observation `stuck_repeat` times in a row (default 4);
- `repeat_error` (stop): the same call failing `stuck_error_repeat` times in a row (default 3);
- `doom_loop` (ask): the same call `stuck_doom_loop` times in a row whatever it returned (default 3); this is
  OpenCode's softer check, where the founder is asked whether to let the agent go on;
- `monologue` (stop): `stuck_monologue` agent messages in a row with no tool call and no progress (3);
- `ping_pong` (stop): the last `stuck_pingpong_steps` steps alternate between two different
  call-and-observation pairs A, B, A, B, ... (default 6 steps, as in OpenHands).

Calls and observations are compared by canonical JSON (sorted keys), so argument order does not matter.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any

from ._db import canonical
from .laws import Laws


@dataclass(frozen=True)
class ToolStep:
    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    observation: Any = None
    error: bool = False

    @property
    def action_key(self) -> str:
        return canonical([self.tool, self.args])

    @property
    def pair_key(self) -> str:
        return canonical([self.tool, self.args, self.observation, self.error])


@dataclass(frozen=True)
class MessageStep:
    text: str
    #: True when the turn moved the task forward without a tool (e.g. a plan item marked done by code).
    progress: bool = False


@dataclass(frozen=True)
class Verdict:
    stuck: bool
    rule: str | None = None
    detail: str = ""
    #: "stop" ends the task's loop; "ask" pauses it for the founder's word (doom loop). None when not stuck.
    severity: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"stuck": self.stuck, "rule": self.rule, "detail": self.detail, "severity": self.severity}


NOT_STUCK = Verdict(False)


class StuckDetector:
    """Per-task, in-memory. Invariant: `check()` depends only on the steps since the last reset."""

    def __init__(self, laws: Laws | None = None):
        self.laws = laws or Laws()
        n = max(self.laws.stuck_repeat, self.laws.stuck_error_repeat, self.laws.stuck_monologue,
                self.laws.stuck_pingpong_steps, self.laws.stuck_doom_loop)
        self._steps: deque[ToolStep | MessageStep] = deque(maxlen=n)

    def record(self, step: ToolStep | MessageStep) -> Verdict:
        """Add one step and return the verdict on the history including it."""
        if not isinstance(step, (ToolStep, MessageStep)):
            raise TypeError("record() takes a ToolStep or a MessageStep")
        self._steps.append(step)
        return self.check()

    def reset(self) -> None:
        """Forget the history (call after a person's answer: what came before no longer counts)."""
        self._steps.clear()

    def snapshot(self) -> list[dict[str, Any]]:
        """The recent history as JSON-safe dicts, so a task that parks can drop this detector and get the same
        verdicts after it resumes (`restore`)."""
        out: list[dict[str, Any]] = []
        for st in self._steps:
            if isinstance(st, ToolStep):
                out.append({"t": "tool", "tool": st.tool, "args": st.args, "observation": st.observation,
                            "error": st.error})
            else:
                out.append({"t": "message", "text": st.text[:2000], "progress": st.progress})
        return out

    def restore(self, steps: list[dict[str, Any]]) -> None:
        """Replace the history with a `snapshot()`; malformed entries are skipped."""
        self._steps.clear()
        for d in steps or []:
            if not isinstance(d, dict):
                continue
            if d.get("t") == "tool":
                self._steps.append(ToolStep(str(d.get("tool")), dict(d.get("args") or {}), d.get("observation"),
                                            bool(d.get("error"))))
            elif d.get("t") == "message":
                self._steps.append(MessageStep(str(d.get("text") or ""), bool(d.get("progress"))))

    def check(self) -> Verdict:
        """The first rule that matches the recent history, or NOT_STUCK."""
        L = self.laws
        tools = self._tail_tools(max(L.stuck_repeat, L.stuck_error_repeat, L.stuck_doom_loop,
                                     L.stuck_pingpong_steps))

        last = tools[-L.stuck_repeat:]
        if len(last) == L.stuck_repeat and len({s.pair_key for s in last}) == 1:
            return Verdict(True, "repeat", f"{last[0].tool} returned the same observation "
                                           f"{L.stuck_repeat} times in a row", "stop")
        last = tools[-L.stuck_error_repeat:]
        if (len(last) == L.stuck_error_repeat and all(s.error for s in last)
                and len({s.action_key for s in last}) == 1):
            return Verdict(True, "repeat_error", f"{last[0].tool} failed {L.stuck_error_repeat} times in a row "
                                                 f"with the same arguments", "stop")
        last = tools[-L.stuck_doom_loop:]
        if len(last) == L.stuck_doom_loop and len({s.action_key for s in last}) == 1:
            return Verdict(True, "doom_loop", f"{last[0].tool} was called {L.stuck_doom_loop} times in a row "
                                              f"with identical arguments", "ask")

        recent = [s for s in list(self._steps)[-L.stuck_monologue:] if isinstance(s, MessageStep)]
        if len(recent) == L.stuck_monologue and not any(s.progress for s in recent):
            return Verdict(True, "monologue", f"{L.stuck_monologue} agent messages in a row with no tool call "
                                              f"and no progress", "stop")

        last = tools[-L.stuck_pingpong_steps:]
        if len(last) == L.stuck_pingpong_steps:
            a, b = last[0].pair_key, last[1].pair_key
            if a != b and all(s.pair_key == (a if i % 2 == 0 else b) for i, s in enumerate(last)):
                return Verdict(True, "ping_pong", f"alternating between {last[0].tool} and {last[1].tool} for "
                                                  f"{L.stuck_pingpong_steps} steps", "stop")
        return NOT_STUCK

    def _tail_tools(self, n: int) -> list[ToolStep]:
        """The longest run of tool steps at the end of the history (at most `n`); a message breaks it."""
        out: list[ToolStep] = []
        for s in reversed(self._steps):
            if not isinstance(s, ToolStep) or len(out) == n:
                break
            out.append(s)
        out.reverse()
        return out

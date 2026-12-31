"""The per-step tool loop.

Invariants:
- Messages are built in cached-prefix order: the profile's system prompt
  (shared rules, role, output contract, example), then the step's context
  block (<step>, <state>, <memory>, <data>, <fetched>, <feedback>), then
  the transcript. The same tools are passed, in a stable order, on every
  turn of a run (a call past the cap is refused, not hidden), so the prompt
  prefix stays cacheable.
- Tool results older than the last KEEP_FULL_RESULTS that are longer than
  STUB_OVER characters are sent as a short stub (providers that set
  `stub_old_results = False`, like the scripted one, get them in full).
- Ledger first: a tool_started event is committed before a handler runs,
  and every started tool gets exactly one tool_finished.
- A step never exceeds its tool-call cap or token budget, and stops when
  the business's daily token budget is used up. The step budget counts what
  is new each turn: prompt tokens minus the provider's cached tokens, or
  minus the previous turn's prompt when the provider reports none.
- Approvals: when a call needs her approval, the rest of that turn's calls
  are answered "not run" without running, and the approval is created in the
  same transaction that saves the transcript and puts the step to waiting.
  Nothing writes the step after that, so a decision that comes at once is
  never lost.
- Finish guard: a final output is accepted only if it validates against the
  profile's output schema and the step's code checks pass.
"""
from __future__ import annotations

import json
import logging
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Literal

from sovereign.harness import validate
from sovereign.runtime import ToolFault

from .config import AgentConfig
from .profiles import Profile
from .providers import ChatProvider, ProviderError, ToolCall, first_json_object
from .store import AgentStore
from .tools.registry import ApprovalSpec, Registry, ToolContext, ToolError, ToolRefused

if TYPE_CHECKING:
    from sovereign.workspace import Workspace

    from ..service import Services
    from .tools.registry import Runtime

log = logging.getLogger("ff.agentsys")
TOOL_MESSAGE_LIMIT = 8000
EVENT_RESULT_LIMIT = 20000
EXTRA_TURNS = 4          # model turns allowed beyond the tool-call cap (finishing, fixing a refused finish)
FINISH_RETRIES = 2
KEEP_FULL_RESULTS = 3
STUB_OVER = 1200
NOT_RUN = "not run: this step is waiting for her approval of an earlier call in this turn; call it again after"


@dataclass
class StepRun:
    """Everything one run of one agent needs. `persist` runs save their transcript to the step row."""
    goal_id: str
    business_id: str
    founder_id: str
    key: str
    profile: Profile
    tools: list[str]
    context: str
    goal_text: str
    max_tool_calls: int
    token_budget: int
    transcript: list[dict[str, Any]] = field(default_factory=list)
    tool_count: int = 0
    tokens: int = 0
    depth: int = 0
    persist: bool = True
    guard: Callable[[dict[str, Any]], list[str]] | None = None
    lang: str = "hi"


@dataclass
class Outcome:
    status: Literal["finished", "waiting", "failed", "cancelled"]
    output: dict[str, Any] | None = None
    approval_id: str | None = None
    error: str | None = None


def block(tag: str, value: Any) -> str:
    """One tagged block. A JSON body escapes "</" (as "<\\/", still the same JSON), so text inside it, like a
    test's output, can never close the block early."""
    body = value if isinstance(value, str) else \
        json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return f"<{tag}>{body}</{tag}>"


def context_message(step: dict[str, Any], state: dict[str, Any] | None = None, memory: list[dict[str, str]] | None = None,
                    data: dict[str, Any] | None = None, fetched: str | None = None, feedback: str | None = None,
                    evidence: dict[str, Any] | None = None) -> str:
    """The step's user message, in fixed tag order; empty blocks are left out to keep prompts small.
    `evidence` is what code recorded for the step to judge (the test runs she approved), never a model's claim."""
    parts = [block("step", step)]
    for tag, value in (("state", state), ("memory", memory), ("data", data), ("evidence", evidence),
                       ("fetched", fetched), ("feedback", feedback)):
        if value:
            parts.append(block(tag, value))
    return "\n".join(parts)


def tool_message(call: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    text = json.dumps(body, ensure_ascii=False, default=str)
    if len(text) > TOOL_MESSAGE_LIMIT:
        text = json.dumps({"ok": body.get("ok", True), "truncated": True, "preview": text[:TOOL_MESSAGE_LIMIT - 200]},
                          ensure_ascii=False)
    return {"role": "tool", "tool_call_id": call["id"], "name": call["name"], "content": text}


def stub_old_results(transcript: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The transcript to send: tool results before the last KEEP_FULL_RESULTS, if long, become a stub."""
    tool_at = [i for i, m in enumerate(transcript) if m.get("role") == "tool"]
    old = {i for i in tool_at[:-KEEP_FULL_RESULTS] if len(transcript[i].get("content") or "") > STUB_OVER}
    if not old:
        return transcript
    out = []
    for i, m in enumerate(transcript):
        if i in old:
            try:
                ok = bool(json.loads(m["content"]).get("ok", True))
            except (ValueError, AttributeError):
                ok = True
            m = {**m, "content": json.dumps({"ok": ok, "stubbed": True, "note": "An older result, shortened to save "
                                             "space; call the tool again if you need it."})}
        out.append(m)
    return out


def clip(value: Any) -> Any:
    text = json.dumps(value, ensure_ascii=False, default=str)
    return value if len(text) <= EVENT_RESULT_LIMIT else {"truncated": True, "preview": text[:EVENT_RESULT_LIMIT]}


class Engine:
    def __init__(self, svc: "Services", config: AgentConfig, store: AgentStore, registry: Registry,
                 provider: ChatProvider, runtime: "Runtime", workspace: "Workspace | None"):
        self.svc, self.config, self.store, self.registry = svc, config, store, registry
        self.provider, self.runtime, self.workspace = provider, runtime, workspace

    # ---- the loop -----------------------------------------------------------------

    def run(self, run: StepRun, cancel: threading.Event) -> Outcome:
        system = {"role": "system", "content": run.profile.system_prompt()}
        user = {"role": "user", "content": run.context}
        schemas = self._schemas(run.tools)
        stub = getattr(self.provider, "stub_old_results", True)
        turns = finish_refusals = 0
        last_prompt = 0
        while True:
            if cancel.is_set():
                return Outcome("cancelled", error="cancelled")
            if self._over_daily_budget(run):
                return Outcome("failed", error="the daily token budget for this business is used up")
            if turns >= run.max_tool_calls + EXTRA_TURNS:
                return Outcome("failed", error="the agent did not finish within its turns")
            transcript = stub_old_results(run.transcript) if stub else run.transcript
            try:
                result = self.provider.complete(messages=[system, user, *transcript], tools=schemas,
                                                tier=run.profile.tier, max_tokens=run.profile.max_output_tokens,
                                                agent=run.profile.name)
            except ProviderError as exc:
                self._event(run, "model_called", {"ok": False, "error": str(exc)})
                return Outcome("failed", error=f"model call failed: {exc}")
            turns += 1
            reported = getattr(result, "cached_tokens", None)
            cached = reported if reported is not None else last_prompt
            new_in = max(0, result.tokens_in - min(cached, result.tokens_in))
            last_prompt = result.tokens_in
            self._usage(run, result.tokens_in, result.tokens_out, len(result.tool_calls), new_in)
            if run.tokens > run.token_budget:
                return Outcome("failed", error="the step used up its token budget")
            if result.tool_calls:
                outcome = self._tool_turn(run, result.content, result.tool_calls, cancel)
                if outcome is not None:
                    return outcome
                continue
            output, problems = self._finish(run, result.content)
            if not problems:
                return Outcome("finished", output=output)
            finish_refusals += 1
            self._event(run, "verification", {"stage": "finish_guard", "passed": False, "problems": problems[:8]})
            if finish_refusals > FINISH_RETRIES:
                return Outcome("failed", error="output refused: " + "; ".join(problems[:3]))
            run.transcript += [{"role": "assistant", "content": result.content or ""},
                               {"role": "user", "content": block("feedback", "Your output was not accepted: "
                                                                 + "; ".join(problems[:8]) + ". Fix it and finish again.")}]
            self._save(run)

    def _tool_turn(self, run: StepRun, content: str | None, calls: list[ToolCall],
                   cancel: threading.Event) -> Outcome | None:
        """Run one assistant turn's tool calls. Returns an Outcome only when the step must wait or stop."""
        wire = [{"id": f"call_{secrets.token_hex(6)}", "name": c.name, "arguments": c.arguments} for c in calls]
        run.transcript.append({"role": "assistant", "content": content, "tool_calls": [
            {"id": w["id"], "name": w["name"], "arguments": w["arguments"] if w["arguments"] is not None else {}}
            for w in wire]})
        for i, call in enumerate(wire):
            if cancel.is_set():
                break
            message, needs = self._call(run, call, cancel)
            if needs is not None:
                rest = wire[i + 1:]
                run.transcript += [tool_message(r, {"ok": False, "error": NOT_RUN}) for r in rest]
                approval_id = self.request_approval(run, needs[0], call, partial=needs[1])
                for r in rest:
                    self._event(run, "tool_refused", {"call_id": r["id"], "tool": r["name"], "reason": NOT_RUN})
                return Outcome("waiting", approval_id=approval_id)
            run.transcript.append(message)
        self._save(run)
        if cancel.is_set():
            return Outcome("cancelled", error="cancelled")
        return None

    def _call(self, run: StepRun, call: dict[str, Any],
              cancel: threading.Event) -> tuple[dict[str, Any] | None, tuple[ApprovalSpec, dict[str, Any]] | None]:
        """(tool message, None) after a call ran or was refused; (None, (spec, partial)) when it needs her approval."""
        name, args = call["name"], call["arguments"]
        ctx = self.context(run, cancel)
        try:
            if run.tool_count >= run.max_tool_calls:
                raise ToolRefused("this step's tool-call limit is reached; finish now")
            tool = self.registry.check(name, args, set(run.tools), self.config)
            tier = tool.effective_tier(ctx, args)
        except ToolRefused as exc:
            self._event(run, "tool_refused", {"call_id": call["id"], "tool": name, "reason": str(exc)})
            return tool_message(call, {"ok": False, "error": str(exc)}), None
        run.tool_count += 1
        if tier == "T2":
            try:
                spec = self.registry.approval(ctx, tool, args)
            except (ToolError, ToolRefused, ToolFault) as exc:
                self._event(run, "tool_refused", {"call_id": call["id"], "tool": name, "reason": str(exc)})
                return tool_message(call, {"ok": False, "error": str(exc)}), None
            return None, (spec, {})
        self._event(run, "tool_started", {"call_id": call["id"], "tool": name, "tier": tier, "arguments": clip(args)},
                    tool_call=True)
        started = time.monotonic()
        try:
            result = self.registry.execute(ctx, tool, args)
        except (ToolError, ToolRefused) as exc:
            self._finished(run, call, False, error=str(exc), ms=_ms(started))
            return tool_message(call, {"ok": False, "error": str(exc)}), None
        except Exception as exc:  # a bug in a handler must not kill the goal silently
            log.exception("tool %s failed", name)
            self._finished(run, call, False, error=f"internal error ({type(exc).__name__})", ms=_ms(started))
            return tool_message(call, {"ok": False, "error": f"internal error ({type(exc).__name__})"}), None
        self._finished(run, call, True, result=result.data, ms=_ms(started))
        if result.approval is not None:
            return None, (result.approval, result.data)
        return tool_message(call, {"ok": True, "result": result.data}), None

    def _finish(self, run: StepRun, content: str | None) -> tuple[dict[str, Any] | None, list[str]]:
        output = first_json_object(content or "")
        if output is None:
            return None, ["reply with one JSON object"]
        try:
            validate(run.profile.output_schema, output)
        except ToolFault as exc:
            return None, [str(exc)]
        return output, run.guard(output) if run.guard else []

    # ---- helpers --------------------------------------------------------------------

    def context(self, run: StepRun, cancel: threading.Event) -> ToolContext:
        return ToolContext(svc=self.svc, config=self.config, store=self.store, business_id=run.business_id,
                           founder_id=run.founder_id, goal_id=run.goal_id, step_id=run.key, agent=run.profile.name,
                           goal_text=run.goal_text, depth=run.depth, cancel=cancel, runtime=self.runtime,
                           workspace=self.workspace, extra={"lang": run.lang, "run": run})

    def request_approval(self, run: StepRun, spec: ApprovalSpec, call: dict[str, Any], partial: dict[str, Any]) -> str:
        """Create the approval; for a persisted step, in the same transaction that saves the transcript and
        puts the step to waiting. The caller writes nothing to the step after this."""
        approval = dict(business_id=run.business_id, founder_id=run.founder_id, step_id=run.key,
                        agent=run.profile.name, kind=spec.kind, title=spec.title, detail=spec.detail,
                        payload=spec.payload, action=spec.action, call_id=call["id"])
        if run.persist:
            approval_id = self.store.create_waiting_approval(
                goal_id=run.goal_id, step_key=run.key, step_fields={
                    "transcript": run.transcript, "tool_count": run.tool_count, "tokens": run.tokens,
                    "pending_call": {"call": call, "partial": partial}}, **approval)
        else:
            approval_id = self.store.create_approval(goal_id=run.goal_id, **approval)
        self._event(run, "approval_requested", {"approval_id": approval_id, "kind": spec.kind, "title": spec.title,
                                                "call_id": call["id"], "tool": call["name"]})
        return approval_id

    def _schemas(self, names: list[str]) -> list[dict[str, Any]]:
        out = []
        for name in names:
            t = self.registry.get(name)
            out.append({"name": t.name, "description": t.description, "input_schema": t.input_schema})
        return out

    def _over_daily_budget(self, run: StepRun) -> bool:
        used = self.store.used_today([run.business_id])
        if used < self.config.daily_tokens:
            return False
        self._event(run, "budget_stop", {"used_today": used, "daily_limit": self.config.daily_tokens})
        return True

    def _usage(self, run: StepRun, tokens_in: int, tokens_out: int, calls: int, new_in: int) -> None:
        """Usage rows and the daily budget count every token sent; the step budget counts new ones."""
        model = self.config.models.get(run.profile.tier) or self.provider.name
        self.store.record_usage(run.business_id, run.goal_id, run.key, run.profile.name, model, tokens_in, tokens_out)
        run.tokens += new_in + tokens_out
        self._event(run, "model_called", {"ok": True, "model": model, "tier": run.profile.tier,
                                          "tokens_in": tokens_in, "tokens_new": new_in, "tokens_out": tokens_out,
                                          "tool_calls": calls})
        self._save(run)

    def _finished(self, run: StepRun, call: dict[str, Any], ok: bool, *, result: Any = None, error: str | None = None,
                  ms: int = 0) -> None:
        data = {"call_id": call["id"], "tool": call["name"], "ok": ok, "ms": ms}
        data.update({"result": clip(result)} if ok else {"error": error})
        self._event(run, "tool_finished", data)

    def _event(self, run: StepRun, kind: str, data: dict[str, Any], tool_call: bool = False) -> None:
        self.store.append_event(run.goal_id, kind, run.key, run.profile.name, data, tool_call=tool_call)

    def _save(self, run: StepRun) -> None:
        if run.persist:
            self.store.update_step(run.goal_id, run.key, transcript=run.transcript, tool_count=run.tool_count,
                                   tokens=run.tokens)


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)

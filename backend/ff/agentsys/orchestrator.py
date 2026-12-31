"""Goal lifecycle: route, plan, check, execute, verify, repair, approve, compose.

Invariants:
- One driver thread per goal at a time (`_kick`); POST /goals returns at once.
- Steps run in dependency order, independent ones in parallel (at most
  MAX_PARALLEL per goal). A step is done only after its code checks and the
  Verifier passed; a failed verification is repaired at most MAX_REPAIRS
  times, then escalated to the founder once, then the step fails.
- An approval is decided exactly once. Its action runs in code (the T2 tool,
  the patch, the ledger confirmation) and its result is appended to the
  waiting step's transcript before the step resumes.
- The step waits from the moment its approval exists (one transaction, see
  Engine.request_approval), so a decision never finds it still running.
- Any exception while carrying out a decision becomes a failed result that
  the step sees; the goal never stays waiting on a decision that broke.
- After a restart, goals that were planning or running are failed with a clear
  error and any tool call without a finish is recorded as unknown; a waiting
  goal whose decision was claimed but never finished gets an "unknown"
  result and goes on. Nothing is replayed.
- A waiting goal whose decision has a result but whose step never resumed
  (a crash in between) resumes on restart; one with nothing left to wait on
  runs again. A waiting goal is never left with no way forward.
- One process drives goals per database (runlock.DriverLock); a second one
  refuses to start, because its reconcile would fail the first one's goals.
  Shutdown cancels every driver and releases the lock only once every goal
  and step thread has stopped (within SHUTDOWN_WAIT); otherwise the lock is
  held until the process exits.
- The Code reviewer runs no tests: it judges the diff and the test runs she
  approved for the Coder, which code takes from the event ledger.
- Her own text (goal, answers) never holds an identity or bank number.
- Code work (code_task, project_review, the workspace agents and tools) is
  only for operators (FF_AGENT_OPERATORS) and only with a workspace.
- A cancelled goal has no error; its status says it was cancelled.
"""
from __future__ import annotations

import logging
import threading
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import Any, Callable

from sovereign.workspace import Workspace

from .. import db
from ..jobs import build_inline
from ..ledger import Ledger, today_local
from ..service import Services
from ..state import pointer
from ..state.invariants import find_pii
from ..store import Forbidden, StoreError
from . import plans
from .checks import code_checks, fill_answer, split_criteria, work_checks
from .config import AgentConfig
from .engine import Engine, Outcome, StepRun, clip, context_message, tool_message
from .profiles import PROFILES, WORK_AGENTS, Profile
from .providers import ChatProvider, load_provider
from .runlock import DriverLock
from .store import GOAL_ACTIVE, GOAL_FINAL, AgentStore, ApprovalRow, StepRow, approval_json
from .tools import Registry, ToolContext, ToolError, ToolRefused, default_registry

log = logging.getLogger("ff.agentsys")
MAX_PARALLEL = 3
MAX_REPAIRS = 2
DECISIONS = {"question": {"approve": "approved", "done": "done", "reject": "rejected"},
             "handoff": {"done": "done", "approve": "done", "reject": "rejected"}}
DEFAULT_DECISIONS = {"approve": "approved", "reject": "rejected"}
RESTART_ERROR = "The server restarted while this goal was running. Nothing was replayed; please ask again."
DECISION_LOST = ("The server restarted while this decision was being carried out, so whether it ran is unknown. "
                 "It was not replayed; check the result before asking again.")
PII_MESSAGE = "Please don't type Aadhaar, PAN or bank numbers here; I never need them."
CODE_FAMILIES = ("code_task", "project_review")
TEST_RUN_READERS = ("Code reviewer",)   # agents that judge the test runs she approved for the steps they follow
SHUTDOWN_WAIT = 10.0                     # seconds to wait for goal and step threads before giving up the lock
DECIDED = ("approved", "rejected", "done")


class IdentityNumberRefused(StoreError):
    code, status = "input.identity_number", 400


class Orchestrator:
    def __init__(self, svc: Services, config: AgentConfig, provider: ChatProvider | None = None,
                 registry: Registry | None = None, goal_workers: int = 4, reconcile_on_start: bool = True):
        self.svc, self.config = svc, config
        self.store = AgentStore(svc.sessions)
        self.registry = registry or default_registry()
        self.provider = provider or load_provider(config)
        self.workspace = Workspace(config.workspace) if config.workspace else None
        self.engine = Engine(svc, config, self.store, self.registry, self.provider, self, self.workspace)
        self._goals = ThreadPoolExecutor(goal_workers, thread_name_prefix="ff-goal")
        self._steps = ThreadPoolExecutor(MAX_PARALLEL * 2, thread_name_prefix="ff-step")
        self._lock = threading.Lock()
        self._driving: set[str] = set()
        self._again: set[str] = set()
        self._cancels: dict[str, threading.Event] = {}
        self._transitions = threading.RLock()   # goal and step status changes that read, then write
        self._stopping = threading.Event()      # set by shutdown: no new drivers, stopped goals fail, not cancel
        self._driver_lock: DriverLock | None = None
        #: Set by the v5 runtime (ff.runtime): carries out a decision on an approval that a v5 run asked for and
        #: returns its result; v4 never applies those itself.
        self.run_decider: Callable[[ApprovalRow, str], dict[str, Any]] | None = None
        #: Called with a goal id when its driver stops (the goal is done, failed, cancelled or waits for her), and
        #: when it reaches a final status. The v5 runtime resumes a task parked on that goal; a listener must be
        #: quick and must not raise.
        self.goal_listeners: list[Callable[[str], None]] = []
        self.drives = reconcile_on_start   # this process drives goals (and v5 runs) on this database
        if reconcile_on_start:   # off for the stdio MCP server, which must not touch the app's running goals
            self._driver_lock = DriverLock(str(svc.sessions.kw["bind"].url))
            self.reconcile()

    def shutdown(self, timeout: float = SHUTDOWN_WAIT) -> bool:
        """Stop driving: set every goal's cancel event, wait up to `timeout` seconds for the goal and step threads,
        then give up the driver lock. A goal stopped this way fails with RESTART_ERROR (she did not cancel it).
        If a thread still runs, the lock is kept (the process exit frees it), so a new process cannot reconcile,
        and fail, goals an old thread still drives. True when every thread stopped."""
        self._stopping.set()
        with self._lock:
            for event in self._cancels.values():
                event.set()

        def drain() -> None:
            self._goals.shutdown(wait=True, cancel_futures=True)
            self._steps.shutdown(wait=True, cancel_futures=True)
        waiter = threading.Thread(target=drain, name="ff-agents-shutdown", daemon=True)
        waiter.start()
        waiter.join(timeout)
        stopped = not waiter.is_alive()
        if not stopped:
            log.warning("agent threads still run after %.0f s; the driver lock is kept until this process exits",
                        timeout)
        elif self._driver_lock is not None:
            self._driver_lock.release()
            self._driver_lock = None
        return stopped

    # ---- public API -----------------------------------------------------------------

    def status(self, founder_id: str, business_id: str | None) -> dict[str, Any]:
        """features.workspace is true only when a workspace is set and this founder is an operator."""
        if business_id:
            with self.store.shared_guard():
                self.svc.store.authorize(founder_id, business_id)
        bids = [business_id] if business_id else self._businesses(founder_id)
        return {"provider": {"kind": self.config.provider, "models": dict(self.config.models),
                             "tool_mode": self.config.tool_mode, "allowed_hosts": list(self.config.allowed_hosts)},
                "features": {"web_search": self.config.web_search_enabled,
                             "workspace": self.config.code_allowed(founder_id)},
                "budget": {"daily_limit": self.config.daily_tokens, "used_today": self.store.used_today(bids)},
                "mcp": {"http_path": "/mcp", "stdio_command": "python -m ff.agentsys.mcp"}}

    def profiles(self, founder_id: str | None = None) -> list[dict[str, Any]]:
        """`enabled` is for this founder: workspace agents only for an operator."""
        code = self.config.code_allowed(founder_id)
        return [_for_founder(p.describe(self.config), p.feature, code) for p in PROFILES.values()]

    def tools(self, founder_id: str | None = None) -> list[dict[str, Any]]:
        """`enabled` is for this founder: workspace and terminal tools only for an operator."""
        code = self.config.code_allowed(founder_id)
        return [_for_founder(t.describe(self.config), t.feature, code) for t in self.registry.all()]

    def create_goal(self, founder_id: str, business_id: str, text: str) -> dict[str, Any]:
        with self.store.shared_guard():
            self.svc.store.authorize(founder_id, business_id)
        _refuse_identity_numbers(text)
        goal_id = self.store.create_goal(business_id, founder_id, text)
        self._kick(goal_id)
        return {"goal_id": goal_id, "status": "queued"}

    def goals(self, founder_id: str, business_id: str | None) -> list[dict[str, Any]]:
        if business_id:
            with self.store.shared_guard():
                self.svc.store.authorize(founder_id, business_id)
        return [{"goal_id": g.id, "business_id": g.business_id, "text": g.text, "status": g.status,
                 "created_at": g.created_at.isoformat(), "answer_preview": (g.answer or "")[:160] or None}
                for g in self.store.goals(founder_id, business_id)]

    def goal_view(self, founder_id: str, goal_id: str) -> dict[str, Any]:
        goal, steps, approvals = self.store.goal_detail(goal_id)
        if goal.founder_id != founder_id:
            raise Forbidden("not your goal")
        return {"goal_id": goal.id, "business_id": goal.business_id, "text": goal.text, "status": goal.status,
                "route": goal.route, "plan": {"steps": [_step_json(s) for s in steps]},
                "answer": {"text": goal.answer} if goal.answer else None, "approvals": approvals,
                "usage": {"tokens_in": goal.tokens_in, "tokens_out": goal.tokens_out, "tool_calls": goal.tool_calls,
                          "model_calls": goal.model_calls},
                "error": goal.error, "cancel_requested": goal.cancel_requested, "created_at": goal.created_at.isoformat(),
                "finished_at": goal.finished_at.isoformat() if goal.finished_at else None}

    def events(self, founder_id: str, goal_id: str, after: int) -> list[dict[str, Any]]:
        self.owned_goal(founder_id, goal_id)
        return self.store.events(goal_id, after)

    def owned_goal(self, founder_id: str, goal_id: str) -> None:
        if self.store.goal(goal_id).founder_id != founder_id:
            raise Forbidden("not your goal")

    def cancel(self, founder_id: str, goal_id: str) -> dict[str, Any]:
        goal = self.store.goal(goal_id)
        if goal.founder_id != founder_id:
            raise Forbidden("not your goal")
        if goal.status in GOAL_FINAL:
            return {"status": goal.status}
        self.store.update_goal(goal_id, cancel_requested=True)
        with self._lock:
            driving = goal_id in self._driving
            if goal_id in self._cancels:
                self._cancels[goal_id].set()
        if driving:   # the driver stops at its next check and finishes the goal as cancelled
            return {"status": "cancelling"}
        self._finish(goal_id, "cancelled")
        return {"status": self.store.goal(goal_id).status}

    def approvals(self, founder_id: str, status: str | None, business_id: str | None) -> list[dict[str, Any]]:
        return [approval_json(a) for a in self.store.approvals(founder_id, status, business_id)]

    def decide(self, founder_id: str, approval_id: str, decision: str, answer: str | None) -> dict[str, Any]:
        a = self.store.approval(approval_id)
        if a.founder_id != founder_id:
            raise Forbidden("not your approval")
        status = DECISIONS.get(a.kind, DEFAULT_DECISIONS).get(decision)
        if status is None:
            raise StoreError(f"a {a.kind} approval takes {', '.join(DECISIONS.get(a.kind, DEFAULT_DECISIONS))}")
        if a.kind == "question" and status != "rejected" and not (answer or "").strip():
            raise StoreError("an answer is needed")
        _refuse_identity_numbers(answer or "")
        if a.run_id is not None and self.run_decider is None:
            raise StoreError("this approval belongs to a v5 run, and no v5 runtime is running here")
        claimed = self.store.claim_approval(approval_id, status, (answer or "").strip() or None)
        if claimed.run_id is not None:
            result = self.run_decider(claimed, status)   # type: ignore[misc]
            self.store.set_approval_result(approval_id, result)
            return {"status": status}
        result = self._apply(claimed, status)
        self.store.set_approval_result(approval_id, result)
        if claimed.goal_id:
            self.store.append_event(claimed.goal_id, "approval_decided", claimed.step_id, claimed.agent,
                                    {"approval_id": approval_id, "kind": claimed.kind, "decision": status,
                                     "ok": result.get("ok", True)})
            self._resume(claimed, status, result)
        return {"status": status}

    # ---- restart safety -------------------------------------------------------------------

    def reconcile(self) -> None:
        for goal in self.store.goals_with_status(GOAL_ACTIVE):
            if goal.status == "queued":
                self._kick(goal.id)
                continue
            self._unknown_tool_calls(goal.id)
            for row in self.store.steps(goal.id):
                if row.status in ("running", "verifying"):
                    self.store.update_step(goal.id, row.key, status="failed", error="interrupted by a restart",
                                           finished_at=db.utcnow())
            self._finish(goal.id, "failed", RESTART_ERROR)
        for goal in self.store.goals_with_status(("waiting",)):
            decided = self.store.unsettled_decisions(goal.id)
            if decided:
                self._unknown_tool_calls(goal.id)
            for a in decided:
                result = self._apply(a, a.status) if a.action.get("type") in ("answer", "escalation", "handoff") \
                    else {"ok": False, "status": "unknown", "error": DECISION_LOST}
                self.store.set_approval_result(a.id, result)
                self.store.append_event(goal.id, "approval_decided", a.step_id, a.agent,
                                        {"approval_id": a.id, "kind": a.kind, "decision": a.status,
                                         "ok": result.get("ok", True), "recovered": True})
                self._resume(a, a.status, result)
            self._resume_settled(goal.id)

    def _resume_settled(self, goal_id: str) -> None:
        """A waiting goal whose decision finished but whose step never resumed (a crash after the result was
        saved) resumes that step; a waiting goal with nothing left to wait on runs again. A decision whose
        approval_decided event was lost in the crash gets one, marked recovered."""
        mine = self.store.goal_approvals(goal_id)
        logged = {e["data"].get("approval_id") for e in self.store.events(goal_id, limit=10_000)
                  if e["kind"] == "approval_decided"}
        settled = {a.id: a for a in mine if a.status in DECIDED and a.result is not None}
        for a in settled.values():
            if a.id not in logged:
                self.store.append_event(goal_id, "approval_decided", a.step_id, a.agent,
                                        {"approval_id": a.id, "kind": a.kind, "decision": a.status,
                                         "ok": a.result.get("ok", True), "recovered": True})
        for row in self.store.steps(goal_id):
            a = settled.get((row.pending_call or {}).get("approval_id"))
            if row.status == "waiting" and a is not None:
                self._resume(a, a.status, a.result)
        goal = self.store.goal(goal_id)
        if goal.status != "waiting" or any(r.status == "waiting" for r in self.store.steps(goal_id)) \
                or any(a.status == "pending" for a in mine):
            return
        self.store.update_goal(goal_id, status="running" if goal.plan is not None else "planning")
        self._kick(goal_id)

    def _unknown_tool_calls(self, goal_id: str) -> None:
        for started in self.store.unfinished_tool_calls(goal_id):
            self.store.append_event(goal_id, "tool_finished", started["step_id"], started["agent"],
                                    {"call_id": started["data"].get("call_id"), "tool": started["data"].get("tool"),
                                     "ok": False, "status": "unknown",
                                     "error": "the server restarted while this tool ran; it was not replayed"})

    # ---- driving ------------------------------------------------------------------------

    def _kick(self, goal_id: str) -> None:
        with self._lock:
            if self._stopping.is_set():   # left as it is; the next process reconciles it
                return
            if goal_id in self._driving:
                self._again.add(goal_id)
                return
            self._driving.add(goal_id)
            self._cancels.setdefault(goal_id, threading.Event())
        self._goals.submit(self._drive, goal_id)

    def _drive(self, goal_id: str) -> None:
        while True:
            try:
                self._run(goal_id)
            except Exception as exc:  # never leave a goal running because of a bug
                log.exception("goal %s failed", goal_id)
                self._finish(goal_id, "failed", f"internal error ({type(exc).__name__})")
            with self._lock:
                if goal_id in self._again:
                    self._again.discard(goal_id)
                    continue
                self._driving.discard(goal_id)
                goal = self.store.goal(goal_id)
                if goal.cancel_requested and goal.status not in GOAL_FINAL:   # cancelled while it settled
                    self._finish(goal_id, "cancelled")
                    goal = self.store.goal(goal_id)
                if goal.status in GOAL_FINAL:
                    self._cancels.pop(goal_id, None)
            self._notify_goal(goal_id)
            return

    def _run(self, goal_id: str) -> None:
        goal = self.store.goal(goal_id)
        if goal.status in GOAL_FINAL:
            return
        cancel = self._cancels.setdefault(goal_id, threading.Event())
        if goal.cancel_requested:
            cancel.set()
        if goal.status == "queued":
            self.store.update_goal(goal_id, status="planning")
            self.store.append_event(goal_id, "goal_started", data={"text": goal.text})
        ctx = self._goal_context(goal)
        stage = self._route(goal, ctx, cancel) if goal.route is None else "ok"
        goal = self.store.goal(goal_id)
        if stage == "ok" and goal.plan is None and goal.route["family"] != "unknown":
            stage = self._plan(goal, ctx, cancel)
        if stage == "ok":
            self.store.update_goal(goal_id, status="running")
            stage = self._execute(self.store.goal(goal_id), ctx, cancel)
        if stage == "ok":
            stage = self._compose(self.store.goal(goal_id), ctx, cancel)
        self._settle(goal_id, stage)

    def _settle(self, goal_id: str, stage: str) -> None:
        if stage == "waiting":
            with self._transitions:   # a decision may have resumed a step since; then the re-run continues
                rows = {r.key: r for r in self.store.steps(goal_id)}
                runnable = [r for r in rows.values() if r.status == "pending"
                            and all(rows[d].status == "done" for d in r.depends_on if d in rows)]
                if not runnable:
                    self.store.update_goal(goal_id, status="waiting")
        elif stage == "cancelled":
            if self._stopping.is_set() and not self.store.goal(goal_id).cancel_requested:
                self._finish(goal_id, "failed", RESTART_ERROR)   # stopped by shutdown, not by her
            else:
                self._finish(goal_id, "cancelled")
        elif stage.startswith("failed"):
            self._finish(goal_id, "failed", stage.partition(":")[2].strip() or "the goal failed")

    def _finish(self, goal_id: str, status: str, error: str | None = None) -> None:
        """Move a goal to a final status once; cancel what still waits and skip what never ran.
        Only a failed goal keeps an error."""
        error = error if status == "failed" else None
        with self._transitions:
            if not self.store.finish_goal(goal_id, status, error):
                return
            if status != "done":
                self.store.cancel_approvals(goal_id)
                for row in self.store.steps(goal_id):
                    if row.status in ("pending", "waiting", "running", "verifying"):
                        self.store.update_step(goal_id, row.key, status="skipped", finished_at=db.utcnow())
            self.store.append_event(goal_id, "goal_finished", data={"status": status, "error": error})
        self._notify_goal(goal_id)

    def _notify_goal(self, goal_id: str) -> None:
        for listener in list(self.goal_listeners):
            try:
                listener(goal_id)
            except Exception:  # noqa: BLE001 - a listener must never break the goal's driver
                log.exception("goal listener failed for %s", goal_id)

    # ---- stages ---------------------------------------------------------------------------

    def _goal_context(self, goal) -> dict[str, Any]:  # noqa: ANN001
        with self.store.shared_guard():
            _, state = self.svc.store.get_state(goal.business_id)
        return {"lang": state["founder"].get("language", "hi"), "today": today_local().isoformat(),
                "features": {"workspace": self.config.code_allowed(goal.founder_id),
                             "web_search": self.config.web_search_enabled}}

    def _route(self, goal, ctx: dict[str, Any], cancel: threading.Event) -> str:  # noqa: ANN001
        def guard(out: dict[str, Any]) -> list[str]:
            if out["family"] in CODE_FAMILIES and not self.config.code_allowed(goal.founder_id):
                return ["code work needs FF_AGENT_WORKSPACE and an operator (FF_AGENT_OPERATORS); "
                        "choose another family"]
            return []
        message = context_message({"goal": goal.text, "language": ctx["lang"], "today": ctx["today"],
                                   "features": ctx["features"]})
        out = self._system_step(goal, "route", PROFILES["Router"], message, cancel, guard, ctx["lang"])
        if out.status != "finished":
            return _stage(out)
        self.store.update_goal(goal.id, route=out.output)
        self.store.append_event(goal.id, "routed", "route", "Router",
                                {k: out.output[k] for k in ("family", "template", "confidence", "reason")})
        return "ok"

    def _plan(self, goal, ctx: dict[str, Any], cancel: threading.Event) -> str:  # noqa: ANN001
        agents = [{"name": p.name, "purpose": p.purpose, "tools": self._tools_of(p)} for n in WORK_AGENTS
                  if (p := PROFILES[n]).enabled(self.config) and self._may_use(p, goal.founder_id)]
        message = context_message({"goal": goal.text, "route": goal.route, "agents": agents, "language": ctx["lang"],
                                   "today": ctx["today"], "features": ctx["features"]})

        def guard(_: dict[str, Any]) -> list[str]:
            return [] if self.store.goal(goal.id).plan else ["submit a plan that plan.submit accepts first"]
        out = self._system_step(goal, "plan", PROFILES["Planner"], message, cancel, guard, ctx["lang"])
        if out.status != "finished":
            return _stage(out)
        steps = self.store.goal(goal.id).plan or []
        position = {sid: i for i, sid in enumerate(plans.order(steps))}
        for s in steps:
            self.store.add_step(goal.id, s["id"], "work", s["agent"], position=position[s["id"]] + 1,
                                instruction=s["instruction"], inputs=s.get("inputs") or {},
                                depends_on=s.get("depends_on") or [], success=s["success"], reads=s.get("reads") or [],
                                tools=s.get("tools"))
        return "ok"

    def _execute(self, goal, ctx: dict[str, Any], cancel: threading.Event) -> str:  # noqa: ANN001
        running: dict[Future[None], str] = {}
        while True:
            rows = {r.key: r for r in self.store.steps(goal.id, role="work")}
            self._skip_blocked(goal.id, rows)
            if not cancel.is_set():
                ready = [r for r in sorted(rows.values(), key=lambda r: r.position)
                         if r.status == "pending" and r.key not in running.values()
                         and all(rows[d].status == "done" for d in r.depends_on)]
                for r in ready[:MAX_PARALLEL - len(running)]:
                    running[self._steps.submit(self._work_step, goal, r.key, ctx, cancel)] = r.key
            if not running:
                return "cancelled" if cancel.is_set() else _overall(rows)
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for f in done:
                running.pop(f)

    def _skip_blocked(self, goal_id: str, rows: dict[str, StepRow]) -> None:
        for r in rows.values():
            if r.status == "pending" and any(rows[d].status in ("failed", "skipped") for d in r.depends_on):
                self.store.update_step(goal_id, r.key, status="skipped", finished_at=db.utcnow())
                self.store.append_event(goal_id, "step_finished", r.key, r.agent,
                                        {"status": "skipped", "reason": "a step it depends on did not finish"})
                r.status = "skipped"

    def _compose(self, goal, ctx: dict[str, Any], cancel: threading.Event) -> str:  # noqa: ANN001
        results = {r.key: {"summary": r.result["summary"], "data": r.result["data"]}
                   for r in self.store.steps(goal.id, role="work") if r.status == "done"}
        message = context_message({"goal": goal.text, "route": goal.route, "language": ctx["lang"]}, data=results)
        sources = [[e["data"].get("result") for e in self.store.tool_events(goal.id) if e["data"].get("ok")],
                   goal.text, self.store.answers(goal.id),
                   [r for s in self.store.steps(goal.id, role="work") for r in self.store.decision_results(goal.id, s.key)]]
        out = self._system_step(goal, "compose", PROFILES["Composer"], message, cancel,
                                lambda o: fill_answer(o, results, ctx["lang"], sources)[1], ctx["lang"])
        if out.status != "finished":
            return _stage(out)
        text, _ = fill_answer(out.output, results, ctx["lang"], sources)
        self.store.update_goal(goal.id, answer=text)
        self.store.append_event(goal.id, "answer", "compose", "Composer", {"text": text})
        self._finish(goal.id, "done")
        return "ok"

    def _system_step(self, goal, key: str, profile: Profile, message: str, cancel: threading.Event,  # noqa: ANN001
                     guard, lang: str) -> Outcome:  # noqa: ANN001
        row = self.store.step(goal.id, key) or self.store.add_step(goal.id, key, key, profile.name)
        if row.status in ("done", "waiting", "failed"):
            return Outcome({"done": "finished"}.get(row.status, row.status), output=row.result, error=row.error)
        run = self._make_run(goal, row, profile, self._tools_of(profile), message, guard, lang)
        return self._run_and_record(goal.id, row, run, cancel)

    def _run_and_record(self, goal_id: str, row: StepRow, run: StepRun, cancel: threading.Event) -> Outcome:
        self.store.update_step(goal_id, row.key, status="running")
        self.store.append_event(goal_id, "step_started", row.key, row.agent,
                                {"role": row.role, "attempt": row.attempts, "resumed": bool(run.transcript)})
        out = self.engine.run(run, cancel)
        if out.status == "waiting":   # the engine put the step to waiting with its approval; a decision
            return out                # may already have resumed it, so the step is not written here
        status = {"finished": "done", "cancelled": "skipped"}.get(out.status, "failed")
        self.store.update_step(goal_id, row.key, status=status, result=out.output, error=out.error,
                               finished_at=db.utcnow())
        self.store.append_event(goal_id, "step_finished", row.key, row.agent, {"status": status, "error": out.error})
        return out

    # ---- work steps -----------------------------------------------------------------------

    def _work_step(self, goal, key: str, ctx: dict[str, Any], cancel: threading.Event) -> None:  # noqa: ANN001
        try:
            self._work_step_loop(goal, key, ctx, cancel)
        except Exception as exc:
            log.exception("step %s of %s failed", key, goal.id)
            self.store.update_step(goal.id, key, status="failed", error=f"internal error ({type(exc).__name__})",
                                   finished_at=db.utcnow())
            self.store.append_event(goal.id, "step_finished", key, None, {"status": "failed", "error": "internal error"})

    def _work_step_loop(self, goal, key: str, ctx: dict[str, Any], cancel: threading.Event) -> None:  # noqa: ANN001
        while True:
            row = self.store.step(goal.id, key)
            if not row.transcript:
                row.attempts += 1
                self.store.update_step(goal.id, key, attempts=row.attempts)
            profile = PROFILES[row.agent]
            run = self._make_run(goal, row, profile, self._tools_of(profile, row.tools), self._work_message(goal, row, ctx),
                                 self._code_guard(goal, row), lang=ctx["lang"])
            self.store.update_step(goal.id, key, status="running")
            self.store.append_event(goal.id, "step_started", key, row.agent,
                                    {"role": "work", "attempt": row.attempts, "resumed": bool(row.transcript)})
            out = self.engine.run(run, cancel)
            if out.status == "waiting":   # already waiting (see _run_and_record); never overwrite a resume
                return
            if out.status != "finished":
                status = "skipped" if out.status == "cancelled" else "failed"
                self.store.update_step(goal.id, key, status=status, error=out.error, finished_at=db.utcnow())
                self.store.append_event(goal.id, "step_finished", key, row.agent, {"status": status, "error": out.error})
                return
            self.store.update_step(goal.id, key, status="verifying", result=out.output)
            verification = self._verify(goal, row, out.output, ctx, cancel)
            self.store.append_event(goal.id, "verification", key, "Verifier", verification)
            if verification["passed"]:
                self.store.update_step(goal.id, key, status="done", verification=verification, finished_at=db.utcnow())
                self.store.append_event(goal.id, "step_finished", key, row.agent, {"status": "done"})
                return
            reasons = [f"{c['name']}: {c['detail']}" for c in verification["checks"] if not c["passed"]]
            self.store.update_step(goal.id, key, verification=verification)
            if row.attempts <= MAX_REPAIRS:
                self.store.append_event(goal.id, "repair", key, row.agent, {"attempt": row.attempts + 1,
                                                                            "reasons": reasons})
                self.store.update_step(goal.id, key, status="pending", transcript=[], tool_count=0, tokens=0,
                                       pending_call=None, feedback="Verification failed: " + "; ".join(reasons))
                continue
            if not row.escalated:
                self._escalate(goal, row, reasons)
                return
            self.store.update_step(goal.id, key, status="failed", error="verification failed: " + "; ".join(reasons),
                                   finished_at=db.utcnow())
            self.store.append_event(goal.id, "step_finished", key, row.agent, {"status": "failed", "reasons": reasons})
            return

    def _escalate(self, goal, row: StepRow, reasons: list[str]) -> None:  # noqa: ANN001
        lang = self._goal_context(goal)["lang"]
        question = ("यह काम पूरा नहीं हो पाया। आगे कैसे करें?" if lang == "hi" else
                    "I could not finish this step. How should I go on?")
        approval_id = self.store.create_waiting_approval(
            goal_id=goal.id, step_key=row.key,
            step_fields={"escalated": True, "pending_call": {"escalation": True, "reasons": reasons}},
            business_id=goal.business_id, founder_id=goal.founder_id, step_id=row.key, agent=row.agent,
            kind="question", title=question, detail=row.instruction + "\n\n" + "\n".join(f"- {r}" for r in reasons),
            payload={"question": question, "reasons": reasons}, action={"type": "escalation"}, call_id=None)
        self.store.append_event(goal.id, "approval_requested", row.key, row.agent,
                                {"approval_id": approval_id, "kind": "question", "title": question, "escalation": True})

    def _work_message(self, goal, row: StepRow, ctx: dict[str, Any]) -> str:  # noqa: ANN001
        profile = PROFILES[row.agent]
        deps = {r.key: {"summary": r.result["summary"], "data": r.result["data"]}
                for r in self.store.steps(goal.id, role="work") if r.key in row.depends_on and r.result}
        memory = self.store.memory_list(goal.business_id, limit=5) if "memory.read" in profile.tools else None
        step = {"goal": goal.text, "step_id": row.key, "instruction": row.instruction, "success": row.success,
                "inputs": row.inputs, "language": ctx["lang"], "today": ctx["today"],
                "route": {k: (goal.route or {}).get(k) for k in ("family", "template")}}
        evidence = {"test_runs": self._approved_test_runs(goal.id, row.depends_on)} \
            if row.agent in TEST_RUN_READERS else None
        return context_message(step, self._state_slice(goal.business_id, row.reads), memory, deps,
                               feedback=row.feedback, evidence=evidence)

    def _approved_test_runs(self, goal_id: str, step_keys: list[str]) -> list[dict[str, Any]]:
        """The terminal runs she approved in the current attempt of these steps, oldest first, as code recorded
        them (the reviewer judges these instead of re-running anything)."""
        runs = []
        for key in step_keys:
            for e in self.store.tool_events(goal_id, key, after=self.store.attempt_start(goal_id, key)):
                d = e["data"]
                if d.get("tool") != "terminal.run" or not d.get("approval_id"):
                    continue
                r = d.get("result") if d.get("ok") else None
                if isinstance(r, dict) and "exit_code" in r:
                    runs.append({"step_id": key, "command": r.get("command"), "ok": True, "exit_code": r["exit_code"],
                                 "passed": bool(r.get("passed")), "output": r.get("output", ""),
                                 "truncated": bool(r.get("truncated")), "isolated": bool(r.get("isolated"))})
                else:
                    runs.append({"step_id": key, "command": (d.get("arguments") or {}).get("command"), "ok": False,
                                 "passed": False, "error": d.get("error") or "the run's record is incomplete"})
        return runs

    def _code_guard(self, goal, row: StepRow):  # noqa: ANN001, ANN202
        code = work_checks(row.success)

        def guard(output: dict[str, Any]) -> list[str]:
            checks = code_checks(code, output, self._evidence_for_checks(goal, row))
            return [f"{c['name']}: {c['detail']}" for c in checks if not c["passed"]]
        return guard

    def _verify(self, goal, row: StepRow, output: dict[str, Any], ctx: dict[str, Any],  # noqa: ANN001
                cancel: threading.Event) -> dict[str, Any]:
        _, free = split_criteria(row.success)
        checks = code_checks(work_checks(row.success), output, self._evidence_for_checks(goal, row))
        if free:
            verifier = PROFILES["Verifier"]
            message = context_message({"goal": goal.text, "step_id": row.key, "criteria": free, "result": output,
                                       "language": ctx["lang"]})
            run = StepRun(goal.id, goal.business_id, goal.founder_id, row.key, verifier, self._tools_of(verifier),
                          message, goal.text, verifier.max_tool_calls, verifier.token_budget, persist=False,
                          lang=ctx["lang"])
            out = self.engine.run(run, cancel)
            judged = {c["name"]: c for c in (out.output or {}).get("checks", [])} if out.status == "finished" else {}
            for criterion in free:
                checks.append(judged.get(criterion) or {"name": criterion, "passed": False,
                                                        "detail": out.error or "the Verifier did not judge it"})
        return {"passed": all(c["passed"] for c in checks), "checks": checks}

    def _evidence_for_checks(self, goal, row: StepRow) -> dict[str, Any]:  # noqa: ANN001
        ev = self.evidence(goal.id, row.key)
        # Sources besides tool results: her own words, what carrying out her decisions returned (code wrote it),
        # and for a reviewer the test runs she approved. The Planner's instruction and inputs are not sources.
        runs = self._approved_test_runs(goal.id, row.depends_on) if row.agent in TEST_RUN_READERS else []
        return {"tools": ev["tools"], "approvals": ev["approvals"],
                "texts": [goal.text, *self.store.answers(goal.id), *self.store.decision_results(goal.id, row.key),
                          *runs],
                "dates": [today_local().isoformat(), goal.created_at.date().isoformat()]}

    # ---- runtime for tools --------------------------------------------------------------------

    def evidence(self, goal_id: str, step_key: str) -> dict[str, Any]:
        row = self.store.step(goal_id, step_key)
        if row is None:
            raise ToolError(f"no step {step_key} in this goal")
        start = self.store.attempt_start(goal_id, step_key)   # only the current attempt is evidence
        tools = [{"call_id": e["data"].get("call_id"), "tool": e["data"].get("tool"), "ok": bool(e["data"].get("ok")),
                  "result": e["data"].get("result") if e["data"].get("ok") else e["data"].get("error")}
                 for e in self.store.tool_events(goal_id, step_key, after=start) if e["agent"] != "Verifier"]
        return {"step_id": step_key, "agent": row.agent, "result": row.result, "tools": tools,
                "approvals": self.store.approval_kinds(goal_id, step_key)}

    def submit_plan(self, goal_id: str, plan: dict[str, Any]) -> list[str]:
        operator = self.config.is_operator(self.store.goal(goal_id).founder_id)
        errors = plans.check_plan(plan, self.registry, self.config, operator=operator)
        self.store.append_event(goal_id, "plan_submitted", "plan", "Planner", {
            "summary": plan.get("summary"), "steps": [{k: s.get(k) for k in ("id", "agent", "depends_on")}
                                                      for s in plan.get("steps", [])]})
        self.store.append_event(goal_id, "plan_checked", "plan", "Planner", {"passed": not errors, "errors": errors})
        if not errors:
            self.store.update_goal(goal_id, plan=plan["steps"])
        return errors

    def delegate(self, ctx: ToolContext, agent: str, instruction: str, tools: list[str] | None,
                 max_tool_calls: int | None, inputs: dict[str, Any]) -> dict[str, Any]:
        profile = PROFILES.get(agent)
        if profile is None or profile.kind != "work" or not profile.enabled(self.config) or agent == ctx.agent \
                or not self._may_use(profile, ctx.founder_id):
            raise ToolError(f"{agent!r} is not another enabled work agent")
        allowed = [n for n in self._tools_of(profile) if self._child_safe(n)]
        if tools:
            unknown = sorted(set(tools) - set(allowed))
            if unknown:
                raise ToolError(f"{agent} cannot be given {', '.join(unknown)} in a delegated step")
            allowed = [n for n in allowed if n in tools]
        parent: StepRun | None = ctx.extra.get("run")
        if parent is None:
            raise ToolError("delegation works only inside a running step")
        budget = min(profile.token_budget, (parent.token_budget - parent.tokens) // 2)
        if budget < 500:
            raise ToolError("not enough of this step's token budget is left to delegate")
        children = [r for r in self.store.steps(ctx.goal_id, role="child") if r.parent_key == ctx.step_id]
        key = f"{ctx.step_id}.c{len(children) + 1}"
        goal = self.store.goal(ctx.goal_id)
        row = self.store.add_step(goal.id, key, "child", agent, instruction=instruction, inputs=inputs,
                                  parent_key=ctx.step_id, attempts=1)
        message = context_message({"goal": goal.text, "step_id": key, "instruction": instruction, "inputs": inputs,
                                   "language": ctx.extra.get("lang", "hi"), "today": today_local().isoformat()})
        run = StepRun(goal.id, goal.business_id, goal.founder_id, key, profile, allowed, message, goal.text,
                      min(profile.max_tool_calls, max_tool_calls or profile.max_tool_calls), budget, depth=1,
                      lang=ctx.extra.get("lang", "hi"))
        out = self._run_and_record(goal.id, row, run, ctx.cancel)
        parent.tokens += run.tokens
        if out.status != "finished":
            raise ToolError(f"{agent} did not finish: {out.error}")
        return {"agent": agent, "step_id": key, "output": out.output, "tokens": run.tokens}

    def read_fetched(self, ctx: ToolContext, question: str, url: str, text: str) -> dict[str, Any]:
        """The Reader's extraction of a fetched page. Runs inside a step, or from the approval that let it run."""
        reader, parent = PROFILES["Reader"], ctx.extra.get("run")
        message = context_message({"question": question, "url": url, "language": ctx.extra.get("lang", "hi")},
                                  fetched=text)
        run = StepRun(ctx.goal_id, ctx.business_id, ctx.founder_id, f"{ctx.step_id}.r"[:20], reader, [], message,
                      ctx.goal_text, 0, reader.token_budget, persist=False)
        out = self.engine.run(run, ctx.cancel)
        if parent is not None:
            parent.tokens += run.tokens
        return out.output if out.status == "finished" else {"passages": [], "answer_found": False}

    # ---- approvals ------------------------------------------------------------------------

    def _apply(self, a: ApprovalRow, status: str) -> dict[str, Any]:
        """Run what the decision means; returns {"ok", "result"} or {"ok": False, "error"}."""
        kind, approved = a.action.get("type"), status in ("approved", "done")
        try:
            if kind == "tool":
                return self._apply_tool(a, approved)
            with self.store.guard():
                if kind == "patch":
                    return self._apply_patch(a, approved)
                if kind == "ledger_confirm":
                    return self._apply_ledger(a, approved)
            if kind in ("answer", "escalation"):
                return {"ok": True, "result": {"answer": a.answer, "declined": not approved}}
            if kind == "handoff":
                return {"ok": True, "result": {"done": approved, "declined": not approved}}
        except (StoreError, ToolError) as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:  # a bug must not strand the step: it sees a failed result and goes on
            log.exception("approval %s (%s) failed", a.id, kind)
            return {"ok": False, "error": f"internal error ({type(exc).__name__})"}
        return {"ok": False, "error": f"unknown approval action {kind!r}"}

    def _apply_tool(self, a: ApprovalRow, approved: bool) -> dict[str, Any]:
        tool, args = self.registry.get(a.action["tool"]), a.action["arguments"]
        ctx = self._approval_context(a)
        if not approved:
            if tool.on_reject:
                with self.store.guard():
                    tool.on_reject(ctx, args)
            return {"ok": True, "result": {"status": "rejected"}}
        call = {"call_id": a.call_id, "tool": tool.name, "approval_id": a.id, "arguments": clip(args)}
        if a.goal_id:
            self.store.append_event(a.goal_id, "tool_started", a.step_id, a.agent, call | {"tier": "T2"},
                                    tool_call=True)
        try:
            data = self.registry.execute(ctx, tool, args, approved=True).data
        except (ToolError, ToolRefused) as exc:
            error = str(exc)
        except Exception as exc:  # a bug in a handler: record the finish, tell the step, never strand it
            log.exception("approved tool %s failed", tool.name)
            error = f"internal error ({type(exc).__name__})"
        else:
            if a.goal_id:
                self.store.append_event(a.goal_id, "tool_finished", a.step_id, a.agent,
                                        call | {"ok": True, "result": clip(data)})
            return {"ok": True, "result": data}
        if a.goal_id:
            self.store.append_event(a.goal_id, "tool_finished", a.step_id, a.agent, call | {"ok": False, "error": error})
        return {"ok": False, "error": error}

    def _apply_patch(self, a: ApprovalRow, approved: bool) -> dict[str, Any]:
        patch_id = a.action["patch_id"]
        if not approved:
            self.svc.store.decide(patch_id, "reject")
            return {"ok": True, "result": {"status": "rejected"}}
        done = self.svc.store.decide(patch_id, "approve", confirm_warnings=True)
        build_inline(self.svc, a.business_id)
        return {"ok": True, "result": {"status": "approved", "applied_version": done.applied_version}}

    def _apply_ledger(self, a: ApprovalRow, approved: bool) -> dict[str, Any]:
        ledger, entry_id = Ledger(self.svc), a.action["entry_id"]
        if not approved:
            ledger.discard(entry_id)
            return {"ok": True, "result": {"status": "discarded"}}
        out = ledger.confirm(entry_id)
        counts = {s: sum(t["status"] == s for t in out["tests"]) for s in ("green", "red", "insufficient_data")}
        return {"ok": True, "result": {"status": "confirmed", "tests": counts}}

    def _approval_context(self, a: ApprovalRow) -> ToolContext:
        goal = self.store.goal(a.goal_id) if a.goal_id else None
        return ToolContext(svc=self.svc, config=self.config, store=self.store, business_id=a.business_id,
                           founder_id=a.founder_id, goal_id=a.goal_id, step_id=a.step_id, agent=a.agent or "mcp",
                           goal_text=goal.text if goal else "", runtime=self, workspace=self.workspace)

    def _resume(self, a: ApprovalRow, status: str, result: dict[str, Any]) -> None:
        with self._transitions:
            resumed = self._resume_step(a, status, result)
        if resumed:
            self._kick(a.goal_id)

    def _resume_step(self, a: ApprovalRow, status: str, result: dict[str, Any]) -> bool:
        """Put the decision into the waiting step and mark it pending; False when nothing waits any more."""
        goal = self.store.goal(a.goal_id)
        row = self.store.step(a.goal_id, a.step_id) if a.step_id else None
        if goal.status in GOAL_FINAL or row is None:
            return False
        pending = row.pending_call or {}
        if pending.get("approval_id") != a.id or row.status not in ("waiting", "running"):
            return False   # running is accepted only for this very approval (defence in depth)
        if pending.get("escalation"):
            if status == "rejected":
                self.store.update_step(goal.id, row.key, status="failed", pending_call=None, finished_at=db.utcnow(),
                                       error="she chose not to go on with this step")
                self.store.append_event(goal.id, "step_finished", row.key, row.agent, {"status": "failed"})
            else:
                self.store.update_step(goal.id, row.key, status="pending", transcript=[], tool_count=0, tokens=0,
                                       pending_call=None, feedback=f"Verification failed: {'; '.join(pending['reasons'])}."
                                                                   f"\nHer answer: {a.answer}")
        else:
            body = result if not result.get("ok") else {"ok": True, "result": {**pending.get("partial", {}),
                                                                               **result["result"], "decision": status}}
            transcript = row.transcript + [tool_message(pending["call"], body)]
            self.store.update_step(goal.id, row.key, status="pending", transcript=transcript, pending_call=None)
        self.store.update_goal(goal.id, status="running" if goal.plan is not None else "planning")
        return True

    # ---- helpers --------------------------------------------------------------------------

    def _make_run(self, goal, row: StepRow, profile: Profile, tools: list[str], message: str, guard,  # noqa: ANN001
                  lang: str = "hi") -> StepRun:
        return StepRun(goal.id, goal.business_id, goal.founder_id, row.key, profile, tools, message, goal.text,
                       profile.max_tool_calls, profile.token_budget, transcript=list(row.transcript or []),
                       tool_count=row.tool_count, tokens=row.tokens, guard=guard, lang=lang)

    def _tools_of(self, profile: Profile, narrowed: list[str] | None = None) -> list[str]:
        enabled = {t.name for t in self.registry.enabled(self.config)}
        return [n for n in profile.tools if n in enabled and (narrowed is None or n in narrowed)]

    def _may_use(self, profile: Profile, founder_id: str) -> bool:
        return profile.feature != "workspace" or self.config.is_operator(founder_id)

    def _child_safe(self, name: str) -> bool:
        t = self.registry.get(name)
        return t.tier != "T2" and t.tier_for is None and not t.creates_approval and name != "agent.delegate"

    def _state_slice(self, business_id: str, reads: list[str]) -> dict[str, Any]:
        if not reads:
            return {}
        with self.store.shared_guard():
            _, state = self.svc.store.get_state(business_id)
            doc = dict(state)
            if any(pointer.is_prefix("/derived", p) for p in reads):
                b = self.svc.store.latest_build(business_id)
                doc["derived"] = b["derived"] if b else {}
        out: dict[str, Any] = {}
        for pattern in reads:
            for path in (pointer.expand(doc, pattern) if "*" in pattern else [pattern]):
                if pointer.exists(doc, path):
                    out[path] = pointer.get(doc, path)
        return out

    def _businesses(self, founder_id: str) -> list[str]:
        from sqlalchemy import select
        with self.store.shared_guard(), self.svc.sessions() as s:
            return list(s.scalars(select(db.BusinessRow.id).where(db.BusinessRow.founder_id == founder_id)))


def _for_founder(described: dict[str, Any], feature: str | None, code_allowed: bool) -> dict[str, Any]:
    if feature == "workspace" and not code_allowed:
        return described | {"enabled": False}
    return described


def _refuse_identity_numbers(text: str) -> None:
    if text and find_pii(text):
        raise IdentityNumberRefused(PII_MESSAGE)


def _stage(out: Outcome) -> str:
    if out.status == "waiting":
        return "waiting"
    if out.status == "cancelled":
        return "cancelled"
    return f"failed: {out.error or 'a step failed'}"


def _overall(rows: dict[str, StepRow]) -> str:
    statuses = [r.status for r in rows.values()]
    failed = [r for r in rows.values() if r.status == "failed"]
    if failed:
        return f"failed: step {failed[0].key} ({failed[0].agent}) failed: {failed[0].error}"
    if "waiting" in statuses:
        return "waiting"
    if all(s == "done" for s in statuses):
        return "ok"
    return "failed: some steps could not run"


def _step_json(s: StepRow) -> dict[str, Any]:
    return {"step_id": s.key, "agent": s.agent, "instruction": s.instruction, "depends_on": s.depends_on,
            "success": s.success, "status": s.status, "attempts": s.attempts, "result": s.result,
            "verification": s.verification}


"""One tool registry for the v5 runtime: every ToolSpec family behind one `execute`.

For each call, in this order (docs/V5_PLAN.md section 5):

1. the tool must be one the agent has (its definition, narrowed by its brief), be available now (its device is
   up) and, for code, terminal and browser tools and the desktop outside dry_run, the founder must be an
   operator (v4's gate);
2. the arguments must validate against the tool's JSON Schema (`sovereign.harness.validate`); a bad call
   becomes an error result naming the required fields, which the model can fix;
3. one tool call is charged to the task's budget (refused when the tree has none left);
4. tier: a T2 call that is not approved yet, or a handler that raises `NeedsApproval`, returns
   `Outcome.approval` with the approval's kind, title, detail and payload (secrets redacted; for a typing
   tool the text's length, `{"chars": n}`, never the text, except the exact terminal command a handler asks
   her about); the caller creates the approval and parks the task in one transaction;
5. leases: the call's resources (`spec.resource_ids(args)`) are registered with their global rank (ledger 10,
   file 20, terminal 30, browser 40, desktop 50; ids over 200 characters are hashed) and acquired together
   through the kernel. A `lease_wait` event is written when another task holds one; `Die` / `DeadlockAbort` /
   `LeaseTimeout` end the call with `Outcome.die` (the kernel has released the task's leases) so the loop ends
   the turn and retries later with the same task, which keeps its original timestamp;
6. the fencing tokens go into `ToolContext.fences` under the spec's own resource ids; when a fence jumped by
   more than one since this task last held the resource, another task used it in between, and the result
   carries a `notice` telling the model the device may have changed;
7. `tool_started` is committed before the handler runs; for an open-world tool an outbox row with the key
   `run:task:seq` is staged in the same transaction and claimed by this process's executor id, then marked
   done or failed. After a crash, `Kernel.recover` marks such a claimed row unknown, and it is never replayed;
8. `tool_finished` with the clipped result (screenshots are kept out of the event log), and the task's other
   leases are renewed. While a task's slice runs, `heartbeat(task)` also renews its leases every TTL/3, so a
   long model turn or a long command never lets a lease lapse under it.

Everything is recorded as kernel events of the run.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Iterator, Mapping

from sovereign.harness import validate
from sovereign.runtime import ToolFault

from ff.devices.desktop.safety import identity_number_kind
from ff.kernel import (BudgetExceeded, DeadlockAbort, Die, Kernel, LeaseError, LeaseTimeout, OutboxItem,
                       TaskStateError, idem_key)
from ff.tools.spec import NeedsApproval, ToolContext, ToolError, ToolSpec

log = logging.getLogger("ff.runtime")

#: Global lease ranks (lower is acquired first): the order every multi-resource acquisition follows.
RANKS = {"ledger": 10, "file": 20, "terminal": 30, "browser": 40, "desktop": 50}
APPROVAL_KINDS = {"computer": "desktop_action", "browser": "browser_action", "terminal": "terminal_command",
                  "fs": "file_change", "editor": "file_change", "web": "web_request"}
#: Groups gated by v4's operators list (FF_AGENT_OPERATORS): they run code or act on her accounts.
#: Groups that read or run the workspace or drive a device: only operators (FF_AGENT_OPERATORS) may use them.
#: v1.01 adds git, tests, deploy, docs and ocr (docs/V1_01_TOOLS.md); comms and phone are for everyone.
#: A device's own words for a session that is gone (the browser or desktop crashed or was closed under it).
DEVICE_GONE = re.compile(r"has been closed|target closed|browser (?:has )?(?:crashed|disconnected)|not running|"
                         r"connection (?:lost|closed|refused)|session (?:is )?(?:gone|closed|died)|display .*gone",
                         re.IGNORECASE)
OPERATOR_GROUPS = frozenset({"fs", "editor", "terminal", "browser", "git", "tests", "deploy", "docs", "ocr"})
RESULT_LIMIT = 8000          # characters of a tool result the model sees
EVENT_LIMIT = 6000           # characters of a result kept in a tool_finished event
IMAGE_KEYS = ("image_png_b64", "screenshot_b64")
#: Keys whose values are secrets: whole words of the key (split at _ - . and camelCase) ...
_SECRET_WORDS = frozenset({"password", "passwd", "passcode", "passphrase", "pass", "pwd", "secret", "token", "otp",
                           "totp", "pin", "cvv", "cvc", "aadhaar", "aadhar", "pan", "ssn", "apikey"})
#: ... or a key that ends with one of these longer words ("authToken", "mypassword", "client_secret").
_SECRET_ENDINGS = ("password", "passwd", "passcode", "secret", "token", "apikey", "otp")
#: Tools whose `text` argument is what the agent types: events and approvals show only its length.
TYPED_TEXT_TOOLS = frozenset({"computer.type", "browser.type"})
_OWN_IDS = re.compile(r"\b(?:t|run|ap|g|call|exec|cse|session)_[0-9a-f]{6,}\b|bb:[\w/-]+@\d+")


def kernel_resource_id(rid: str) -> str:
    """The kernel's id for a resource: the id itself, or kind:#sha256 when it is over 200 characters."""
    if len(rid) <= 200:
        return rid
    kind = rid.split(":", 1)[0][:40]
    return f"{kind}:#{hashlib.sha256(rid.encode()).hexdigest()[:40]}"


def secret_key(key: Any) -> bool:
    """Is `key` the name of a secret (password, secret, token, otp, pin, aadhaar, pan, ...)?"""
    if not isinstance(key, str):
        return False
    words = [w.lower() for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", key)]
    compact = "".join(words)
    return any(w in _SECRET_WORDS for w in words) or compact in _SECRET_WORDS or compact.endswith(_SECRET_ENDINGS)


def redact(value: Any) -> Any:
    """A copy safe to show and store: values under secret-like keys and identity or bank numbers are hidden."""
    if isinstance(value, dict):
        return {k: ("[redacted]" if secret_key(k) else redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        # Our own ids (t_..., g_..., bb:...@1) are random hex and can hold a long run of digits: not hers.
        if identity_number_kind(_OWN_IDS.sub(" ", value)):
            return "[redacted: looks like an identity or bank number]"
        return value
    return value


def shown_args(tool: str, args: Mapping[str, Any]) -> dict[str, Any]:
    """A call's arguments as events, the outbox and approvals show them: redacted, and for a typing tool the
    length of the text in place of the text (`{"chars": n}`), because typed text can be private."""
    out = redact(dict(args))
    if tool in TYPED_TEXT_TOOLS and "text" in args:
        out.pop("text", None)
        out["chars"] = len(args["text"]) if isinstance(args["text"], str) else 0
    return out


def strip_images(value: Any) -> tuple[Any, str | None]:
    """(value without base64 pictures, the last picture found) so pictures never reach text or the log."""
    found: list[str] = []

    def walk(v: Any) -> Any:
        if isinstance(v, dict):
            out = {}
            for k, x in v.items():
                if k in IMAGE_KEYS and isinstance(x, str):
                    found.append(x)
                    out[k] = f"<{len(x) * 3 // 4} bytes of PNG, not shown as text>"
                else:
                    out[k] = walk(x)
            return out
        if isinstance(v, list):
            return [walk(x) for x in v]
        return v
    return walk(value), (found[-1] if found else None)


def clip_json(value: Any, limit: int) -> Any:
    """`value` if its JSON is within `limit` characters, else a string with its head."""
    text = json.dumps(value, ensure_ascii=False, default=str)
    if len(text) <= limit:
        return value
    return text[:limit] + f"... [{len(text) - limit} more characters cut]"


def json_object(value: Any, limit: int) -> dict[str, Any]:
    """A JSON object within `limit` characters: `value` itself, or {"clipped": <its head>}."""
    clipped = clip_json(value, limit)
    return clipped if isinstance(clipped, dict) else {"clipped": clipped}


@dataclass(frozen=True)
class Caller:
    """Who is calling: the task, its run and founder, and the tools it may use."""
    run_id: str
    task_id: str
    agent: str
    founder_id: str
    business_id: str | None
    operator: bool
    tools: frozenset[str]
    cancel: threading.Event = field(default_factory=threading.Event, compare=False)


@dataclass
class Outcome:
    """What one call came to. `status`: ok, error, approval, die, park (wait for child tasks)."""
    status: str
    call_id: str
    tool: str
    result: dict[str, Any] | None = None
    error: str | None = None
    approval: dict[str, Any] | None = None     # kind, title, detail, payload, action
    park_on: list[str] | None = None
    retry_after: float | None = None
    changed: bool = False
    observation: dict[str, Any] | None = None  # {"source", "text"} for the per-turn block
    image_b64: str | None = None
    park_goal: dict[str, Any] | None = None    # {"goal_id", "deadline"}: wait for a v4 business goal
    #: The kernel's word that a device this task held before was held by another task in between.
    notice: str | None = None
    #: The call itself was malformed (unknown tool, arguments not an object or not matching the schema).
    malformed: bool = False
    #: The device the call used broke (its handler crashed, or the device reports its session gone): recovery.
    lost_device: str | None = None

    def message_body(self) -> dict[str, Any]:
        """What the model reads for this call."""
        if self.status == "ok":
            body: dict[str, Any] = {"ok": True, "result": self.result}
        elif self.status == "approval":
            body = {"ok": False, "status": "waiting_for_approval", "error": self.error}
        else:
            body = {"ok": False, "error": self.error}
        if self.notice:
            body["notice"] = self.notice
        return body


class ParkForChildren(Exception):
    """Raised by task.wait when some children are still running: the task parks until they finish."""

    def __init__(self, task_ids: list[str]):
        super().__init__(", ".join(task_ids))
        self.task_ids = task_ids


class ParkForGoal(Exception):
    """Raised by business.goal when the v4 goal it started is still running: the task parks (giving up its
    thread) and resumes when the goal settles, or at `deadline` (time.time()) with its status then."""

    def __init__(self, goal_id: str, status: str, deadline: float):
        super().__init__(goal_id)
        self.goal_id, self.status, self.deadline = goal_id, status, deadline


@dataclass
class Entry:
    spec: ToolSpec
    #: () -> (available, reason); checked on every call and in the catalogue.
    availability: Callable[[], tuple[bool, str | None]] = lambda: (True, None)
    operators_only: bool = False
    #: (args) -> True when this call needs the operator gate (desktop tools in drive mode).
    gate: Callable[[dict[str, Any]], bool] | None = None
    #: Observation source for the per-turn block ("desktop" or "browser"), or None.
    device: str | None = None
    #: Only these agents may call it (phone.notify: the comms graph's phone senders); None: anyone granted it.
    senders: frozenset[str] | None = None

    def available(self) -> tuple[bool, str | None]:
        try:
            return self.availability()
        except Exception as exc:  # noqa: BLE001 - an availability probe must never break a run
            return False, f"{type(exc).__name__}: {exc}"


class Effects:
    """This process's executor for outbox rows: claims exactly the rows its own callers staged.

    A caller registers its key, stages the row (in the transaction of its tool_started event) and claims it.
    `claim` takes the oldest staged rows; a row whose key no caller here is waiting for was staged by a process
    that is gone and is marked failed, never run."""

    def __init__(self, kernel: Kernel, executor: str):
        self.kernel, self.executor = kernel, executor
        self._lock = threading.Lock()
        self._waiting: set[str] = set()
        self._claimed: set[str] = set()

    def expect(self, key: str) -> None:
        with self._lock:
            self._waiting.add(key)

    def claim(self, key: str, timeout: float = 10.0) -> None:
        deadline = time.monotonic() + timeout
        while True:
            with self._lock:
                if key in self._claimed:
                    self._claimed.discard(key)
                    self._waiting.discard(key)
                    return
                items: list[OutboxItem] = self.kernel.outbox.claim(self.executor, 50)
                for it in items:
                    if it.idem_key in self._waiting:
                        self._claimed.add(it.idem_key)
                    else:
                        self.kernel.outbox.mark_failed(it.idem_key, self.executor,
                                                       "staged by an earlier server process; never run")
            if time.monotonic() > deadline:
                raise ToolError("the effect could not be claimed in time; it was not run")
            if not items:
                time.sleep(0.005)

    def done(self, key: str, result: Any) -> None:
        self.kernel.outbox.mark_done(key, self.executor, clip_json(result, 4000))

    def failed(self, key: str, error: str) -> None:
        self.kernel.outbox.mark_failed(key, self.executor, error[:2000])


class Registry:
    def __init__(self, kernel: Kernel, executor: str):
        self.kernel = kernel
        self.effects = Effects(kernel, executor)
        self._entries: dict[str, Entry] = {}
        self._registered: set[str] = set()
        self._held: dict[str, dict[str, int]] = {}         # task -> kernel resource id -> fence
        self._seen: dict[str, dict[str, int]] = {}         # task -> kernel resource id -> last fence it held
        self._last_image: dict[tuple[str, str], str] = {}   # (task, device) -> digest of the last picture
        self._lock = threading.Lock()
        #: (caller, spec, result) -> result: runs after a handler succeeds (the runtime's Reader on page text).
        self.post: Callable[[Caller, ToolSpec, dict[str, Any]], dict[str, Any]] | None = None

    # ---- contents -------------------------------------------------------------------------------

    def add(self, spec: ToolSpec, **kw: Any) -> None:
        if spec.name in self._entries:
            raise ValueError(f"tool {spec.name} is registered twice")
        kw.setdefault("operators_only", spec.group in OPERATOR_GROUPS)
        self._entries[spec.name] = Entry(spec, **kw)

    def schemas(self, names: Iterable[str]) -> dict[str, dict[str, Any]]:
        """Input schemas by tool name (the loop's tool-call repair)."""
        return {n: self._entries[n].spec.input_schema for n in names if n in self._entries}

    def names(self) -> list[str]:
        return list(self._entries)

    def get(self, name: str) -> Entry:
        return self._entries[name]

    def describe(self, operator: bool) -> list[dict[str, Any]]:
        """The catalogue's tool list: name, group, tier, description, hints, input_schema, available."""
        out = []
        for e in self._entries.values():
            ok, reason = e.available()
            if ok and e.operators_only and not operator:
                ok, reason = False, "only for operators (FF_AGENT_OPERATORS)"
            s = e.spec
            out.append({"name": s.name, "group": s.group, "tier": s.tier, "description": s.description,
                        "hints": {"read_only": s.hints.read_only, "destructive": s.hints.destructive,
                                  "idempotent": s.hints.idempotent, "open_world": s.hints.open_world},
                        "input_schema": s.input_schema, "available": ok, "reason": reason})
        return out

    def model_tools(self, names: Iterable[str], operator: bool) -> list[dict[str, Any]]:
        """Schemas for the model, in the agent's stable order, with availability for the prompt's tool list.
        Unavailable tools stay listed (so the prompt prefix stays stable) and are refused when called."""
        out = []
        for name in names:
            e = self._entries[name]
            ok, reason = e.available()
            if ok and e.operators_only and not operator:
                ok, reason = False, "only for operators"
            out.append({"name": name, "description": e.spec.description, "input_schema": e.spec.input_schema,
                        "tier": e.spec.tier, "group": e.spec.group, "available": ok, "reason": reason})
        return out

    # ---- leases ---------------------------------------------------------------------------------

    def _register(self, kid: str) -> None:
        if kid in self._registered:
            return
        kind = kid.split(":", 1)[0]
        rank = RANKS.get(kind, 60)
        self.kernel.leases.register_resource(kid, kind=kind, rank=rank)
        self._registered.add(kid)

    def held(self, task_id: str) -> dict[str, int]:
        with self._lock:
            return dict(self._held.get(task_id, {}))

    def release(self, task_id: str) -> list[str]:
        """Give up every lease of the task (when it parks or ends)."""
        with self._lock:
            self._held.pop(task_id, None)
            for key in [k for k in self._last_image if k[0] == task_id]:
                self._last_image.pop(key, None)
        return self.kernel.leases.release(task_id)

    def forget(self, task_id: str) -> list[str]:
        """The task ended: give up its leases and drop what this registry remembers of it."""
        with self._lock:
            self._seen.pop(task_id, None)
        return self.release(task_id)

    # ---- heartbeat: leases outlive slow model turns and long tool calls ---------------------------

    def renew_task(self, task_id: str) -> None:
        """Renew every lease the task holds now (keeps their fences); drops the ones it lost."""
        held = self.held(task_id)
        if not held:
            return
        try:
            self.kernel.leases.renew(task_id, list(held))
        except LeaseError:
            with self._lock:   # one expired in between; the next call re-acquires it with a new fence
                live = {lv.resource_id for lv in self.kernel.leases.leases(task_id)}
                if task_id in self._held:
                    self._held[task_id] = {k: v for k, v in self._held[task_id].items() if k in live}
        except Exception:  # noqa: BLE001 - a heartbeat must never break the task (the DB may be closing)
            log.debug("lease heartbeat of %s failed", task_id, exc_info=True)

    @contextlib.contextmanager
    def heartbeat(self, task_id: str, interval: float | None = None) -> Iterator[None]:
        """While the block runs (a task's slice: its model calls and tool handlers), renew the task's leases
        every TTL/3 from a thread of its own, so a long model turn or a 180 s command keeps its devices."""
        every = interval if interval is not None else max(0.01, self.kernel.laws.lease_ttl_seconds / 3)
        stop = threading.Event()

        def beat() -> None:
            while not stop.wait(every):
                self.renew_task(task_id)
        t = threading.Thread(target=beat, name=f"lease-heartbeat-{task_id}", daemon=True)
        t.start()
        try:
            yield
        finally:
            stop.set()
            t.join(timeout=2.0)

    def _acquire(self, caller: Caller, rids: tuple[str, ...]) -> tuple[dict[str, int], list[str]]:
        """Lease `rids` for the caller; returns (fences by the spec's ids, the ids another task held since this one
        last did). Raises Die/LeaseTimeout (LeaseError)."""
        kids = {rid: kernel_resource_id(rid) for rid in rids}
        for kid in kids.values():
            self._register(kid)
        me = self.kernel.tasks.get(caller.task_id)
        for rid, kid in kids.items():
            holder = self.kernel.leases.holder(kid)
            if holder is not None and holder.task_id != caller.task_id:
                other = self.kernel.tasks.get(holder.task_id)
                self._event(caller, "lease_wait", {"resource": rid, "holder_task": holder.task_id,
                                                   "holder_agent": other.agent, "older": me.birth < other.birth,
                                                   "rule": "wait (older)" if me.birth < other.birth
                                                   else "die (younger)"})
        grant = self.kernel.leases.acquire(caller.task_id, list(kids.values()))
        with self._lock:
            held = self._held.setdefault(caller.task_id, {})
            new = {kid: f for kid, f in grant.fences.items() if held.get(kid) != f}
            held.update(grant.fences)
            seen = self._seen.setdefault(caller.task_id, {})
            # Fences go up by one per grant: a jump of more than one means another task held it in between.
            others = [rid for rid, kid in kids.items() if kid in seen and grant.fences[kid] > seen[kid] + 1]
            seen.update(grant.fences)
        if new:
            data: dict[str, Any] = {"resources": [r for r, k in kids.items() if k in new],
                                    "fences": {r: grant.fences[k] for r, k in kids.items() if k in new}}
            if others:
                data["held_by_others_since"] = others
            self._event(caller, "lease_acquired", data)
        return {rid: grant.fences[kid] for rid, kid in kids.items()}, others

    def _renew(self, caller: Caller) -> None:
        self.renew_task(caller.task_id)

    # ---- calls ----------------------------------------------------------------------------------

    def execute(self, caller: Caller, call: Mapping[str, Any], *, approved: bool = False,
                answer: str | None = None) -> Outcome:
        """Run one tool call for `caller`. Never raises for anything the model or a device did wrong."""
        call_id, name, args = str(call.get("id") or ""), str(call.get("name") or ""), call.get("arguments")
        refused = self._precheck(caller, call_id, name, args)
        if refused is not None:
            return refused
        assert isinstance(args, dict)
        entry = self._entries[name]
        spec = entry.spec
        try:
            self.kernel.tasks.charge(caller.task_id, tool_calls=1)
        except BudgetExceeded as exc:
            return self._refuse(caller, call_id, name, f"the tool-call budget is used up ({exc.dimension}); "
                                                       "finish now with what you have")
        except TaskStateError as exc:
            return self._refuse(caller, call_id, name, str(exc))
        if spec.tier == "T2" and not approved:
            return self._approval(caller, call_id, spec, args, None)
        try:
            fences, others = self._acquire(caller, spec.resource_ids(args)) if spec.resource_ids(args) else ({}, [])
        except (Die, LeaseTimeout) as exc:
            self._refund_call(caller)
            kind = "die" if isinstance(exc, Die) else "lease_timeout"
            data: dict[str, Any] = {"tool": name, "call_id": call_id, "reason": str(exc)}
            if isinstance(exc, DeadlockAbort):
                data["cycle"] = exc.cycle
            if isinstance(exc, Die):
                data.update(resource=exc.resource_id, holder_task=exc.holder_task_id)
            self._event(caller, kind, data)
            with self._lock:
                self._held.pop(caller.task_id, None)
            return Outcome("die", call_id, name, error=str(exc), retry_after=0.2)
        out = self._run(caller, entry, call_id, args, fences, approved, answer)
        if others:
            out.notice = (f"{', '.join(others)} was used by another task since you last held it: the device may "
                          "have changed. Look again (a screenshot, a page snapshot or a read) before you act on "
                          "what you saw earlier.")
        return out

    def _precheck(self, caller: Caller, call_id: str, name: str, args: Any) -> Outcome | None:
        entry = self._entries.get(name)
        if entry is None or name not in caller.tools:
            mine = ", ".join(sorted(caller.tools)) or "none"
            return self._refuse(caller, call_id, name, f"{name!r} is not one of your tools (yours: {mine})",
                                malformed=True)
        if entry.senders is not None and caller.agent not in entry.senders:
            return self._refuse(caller, call_id, name, f"only {', '.join(sorted(entry.senders))} may use {name}")
        ok, reason = entry.available()
        if not ok:
            return self._refuse(caller, call_id, name, f"{name} is not available now: {reason}")
        if not isinstance(args, dict):
            return self._refuse(caller, call_id, name, "the arguments must be one JSON object", malformed=True)
        if (entry.operators_only or (entry.gate is not None and entry.gate(args))) and not caller.operator:
            return self._refuse(caller, call_id, name, f"{name} is only for operators (FF_AGENT_OPERATORS); "
                                                       "this founder is not one")
        try:
            validate(entry.spec.input_schema, args)
        except ToolFault as exc:
            schema = entry.spec.input_schema
            need = ", ".join(schema.get("required", [])) or "none"
            props = ", ".join(schema.get("properties", {})) or "none"
            return self._refuse(caller, call_id, name, f"invalid arguments: {exc}. Required: {need}. "
                                                       f"Allowed: {props}. Fix the call and try again.",
                                malformed=True)
        return None

    def _refund_call(self, caller: Caller) -> None:
        try:
            self.kernel.tasks.refund(caller.task_id, tool_calls=1)
        except Exception:  # noqa: BLE001 - a refund is best effort
            pass

    def _approval(self, caller: Caller, call_id: str, spec: ToolSpec, args: dict[str, Any],
                  needs: NeedsApproval | None) -> Outcome:
        self._refund_call(caller)   # charged again when it runs after her yes
        shown = shown_args(spec.name, args)
        title = needs.title if needs else f"{caller.agent}: run {spec.name}?"
        detail = needs.detail if needs else (f"{caller.agent} wants to call {spec.name} ({spec.description.split('. ')[0]}).\n"
                                             f"Arguments: {json.dumps(shown, ensure_ascii=False)[:1500]}")
        kind = (needs.kind if needs and needs.kind else
                APPROVAL_KINDS.get(spec.group, "web_request" if spec.hints.open_world else "file_change"))
        # A handler's own payload fields (a terminal command she approves) are shown as given; secrets in them
        # are still redacted, and they never replace the tool and its shown arguments.
        extra = {k: v for k, v in redact(needs.payload).items() if k not in ("tool", "args")} if needs else {}
        approval = {"kind": kind, "title": title[:200], "detail": detail,
                    "payload": {"tool": spec.name, "args": shown, **extra},
                    "action": {"type": "v5_tool", "task_id": caller.task_id, "call_id": call_id, "tool": spec.name}}
        return Outcome("approval", call_id, spec.name, approval=approval,
                       error="this call waits for her yes; the task goes on when she decides")

    def _run(self, caller: Caller, entry: Entry, call_id: str, args: dict[str, Any], fences: dict[str, int],
             approved: bool, answer: str | None = None) -> Outcome:
        spec = entry.spec
        open_world = spec.hints.open_world
        key = None
        with self.kernel.transaction() as c:
            ev = self.kernel.events.append(caller.run_id, "tool_started", task_id=caller.task_id, agent=caller.agent,
                                           conn=c, data={"call_id": call_id, "tool": spec.name, "tier": spec.tier,
                                                         "approved": approved, "fences": fences,
                                                         "arguments": clip_json(shown_args(spec.name, args), 2000)})
            if open_world:
                key = idem_key(caller.run_id, caller.task_id, ev.seq)
                self.effects.expect(key)
                self.kernel.outbox.stage(key, spec.name, json_object(shown_args(spec.name, args), 4000),
                                         run_id=caller.run_id, task_id=caller.task_id, conn=c)
        self.kernel.db.notifier.notify(self.kernel.events.topic(caller.run_id))
        started = time.monotonic()
        cause = ev.seq   # every observation and result names the call that caused it
        ctx = ToolContext(run_id=caller.run_id, task_id=caller.task_id, agent=caller.agent, approved=approved,
                          fences=fences, cancel=caller.cancel, answer=answer,
                          emit=lambda kind, data: self._emit(caller, kind, data, cause))
        try:
            if key is not None:
                self.effects.claim(key)
            result = spec.handler(ctx, args)
        except NeedsApproval as needs:
            if key is not None:
                self.effects.failed(key, "waits for her approval; not run")
            self._finished(caller, call_id, spec.name, started, ok=False, status="needs_approval",
                           error=needs.title, cause=cause)
            return self._approval(caller, call_id, spec, args, needs)
        except ParkForChildren as park:
            self._finished(caller, call_id, spec.name, started, ok=True, status="waiting_for_children",
                           result={"waiting_for": park.task_ids}, cause=cause)
            return Outcome("park", call_id, spec.name, park_on=park.task_ids)
        except ParkForGoal as park:
            self._finished(caller, call_id, spec.name, started, ok=True, status="waiting_for_goal",
                           result={"goal_id": park.goal_id, "status": park.status}, cause=cause)
            return Outcome("park", call_id, spec.name, park_goal={"goal_id": park.goal_id, "deadline": park.deadline})
        except ToolError as exc:
            if key is not None:
                self.effects.failed(key, str(exc))
            self._finished(caller, call_id, spec.name, started, ok=False, error=str(exc), cause=cause)
            self._renew(caller)
            lost = entry.device if entry.device and DEVICE_GONE.search(str(exc)) else None
            return Outcome("error", call_id, spec.name, error=str(exc), lost_device=lost)
        except Exception as exc:  # noqa: BLE001 - a bug in a handler is an error result, not a dead run
            log.exception("tool %s failed", spec.name)
            msg = f"internal error in {spec.name} ({type(exc).__name__}: {str(exc)[:300]})"
            if key is not None:
                self.effects.failed(key, msg)
            self._finished(caller, call_id, spec.name, started, ok=False, error=msg, cause=cause)
            return Outcome("error", call_id, spec.name, error=msg, lost_device=entry.device)
        if not isinstance(result, dict):
            result = {"value": result}
        if self.post is not None:
            result = self.post(caller, spec, result)
        text_result, image = strip_images(result)
        if key is not None:
            self.effects.done(key, text_result)
        changed = self._changed(caller, entry, result, image)
        if entry.device == "desktop" and isinstance(text_result, dict):
            text_result["changed"] = changed
        self._finished(caller, call_id, spec.name, started, ok=True, result=text_result, cause=cause)
        self._renew(caller)
        return Outcome("ok", call_id, spec.name, result=json_object(text_result, RESULT_LIMIT),
                       changed=changed, observation=self._observation(entry, text_result), image_b64=image)

    def _changed(self, caller: Caller, entry: Entry, result: dict[str, Any], image: str | None) -> bool:
        """Did the device state change? The browser reports it; for the desktop, the picture differs."""
        if entry.device == "browser":
            return bool(result.get("changed"))
        if entry.device == "desktop" and image is not None:
            digest = hashlib.sha256(image.encode()).hexdigest()
            k = (caller.task_id, "desktop")
            with self._lock:
                before = self._last_image.get(k)
                self._last_image[k] = digest
            if before is None:   # the task's first picture: an action changed something, a look did not
                return not entry.spec.hints.read_only
            return before != digest
        return False

    @staticmethod
    def _observation(entry: Entry, result: dict[str, Any]) -> dict[str, Any] | None:
        if entry.device == "browser" and "state_text" in result:
            return {"source": "browser", "text": str(result["state_text"])[:6000]}
        if entry.device == "desktop" and "marks" in result:
            marks = result.get("marks") or []
            lines = [f"mode={result.get('mode')} paused={result.get('paused')} size={result.get('width')}x"
                     f"{result.get('height')} cursor={result.get('cursor')} changed={result.get('changed')}",
                     f"active window: {json.dumps(result.get('active_window'), ensure_ascii=False)}",
                     f"last action: {result.get('action')}"]
            lines += [f"[{m.get('id')}] {m.get('role')} {json.dumps(m.get('name'), ensure_ascii=False)} "
                      f"bbox={m.get('bbox')}" for m in marks[:40]]
            lines += [f"note: {n}" for n in result.get("notes") or []]
            return {"source": "desktop", "text": "\n".join(lines)}
        return None

    # ---- events ---------------------------------------------------------------------------------

    def _refuse(self, caller: Caller, call_id: str, name: str, reason: str, *, malformed: bool = False) -> Outcome:
        self._event(caller, "tool_refused", {"call_id": call_id, "tool": name, "reason": reason})
        return Outcome("error", call_id, name, error=reason, malformed=malformed)

    def _finished(self, caller: Caller, call_id: str, tool: str, started: float, *, ok: bool,
                  result: Any = None, error: str | None = None, status: str | None = None,
                  cause: int | None = None) -> None:
        data: dict[str, Any] = {"call_id": call_id, "tool": tool, "ok": ok,
                                "ms": int((time.monotonic() - started) * 1000)}
        if status:
            data["status"] = status
        if ok:
            data["result"] = clip_json(redact(result), EVENT_LIMIT)
        else:
            data["error"] = (error or "")[:2000]
        self._event(caller, "tool_finished", data, cause)

    def _emit(self, caller: Caller, kind: str, data: dict[str, Any], cause: int | None = None) -> None:
        safe, _ = strip_images(data)
        self._event(caller, kind[:40], json_object(redact(safe), EVENT_LIMIT), cause)

    def _event(self, caller: Caller, kind: str, data: dict[str, Any], cause: int | None = None) -> None:
        try:
            self.kernel.events.append(caller.run_id, kind, task_id=caller.task_id, agent=caller.agent, data=data,
                                      cause_seq=cause)
            if hasattr(self,'audit'):self.audit(caller,kind,data)
        except Exception:  # noqa: BLE001 - the log must never break a tool call
            log.exception("could not log %s", kind)

"""The founder's controls over the office (docs/V1_01_API.md): live state, pause and resume, the H flag, chat
while an agent works, availability, slash commands, the route preview, cost, reports, voice and the phone.

Privacy: the live view shows every agent's status, but a task's run, goal and last line only to the founder whose
run it is (operators see all). Chat replies come from the small tier with the agent's goal board, current step and
last events; the text also becomes a founder note on the agent's next step. Chat is rate-limited per founder
(FF_CHAT_PER_MIN, default 12, and at most one message every 2 seconds).
"""
from __future__ import annotations

import contextvars
import json
import os
import re
import threading
import time
from collections import deque
from typing import TYPE_CHECKING, Any, Mapping

from ff.agentsys.providers import first_json_object
from ff.agentsys.store import new_id
from ff.store import Conflict, Forbidden, NotFound, StoreError

_BUSINESS: contextvars.ContextVar[str | None] = contextvars.ContextVar("ff_command_business", default=None)


if TYPE_CHECKING:
    from .runtime import Runtime

CHAT_TIER = "small"
CHATTER = "Chatter"
MIN_GAP_S = 2.0
CONTENT_TYPES = {"jpg":"image/jpeg","eml":"message/rfc822","zip": "application/zip", "md": "text/markdown; charset=utf-8", "csv": "text/csv; charset=utf-8", "pdf": "application/pdf",
                 "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                 "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                 "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation"}
COMMANDS = ("relay", "project", "go", "call", "ask", "assign", "pause", "resume", "stop", "status", "goals", "inbox", "team", "route",
            "cost", "help", "pin", "unpin")
HELP = {
    "relay": "/relay Engineering Lead -> Backend Builder | Review the API (founder-directed)",
    "project": "/project stock UrbanThread — offline ZIP in your inbox. Also tasks or landing.",
    "go": "/go <agent>: take me to the agent (says if it is busy, paused or offline)",
    "call": "/call <agent>: the agent walks to you if it is free",
    "ask": "/ask <agent> <text>: ask the agent while it works (a short reply; your words reach its next step)",
    "assign": "/assign <agent> <task>: give the agent this task directly",
    "pin": "/pin <agent> <task>: the agent takes only this task until /unpin",
    "unpin": "/unpin <agent>: the agent takes other work again",
    "pause": "/pause <agent>: hold the agent before its next step", "resume": "/resume <agent>: let it go on",
    "stop": "/stop <run id>: stop a run", "status": "/status: your runs and who is working",
    "goals": "/goals <agent>: the agent's goal board", "inbox": "/inbox: your reports and waiting approvals",
    "team": "/team <name>: a team and what each member is doing",
    "route": "/route <text>: where a request would go and what it would cost (nothing starts)",
    "cost": "/cost: tokens and tool calls today, by agent", "help": "/help: this list",
}


class CommandError(StoreError):
    code, status = "runtime.command", 400


class RateLimited(StoreError):
    code, status = "runtime.rate_limited", 429


class Controls:
    def __init__(self, rt: "Runtime", env: Mapping[str, str] | None = None):
        e = os.environ if env is None else env
        self.rt = rt
        self.per_min = max(1, int(e.get("FF_CHAT_PER_MIN", "12")))
        self.voice_replies = e.get("FF_VOICE_REPLIES", "0") == "1"
        self._chats: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._whisper: Any = None
        self._env = e

    # ---- helpers --------------------------------------------------------------------------------

    def agent(self, name: str) -> str:
        """The roster name `name` means (case, spaces, `_` and `-` do not matter), or NotFound."""
        want = re.sub(r"[\s_-]+", " ", name.strip()).casefold()
        for n, d in self.rt.defs.items():
            if not d.system and re.sub(r"[\s_-]+", " ", n).casefold() == want:
                return n
        raise NotFound(f"there is no agent called {name.strip()!r}")

    def _mine(self, founder_id: str, run_id: str | None) -> bool:
        if run_id is None:
            return False
        if self.rt.config.is_operator(founder_id):
            return True
        run = self.rt.store.run(run_id)
        return run is not None and run.founder_id == founder_id

    def _run_events(self, run_id: str, agent: str) -> list[dict[str, Any]]:
        out = []
        for e in self.rt.kernel.events.read(run_id, 0, 1000):
            if e.agent == agent and e.kind in ("tool_finished", "model_called", "goal_checked", "recovery",
                                               "message_sent", "approval_requested", "task_started"):
                out.append({"kind": e.kind, "tool": e.data.get("tool"), "ok": e.data.get("ok"),
                            "drift": e.data.get("drift"), "action": e.data.get("action")})
        return [{k: v for k, v in item.items() if v is not None} for item in out[-6:]]

    # ---- live state -----------------------------------------------------------------------------

    def live(self, founder_id: str) -> list[dict[str, Any]]:
        rows = self.rt.office.live()
        for r in rows:
            if r["run_id"] and not self._mine(founder_id, r["run_id"]):
                r.update(run_id=None, task_id=None, goal=None, last_line="")
        return rows

    def wake(self, agent: str) -> int:
        """Schedule every task of the agent that is parked on a pause; how many."""
        n = 0
        for run in self.rt.store.active_runs():
            for row in self.rt.store.run_loops(run.id):
                if row.agent == agent and row.status == "parked" and (row.park or {}).get("kind") == "paused":
                    self.rt.event(row, "resumed", {"agent": agent})
                    self.rt.schedule(row.task_id)
                    n += 1
        return n

    def pause(self, name: str) -> dict[str, Any]:
        agent = self.agent(name)
        self.rt.office_store.set_control(agent, paused=True)
        return {"status": "paused", "agent": agent}

    def resume(self, name: str) -> dict[str, Any]:
        agent = self.agent(name)
        self.rt.office_store.set_control(agent, paused=False)
        woke = self.wake(agent)
        return {"status": "resumed", "agent": agent, "tasks_resumed": woke}

    def flag(self, name: str, note: str | None, founder_id: str) -> dict[str, Any]:
        agent = self.agent(name)
        flag_id = new_id("flag")
        self.rt.office_store.set_control(agent, paused=True, flag={"id": flag_id, "note": (note or "")[:1000],
                                                                   "pending": True, "founder_id": founder_id})
        return {"status": "paused", "flag_id": flag_id}

    def availability(self, name: str) -> dict[str, Any]:
        try:
            agent = self.agent(name)
        except NotFound:
            return {"available": False, "status": "unknown", "reason": "unknown_agent"}
        return self.rt.office.availability(agent)

    # ---- chat -----------------------------------------------------------------------------------

    def _rate(self, founder_id: str) -> None:
        now = time.monotonic()
        with self._lock:
            q = self._chats.setdefault(founder_id, deque())
            while q and now - q[0] > 60:
                q.popleft()
            if q and now - q[-1] < MIN_GAP_S:
                raise RateLimited(f"one message every {MIN_GAP_S:.0f} seconds; try again in a moment")
            if len(q) >= self.per_min:
                raise RateLimited(f"at most {self.per_min} messages a minute; try again shortly")
            q.append(now)

    def chat(self, name: str, text: str, founder_id: str) -> dict[str, Any]:
        agent = self.agent(name)
        if agent == "Personal Agent":
            return {"reply": "Open Forge Voice Drive → Personal Agent to review a local field request. Do not send personal details in chat.", "voice": False, "noted": False}
        self._rate(founder_id)
        mine = [r for r in self.rt.office.live() if r["agent"] == agent and r["task_id"]
                and self._mine(founder_id, r["run_id"])]
        current = mine[0] if mine else None
        context: dict[str, Any] = {"agent": agent, "role": self.rt.defs[agent].description,
                                   "status": current["status"] if current else "idle",
                                   "goal": current["goal"] if current else None,
                                   "last_line": current["last_line"] if current else "",
                                   "last_events": self._run_events(current["run_id"], agent) if current else []}
        messages = [{"role": "system", "content": f"# Agent: {CHATTER}\nYou are {agent} in Forge Voice Drive, "
                     "answering the founder while you work. Reply in one or two short, plain sentences, in her "
                     "language, from the context only: what you are doing now and what is next. Never claim work "
                     'the context does not show. Answer as JSON {"reply": "..."}. Her message is in <founder>.'},
                    {"role": "user", "content": "<context>" + json.dumps(context, ensure_ascii=False, default=str)
                     + "</context>\n<founder>" + text[:1000].replace("<", "&lt;") + "</founder>"}]
        row = self.rt.store.loop(current["task_id"]) if current else None
        try:
            if row is not None:
                raw = self.rt.complete_for(row, CHATTER, CHAT_TIER, messages)
            else:
                result = self.rt.models.complete(agent=CHATTER, tier=CHAT_TIER, messages=messages, tools=[],
                                                 max_tokens=min(1024, self.rt.models.settings.max_tokens))
                self.rt.office_store.add_usage(agent, tokens=result.tokens_in + result.tokens_out)
                raw = result.content or ""
            reply = str((first_json_object(raw) or {}).get("reply") or raw).strip()[:600]
        except Exception as exc:  # noqa: BLE001 - a chat that cannot reach the model says so; the note still counts
            reply = f"I can't answer right now ({type(exc).__name__}); I'll read your note at my next step."
        noted = False
        if current is not None:
            noted = self.rt.office_store.add_note(current["task_id"], {"kind": "founder_note", "text": text[:2000],
                                                                       "via": "chat"})
        return {"reply": reply or "...", "voice": self.voice_replies, "noted": noted}

    # ---- cost, reports, voice, phone ------------------------------------------------------------

    def cost(self) -> dict[str, Any]:
        by_agent = self.rt.office_store.usage_on()
        return {"today": {"tokens": sum(a["tokens"] for a in by_agent),
                          "tool_calls": sum(a["tool_calls"] for a in by_agent)},
                "by_agent": by_agent, "limits": {"daily_tokens": self.rt.daily_tokens},
                "circuits": self.rt.models.breaker.state()}

    def reports(self, founder_id: str) -> list[dict[str, Any]]:
        return self.rt.office_store.reports_of(founder_id)

    def report(self, founder_id: str, report_id: str) -> dict[str, Any]:
        rep = self.rt.office_store.report(report_id)
        if rep is None:
            raise NotFound("report not found")
        if rep["founder_id"] != founder_id:
            raise Forbidden("not your report")
        return rep

    def voice(self) -> dict[str, Any]:
        from ff.devices.voice import WhisperTranscriber
        ok, _ = WhisperTranscriber.available()
        return {"stt": "whisper" if ok else "browser", "whisper_available": ok, "languages": ["en", "hi"]}

    def transcribe(self, audio: bytes, lang: str | None) -> dict[str, Any]:
        from ff.devices.voice import WhisperTranscriber
        ok, reason = WhisperTranscriber.available()
        if not ok:
            raise _Unavailable(f"no local Whisper on this server: {reason}")
        if lang not in (None, "", "en", "hi"):
            raise CommandError("lang must be en or hi")
        with self._lock:
            if self._whisper is None:
                self._whisper = WhisperTranscriber(env=self._env)
        # Process in memory. Windows cannot reopen an exclusive NamedTemporaryFile.
        out = self._whisper.transcribe(audio, language=lang or None)
        return {"text": out.get("text", "")}

    def notify_info(self) -> dict[str, Any]:
        n = self.rt.v101.notifier
        channel = getattr(n.channel, "name", None) if n.channel is not None else None
        quiet = n.quiet
        return {"channel": channel or "none", "configured": n.channel is not None,
                "quiet_hours": f"{quiet[0] // 60:02d}:{quiet[0] % 60:02d}-{quiet[1] // 60:02d}:{quiet[1] % 60:02d}"
                if quiet else None}

    def notify_test(self) -> dict[str, Any]:
        from ff.tools.spec import ToolError
        n = self.rt.v101.notifier
        if n.channel is None:
            raise _Unavailable("no phone channel is set up (see FF_NOTIFY_* in .env.example)")
        try:
            n.channel.send("Forge Voice Drive: test", "This is a test message from your Forge Voice Drive office.",
                           "needs_you")
        except ToolError as exc:
            raise _Unavailable(str(exc)) from None
        return {"sent": True}

    # ---- commands -------------------------------------------------------------------------------

    def _split_agent(self, rest: str) -> tuple[str, str]:
        """(agent, the text after its name): the longest leading words that name an agent."""
        parts = rest.split()
        for n in range(min(4, len(parts)), 0, -1):
            try:
                return self.agent(" ".join(parts[:n])), " ".join(parts[n:])
            except NotFound:
                continue
        raise NotFound(f"there is no agent called {' '.join(parts[:2]) or '(none)'!r}")

    def command(self, founder_id: str, text: str, business_id: str | None = None) -> dict[str, Any]:
        # The founder's business rides along to every run a command starts, as POST /v1/runs does.
        token = _BUSINESS.set(business_id)
        try:
            return self._command(founder_id, text)
        finally:
            _BUSINESS.reset(token)

    def _command(self, founder_id: str, text: str) -> dict[str, Any]:
        text = text.strip()
        if not text.startswith("/"):
            run = self.rt.start_run(founder_id, text, _BUSINESS.get(), None)
            return {"ok": True, "kind": "run", "result": run, "message": "Started a run."}
        word, _, rest = text[1:].partition(" ")
        kind, rest = word.lower(), rest.strip()
        if self.rt.production and kind in ("pause","resume","unpin","pin","cost") and not self.rt.config.is_operator(founder_id):
            raise Forbidden("Shared controls and usage require an operator")
        from .factory import parse, COMMANDS as ORDERS, BOXES
        if kind in ORDERS or kind in ("goal","share","note","read"):
            business=_BUSINESS.get()
            if not business:raise CommandError("Select a business first.")
            self.rt.agents.svc.store.authorize(founder_id,business)
            try:
                if kind in ORDERS:
                    result=self.rt.start_run(founder_id,text,business,None,order=parse(text))
                    return {"ok":True,"kind":"run","result":result,"message":"Company order queued"}
                box,_,body=rest.partition(" ")
                if kind=="share":box,body="shared",rest
                if box not in BOXES:raise ValueError("Choose "+", ".join(BOXES))
                if kind=="read":
                    rows=self.rt.factory.rows(founder_id,business,box,["goal","note","result"],limit=5)
                    return {"ok":True,"kind":kind,"result":{},"message":"\n".join(r["body"] for r in rows) or "Empty"}
                if not body.strip() or len(body)>1000:raise ValueError("Write 1–1000 characters.")
                with self.rt.office_store.tx() as c:
                    self.rt.factory.write(c,founder_id,business,box,"goal" if kind=="goal" else "note","Founder",body)
                return {"ok":True,"kind":kind,"result":{},"message":"Saved to "+BOXES[box]}
            except ValueError as exc:
                return {"ok":False,"kind":kind,"result":{},"message":str(exc)}
        if kind not in COMMANDS:
            # team slash commands (/code, /finance ...) are routing L0: they start a run
            from .router import SLASH
            if "/" + kind in SLASH:
                run = self.rt.start_run(founder_id, text, _BUSINESS.get(), None)
                return {"ok": True, "kind": "run", "result": run, "message": f"Started a run for /{kind}."}
            return {"ok": False, "kind": "help", "result": {"commands": list(HELP.values())},
                    "message": f"unknown command /{kind}; /help lists them"}
        try:
            return getattr(self, f"_cmd_{kind}")(founder_id, rest)
        except (NotFound, Forbidden, CommandError, RateLimited, StoreError) as exc:
            return {"ok": False, "kind": kind, "result": {}, "message": str(exc)}

    def _need(self, rest: str, what: str) -> str:
        if not rest:
            raise CommandError(f"say {what}")
        return rest

    def _where(self, agent: str) -> str:
        from .agents import ROOMS
        d = self.rt.defs[agent]
        room = next(str(r["name"]) for r in ROOMS if r["id"] == d.room)
        return room + (f", {d.bay} bay" if d.bay else "")

    def _cmd_go(self, founder_id: str, rest: str) -> dict[str, Any]:
        agent = self.agent(self._need(rest, "which agent"))
        av = self.availability(agent)
        d = self.rt.defs[agent]
        return {"ok": True, "kind": "go", "result": {"agent": agent, "room": d.room, "bay": d.bay, "visit_desk": True, **av},
                "message": f"Visiting {agent} in {self._where(agent)}. Press E for the desk or hold T to speak."}

    def _cmd_call(self, founder_id: str, rest: str) -> dict[str, Any]:
        agent = self.agent(self._need(rest, "which agent"))
        av = self.availability(agent)
        msg = f"{agent} is walking to you." if av["available"] else f"{agent} cannot come: it is {av['reason']}."
        return {"ok": True, "kind": "call", "result": {"agent": agent, "coming": av["available"], **av}, "message": msg}

    def _cmd_ask(self, founder_id: str, rest: str) -> dict[str, Any]:
        agent, question = self._split_agent(self._need(rest, "the agent and your question"))
        out = self.chat(agent, self._need(question, "your question"), founder_id)
        return {"ok": True, "kind": "ask", "result": {"agent": agent, **out}, "message": f"{agent}: {out['reply']}"}

    def _start(self, founder_id: str, rest: str, kind: str, pin: bool) -> dict[str, Any]:
        agent, task = self._split_agent(self._need(rest, "the agent and the task"))
        run = self.rt.start_run(founder_id, self._need(task, "the task"), _BUSINESS.get(), None, assign=agent, pin=pin)
        how = "pinned to" if pin else "given"
        return {"ok": True, "kind": kind, "result": {"agent": agent, **run}, "message": f"{agent} was {how} the task."}

    def _cmd_assign(self, founder_id: str, rest: str) -> dict[str, Any]:
        return self._start(founder_id, rest, "assign", pin=False)

    def _cmd_pin(self, founder_id: str, rest: str) -> dict[str, Any]:
        return self._start(founder_id, rest, "pin", pin=True)

    def _cmd_unpin(self, founder_id: str, rest: str) -> dict[str, Any]:
        agent = self.agent(self._need(rest, "which agent"))
        self.rt.office_store.set_control(agent, pinned_run=None, pinned_text=None)
        return {"ok": True, "kind": "unpin", "result": {"agent": agent}, "message": f"{agent} takes other work again."}

    def _cmd_pause(self, founder_id: str, rest: str) -> dict[str, Any]:
        out = self.pause(self._need(rest, "which agent"))
        return {"ok": True, "kind": "pause", "result": out, "message": f"{out['agent']} will stop before its next step."}

    def _cmd_resume(self, founder_id: str, rest: str) -> dict[str, Any]:
        out = self.resume(self._need(rest, "which agent"))
        return {"ok": True, "kind": "resume", "result": out, "message": f"{out['agent']} goes on."}

    def _cmd_stop(self, founder_id: str, rest: str) -> dict[str, Any]:
        out = self.rt.cancel(founder_id, self._need(rest, "the run id"))
        return {"ok": True, "kind": "stop", "result": out, "message": f"The run is {out['status']}."}

    def _cmd_status(self, founder_id: str, rest: str) -> dict[str, Any]:
        runs = [r for r in self.rt.runs(founder_id, 20) if r["status"] in ("working", "input_required")]
        working = [r for r in self.live(founder_id) if r["status"] not in ("idle", "offline")]
        return {"ok": True, "kind": "status", "result": {"runs": runs, "agents": working},
                "message": f"{len(runs)} run(s) going; {len(working)} agent copy(ies) busy or paused."}

    def _cmd_goals(self, founder_id: str, rest: str) -> dict[str, Any]:
        agent = self.agent(self._need(rest, "which agent"))
        boards = [{"copy": r["copy"], "status": r["status"], "goal": r["goal"]} for r in self.live(founder_id)
                  if r["agent"] == agent]
        has = [b for b in boards if b["goal"]]
        return {"ok": True, "kind": "goals", "result": {"agent": agent, "boards": boards},
                "message": f"{agent}: " + ("; ".join(b["goal"]["text"][:80] for b in has) if has else "no goal now")}

    def _cmd_inbox(self, founder_id: str, rest: str) -> dict[str, Any]:
        reports = self.reports(founder_id)
        unread = [r for r in reports if not r["read"]]
        pending = self.rt.approvals.approvals(founder_id, "pending", None)
        return {"ok": True, "kind": "inbox", "result": {"reports": reports[:20], "unread": len(unread),
                                                         "approvals_waiting": len(pending)},
                "message": f"{len(unread)} unread report(s)."}

    def _cmd_team(self, founder_id: str, rest: str) -> dict[str, Any]:
        from .agents import teams
        want = self._need(rest, "which team").strip().casefold()
        team = next((t for t in teams(self.rt.defs) if want in (str(t["id"]).casefold(), str(t["name"]).casefold())),
                    None)
        if team is None:
            raise NotFound(f"there is no team called {rest!r}; teams: front, engineering, marketing, finance, operations")
        live = [r for r in self.live(founder_id) if r["agent"] in team["agents"]]
        return {"ok": True, "kind": "team", "result": {**team, "live": live},
                "message": f"{team['name']}: {len(team['agents'])} agents, led by {team['lead']}."}  # type: ignore[arg-type]

    def _cmd_relay(self, founder_id: str, rest: str) -> dict[str, Any]:
        pair, _, text = rest.partition("|")
        left, _, right = pair.partition("->")
        sender, recipient = self.agent(left), self.agent(right)
        text = self._need(text.strip(), "a message after |")
        if not self.rt.comms.allowed(sender, recipient):
            raise CommandError("That route is closed. Allowed recipients: " + ", ".join(self.rt.comms.contacts(sender)))
        brief = f"Founder request via {sender} to {recipient}: {text}"
        run = self.rt.start_run(founder_id, brief, _BUSINESS.get(), None, assign=recipient)
        rid = run["run_id"]
        mid = self.rt.office_store.add_message(rid, None, sender, recipient, "founder relay", text[:200], text, None)
        self.rt.kernel.events.append(rid, "message_sent", agent=sender, data={
            "from": sender, "to": recipient, "summary": text[:200], "kind": "founder relay",
            "message_id": mid, "initiated_by": "founder"})
        return {"ok": True, "kind": "run", "result": run, "message": brief}

    def _cmd_project(self, founder_id: str, rest: str) -> dict[str, Any]:
        from .projects import bundle
        from ff.tools.spec import ToolError
        kind, _, name = rest.partition(" ")
        name = name.strip()
        try:
            data, info = bundle(name, kind.lower())
        except ToolError as exc:
            raise CommandError(str(exc)) from exc
        rid = self.rt.office_store.add_report(founder_id, None, "Scribe", name, "zip", data)
        return {"ok": True, "kind": "inbox", "result": {**info, "report_id": rid},
                "message": "Offline starter ZIP ready in Inbox. Template mode, no model call."}

    def _cmd_route(self, founder_id: str, rest: str) -> dict[str, Any]:
        out = self.route_preview(founder_id, self._need(rest, "the request"), _BUSINESS.get())
        if out.get("refusal"):
            return {"ok":False,"kind":"route","result":out,"message":out["refusal"]}
        if out.get("stations"):
            return {"ok":True,"kind":"route","result":out,"message":" → ".join(out["stations"])}
        where = out.get("agent") or ("a question to you first" if out.get("question") else "nowhere")
        return {"ok": True, "kind": "route", "result": out,
                "message": f"It would go to {where} on the {out.get('tier') or '-'} tier, about "
                           f"{out['estimated_tokens']} tokens."}

    def _cmd_cost(self, founder_id: str, rest: str) -> dict[str, Any]:
        out = self.cost()
        return {"ok": True, "kind": "cost", "result": out,
                "message": f"Today: {out['today']['tokens']} tokens, {out['today']['tool_calls']} tool calls."}

    def _cmd_help(self, founder_id: str, rest: str) -> dict[str, Any]:
        return {"ok": True, "kind": "help", "result": {"commands": list(HELP.values())},
                "message": "Company: /launch /build /post /money /email /goal /share /note /read /floor /terminal /assemble. Commands: " + ", ".join("/" + c for c in COMMANDS)}

    def route_preview(self, founder_id: str, text: str, business_id: str | None = None) -> dict[str, Any]:
        route = self.rt.router.route(text, business_id=business_id, operator=self.rt.config.is_operator(founder_id), ask=True)
        return route.preview()


class _Unavailable(Conflict):
    """A device or channel this server does not have (no local Whisper, no phone channel): HTTP 409."""

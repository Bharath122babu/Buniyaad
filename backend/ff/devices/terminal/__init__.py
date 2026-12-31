"""Terminal device: persistent shell sessions the agent drives and the UI watches.

Usage::

    terminals = SessionManager(root, config=AgentConfig.from_env(), scratch=files.state.scratch)
    tools = terminals.specs()     # terminal.open/run/close (T1), terminal.read/list (T0)
    ...
    terminals.close_all()         # at shutdown

Each session is a shell in the workspace root with a minimal environment: PATH, LANG and LC_ALL from this
process, HOME and TMPDIR set to the session's own temporary folder, and fixed non-secret settings for a
non-interactive terminal (TERM=dumb, PAGER=cat, GIT_PAGER=cat, empty prompts, no history file). No key,
token, database URL or provider setting of this app reaches it.

``terminal.run`` is listed as T1: v4's read-only command shapes run at once (outside the shell, see
:mod:`.policy`); any other command raises :class:`NeedsApproval` showing the exact command, and runs in the
session's shell when the runtime calls again with ``ctx.approved``. With FF_AGENT_ISOLATE_TESTS=1 an
approved Python test run goes to Docker as in v4 and never runs on this computer. Output over 2,000 lines
or 50 KB spills to the run's scratch folder. Each session's resource id is ``terminal:<id>``; a call with a
fencing token older than one already used on it is refused.
"""
from __future__ import annotations

import itertools
import os
import shlex
import tempfile
import threading
from pathlib import Path
from typing import Any

from ff.agentsys.config import AgentConfig
from ff.agentsys.tools.registry import ToolError as V4ToolError
from ff.agentsys.tools.workspace import _isolated, _run_read_only
from ff.tools.fs.paths import Confined
from ff.tools.fs.state import Fences
from ff.tools.fs.truncate import ScratchSpace, truncate_output
from ff.tools.spec import Hints, NeedsApproval, ToolContext, ToolError, ToolSpec
from sovereign.isolation import isolated_python_tests
from sovereign.runtime import RuntimeFault

from .policy import classify
from .process import default_pty, find_shell, spawn
from .session import RingBuffer, Session, clean

MAX_TIMEOUT = 180
ENV_PASS = ("PATH", "LANG", "LC_ALL")
FIXED_ENV = {"TERM": "dumb", "PAGER": "cat", "GIT_PAGER": "cat", "PS1": "", "PS2": "", "HISTFILE": os.devnull}


def shell_env() -> dict[str, str]:
    """The allow-listed environment every session starts from (HOME and TMPDIR are added per session)."""
    return {**{k: os.environ[k] for k in ENV_PASS if k in os.environ}, **FIXED_ENV}


class SessionManager:
    def __init__(self, root: str | Path, *, config: AgentConfig | None = None, scratch: ScratchSpace | None = None,
                 shell: list[str] | None = None, max_sessions: int = 8, use_pty: bool | None = None):
        self.confined = Confined(root)
        self.config = config if config is not None else AgentConfig()
        self.scratch = scratch
        self.shell = shell
        self.max_sessions = max_sessions
        self.use_pty = default_pty() if use_pty is None else use_pty
        self.fences = Fences()
        self._sessions: dict[str, Session] = {}
        self._retired: set[str] = set()   # owners (runs) that ended: their idle sessions may be reclaimed
        self._lock = threading.Lock()
        self._ids = itertools.count(1)

    # -- sessions ------------------------------------------------------------------------------------
    def retire(self, owner: str) -> None:
        """The owner (a run) ended: its sessions stay open for the UI to show, and the oldest idle one is closed
        when a new session would go over the limit."""
        with self._lock:
            self._retired.add(owner)

    def _reclaim(self) -> Session | None:
        """Take out the oldest idle session of a retired owner (caller holds the lock); None if there is none."""
        for sid, sess in sorted(self._sessions.items(), key=lambda kv: kv[1].created):
            if sess.owner in self._retired and not sess.run_lock.locked():
                return self._sessions.pop(sid)
        return None

    def open(self, name: str | None = None, owner: str | None = None) -> Session:
        argv = self.shell or find_shell(self.use_pty)
        reclaimed: Session | None = None
        with self._lock:
            if len(self._sessions) >= self.max_sessions:
                reclaimed = self._reclaim()
            if len(self._sessions) >= self.max_sessions:
                raise ToolError(f"at most {self.max_sessions} terminal sessions may be open; close one first")
            session_id = f"t{next(self._ids)}"
            session = Session(session_id, name or session_id,
                              lambda cwd, env: spawn(argv, cwd, env, self.use_pty),
                              self.confined.root, shell_env(), owner)
            self._sessions[session_id] = session
        if reclaimed is not None:
            reclaimed.close()
        return session

    def get(self, session_id: str) -> Session:
        with self._lock:
            session = self._sessions.get(session_id)
        if session is None:
            raise ToolError(f"no terminal session {session_id!r}; open one with terminal.open or see terminal.list")
        return session

    def close(self, session_id: str) -> None:
        session = self.get(session_id)
        with self._lock:
            self._sessions.pop(session_id, None)
        session.close()

    def close_all(self) -> None:
        with self._lock:
            sessions, self._sessions = list(self._sessions.values()), {}
        for s in sessions:
            s.close()

    def sessions(self) -> list[dict[str, Any]]:
        with self._lock:
            sessions = list(self._sessions.values())
        return [s.info() for s in sessions]

    # -- commands ------------------------------------------------------------------------------------
    def _approval(self, session: Session, command: str, timeout: int, chaining: list[str]) -> NeedsApproval:
        why = (f"It uses {', '.join(chaining)}, so it is not one of the read-only commands that run at once.\n"
               if chaining else "")
        return NeedsApproval(
            "Run this command in the terminal?",
            f"Session: {session.name} ({session.id})\nFolder: {self.confined.root}\nCommand: {command}\n"
            f"Timeout: {timeout} s\n{why}It runs in a persistent shell on this computer and can run any code in "
            "the folder. HOME and TMPDIR are the session's own folder; no keys or settings of this app are "
            "passed.")

    def run(self, ctx: ToolContext, session_id: str, command: str, timeout: int = 60) -> dict[str, Any]:
        if not 1 <= timeout <= MAX_TIMEOUT:
            raise ToolError(f"timeout must be 1-{MAX_TIMEOUT} seconds")
        session = self.get(session_id)
        self.fences.check(ctx, f"terminal:{session_id}")
        decision = classify(command, self.config, self.confined.workspace)
        if not ctx.approved and decision.read_only is None:
            raise self._approval(session, command, timeout, decision.chaining)
        if not session.run_lock.acquire(timeout=min(timeout, 30)):
            raise ToolError(f"terminal session {session_id} is busy with another command")
        try:
            if not ctx.approved:
                mode, result = "read-only", self._outside_shell(ctx, session, command, decision.read_only, timeout)
            elif _isolated(decision.argv, self.config):
                mode, result = "isolated", self._isolated(ctx, session, command)
            else:
                mode, result = "shell", session.run(command, timeout, ctx.cancel)
        finally:
            session.run_lock.release()
        text = clean(result.pop("output"))
        out = truncate_output(text, self.scratch, ctx.run_id, f"terminal-{session_id}")
        result.update(session=session_id, command=command, mode=mode, output=out["text"],
                      truncated=out["truncated"] or bool(result.get("truncated")), spilled_to=out["spilled_to"])
        if result.get("restarted"):
            result["note"] = ("the shell was restarted in the workspace root; its working folder and variables "
                              "were reset")
        ctx.emit("terminal.command", {"session": session_id, "command": command, "mode": mode,
                                      "exit_code": result.get("exit_code"), "timed_out": result.get("timed_out")})
        return result

    def _outside_shell(self, ctx: ToolContext, session: Session, command: str, argv: list[str],
                       timeout: int) -> dict[str, Any]:
        session.note(f"$ {command}    (read-only, run from the workspace root)\n")
        with tempfile.TemporaryDirectory(prefix="ff-terminal-") as home:
            try:
                out = _run_read_only(ctx, self.confined.workspace, argv, timeout, home)
            except (V4ToolError, RuntimeFault) as e:
                raise ToolError(str(e)) from None
        session.note(out["output"] + ("" if out["output"].endswith("\n") or not out["output"] else "\n"))
        return {"exit_code": out["exit_code"], "output": out["output"], "truncated": out["truncated"],
                "ran": shlex.join(argv), "timed_out": False, "restarted": False}

    def _isolated(self, ctx: ToolContext, session: Session, command: str) -> dict[str, Any]:
        session.note(f"$ {command}    (in Docker: {self.config.test_image}, no network)\n")
        try:
            out = isolated_python_tests(self.confined.workspace, ctx.cancel, self.config.test_image)
        except RuntimeFault as e:
            raise ToolError(str(e)) from None
        session.note(out.get("output", "") + "\n")
        return {"exit_code": out.get("exit_code"), "output": out.get("output", ""),
                "truncated": bool(out.get("truncated")), "test_count": out.get("test_count", 0),
                "timed_out": False, "restarted": False}

    # -- tools ---------------------------------------------------------------------------------------
    def specs(self) -> list[ToolSpec]:
        sid = {"type": "string", "minLength": 1, "maxLength": 32}

        def open_handler(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
            return self.open(args.get("name"), ctx.run_id).info()

        def run_handler(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
            return self.run(ctx, args["session"], args["command"], args.get("timeout", 60))

        def read_handler(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
            return {"session": args["session"], **self.get(args["session"]).buffer.read(args.get("after", 0))}

        def close_handler(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
            self.fences.check(ctx, f"terminal:{args['session']}")
            self.close(args["session"])
            return {"session": args["session"], "closed": True}

        def list_handler(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
            return {"sessions": self.sessions()}

        reads = Hints(read_only=True, destructive=False, idempotent=True, open_world=False)
        lease = lambda args: (f"terminal:{args.get('session')}",)
        return [
            ToolSpec("terminal.open", "terminal", "T1",
                     "Open a persistent shell session in the workspace root. Its working folder and variables "
                     "persist between terminal.run calls.",
                     {"type": "object", "additionalProperties": False,
                      "properties": {"name": {"type": "string", "minLength": 1, "maxLength": 40}}},
                     open_handler, Hints(read_only=False, destructive=False, idempotent=False, open_world=False)),
            ToolSpec("terminal.run", "terminal", "T1",
                     "Run a command in a terminal session and return its output and exit code. `git status`, "
                     "`git diff [--stat|--name-only|-U<n>] [paths]` and `ruff check [paths]` run at once from the "
                     "workspace root; every other command, and any command that chains, pipes or redirects, waits "
                     "for the founder's approval of that exact command and then runs in the session's shell. "
                     "timeout is in seconds (default 60, at most 180); on timeout the command is interrupted.",
                     {"type": "object", "additionalProperties": False, "required": ["session", "command"],
                      "properties": {"session": sid, "command": {"type": "string", "minLength": 1, "maxLength": 4000},
                                     "timeout": {"type": "integer", "minimum": 1, "maximum": MAX_TIMEOUT}}},
                     run_handler, Hints(read_only=False, destructive=True, idempotent=False, open_world=True),
                     resources=lease),
            ToolSpec("terminal.read", "terminal", "T0",
                     "Read a session's recent output (what the founder sees), from byte offset 'after'.",
                     {"type": "object", "additionalProperties": False, "required": ["session"],
                      "properties": {"session": sid, "after": {"type": "integer", "minimum": 0}}},
                     read_handler, reads),
            ToolSpec("terminal.close", "terminal", "T1", "Close a terminal session and stop its shell.",
                     {"type": "object", "additionalProperties": False, "required": ["session"],
                      "properties": {"session": sid}},
                     close_handler, Hints(read_only=False, destructive=True, idempotent=True, open_world=False),
                     resources=lease),
            ToolSpec("terminal.list", "terminal", "T0", "List the open terminal sessions.",
                     {"type": "object", "additionalProperties": False, "properties": {}}, list_handler, reads),
        ]


__all__ = ["RingBuffer", "Session", "SessionManager", "shell_env"]

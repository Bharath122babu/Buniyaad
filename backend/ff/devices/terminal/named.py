"""A run's own named terminal session (for example "tests" or "tasks"), opened on first use and reused.

Tools that run fixed commands through the terminal device (``tests.run``, ``editor.run_task``) use their own
session per run, so they never interleave with the agent's ``terminal.run`` commands, and the founder still sees
every command in the terminal panel. The session belongs to the run (its owner), so ``SessionManager.retire``
lets it be reclaimed when the run ends.
"""
from __future__ import annotations

import shlex
import threading
from pathlib import Path
from typing import Any

from ff.tools.spec import ToolContext, ToolError

from . import SessionManager
from .session import Session, clean


class NamedSessions:
    def __init__(self, manager: SessionManager, name: str):
        self.manager = manager
        self.name = name
        self._ids: dict[str, str] = {}
        self._lock = threading.Lock()

    def get(self, ctx: ToolContext) -> Session:
        with self._lock:
            sid = self._ids.get(ctx.run_id)
            if sid is not None:
                try:
                    session = self.manager.get(sid)
                    if not session.closed:
                        return session
                except ToolError:
                    pass
            session = self.manager.open(f"{self.name}", owner=ctx.run_id)
            self._ids[ctx.run_id] = session.id
            return session

    def run(self, ctx: ToolContext, argv: list[str], *, cwd: Path, timeout: float,
            env: dict[str, str] | None = None) -> dict[str, Any]:
        """Run ``argv`` (quoted for the shell, never interpreted) in ``cwd`` in this run's session.

        Returns the session's result with ``output`` cleaned of terminal escapes, plus ``command`` and ``session``."""
        session = self.get(ctx)
        prefix = " ".join(f"{k}={shlex.quote(v)}" for k, v in sorted((env or {}).items()))
        command = f"cd -- {shlex.quote(str(cwd))} && {prefix + ' ' if prefix else ''}{shlex.join(argv)}"
        if not session.run_lock.acquire(timeout=30):
            raise ToolError(f"the {self.name} terminal session is busy with another command")
        try:
            result = session.run(command, timeout, ctx.cancel)
        finally:
            session.run_lock.release()
        result["output"] = clean(result.get("output", ""))
        result.update(command=command, session=session.id)
        ctx.emit("terminal.command", {"session": session.id, "command": command, "mode": self.name,
                                      "exit_code": result.get("exit_code"), "timed_out": result.get("timed_out")})
        return result

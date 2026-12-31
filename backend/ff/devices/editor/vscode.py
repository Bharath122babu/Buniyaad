"""VS Code through its command-line launcher (``code``, ``code-insiders`` or ``codium``).

- open: ``code -r -g <file>:<line>:<col>`` (reuse the window, go to the position)
- diff: ``code -r -d <before> <after>``: the file as it was before this run first changed it (from the
  file tools' before-snapshots) against the file now
- wait: add ``-w`` and block until she closes the editor tab, up to a timeout (the tab stays open after a
  timeout; only the launcher process is stopped)

The launcher is ``FF_EDITOR_CMD`` (a command line, e.g. ``code-insiders`` or ``/opt/VSCodium/codium``) or the
first of code / code-insiders / codium on PATH, looked up at each call. With none installed every editor
tool fails with a clear ToolError; nothing pretends that a file was opened. The launcher gets only the
variables it needs to reach her desktop session (display, D-Bus, VS Code's IPC hook), never this app's keys.
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ff.tools.fs.paths import Confined
from ff.tools.fs.state import FileState
from ff.tools.spec import Hints, ToolContext, ToolError, ToolSpec

from .diagnostics import diagnostics

CANDIDATES = ("code", "code-insiders", "codium")
LAUNCH_TIMEOUT = 20
MAX_WAIT = 1800
_ENV_PASS = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY",
             "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_SESSION_TYPE", "DBUS_SESSION_BUS_ADDRESS",
             "VSCODE_IPC_HOOK_CLI", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "APPDATA", "LOCALAPPDATA",
             "USERPROFILE", "PROGRAMFILES", "COMSPEC", "PATHEXT")


def find_editor(env: dict[str, str] | None = None) -> list[str] | None:
    """The launcher argv prefix, or None when no editor is installed. FF_EDITOR_CMD wins when set."""
    e = os.environ if env is None else env
    configured = e.get("FF_EDITOR_CMD", "").strip()
    if configured:
        argv = shlex.split(configured, posix=os.name != "nt")
        exe = argv[0] if os.path.isabs(argv[0]) and os.access(argv[0], os.X_OK) else shutil.which(argv[0])
        if exe is None:
            raise ToolError(f"FF_EDITOR_CMD names {argv[0]!r}, which is not installed or not executable")
        return [exe, *argv[1:]]
    for name in CANDIDATES:
        exe = shutil.which(name)
        if exe:
            return [exe]
    return None


class Editor:
    def __init__(self, root: str | Path, state: FileState, *,
                 diagnose: Callable[..., dict[str, Any]] = diagnostics):
        self.confined = Confined(root)
        self.state = state
        self._diagnose = diagnose

    def _launcher(self) -> list[str]:
        argv = find_editor()
        if argv is None:
            raise ToolError("no editor: VS Code's 'code' command (or code-insiders / codium) is not on PATH and "
                            "FF_EDITOR_CMD is not set, so nothing was opened. In VS Code run 'Shell Command: "
                            "Install code command in PATH', or set FF_EDITOR_CMD.")
        return argv

    def _run(self, ctx: ToolContext, argv: list[str], wait: bool, timeout: int) -> dict[str, Any]:
        env = {k: os.environ[k] for k in _ENV_PASS if k in os.environ}
        try:
            proc = subprocess.Popen(argv, cwd=self.confined.root, env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    start_new_session=os.name != "nt")
        except OSError as e:
            raise ToolError(f"could not start the editor ({argv[0]}): {e}") from None
        limit = timeout if wait else LAUNCH_TIMEOUT
        deadline = time.monotonic() + limit
        while proc.poll() is None:
            if ctx.cancel.is_set() or time.monotonic() > deadline:
                proc.kill()
                proc.wait()
                if wait:
                    return {"command": argv, "waited": True, "closed": False,
                            "note": "stopped waiting; the editor tab is still open"}
                raise ToolError(f"the editor launcher did not return within {LAUNCH_TIMEOUT} s")
            time.sleep(0.1)
        output = proc.stdout.read().decode("utf-8", "replace").strip() if proc.stdout else ""
        if proc.returncode != 0:
            raise ToolError(f"the editor exited with code {proc.returncode}: {output[:1000]}")
        result: dict[str, Any] = {"command": argv, "exit_code": 0}
        if wait:
            result.update(waited=True, closed=True)
        if output:
            result["launcher_output"] = output[:2000]
        return result

    # -- operations ----------------------------------------------------------------------------------
    def open(self, ctx: ToolContext, raw: str, line: int | None = None, col: int | None = None,
             wait: bool = False, timeout: int = 600) -> dict[str, Any]:
        target, rel = self.confined.resolve(raw, directory=True)
        if not target.exists():
            raise ToolError(f"{rel} does not exist")
        argv = self._launcher() + ["-r"] + (["-w"] if wait else [])
        if target.is_dir():
            argv.append(str(target))
        else:
            where = str(target) + (f":{line}" if line else "") + (f":{col}" if line and col else "")
            argv += ["-g", where]
        return {"path": rel, **self._run(ctx, argv, wait, timeout)}

    def diff(self, ctx: ToolContext, raw: str, wait: bool = False, timeout: int = 600) -> dict[str, Any]:
        target, rel = self.confined.resolve(raw)
        snap = self.state.before(ctx.run_id, rel)
        if snap is None:
            raise ToolError(f"{rel} has not been changed by this run, so there is no diff to show")
        if snap.existed and snap.data is None:
            raise ToolError(f"{rel} was too large to keep a copy of its earlier version")
        folder = self.state.scratch.dir(ctx.run_id) / "diff"
        folder.mkdir(exist_ok=True)
        stamp = time.strftime("%H%M%S")
        left = folder / f"{stamp}-before-{target.name}"
        left.write_bytes(snap.data or b"")
        if target.is_file():
            right = target
        else:   # deleted by this run: compare against an empty file
            right = folder / f"{stamp}-deleted-{target.name}"
            right.write_bytes(b"")
        argv = self._launcher() + ["-r"] + (["-w"] if wait else []) + ["-d", str(left), str(right)]
        return {"path": rel, "before": str(left), "after": str(right), "created_by_run": not snap.existed,
                "deleted_by_run": not target.is_file(), **self._run(ctx, argv, wait, timeout)}

    # -- tools ---------------------------------------------------------------------------------------
    def specs(self) -> list[ToolSpec]:
        def open_handler(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
            return self.open(ctx, args["path"], args.get("line"), args.get("col"), args.get("wait", False),
                             args.get("timeout", 600))

        def diff_handler(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
            return self.diff(ctx, args["path"], args.get("wait", False), args.get("timeout", 600))

        def diagnostics_handler(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
            _, rel = self.confined.resolve(args["path"])
            return self._diagnose(self.confined.root, rel, ctx.cancel, timeout=args.get("timeout", 25))

        wait_props = {"wait": {"type": "boolean", "description": "Block until she closes the tab."},
                      "timeout": {"type": "integer", "minimum": 1, "maximum": MAX_WAIT,
                                  "description": "Seconds to wait when wait is true (default 600)."}}
        path = {"type": "string", "minLength": 1, "maxLength": 2048}
        ui = Hints(read_only=False, destructive=False, idempotent=True, open_world=False)
        return [
            ToolSpec("editor.open", "editor", "T1",
                     "Open a workspace file in VS Code at a line and column (or a folder), for the founder to see.",
                     {"type": "object", "additionalProperties": False, "required": ["path"],
                      "properties": {"path": path, "line": {"type": "integer", "minimum": 1},
                                     "col": {"type": "integer", "minimum": 1}, **wait_props}},
                     open_handler, ui),
            ToolSpec("editor.diff", "editor", "T1",
                     "Show in VS Code what this run changed in a file: its version before the run's first change "
                     "against the file now.",
                     {"type": "object", "additionalProperties": False, "required": ["path"],
                      "properties": {"path": path, **wait_props}},
                     diff_handler, ui),
            ToolSpec("editor.diagnostics", "editor", "T0",
                     "Errors and warnings for a workspace file from its language server when one is installed, "
                     "else from a syntax check (the result names the method).",
                     {"type": "object", "additionalProperties": False, "required": ["path"],
                      "properties": {"path": path, "timeout": {"type": "integer", "minimum": 1, "maximum": 60}}},
                     diagnostics_handler, Hints(read_only=True, destructive=False, idempotent=True, open_world=False)),
        ]

"""editor.run_task: run a VS Code task from the workspace's ``.vscode/tasks.json`` by its label, in a terminal.

Supported, as VS Code defines them: ``shell`` and ``process`` tasks (``command`` and ``args``, ``options.cwd`` and
``options.env``), ``npm`` tasks (``script``, run as ``npm run <script>``), the ``linux`` / ``osx`` / ``windows``
overrides, and ``dependsOn`` (dependencies run first, one after another, each once; a cycle is refused). The
variables ``${workspaceFolder}``, ``${workspaceFolderBasename}``, ``${cwd}``, ``${pathSeparator}`` and ``${/}``
are filled in; any other (``${input:...}``, ``${command:...}``, ``${env:...}``, ``${file}``...) is refused, since
they need VS Code or would read this app's environment. Background tasks (watchers, ``isBackground``) are
refused because they never finish; start those with ``terminal.run``.

The file is read directly (the file tools exclude dot-folders), only if neither ``.vscode`` nor ``tasks.json`` is
a symlink and it resolves inside the workspace. A task's working folder must be inside the workspace too. Agents
cannot write ``.vscode`` with their file tools, so the tasks are the founder's own; that is why running one by
label is T1, as running a test is. Each command runs in the run's "tasks" terminal session, where the founder
sees it.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path
from typing import Any

from ff.devices.terminal import SessionManager
from ff.devices.terminal.named import NamedSessions
from ff.tools.spec import ToolContext, ToolError

MAX_DEPTH = 10
DEFAULT_TIMEOUT = 300
MAX_TIMEOUT = 900
_VARIABLE = re.compile(r"\$\{([^}]*)\}")
_PLATFORM = "windows" if os.name == "nt" else ("osx" if sys.platform == "darwin" else "linux")


def strip_jsonc(text: str) -> str:
    """JSON with comments and trailing commas (VS Code's format) -> plain JSON."""
    out, i, n = [], 0, len(text)
    in_string = False
    while i < n:
        c = text[i]
        if in_string:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                in_string = False
            i += 1
            continue
        if c == '"':
            in_string = True
            out.append(c)
            i += 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            out.append(c)
            i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


class TaskRunner:
    def __init__(self, root: Path, terminals: SessionManager):
        self.root = root
        self.sessions = NamedSessions(terminals, "tasks")

    def load(self) -> list[dict[str, Any]]:
        folder = self.root / ".vscode"
        path = folder / "tasks.json"
        if folder.is_symlink() or path.is_symlink():
            raise ToolError(".vscode/tasks.json is a symlink; it is not read")
        if not path.is_file():
            raise ToolError("this workspace has no .vscode/tasks.json, so there are no VS Code tasks to run")
        if not path.resolve().is_relative_to(self.root):
            raise ToolError(".vscode/tasks.json is outside the workspace; it is not read")
        if path.stat().st_size > 1_000_000:
            raise ToolError(".vscode/tasks.json is larger than 1 MB")
        try:
            data = json.loads(strip_jsonc(path.read_text(encoding="utf-8-sig")))
        except (ValueError, UnicodeDecodeError) as e:
            raise ToolError(f".vscode/tasks.json is not valid JSON: {e}") from None
        tasks = data.get("tasks") if isinstance(data, dict) else None
        if not isinstance(tasks, list):
            raise ToolError(".vscode/tasks.json has no tasks list")
        out = []
        for t in tasks:
            if not isinstance(t, dict):
                continue
            merged = {**t, **(t.get(_PLATFORM) or {})}
            if "options" in t and isinstance(t.get(_PLATFORM, {}).get("options"), dict):
                merged["options"] = {**t["options"], **t[_PLATFORM]["options"]}
            if not merged.get("label") and merged.get("type") == "npm" and merged.get("script"):
                merged["label"] = f"npm: {merged['script']}"
            out.append(merged)
        return out

    def labels(self) -> list[str]:
        return [str(t.get("label")) for t in self.load() if t.get("label")]

    def _fill(self, value: str, label: str) -> str:
        def sub(m: re.Match[str]) -> str:
            name = m.group(1)
            if name == "workspaceFolder" or name == "cwd":
                return str(self.root)
            if name == "workspaceFolderBasename":
                return self.root.name
            if name in ("pathSeparator", "/"):
                return os.sep
            raise ToolError(f"task {label!r} uses ${{{name}}}, which needs VS Code or this app's environment; run "
                            "it from VS Code, or ask the founder to change the task")
        return _VARIABLE.sub(sub, value)

    def plan(self, label: str) -> list[dict[str, Any]]:
        """The commands to run, dependencies first: [{label, argv, cwd, env}]."""
        tasks = {str(t.get("label")): t for t in self.load() if t.get("label")}
        if label not in tasks:
            raise ToolError(f"no task labelled {label!r}; the tasks are: {', '.join(sorted(tasks)) or 'none'}")
        order: list[dict[str, Any]] = []
        done: set[str] = set()

        def visit(name: str, chain: tuple[str, ...]) -> None:
            if name in chain:
                raise ToolError(f"tasks.json has a dependency cycle: {' -> '.join(chain + (name,))}")
            if name in done:
                return
            if len(chain) >= MAX_DEPTH:
                raise ToolError("tasks.json dependencies are nested too deeply")
            task = tasks.get(name)
            if task is None:
                raise ToolError(f"task {chain[-1]!r} depends on {name!r}, which tasks.json does not define")
            deps = task.get("dependsOn") or []
            for dep in [deps] if isinstance(deps, str) else deps:
                if isinstance(dep, str):
                    visit(dep, chain + (name,))
            done.add(name)
            if task.get("command") or task.get("type") == "npm":
                order.append(self._command(name, task))
        visit(label, ())
        return order

    def _command(self, label: str, task: dict[str, Any]) -> dict[str, Any]:
        if task.get("isBackground") or task.get("isWatching"):
            raise ToolError(f"task {label!r} is a background task that never finishes; start it with terminal.run")
        kind = task.get("type") or "shell"
        args = [self._fill(str(a.get("value", "")) if isinstance(a, dict) else str(a), label)
                for a in task.get("args") or []]
        if kind == "npm":
            script = str(task.get("script") or "")
            if not script:
                raise ToolError(f"npm task {label!r} has no script")
            argv = ["npm", "run", script, *(["--", *args] if args else [])]
            shell = False
        elif kind in ("shell", "process"):
            command = task.get("command")
            if isinstance(command, dict):
                command = command.get("value")
            if isinstance(command, list):
                command = " ".join(str(c) for c in command)
            if not command:
                raise ToolError(f"task {label!r} has no command")
            command = self._fill(str(command), label)
            argv = [command, *args]
            shell = kind == "shell"
        else:
            raise ToolError(f"task {label!r} has type {kind!r}; run_task supports shell, process and npm tasks")
        options = task.get("options") or {}
        cwd = Path(self._fill(str(options.get("cwd") or "${workspaceFolder}"), label))
        cwd = (cwd if cwd.is_absolute() else self.root / cwd).resolve()
        if not cwd.is_relative_to(self.root) or not cwd.is_dir():
            raise ToolError(f"task {label!r} runs in {cwd.name!r}, which is not a folder inside the workspace")
        env = {str(k): self._fill(str(v), label) for k, v in (options.get("env") or {}).items()}
        if any(not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", k) for k in env):
            raise ToolError(f"task {label!r} sets an environment variable with an invalid name")
        return {"label": label, "argv": argv, "shell": shell, "cwd": cwd, "env": env}

    def run(self, ctx: ToolContext, label: str, timeout: int = DEFAULT_TIMEOUT) -> dict[str, Any]:
        if not 1 <= timeout <= MAX_TIMEOUT:
            raise ToolError(f"timeout must be 1-{MAX_TIMEOUT} seconds")
        steps = self.plan(label)
        if not steps:
            raise ToolError(f"task {label!r} runs nothing (no command and no dependencies with a command)")
        results = []
        for step in steps:
            if step["shell"]:
                # A shell task's command line is shell text by definition (VS Code runs it the same way); its
                # arguments are quoted, as VS Code quotes them.
                command = step["argv"][0] + "".join(" " + shlex.quote(a) for a in step["argv"][1:])
                argv = ["bash", "-c", command] if os.name != "nt" else ["cmd", "/c", command]
            else:
                argv = step["argv"]
            out = self.sessions.run(ctx, argv, cwd=step["cwd"], timeout=timeout, env=step["env"])
            tail = "\n".join(out.get("output", "").rstrip().splitlines()[-80:])
            results.append({"label": step["label"], "command": out["command"], "exit_code": out.get("exit_code"),
                            "timed_out": out.get("timed_out", False), "seconds": out.get("seconds"),
                            "output_tail": tail})
            if out.get("exit_code") != 0:
                break
        ok = len(results) == len(steps) and all(r["exit_code"] == 0 for r in results)
        return {"label": label, "ok": ok, "steps": results,
                "note": "" if ok else f"stopped at {results[-1]['label']!r} (exit {results[-1]['exit_code']})"}

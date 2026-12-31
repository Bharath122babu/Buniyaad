"""Workspace and terminal tools over the vendored SOVEREIGN runtime.

Invariants:
- Only operators (FF_AGENT_OPERATORS) may use these tools; every handler and
  the approval description refuse anyone else. None of them is on MCP.
- Paths go through `sovereign.workspace.Workspace` (no traversal, links,
  dot-files or secrets); edits are revision-checked exact replacements.
- terminal.run never uses a shell: the command is split with shlex and run
  with `sovereign.host.run_process` and a timeout, in the workspace root.
- Only three read-only commands run without approval (T1), each only in its
  exact allowed shape and always in a fixed safe form: `git status`
  [`--short`|`-s`]; `git diff` [`--stat`|`--name-only`|`-U<n>`] [--] <existing
  workspace paths> (no revisions, run with no pager, no external diff, no
  textconv, no fsmonitor, literal pathspecs, no config outside the repo, and
  refused unless the repository top is the workspace itself); `ruff check`
  [`--select`|`--output-format`] <workspace paths>, run `--isolated
  --no-cache --no-fix`.
- Every other command can run the project's code (a test runner, python,
  npm, node, any other configured command), so every run of it is T2: it
  runs only after she approves that exact argv, which the approval shows.
- The child process gets PATH, LANG and LC_ALL, with HOME and TMPDIR set to a
  fresh folder that is removed afterwards; no PYTHONPATH, database URL, key,
  token or provider setting reaches it. With FF_AGENT_ISOLATE_TESTS=1 an
  approved Python test run goes to Docker (`sovereign.isolation`, network
  none) and never falls back to this computer.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

from sovereign.host import run_process
from sovereign.isolation import isolated_python_tests
from sovereign.runtime import RuntimeFault
from sovereign.workspace import CODE, Workspace

from ..config import AgentConfig
from .registry import ApprovalSpec, Tier, ToolContext, ToolDef, ToolError, ToolRefused, ToolResult, obj

ENV_PASS = ("PATH", "LANG", "LC_ALL")
CODERS = ("Coder", "Code reviewer", "Project reviewer")
GIT_SAFE = ("-c", "core.pager=cat", "-c", "core.fsmonitor=false")


def _ws(ctx: ToolContext):
    if ctx.workspace is None:
        raise ToolError("no workspace is configured (FF_AGENT_WORKSPACE)")
    if not ctx.config.is_operator(ctx.founder_id):
        raise ToolError("workspace and terminal tools are only for operators (FF_AGENT_OPERATORS)")
    return ctx.workspace


def _view(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    w = _ws(ctx)
    path = args["path"]
    if path in (".", "") or w.path(path, directory=True).is_dir():
        listing = w.glob(CODE, "**/*", path or ".", 0, 200)
        return ToolResult({"path": path, "kind": "folder", "entries": listing["entries"],
                           "count": len(listing["entries"]), "truncated": listing["truncated"]})
    out = w.read(path, args.get("start", 1), args.get("count", 80))
    return ToolResult({"kind": "file", **out})


def _search(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    out = _ws(ctx).search(args["query"], CODE, ".", args.get("pattern", "**/*"), 0, args.get("limit", 20), ctx.cancel)
    return ToolResult({**out, "count": len(out["matches"])})


def _diff(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    """Every change this goal made in the workspace, in order, from the event ledger."""
    _ws(ctx)
    if ctx.goal_id is None:
        raise ToolError("workspace.diff shows the changes of a goal")
    parts, files = [], []
    for e in ctx.store.tool_events(ctx.goal_id):
        d = e["data"]
        if d.get("tool") in ("workspace.edit", "workspace.write") and d.get("ok"):
            result = d.get("result") or {}
            if result.get("changed"):
                files.append(result["path"])
                parts.append(result.get("diff", ""))
    return ToolResult({"files": sorted(set(files)), "changes": len(parts), "diff": "".join(parts)[:12000]})


def _edit(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    return ToolResult(_ws(ctx).edit(args["path"], args["expected_revision"], args["old_text"], args["new_text"]))


def _write(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    return ToolResult(_ws(ctx).write(args["path"], args["expected_revision"], args["content"]))


def split_command(command: str) -> list[str]:
    if "\x00" in command:
        raise ToolRefused("the command contains a NUL character")
    try:
        argv = shlex.split(command)
    except ValueError:
        raise ToolRefused("the command has unbalanced quotes") from None
    if not argv:
        raise ToolRefused("the command is empty")
    return argv


def _workspace_path(w: Workspace, arg: str) -> str | None:
    """arg, if it names a path the workspace rules allow (inside, no link, no dot-file or secret), else None."""
    if not arg or arg.startswith((":", "@", "-")):
        return None
    try:
        full = w.path(arg, directory=True)
    except RuntimeFault:
        return None
    base = os.path.realpath(w.root)
    resolved = os.path.realpath(full)
    return arg if resolved == base or resolved.startswith(base + os.sep) else None


def _paths(args: list[str], w: Workspace, existing: bool) -> list[str] | None:
    out = []
    for a in args:
        if _workspace_path(w, a) is None or (existing and not os.path.lexists(w.path(a, directory=True))):
            return None
        out.append(a)
    return out


def _git_status(extra: list[str], w: Workspace) -> list[str] | None:
    if extra not in ([], ["--short"], ["-s"]):
        return None
    return ["git", *GIT_SAFE, "--no-optional-locks", "status", *extra]


def _git_diff(extra: list[str], w: Workspace) -> list[str] | None:
    flags, rest = [], list(extra)
    while rest and rest[0].startswith("-") and rest[0] != "--":
        if not re.fullmatch(r"--stat|--name-only|-U\d{1,2}", rest[0]):
            return None
        flags.append(rest.pop(0))
    if rest[:1] == ["--"]:
        rest = rest[1:]
    if any(a.startswith("-") for a in rest):   # no flag after a path, and no second "--"
        return None
    paths = _paths(rest, w, existing=True)
    return None if paths is None else ["git", *GIT_SAFE, "diff", "--no-ext-diff", "--no-textconv", "--no-color",
                                       *flags, "--", *paths]


_RUFF_VALUES = {"--select": r"[A-Z]{1,4}[0-9]{0,4}(,[A-Z]{1,4}[0-9]{0,4}){0,49}",
                "--output-format": r"concise|full|json|grouped"}


def _ruff_check(extra: list[str], w: Workspace) -> list[str] | None:
    flags, rest = [], list(extra)
    while rest and rest[0].startswith("-") and rest[0] != "--":
        name, eq, value = rest.pop(0).partition("=")
        if not eq:
            if not rest:
                return None
            value = rest.pop(0)
        if name not in _RUFF_VALUES or not re.fullmatch(_RUFF_VALUES[name], value):
            return None
        flags.append(f"{name}={value}")
    if rest[:1] == ["--"]:
        rest = rest[1:]
    if any(a.startswith("-") for a in rest):
        return None
    paths = _paths(rest, w, existing=False)
    return None if paths is None else ["ruff", "check", "--isolated", "--no-cache", "--no-fix", *flags, "--", *paths]


# The only commands that run without her approval: they read the workspace and run none of its code.
READ_ONLY: dict[tuple[str, ...], Callable[[list[str], Workspace], list[str] | None]] = {
    ("git", "status"): _git_status, ("git", "diff"): _git_diff, ("ruff", "check"): _ruff_check}
PYTHON_TESTS = (("pytest",), ("python", "-m", "pytest"), ("python3", "-m", "pytest"),
                ("python", "-m", "unittest"), ("python3", "-m", "unittest"))


def read_only_argv(argv: list[str], config: AgentConfig, w: Workspace | None) -> list[str] | None:
    """The fixed, safe argv to run for a read-only command in one of its exact allowed shapes, or None (T2).

    A read-only command counts only while FF_AGENT_TERMINAL_ALLOW names it (or a prefix of it, like "ruff")."""
    if w is None:
        return None
    for key, shape in READ_ONLY.items():
        enabled = any(entry and key[:len(entry)] == entry for entry in config.terminal_allow)
        if enabled and tuple(argv[:len(key)]) == key:
            return shape(argv[len(key):], w)
    return None


def is_read_only(argv: list[str], config: AgentConfig, w: Workspace | None) -> bool:
    return read_only_argv(argv, config, w) is not None


def _isolated(argv: list[str], config: AgentConfig) -> bool:
    """Does this approved command run as a Python test run inside Docker (FF_AGENT_ISOLATE_TESTS=1)?"""
    return config.isolate_tests and any(tuple(argv[:len(p)]) == p for p in PYTHON_TESTS)


def _terminal_tier(ctx: ToolContext, args: dict[str, Any]) -> Tier:
    return "T1" if is_read_only(split_command(args["command"]), ctx.config, ctx.workspace) else "T2"


def _terminal_approval(ctx: ToolContext, args: dict[str, Any]) -> ApprovalSpec:
    argv = split_command(args["command"])
    w = _ws(ctx)
    timeout = args.get("timeout", 60)
    if _isolated(argv, ctx.config):
        where = (f"Runs the workspace's Python tests in Docker ({ctx.config.test_image}) with no network, a "
                 f"read-only copy of the folder and the unittest runner; never on this computer.")
    else:
        where = ("Runs on this computer and can run any code in the folder. HOME and TMPDIR are a fresh empty "
                 "folder; no keys or settings of this app are passed.")
    return ApprovalSpec("run_command", "Run this command in the workspace?",
                        f"Folder: {w.root}\nCommand: {shlex.join(argv)}\nTimeout: {timeout} s\n{where}",
                        {"argv": argv, "cwd": str(w.root), "timeout": timeout,
                         "isolated": _isolated(argv, ctx.config)}, {})


def child_env(home: str) -> dict[str, str]:
    """PATH, LANG and LC_ALL from the app; HOME and TMPDIR a fresh folder; nothing else (no PYTHONPATH)."""
    env = {k: os.environ[k] for k in ENV_PASS if k in os.environ}
    env["HOME"] = env["TMPDIR"] = home
    return env


def git_env(home: str, root: Path) -> dict[str, str]:
    """The child environment for git: no system or user config, no repository above the workspace."""
    return child_env(home) | {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CEILING_DIRECTORIES": str(Path(root).resolve().parent),
                              "GIT_LITERAL_PATHSPECS": "1", "GIT_PAGER": "cat", "GIT_TERMINAL_PROMPT": "0",
                              "GIT_OPTIONAL_LOCKS": "0"}


def _executable(argv: list[str]) -> list[str]:
    argv = list(argv)
    if argv[0] in ("python", "python3"):
        argv[0] = sys.executable   # "python" means the interpreter the app runs on
    else:
        exe = shutil.which(argv[0])
        if exe is None:
            raise ToolError(f"{argv[0]} is not installed")
        argv[0] = exe
    return argv


def _run_read_only(ctx: ToolContext, w: Workspace, argv: list[str], timeout: int, home: str) -> dict[str, Any]:
    if argv[0] != "git":
        return run_process(_executable(argv), w.root, ctx.cancel, timeout, shell=False, limit=6000,
                           env=child_env(home))
    env = git_env(home, w.root)

    def git(args: list[str], limit: int = 6000) -> dict[str, Any]:
        return run_process(_executable(args), w.root, ctx.cancel, timeout, shell=False, limit=limit, env=env)
    top = git(["git", "rev-parse", "--show-toplevel"], 2000)
    if not top["passed"] or os.path.realpath(top["output"].strip()) != os.path.realpath(w.root):
        raise ToolError("the workspace folder is not the top of a git repository")
    sub = len(GIT_SAFE) + 1
    if argv[sub] == "diff":   # show only files the workspace rules let an agent read (no dot-files, no secrets)
        cut = argv.index("--")
        names = git([*argv[:sub + 1], "--no-ext-diff", "--no-textconv", "--name-only", "-z", *argv[cut:]], 200_000)
        if not names["passed"] or names["truncated"]:
            raise ToolError("git could not list the changed files")
        files = [n for n in names["output"].split("\0") if n and _workspace_path(w, n) is not None]
        if not files:
            return {"exit_code": 0, "passed": True, "output": "", "truncated": False}
        argv = [*argv[:cut + 1], *files]
    return git(argv)


def _terminal(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    """Run a read-only command in its fixed safe form, or (only after her approval; the registry refuses a T2
    call that is not approved) her approved argv with a clean environment, in Docker when so configured."""
    w = _ws(ctx)
    argv, timeout = split_command(args["command"]), args.get("timeout", 60)
    safe = read_only_argv(argv, ctx.config, w)
    with tempfile.TemporaryDirectory(prefix="ff-terminal-") as home:
        if safe is not None:
            out = _run_read_only(ctx, w, safe, timeout, home)
        elif _isolated(argv, ctx.config):
            out = isolated_python_tests(w, ctx.cancel, ctx.config.test_image)
        else:
            out = run_process(_executable(argv), w.root, ctx.cancel, timeout, shell=False, limit=6000,
                              env=child_env(home))
    result = {"command": args["command"], "exit_code": out["exit_code"], "passed": out["passed"],
              "output": out["output"], "truncated": out["truncated"]}
    if safe is None:
        result["isolated"] = _isolated(argv, ctx.config)
        if result["isolated"]:
            result["test_count"] = out.get("test_count", 0)
    return ToolResult(result)


_REV = {"type": "string", "pattern": "^([0-9a-f]{64}|new)$"}
_P = {"type": "string", "minLength": 1, "maxLength": 400}
TOOLS = [
    ToolDef("workspace.view", "workspace", "T0", "Read lines of a file (with its revision) or list a folder.",
            obj({"path": {"type": "string", "maxLength": 400}, "start": {"type": "integer", "minimum": 1},
                 "count": {"type": "integer", "minimum": 1, "maximum": 100}}, ["path"]),
            _view, CODERS, feature="workspace", needs_db=False, mcp=False),
    ToolDef("workspace.search", "workspace", "T0", "Find text in workspace files (case-insensitive).",
            obj({"query": {"type": "string", "minLength": 1, "maxLength": 200},
                 "pattern": {"type": "string", "maxLength": 200},
                 "limit": {"type": "integer", "minimum": 1, "maximum": 100}}, ["query"]),
            _search, CODERS, feature="workspace", needs_db=False, mcp=False),
    ToolDef("workspace.diff", "workspace", "T0", "All changes this goal made in the workspace, as a unified diff.",
            obj({}), _diff, ("Coder", "Code reviewer"), feature="workspace", mcp=False),
    ToolDef("workspace.edit", "workspace", "T1",
            "Replace exactly one matching region of a file; needs the revision from workspace.view.",
            obj({"path": _P, "expected_revision": _REV, "old_text": {"type": "string", "minLength": 1},
                 "new_text": {"type": "string"}}, ["path", "expected_revision", "old_text", "new_text"]),
            _edit, ("Coder",), feature="workspace", needs_db=False, mcp=False),
    ToolDef("workspace.write", "workspace", "T1",
            "Write a whole file; expected_revision is the current revision, or new for a new file.",
            obj({"path": _P, "expected_revision": _REV, "content": {"type": "string", "maxLength": 100000}},
                ["path", "expected_revision", "content"]),
            _write, ("Coder",), feature="workspace", needs_db=False, mcp=False),
    ToolDef("terminal.run", "terminal", "T2",   # listed as T2: only the read-only shapes run as T1 (tier_for)
            "Run a command in the workspace without a shell. Only `git status`, `git diff [--stat|--name-only|"
            "-U<n>] [paths]` and `ruff check [--select=..|--output-format=..] [paths]` run at once; every other "
            "command, every test run included, waits for her approval of that exact command.",
            obj({"command": {"type": "string", "minLength": 1, "maxLength": 500},
                 "timeout": {"type": "integer", "minimum": 1, "maximum": 180}}, ["command"]),
            _terminal, ("Coder",), feature="workspace", needs_db=False, mcp=False,
            tier_for=_terminal_tier, approval_for=_terminal_approval),
]

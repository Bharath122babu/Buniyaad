"""Git tools for the engineering agents: read the repository, stage and commit, branch, stash, revert, restore.

Usage::

    git = GitTools(root, scratch=files.state.scratch, state=files.state)    # author and remote from config
    tools = git.specs()          # or ff.tools.git.tools(root, ...)

Tiers: status, diff, log, blame and show are T0; branch, add, commit, stash, revert and restore are T1 (they
change only this repository, and every change can be undone with git itself; restore first copies each file
it overwrites into the run's scratch folder); push and open_pr are T2 (they leave the machine), so their
handlers also refuse to run without ``ctx.approved`` and raise :class:`NeedsApproval` with the exact item.

Rules every call follows:

- git runs from an argument list (never a shell) with a timeout, ``--literal-pathspecs`` and fixed safety
  settings on the command line: repository hooks off (``core.hooksPath`` is the null device), commit and tag
  signing off, no pager, no external diff or text conversion, no fsmonitor, the system config skipped and no
  terminal prompts. Commands other than push and open_pr get an empty private HOME, so her global git config,
  aliases and credential helpers are never involved; push and open_pr get her real HOME so her own
  credentials (SSH agent, credential helper, ``gh auth``) work.
- the workspace root must be the top of the repository, so no command reaches files outside it;
- every path an agent names goes through the file tools' workspace guard (no ``..``, dot-folders, secrets,
  symlinks or skipped folders), and listings show only paths the guard allows (the rest are counted as
  ``hidden``); ``git.add`` never stages a file the guard refuses, whatever folder was named;
- refs are resolved to a commit with ``rev-parse --verify --end-of-options`` before use, so a ref can never be
  read as an option;
- large output (diff, show) is cut to 2,000 lines / 50 KB (or the call's own ``max_bytes``) and the whole
  text is saved to the run's scratch folder for ``fs.read``.

The author of commits is ``author`` (name, email), else ``FF_GIT_AUTHOR_NAME`` / ``FF_GIT_AUTHOR_EMAIL``, else
"Founders Factory Agent <agent@founders-factory.invalid>". The remote for push is ``remote``, else
``FF_GIT_REMOTE``, else ``origin``. Pull requests go through GitHub's ``gh`` CLI, only when it is installed.
"""
from __future__ import annotations

import contextlib
import os
import re
import shutil
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from ff.tools.fs.paths import Confined
from ff.tools.fs.state import FileState
from ff.tools.fs.truncate import MAX_BYTES, MAX_LINES, ScratchSpace, truncate_output
from ff.tools.proc import Completed, base_env, run
from ff.tools.spec import Hints, NeedsApproval, ToolContext, ToolError, ToolSpec

from . import parse

DEFAULT_AUTHOR = ("Founders Factory Agent", "agent@founders-factory.invalid")
TIMEOUT = 60
NETWORK_TIMEOUT = 180
MAX_ENTRIES = 1000
_REF = re.compile(r"^(?!-)[A-Za-z0-9_./@{}~^:+-]{1,200}$")
_SAFE_LABEL = re.compile(r"[^A-Za-z0-9_.-]")
READ = Hints(read_only=True, destructive=False, idempotent=True, open_world=False)
LOCAL = Hints(read_only=False, destructive=False, idempotent=False, open_world=False)
LOCAL_DESTRUCTIVE = Hints(read_only=False, destructive=True, idempotent=False, open_world=False)
NETWORK = Hints(read_only=False, destructive=False, idempotent=False, open_world=True)
#: Variables push and gh need to reach her own credentials (never this app's keys).
_CREDENTIAL_ENV = ("SSH_AUTH_SOCK", "GIT_SSH_COMMAND", "GH_TOKEN", "GITHUB_TOKEN", "GH_HOST", "GH_ENTERPRISE_TOKEN",
                   "GH_CONFIG_DIR", "XDG_CONFIG_HOME", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy",
                   "http_proxy", "no_proxy", "SSL_CERT_FILE", "GIT_SSL_CAINFO")


def redact_url(url: str) -> str:
    """A remote URL without any user name or password in it."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "(unreadable URL)"
    if parts.scheme and parts.hostname and (parts.username or parts.password):
        host = parts.hostname + (f":{parts.port}" if parts.port else "")
        return urlunsplit((parts.scheme, f"***@{host}", parts.path, parts.query, parts.fragment))
    return url


class GitTools:
    def __init__(self, root: str | Path, *, scratch: ScratchSpace | None = None, state: FileState | None = None,
                 author: tuple[str, str] | None = None, remote: str | None = None, git: str | None = None,
                 gh: str | None = None, env: Mapping[str, str] | None = None, timeout: int = TIMEOUT):
        e = os.environ if env is None else env
        self.confined = Confined(root)
        self.root = self.confined.root
        self.state = state
        self.scratch = scratch if scratch is not None else (state.scratch if state is not None else None)
        name = (author[0] if author else e.get("FF_GIT_AUTHOR_NAME", "")).strip() or DEFAULT_AUTHOR[0]
        email = (author[1] if author else e.get("FF_GIT_AUTHOR_EMAIL", "")).strip() or DEFAULT_AUTHOR[1]
        self.author = (name, email)
        self.remote = (remote or e.get("FF_GIT_REMOTE", "")).strip() or "origin"
        self._git = git
        self._gh = gh
        self.timeout = timeout
        self._home = Path(tempfile.mkdtemp(prefix="ff-git-home-"))
        self._top_checked = False

    # -- running git ---------------------------------------------------------------------------------
    def git_path(self) -> str:
        exe = self._git or shutil.which("git")
        if not exe:
            raise ToolError("git is not installed (no 'git' on PATH), so no git tool can run")
        return exe

    def gh_path(self) -> str | None:
        return self._gh or shutil.which("gh")

    def available(self) -> tuple[bool, str | None]:
        if not (self._git or shutil.which("git")):
            return False, "git is not installed"
        return True, None

    def _argv(self, args: list[str], literal: bool = True) -> list[str]:
        # --literal-pathspecs: a path an agent names is never a glob or magic pathspec. (git stash takes no
        # paths here, and its untracked clean-up breaks under that flag, so stash runs without it.)
        return [self.git_path(), "--no-pager", *(["--literal-pathspecs"] if literal else []),
                "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false", "-c", "core.quotePath=false",
                "-c", "color.ui=false", "-c", "commit.gpgSign=false", "-c", "tag.gpgSign=false",
                "-c", "core.pager=cat", "-c", "advice.detachedHead=false", "-c", f"safe.directory={self.root}",
                *args]

    def _env(self, *, network: bool = False, extra: dict[str, str] | None = None) -> dict[str, str]:
        keep = ("PATH", "LANG", "TMPDIR") + (("HOME", "USER", "LOGNAME", *_CREDENTIAL_ENV) if network else ())
        env = base_env({"GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C",
                        "GIT_PAGER": "cat", "GIT_EDITOR": "true"}, keep=keep)
        if not network:
            env["HOME"] = str(self._home)
            env["GIT_OPTIONAL_LOCKS"] = "0"
            env["GIT_CONFIG_GLOBAL"] = os.devnull
        env.update(extra or {})
        return env

    def run_git(self, ctx: ToolContext, args: list[str], *, check: bool = True, network: bool = False,
                stdin: bytes | None = None, extra_env: dict[str, str] | None = None,
                timeout: float | None = None) -> Completed:
        done = run(self._argv(args, literal=args[0] != "stash"), cwd=self.root, timeout=timeout or (NETWORK_TIMEOUT if network else self.timeout),
                   env=self._env(network=network, extra=extra_env), cancel=ctx.cancel, stdin=stdin, label="git")
        if check and not done.ok:
            message = (done.err().strip() or done.out().strip())[:2000]
            raise ToolError(f"git {args[0]} failed (exit {done.exit_code}): {message}")
        return done

    def ensure_repo(self, ctx: ToolContext) -> None:
        if self._top_checked:
            return
        done = self.run_git(ctx, ["rev-parse", "--show-toplevel"], check=False)
        if not done.ok:
            raise ToolError("the workspace is not a git repository (no .git found); the founder or DevOps can "
                            "run `git init` there first")
        top = Path(done.out().strip()).resolve()
        if top != self.root:
            raise ToolError(f"the workspace is inside a larger git repository (its top is {top.name!r}); git tools "
                            "work only when the workspace folder is the top of its own repository")
        self._top_checked = True

    def has_head(self, ctx: ToolContext) -> bool:
        return self.run_git(ctx, ["rev-parse", "--verify", "--quiet", "HEAD^{commit}"], check=False).ok

    def resolve_ref(self, ctx: ToolContext, raw: str, *, what: str = "commit") -> str:
        """The full commit id ``raw`` names (a branch, tag, sha, HEAD~2...), or ToolError."""
        if not isinstance(raw, str) or not _REF.match(raw) or ".." in raw:
            raise ToolError(f"{raw!r} is not a ref (a branch, tag or commit id, like main, v1.2 or HEAD~1)")
        done = self.run_git(ctx, ["rev-parse", "--verify", "--quiet", "--end-of-options", f"{raw}^{{{what}}}"],
                            check=False)
        if not done.ok:
            raise ToolError(f"no {what} named {raw!r} in this repository")
        return done.out().strip()

    def rel(self, raw: str, *, directory: bool = True) -> str:
        """A workspace-relative path the guard allows (it need not exist: a deleted file is a valid path)."""
        _, rel = self.confined.resolve(raw, directory=directory)
        return rel

    def allowed(self, rel: str) -> bool:
        try:
            self.confined.resolve(rel, directory=True)
            return True
        except ToolError:
            return False

    def _truncate(self, ctx: ToolContext, text: str, label: str, max_bytes: int = MAX_BYTES) -> dict[str, Any]:
        return truncate_output(text, self.scratch, ctx.run_id, _SAFE_LABEL.sub("_", label), MAX_LINES, max_bytes)

    # -- status and diff -----------------------------------------------------------------------------
    def status(self, ctx: ToolContext, *, ignored: bool = False) -> dict[str, Any]:
        self.ensure_repo(ctx)
        args = ["status", "--porcelain=v2", "--branch", "-z", "--untracked-files=all"]
        if ignored:
            args.append("--ignored=matching")
        info = parse.status_v2(self.run_git(ctx, args).stdout)
        shown, hidden = [], 0
        for entry in info.pop("entries"):
            if self.allowed(entry["path"]) and ("orig_path" not in entry or self.allowed(entry["orig_path"])):
                shown.append(entry)
            else:
                hidden += 1
        counts: dict[str, int] = {}
        for e in shown:
            if e["kind"] in ("untracked", "ignored", "unmerged"):
                counts[e["kind"]] = counts.get(e["kind"], 0) + 1
            else:
                if e["index"] != "unmodified":
                    counts["staged"] = counts.get("staged", 0) + 1
                if e["worktree"] != "unmodified":
                    counts["unstaged"] = counts.get("unstaged", 0) + 1
        return {**info, "clean": not hidden and all(e["kind"] == "ignored" for e in shown), "files": shown[:MAX_ENTRIES],
                "files_truncated": len(shown) > MAX_ENTRIES, "hidden": hidden, "counts": counts,
                "has_commits": info["commit"] is not None}

    def _diff_range(self, ctx: ToolContext, mode: str, base: str | None, head: str | None) -> list[str]:
        if mode == "working":
            return []
        if mode == "staged":
            return ["--cached"]
        if mode == "head":
            if not self.has_head(ctx):
                raise ToolError("the repository has no commit yet, so there is no HEAD to compare with")
            return ["HEAD"]
        if not base:
            raise ToolError("mode 'refs' needs base (and optionally head; without it the working tree is compared)")
        out = [self.resolve_ref(ctx, base)]
        if head:
            out.append(self.resolve_ref(ctx, head))
        return out

    def diff(self, ctx: ToolContext, *, mode: str = "working", base: str | None = None, head: str | None = None,
             paths: list[str] | None = None, context: int = 3, max_bytes: int = MAX_BYTES,
             stat_only: bool = False) -> dict[str, Any]:
        self.ensure_repo(ctx)
        span = self._diff_range(ctx, mode, base, head)
        wanted = [self.rel(p) for p in paths or []]
        common = ["--no-ext-diff", "--no-textconv", "--no-color", "-M"]
        names = self.run_git(ctx, ["diff", *common, "--name-only", "-z", *span, "--", *wanted]).stdout
        listed = [n for n in names.decode("utf-8", "replace").split("\0") if n]
        files = [n for n in listed if self.allowed(n)]
        hidden = len(listed) - len(files)
        if not files:
            return {"mode": mode, "files": [], "hidden": hidden, "truncated": False, "spilled_to": None, "diff": "",
                    "note": "no changes" + (" in the paths given" if wanted else "") +
                            (f" ({hidden} changed file(s) are outside what agents may read)" if hidden else "")}
        stats = parse.numstat(self.run_git(ctx, ["diff", *common, "--numstat", "-z", *span, "--", *files]).stdout)
        result: dict[str, Any] = {"mode": mode, "files": stats, "hidden": hidden,
                                  "additions": sum(s["additions"] for s in stats),
                                  "deletions": sum(s["deletions"] for s in stats)}
        if stat_only:
            return {**result, "truncated": False, "spilled_to": None, "diff": ""}
        patch = self.run_git(ctx, ["diff", *common, f"-U{context}", *span, "--", *files]).out()
        out = self._truncate(ctx, patch, f"git-diff-{mode}", max_bytes)
        return {**result, "truncated": out["truncated"], "spilled_to": out["spilled_to"], "diff": out["text"]}

    # -- history -------------------------------------------------------------------------------------
    def log(self, ctx: ToolContext, *, n: int = 20, path: str | None = None, ref: str | None = None) -> dict[str, Any]:
        self.ensure_repo(ctx)
        if not self.has_head(ctx) and ref is None:
            return {"commits": [], "note": "the repository has no commit yet"}
        start = self.resolve_ref(ctx, ref) if ref else "HEAD"
        args = ["log", f"--max-count={n}", f"--format={parse.LOG_FORMAT}", start]
        if path:
            args += ["--follow", "--", self.rel(path)]
        commits = parse.log_records(self.run_git(ctx, args).stdout)
        return {"ref": ref or "HEAD", "path": self.rel(path) if path else None, "commits": commits,
                "count": len(commits)}

    def blame(self, ctx: ToolContext, path: str, start: int = 1, end: int | None = None,
              ref: str | None = None) -> dict[str, Any]:
        self.ensure_repo(ctx)
        rel = self.rel(path, directory=False)
        end = end if end is not None else start + 199
        if end < start:
            raise ToolError("end must be at or after start")
        if end - start >= 500:
            raise ToolError("blame shows at most 500 lines per call; narrow start and end")
        args = ["blame", "--porcelain", "-L", f"{start},{end}"]
        if ref:
            args.append(self.resolve_ref(ctx, ref))
        done = self.run_git(ctx, [*args, "--", rel], check=False)
        if not done.ok:
            err = done.err().strip()
            if "has only" in err or "no such path" in err or "no such ref" in err:
                raise ToolError(f"git blame: {err[:500]}")
            raise ToolError(f"git blame failed for {rel}: {err[:500]}")
        lines = parse.blame_porcelain(done.stdout)
        return {"path": rel, "start": start, "end": lines[-1]["line"] if lines else start - 1, "lines": lines}

    def show(self, ctx: ToolContext, ref: str, path: str | None = None, max_bytes: int = MAX_BYTES) -> dict[str, Any]:
        self.ensure_repo(ctx)
        sha = self.resolve_ref(ctx, ref)
        if path:
            rel = self.rel(path, directory=False)
            done = self.run_git(ctx, ["cat-file", "blob", f"{sha}:{rel}"], check=False)
            if not done.ok:
                raise ToolError(f"{rel} does not exist in {ref} ({sha[:12]})")
            if b"\0" in done.stdout[:8192]:
                return {"ref": ref, "commit": sha, "path": rel, "binary": True, "bytes": len(done.stdout),
                        "content": "", "truncated": False, "spilled_to": None}
            out = self._truncate(ctx, done.out(), f"git-show-{rel}", max_bytes)
            return {"ref": ref, "commit": sha, "path": rel, "binary": False, "bytes": len(done.stdout),
                    "truncated": out["truncated"], "spilled_to": out["spilled_to"], "content": out["text"]}
        meta = parse.log_records(self.run_git(ctx, ["log", "-1", f"--format={parse.LOG_FORMAT}", sha]).stdout)
        tree = self.run_git(ctx, ["diff-tree", "--no-commit-id", "-r", "--root", "-M", "--numstat", "-z", sha]).stdout
        stats = parse.numstat(tree)
        files = [s for s in stats if self.allowed(s["path"])]
        patch = ""
        if files:
            patch = self.run_git(ctx, ["show", "--format=", "--no-ext-diff", "--no-textconv", "--no-color", "-M", sha,
                                       "--", *[f["path"] for f in files]]).out()
        out = self._truncate(ctx, patch, f"git-show-{sha[:12]}", max_bytes)
        return {"ref": ref, **(meta[0] if meta else {"commit": sha}), "files": files,
                "hidden": len(stats) - len(files), "truncated": out["truncated"], "spilled_to": out["spilled_to"],
                "diff": out["text"]}

    # -- branches ------------------------------------------------------------------------------------
    def current_branch(self, ctx: ToolContext) -> str | None:
        done = self.run_git(ctx, ["symbolic-ref", "--quiet", "--short", "HEAD"], check=False)
        return (done.out().strip() or None) if done.ok else None

    def _branch_name(self, ctx: ToolContext, name: str) -> str:
        done = self.run_git(ctx, ["check-ref-format", "--branch", name], check=False)
        if not done.ok or name.startswith("-"):
            raise ToolError(f"{name!r} is not a valid branch name")
        return done.out().strip()

    def branch(self, ctx: ToolContext, action: str, name: str | None = None, start: str | None = None,
               switch: bool = True) -> dict[str, Any]:
        self.ensure_repo(ctx)
        if action == "list":
            fmt = "%(refname:short)%1f%(objectname)%1f%(upstream:short)%1f%(upstream:track)%1f%(HEAD)%1f%(subject)"
            rows = self.run_git(ctx, ["for-each-ref", f"--format={fmt}", "refs/heads"]).out().splitlines()
            branches = []
            for row in rows:
                parts = row.split("\x1f")
                if len(parts) == 6:
                    branches.append({"name": parts[0], "commit": parts[1], "upstream": parts[2] or None,
                                     "track": parts[3] or None, "current": parts[4] == "*", "subject": parts[5]})
            return {"current": self.current_branch(ctx), "branches": branches}
        if not name:
            raise ToolError(f"action {action!r} needs name")
        branch = self._branch_name(ctx, name)
        if action == "create":
            exists = self.run_git(ctx, ["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], check=False).ok
            if exists:
                raise ToolError(f"branch {branch!r} already exists; use action 'switch'")
            if not self.has_head(ctx) and start is None:
                raise ToolError("the repository has no commit yet; commit once before creating a branch")
            base = self.resolve_ref(ctx, start) if start else "HEAD"
            if switch:
                self.run_git(ctx, ["switch", "--no-guess", "-c", branch, base])
            else:
                self.run_git(ctx, ["branch", "--no-track", branch, base])
            return {"action": "create", "branch": branch, "from": start or "HEAD", "switched": switch,
                    "current": self.current_branch(ctx)}
        if action == "switch":
            exists = self.run_git(ctx, ["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], check=False).ok
            if not exists:
                raise ToolError(f"no local branch {branch!r}; create it with action 'create'")
            done = self.run_git(ctx, ["switch", "--no-guess", branch], check=False)
            if not done.ok:
                raise ToolError(f"git refused to switch to {branch!r}: {done.err().strip()[:1500]} "
                                "(commit, stash or restore the changes it names first)")
            return {"action": "switch", "branch": branch, "current": self.current_branch(ctx)}
        raise ToolError("action must be list, create or switch")

    # -- staging and committing ---------------------------------------------------------------------
    def _candidates(self, ctx: ToolContext, wanted: list[str] | None) -> tuple[list[str], list[str]]:
        """(changed paths to act on, paths refused by the workspace rules) among the status entries that match
        ``wanted`` (a file, or everything under a folder); all changed paths when ``wanted`` is None."""
        info = parse.status_v2(self.run_git(ctx, ["status", "--porcelain=v2", "-z", "--untracked-files=all"]).stdout)
        chosen, refused = [], []
        for entry in info["entries"]:
            if entry["kind"] == "ignored":
                continue
            names = [entry["path"]] + ([entry["orig_path"]] if entry.get("orig_path") else [])
            if wanted is not None and not any(n == w or w == "." or n.startswith(w.rstrip("/") + "/")
                                              for n in names for w in wanted):
                continue
            for n in names:
                (chosen if self.allowed(n) else refused).append(n)
        return sorted(set(chosen)), sorted(set(refused))

    def add(self, ctx: ToolContext, paths: list[str] | None = None, all_changes: bool = False) -> dict[str, Any]:
        self.ensure_repo(ctx)
        if not paths and not all_changes:
            raise ToolError("name the paths to stage, or set all to true to stage every changed file")
        wanted = None if all_changes else [self.rel(p) for p in paths or []]
        chosen, refused = self._candidates(ctx, wanted)
        if not chosen:
            note = "nothing to stage: the paths have no changes" if not refused else \
                "nothing staged: every changed path there is outside what agents may stage"
            return {"staged": [], "refused": refused, "note": note}
        self.run_git(ctx, ["add", "--all", "--", *chosen])
        status = self.status(ctx)
        return {"staged": chosen, "refused": refused, "counts": status["counts"],
                "note": (f"{len(refused)} path(s) were not staged because the workspace rules exclude them "
                         "(secrets, dot-folders, skipped folders)") if refused else ""}

    def commit(self, ctx: ToolContext, message: str) -> dict[str, Any]:
        self.ensure_repo(ctx)
        message = message.strip()
        if not message:
            raise ToolError("the commit message is empty")
        if self.run_git(ctx, ["diff", "--cached", "--quiet"], check=False).exit_code == 0:
            raise ToolError("nothing is staged, so there is nothing to commit (stage files with git.add first); "
                            "empty commits are refused")
        unmerged = [e["path"] for e in self.status(ctx)["files"] if e["kind"] == "unmerged"]
        if unmerged:
            raise ToolError(f"resolve the merge conflicts first: {', '.join(unmerged[:20])}")
        name, email = self.author
        ident = {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_NAME": name,
                 "GIT_COMMITTER_EMAIL": email}
        self.run_git(ctx, ["commit", "--no-verify", "--cleanup=strip", "-F", "-"], stdin=message.encode("utf-8"),
                     extra_env=ident)
        sha = self.run_git(ctx, ["rev-parse", "HEAD"]).out().strip()
        stats = parse.numstat(self.run_git(ctx, ["diff-tree", "--no-commit-id", "-r", "--root", "-M", "--numstat",
                                                 "-z", sha]).stdout)
        return {"commit": sha, "short": sha[:12], "branch": self.current_branch(ctx), "author": f"{name} <{email}>",
                "subject": message.splitlines()[0][:200], "files": [s for s in stats if self.allowed(s["path"])],
                "additions": sum(s["additions"] for s in stats), "deletions": sum(s["deletions"] for s in stats)}

    def stash(self, ctx: ToolContext, action: str, message: str | None = None, include_untracked: bool = False,
              index: int = 0) -> dict[str, Any]:
        self.ensure_repo(ctx)

        def entries() -> list[dict[str, str]]:
            rows = self.run_git(ctx, ["stash", "list", "--format=%gd%x1f%H%x1f%gs"]).out().splitlines()
            return [dict(zip(("ref", "commit", "message"), r.split("\x1f"))) for r in rows if r.count("\x1f") == 2]

        if action == "list":
            return {"stashes": entries()}
        if action == "push":
            if not self.has_head(ctx):
                raise ToolError("the repository has no commit yet; there is nothing to stash against")
            before = len(entries())
            args = ["stash", "push"] + (["--include-untracked"] if include_untracked else [])
            if message:
                args += ["-m", message]
            name, email = self.author
            self.run_git(ctx, args, extra_env={"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email,
                                               "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email})
            after = entries()
            if len(after) == before:
                return {"action": "push", "stashed": False, "note": "no local changes to stash", "stashes": after}
            return {"action": "push", "stashed": True, "ref": "stash@{0}", "stashes": after}
        if action == "pop":
            listed = entries()
            if index >= len(listed):
                raise ToolError(f"there is no stash@{{{index}}} ({len(listed)} stash(es))")
            done = self.run_git(ctx, ["stash", "pop", "--index", f"stash@{{{index}}}"], check=False)
            if not done.ok:
                conflicts = [e["path"] for e in self.status(ctx)["files"] if e["kind"] == "unmerged"]
                if conflicts:
                    return {"action": "pop", "applied": True, "dropped": False, "conflicts": conflicts,
                            "note": "the stash applied with conflicts and was kept; resolve them, then drop it"}
                raise ToolError(f"git stash pop failed: {(done.err() or done.out()).strip()[:1500]}")
            return {"action": "pop", "applied": True, "dropped": True, "stashes": entries()}
        raise ToolError("action must be push, pop or list")

    def revert(self, ctx: ToolContext, commit: str, mainline: int | None = None) -> dict[str, Any]:
        self.ensure_repo(ctx)
        sha = self.resolve_ref(ctx, commit)
        if self.run_git(ctx, ["diff", "--quiet", "HEAD"], check=False).exit_code != 0:
            raise ToolError("the working tree has uncommitted changes to tracked files; commit or stash them "
                            "before a revert")
        name, email = self.author
        args = ["revert", "--no-edit"] + ([f"--mainline={mainline}"] if mainline else []) + [sha]
        done = self.run_git(ctx, args, check=False, extra_env={
            "GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_NAME": name,
            "GIT_COMMITTER_EMAIL": email})
        if not done.ok:
            conflicts = [e["path"] for e in self.status(ctx)["files"] if e["kind"] == "unmerged"]
            self.run_git(ctx, ["revert", "--abort"], check=False)
            detail = f"conflicts in {', '.join(conflicts[:20])}" if conflicts else (done.err() or done.out()).strip()[:1500]
            raise ToolError(f"the revert of {sha[:12]} did not apply cleanly ({detail}); nothing was changed")
        new = self.run_git(ctx, ["rev-parse", "HEAD"]).out().strip()
        return {"reverted": sha, "commit": new, "short": new[:12], "branch": self.current_branch(ctx)}

    def restore(self, ctx: ToolContext, paths: list[str], *, staged: bool = False, worktree: bool = True,
                source: str | None = None) -> dict[str, Any]:
        self.ensure_repo(ctx)
        if not staged and not worktree:
            raise ToolError("set staged, worktree or both")
        wanted = [self.rel(p) for p in paths]
        chosen, refused = self._candidates(ctx, wanted)
        known: set[str] = set()   # paths git can restore: in the index or in HEAD (untracked files are not)
        if chosen:
            known |= set(self.run_git(ctx, ["ls-files", "-z", "--", *chosen]).out().split("\0"))
            if self.has_head(ctx):
                known |= set(self.run_git(ctx, ["ls-tree", "-r", "-z", "--name-only", "HEAD", "--",
                                                *chosen]).out().split("\0"))
        chosen = [p for p in chosen if p in known]
        if source:
            sha = self.resolve_ref(ctx, source)
            listed = self.run_git(ctx, ["ls-tree", "-r", "--name-only", "-z", sha, "--", *wanted]).out().split("\0")
            chosen = sorted(set(chosen) | {p for p in listed if p and self.allowed(p)})
        else:
            sha = None
        if not chosen:
            return {"restored": [], "refused": refused, "note": "nothing to restore in the paths given"}
        backups: dict[str, str] = {}
        with self.state.locked(chosen) if self.state is not None else contextlib.nullcontext():
            if worktree:
                backups = self._backup(ctx, chosen)
            args = ["restore"] + (["--staged"] if staged else []) + (["--worktree"] if worktree else [])
            if sha:
                args.append(f"--source={sha}")
            done = self.run_git(ctx, [*args, "--", *chosen], check=False)
            if not done.ok:
                raise ToolError(f"git restore failed: {done.err().strip()[:1500]}")
            if self.state is not None and worktree:
                for rel in chosen:
                    self.state.forget_read(ctx.run_id, rel)
        return {"restored": chosen, "refused": refused, "staged": staged, "worktree": worktree,
                "source": source, "backups": backups,
                "note": "the files' previous contents were saved in the run's scratch folder (see backups)"
                        if backups else ""}

    def _backup(self, ctx: ToolContext, rels: list[str]) -> dict[str, str]:
        """Copy each existing file into the run's scratch folder, and record it as a before-snapshot."""
        if self.scratch is None:
            return {}
        folder = self.scratch.dir(ctx.run_id) / f"git-restore-{time.strftime('%H%M%S')}-{os.getpid()}"
        out = {}
        for rel in rels:
            src = self.root / rel
            if not src.is_file() or src.is_symlink():
                continue
            dst = folder / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            data = src.read_bytes()
            dst.write_bytes(data)
            out[rel] = str(dst)
            if self.state is not None:
                self.state.snapshot(ctx.run_id, rel, data)
        return out

    # -- leaving the machine (T2) -------------------------------------------------------------------
    def _remote_url(self, ctx: ToolContext) -> str:
        done = self.run_git(ctx, ["remote", "get-url", "--", self.remote], check=False)
        if not done.ok:
            raise ToolError(f"there is no git remote named {self.remote!r} (configured with FF_GIT_REMOTE); "
                            "the founder adds it with `git remote add`")
        return done.out().strip()

    def _ahead(self, ctx: ToolContext, branch: str) -> tuple[bool, int]:
        """(has an upstream, commits not on it yet)."""
        up = self.run_git(ctx, ["rev-parse", "--verify", "--quiet", f"refs/remotes/{self.remote}/{branch}"],
                          check=False)
        if up.ok:
            count = self.run_git(ctx, ["rev-list", "--count", f"{up.out().strip()}..HEAD"]).out().strip()
            return True, int(count or 0)
        return False, int(self.run_git(ctx, ["rev-list", "--count", "HEAD"]).out().strip() or 0)

    def push(self, ctx: ToolContext) -> dict[str, Any]:
        self.ensure_repo(ctx)
        branch = self.current_branch(ctx)
        if branch is None:
            raise ToolError("HEAD is detached; switch to a branch before pushing")
        if not self.has_head(ctx):
            raise ToolError("the repository has no commit yet; there is nothing to push")
        url = redact_url(self._remote_url(ctx))
        tracked, ahead = self._ahead(ctx, branch)
        if tracked and ahead == 0:
            return {"pushed": False, "branch": branch, "remote": self.remote,
                    "note": f"{branch} is already on {self.remote}; nothing to push"}
        if not ctx.approved:
            raise NeedsApproval(
                f"Push branch {branch} to {self.remote}?",
                f"Remote: {self.remote} ({url})\nBranch: {branch}\nCommits to send: {ahead}"
                f"{'' if tracked else ' (new branch on the remote)'}\nA normal push: it never forces or rewrites "
                "history on the remote. The code leaves this computer.",
                kind="git_push", payload={"remote": self.remote, "branch": branch, "commits": ahead})
        done = self.run_git(ctx, ["push", "--porcelain", "--set-upstream", "--", self.remote,
                                  f"HEAD:refs/heads/{branch}"], check=False, network=True)
        if not done.ok:
            raise ToolError(f"git push was refused: {redact_url(done.err().strip())[:1500]}")
        return {"pushed": True, "branch": branch, "remote": self.remote, "commits": ahead,
                "output": done.out().strip()[:2000]}

    def open_pr(self, ctx: ToolContext, title: str, body: str, base: str | None = None,
                draft: bool = False) -> dict[str, Any]:
        self.ensure_repo(ctx)
        gh = self.gh_path()
        if gh is None:
            raise ToolError("GitHub's `gh` CLI is not installed, so no pull request can be opened from here; "
                            "the founder can open it on GitHub")
        branch = self.current_branch(ctx)
        if branch is None:
            raise ToolError("HEAD is detached; switch to the branch the pull request is for")
        tracked, ahead = self._ahead(ctx, branch)
        if not tracked or ahead:
            raise ToolError(f"push {branch} first (git.push): the remote does not have its latest commits")
        if base:
            base = self._branch_name(ctx, base)
        if not ctx.approved:
            raise NeedsApproval(
                f"Open a pull request for {branch}?",
                f"Title: {title}\nFrom: {branch}\nInto: {base or 'the repository default branch'}\n"
                f"Draft: {'yes' if draft else 'no'}\nRemote: {redact_url(self._remote_url(ctx))}\n\n{body[:3000]}",
                kind="pull_request", payload={"branch": branch, "base": base, "title": title, "draft": draft})
        argv = [gh, "pr", "create", "--title", title, "--body-file", "-", "--head", branch]
        if base:
            argv += ["--base", base]
        if draft:
            argv.append("--draft")
        env = self._env(network=True, extra={"GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1",
                                             "NO_COLOR": "1", "GH_SPINNER_DISABLED": "1"})
        done = run(argv, cwd=self.root, timeout=NETWORK_TIMEOUT, env=env, cancel=ctx.cancel,
                   stdin=body.encode("utf-8"), label="gh")
        if not done.ok:
            raise ToolError(f"gh pr create failed: {(done.err() or done.out()).strip()[:1500]}")
        urls = re.findall(r"https://\S+/pull/\d+", done.out())
        return {"opened": True, "branch": branch, "base": base, "url": urls[-1] if urls else None,
                "output": done.out().strip()[:1000]}

    # -- tools ---------------------------------------------------------------------------------------
    def specs(self) -> list[ToolSpec]:
        path = {"type": "string", "minLength": 1, "maxLength": 2048}
        paths = {"type": "array", "minItems": 1, "maxItems": 200, "items": path}
        ref = {"type": "string", "minLength": 1, "maxLength": 200}
        lease = ("git:workspace",)

        def obj(props: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
            return {"type": "object", "additionalProperties": False, "required": required or [], "properties": props}

        return [
            ToolSpec("git.status", "git", "T0",
                     "The repository's branch, upstream (ahead/behind) and changed files: staged, unstaged, "
                     "untracked and conflicted, each with its index and worktree state.",
                     obj({"ignored": {"type": "boolean", "description": "Also list ignored files."}}),
                     lambda ctx, a: self.status(ctx, ignored=a.get("ignored", False)), READ),
            ToolSpec("git.diff", "git", "T0",
                     "A unified diff with per-file +/- counts. mode: working (unstaged changes, default), staged "
                     "(what the next commit holds), head (all uncommitted changes), refs (base against head, or "
                     "against the working tree when head is left out). paths limits it to files or folders; "
                     "stat_only gives only the counts. Output over max_bytes (default 50 KB) is cut and saved "
                     "whole to the scratch folder.",
                     obj({"mode": {"type": "string", "enum": ["working", "staged", "head", "refs"]},
                          "base": ref, "head": ref, "paths": {**paths, "minItems": 0},
                          "context": {"type": "integer", "minimum": 0, "maximum": 20},
                          "max_bytes": {"type": "integer", "minimum": 1024, "maximum": 200_000},
                          "stat_only": {"type": "boolean"}}),
                     lambda ctx, a: self.diff(ctx, mode=a.get("mode", "working"), base=a.get("base"),
                                                head=a.get("head"), paths=a.get("paths"), context=a.get("context", 3),
                                                max_bytes=a.get("max_bytes", MAX_BYTES),
                                                stat_only=a.get("stat_only", False)), READ),
            ToolSpec("git.log", "git", "T0",
                     "Recent commits (newest first): id, author, ISO date, parents, subject and body. n is how many "
                     "(default 20, at most 200); path follows one file's history; ref starts from a branch or tag.",
                     obj({"n": {"type": "integer", "minimum": 1, "maximum": 200}, "path": path, "ref": ref}),
                     lambda ctx, a: self.log(ctx, n=a.get("n", 20), path=a.get("path"), ref=a.get("ref")), READ),
            ToolSpec("git.blame", "git", "T0",
                     "Who last changed each line of a file: commit, author, date, summary and the line's text, for "
                     "lines start..end (at most 500 per call; default 200 lines from start).",
                     obj({"path": path, "start": {"type": "integer", "minimum": 1},
                          "end": {"type": "integer", "minimum": 1}, "ref": ref}, ["path"]),
                     lambda ctx, a: self.blame(ctx, a["path"], a.get("start", 1), a.get("end"), a.get("ref")),
                     READ),
            ToolSpec("git.show", "git", "T0",
                     "With path: the file's content at ref (git show ref:path). Without path: the commit's "
                     "message, files and diff.",
                     obj({"ref": ref, "path": path,
                          "max_bytes": {"type": "integer", "minimum": 1024, "maximum": 200_000}}, ["ref"]),
                     lambda ctx, a: self.show(ctx, a["ref"], a.get("path"), a.get("max_bytes", MAX_BYTES)), READ),
            ToolSpec("git.branch", "git", "T1",
                     "list: local branches with upstream and current marker. create: a new branch from start "
                     "(default HEAD) and switch to it unless switch is false. switch: check out an existing local "
                     "branch (git refuses when uncommitted changes would be lost).",
                     obj({"action": {"type": "string", "enum": ["list", "create", "switch"]},
                          "name": {"type": "string", "minLength": 1, "maxLength": 200}, "start": ref,
                          "switch": {"type": "boolean"}}, ["action"]),
                     lambda ctx, a: self.branch(ctx, a["action"], a.get("name"), a.get("start"),
                                                a.get("switch", True)), LOCAL, lease),
            ToolSpec("git.add", "git", "T1",
                     "Stage changes for the next commit: the files named (a folder stages the changed files inside "
                     "it), or every changed file with all=true. Files the workspace rules exclude (secrets like "
                     ".env, dot-folders, node_modules) are never staged and are listed under refused.",
                     obj({"paths": {**paths, "minItems": 0}, "all": {"type": "boolean"}}),
                     lambda ctx, a: self.add(ctx, a.get("paths"), a.get("all", False)), LOCAL, lease),
            ToolSpec("git.commit", "git", "T1",
                     "Commit what is staged, with this message (first line a short summary). The author is the "
                     "configured agent identity. Refused when nothing is staged.",
                     obj({"message": {"type": "string", "minLength": 3, "maxLength": 5000}}, ["message"]),
                     lambda ctx, a: self.commit(ctx, a["message"]), LOCAL, lease),
            ToolSpec("git.stash", "git", "T1",
                     "push: set uncommitted changes aside (include_untracked also takes new files). pop: re-apply "
                     "stash@{index} (default 0) and drop it; kept when it conflicts. list: the stashes.",
                     obj({"action": {"type": "string", "enum": ["push", "pop", "list"]},
                          "message": {"type": "string", "minLength": 1, "maxLength": 200},
                          "include_untracked": {"type": "boolean"},
                          "index": {"type": "integer", "minimum": 0, "maximum": 100}}, ["action"]),
                     lambda ctx, a: self.stash(ctx, a["action"], a.get("message"), a.get("include_untracked", False),
                                               a.get("index", 0)), LOCAL, lease),
            ToolSpec("git.revert", "git", "T1",
                     "Undo a commit by creating a new commit that reverses it (history is kept). Needs a clean "
                     "working tree; when it conflicts nothing is changed. mainline picks the parent for a merge.",
                     obj({"commit": ref, "mainline": {"type": "integer", "minimum": 1, "maximum": 8}}, ["commit"]),
                     lambda ctx, a: self.revert(ctx, a["commit"], a.get("mainline")), LOCAL, lease),
            ToolSpec("git.restore", "git", "T1",
                     "Discard changes to files: worktree (default) puts the file back as staged (or as in source); "
                     "staged unstages it. The current contents are first saved to the run's scratch folder "
                     "(listed under backups), so nothing is lost.",
                     obj({"paths": paths, "staged": {"type": "boolean"}, "worktree": {"type": "boolean"},
                          "source": ref}, ["paths"]),
                     lambda ctx, a: self.restore(ctx, a["paths"], staged=a.get("staged", False),
                                                 worktree=a.get("worktree", True), source=a.get("source")),
                     LOCAL_DESTRUCTIVE, lease),
            ToolSpec("git.push", "git", "T2",
                     "Push the current branch to the configured remote (never forced). The founder approves each "
                     "push first, seeing the remote, branch and number of commits.",
                     obj({}), lambda ctx, a: self.push(ctx), NETWORK, lease),
            ToolSpec("git.open_pr", "git", "T2",
                     "Open a GitHub pull request for the current, already pushed branch through the gh CLI (only "
                     "when gh is installed). The founder approves the title, body and target first.",
                     obj({"title": {"type": "string", "minLength": 3, "maxLength": 200},
                          "body": {"type": "string", "maxLength": 20_000},
                          "base": {"type": "string", "minLength": 1, "maxLength": 200},
                          "draft": {"type": "boolean"}}, ["title", "body"]),
                     lambda ctx, a: self.open_pr(ctx, a["title"], a["body"], a.get("base"), a.get("draft", False)),
                     NETWORK, lease),
        ]


def tools(root: str | Path, **kwargs: Any) -> list[ToolSpec]:
    """The git tools for one workspace (see :class:`GitTools` for the keyword arguments)."""
    return GitTools(root, **kwargs).specs()


__all__ = ["GitTools", "redact_url", "tools"]

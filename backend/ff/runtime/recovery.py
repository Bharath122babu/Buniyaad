"""Recovery helpers (docs/V1_01_PLAN.md section 12): tool-call repair, the provider circuit breaker, git
checkpoints of a build step, and deploy rollback. The loop, the model client and the runtime call these and emit a
`recovery {kind, action, ...}` event for each, so the office can show what happened.

- `repair`: a malformed tool call is parsed leniently (code fences, single quotes, trailing commas, Python
  literals, unquoted keys), its argument types are coerced to the schema ("3" -> 3, "true" -> true, a lone value
  -> [value]) and a near-miss tool name is mapped to one of the agent's tools (`fs_read`, `FS.Read`, `fs.raed`).
  What cannot be repaired goes back to the model with the schema; the third malformed call in a row stops the task.
- `CircuitBreaker`: FF_CIRCUIT_FAILURES (5) failed calls in a row to one provider open its circuit for
  FF_CIRCUIT_OPEN_S (60) seconds; calls then fail fast (queued by the loop) or go to the local small-tier model.
- `GitCheckpoints`: before a build step, a commit of the whole working tree on the work branch
  `ff/work/<run id>` (her branch, index and files are not touched); a Verifier rejection restores the tree to it.
- `DeployGuard`: records the images each Compose deploy ran; after a failed health check it proposes (T2, her yes)
  a rollback to the images of the last healthy deploy of the same file.
"""
from __future__ import annotations

import ast
import difflib
import json
import os
import re
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from ff.tools.spec import ToolContext, ToolError

# ---- tool-call repair ---------------------------------------------------------------------------------

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_TRAILING = re.compile(r",\s*([}\]])")
_BARE_KEY = re.compile(r'([{,]\s*)([A-Za-z_][\w.-]*)(\s*:)')


def lenient_json(raw: str | None) -> dict[str, Any] | None:
    """The JSON object a model meant, from text that is not quite JSON; None when nothing sensible is there."""
    if not raw or not isinstance(raw, str):
        return None
    text = _FENCE.sub("", raw.strip())
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    text = text[start:end + 1]
    for candidate in (text, _TRAILING.sub(r"\1", text), _BARE_KEY.sub(r'\1"\2"\3', _TRAILING.sub(r"\1", text))):
        try:
            value = json.loads(candidate)
            return value if isinstance(value, dict) else None
        except ValueError:
            pass
    try:   # single quotes, True/False/None: a Python literal
        value = ast.literal_eval(text)
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _coerce_value(value: Any, schema: Mapping[str, Any]) -> tuple[Any, bool]:
    kind = schema.get("type")
    kinds = kind if isinstance(kind, list) else [kind]
    if "integer" in kinds and isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        return int(value.strip()), True
    if "number" in kinds and isinstance(value, str):
        try:
            return float(value.strip()), True
        except ValueError:
            pass
    if "integer" in kinds and isinstance(value, float) and value.is_integer():
        return int(value), True
    if "boolean" in kinds and isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true", True
    if "string" in kinds and isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value), True
    if ("array" in kinds or "object" in kinds) and isinstance(value, str) and value.strip()[:1] in "[{":
        try:
            parsed = json.loads(value)
            if ("array" in kinds and isinstance(parsed, list)) or ("object" in kinds and isinstance(parsed, dict)):
                return parsed, True
        except ValueError:
            pass
    if "array" in kinds and not isinstance(value, list) and value is not None:
        item = schema.get("items") or {}
        coerced, _ = _coerce_value(value, item) if isinstance(item, Mapping) else (value, False)
        return [coerced], True
    if "array" in kinds and isinstance(value, list) and isinstance(schema.get("items"), Mapping):
        out, changed = [], False
        for v in value:
            c, ch = _coerce_value(v, schema["items"])
            out.append(c)
            changed = changed or ch
        return out, changed
    return value, False


def coerce(args: dict[str, Any], schema: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Arguments with types fixed to the schema's properties; the names of the fields that changed."""
    props = schema.get("properties") or {}
    out, changed = dict(args), []
    for key, value in args.items():
        sub = props.get(key)
        if isinstance(sub, Mapping):
            new, did = _coerce_value(value, sub)
            if did:
                out[key] = new
                changed.append(key)
    return out, changed


def near_tool(name: str, mine: Iterable[str]) -> str | None:
    """One of `mine` that `name` plainly means (separators, case, a small typo), or None."""
    tools = sorted(set(mine))
    if name in tools:
        return name
    norm = re.sub(r"[_\-/: ]+|__", ".", name.strip()).lower()
    lowered = {t.lower(): t for t in tools}
    if norm in lowered:
        return lowered[norm]
    match = difflib.get_close_matches(norm, list(lowered), n=1, cutoff=0.85)
    return lowered[match[0]] if match else None


@dataclass
class Repair:
    call: dict[str, Any]
    notes: list[str] = field(default_factory=list)

    @property
    def repaired(self) -> bool:
        return bool(self.notes)


def repair(call: Mapping[str, Any], schemas: Mapping[str, Mapping[str, Any]], mine: Iterable[str]) -> Repair:
    """The call with what can be fixed fixed (see the module doc); unchanged when nothing needed fixing."""
    out = dict(call)
    notes: list[str] = []
    name = str(call.get("name") or "")
    if name not in set(mine):
        mapped = near_tool(name, mine)
        if mapped is not None:
            out["name"] = mapped
            notes.append(f"tool name {name!r} -> {mapped!r}")
    args = call.get("arguments")
    if not isinstance(args, dict):
        parsed = lenient_json(call.get("raw") if isinstance(call.get("raw"), str) else
                              (args if isinstance(args, str) else None))
        if parsed is not None:
            args = parsed
            notes.append("arguments parsed leniently")
    if isinstance(args, dict) and out["name"] in schemas:
        args, changed = coerce(args, schemas[out["name"]])
        if changed:
            notes.append(f"types coerced: {', '.join(changed)}")
    if isinstance(args, dict):
        out["arguments"] = args
    out.pop("raw", None)
    return Repair(out, notes)


# ---- circuit breaker ------------------------------------------------------------------------------------

class CircuitOpen(Exception):
    def __init__(self, key: str, wait_s: float):
        super().__init__(f"the model provider {key} is not answering (circuit open for {wait_s:.0f} s more)")
        self.key, self.wait_s = key, wait_s


class CircuitBreaker:
    def __init__(self, env: Mapping[str, str] | None = None, *, clock: Any = time.monotonic):
        e = os.environ if env is None else env
        self.threshold = max(1, int(e.get("FF_CIRCUIT_FAILURES", "5")))
        self.open_s = max(1.0, float(e.get("FF_CIRCUIT_OPEN_S", "60")))
        self.clock = clock
        self._fails: dict[str, int] = {}
        self._opened: dict[str, float] = {}
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        """Raise CircuitOpen while the key's circuit is open; after the wait one trial call goes through."""
        with self._lock:
            at = self._opened.get(key)
            if at is None:
                return
            left = self.open_s - (self.clock() - at)
            if left > 0:
                raise CircuitOpen(key, left)
            del self._opened[key]           # half-open: this call is the trial
            self._fails[key] = self.threshold - 1

    def success(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)
            self._opened.pop(key, None)

    def failure(self, key: str) -> bool:
        """Count a failure; True when this one opened the circuit."""
        with self._lock:
            n = self._fails.get(key, 0) + 1
            self._fails[key] = n
            if n >= self.threshold and key not in self._opened:
                self._opened[key] = self.clock()
                return True
            return False

    def state(self) -> dict[str, Any]:
        with self._lock:
            now = self.clock()
            return {k: {"open": True, "seconds_left": round(max(0.0, self.open_s - (now - at)), 1)}
                    for k, at in self._opened.items()}


# ---- git checkpoints --------------------------------------------------------------------------------------

#: Never in a checkpoint and never deleted by a revert (the same secrets the file guard refuses).
SECRET_GLOBS = (".env", ".env.*", "*.pem", "*.key", "id_rsa", "id_rsa.*", "id_ed25519", "credentials.json",
                "*.p12", "*.pfx")


def _quiet_ctx() -> ToolContext:
    return ToolContext(run_id="runtime", task_id="checkpoint", agent="runtime")


class GitCheckpoints:
    """Checkpoint commits on `ff/work/<run id>` through ff.tools.git's hardened runner (hooks off, no signing)."""

    def __init__(self, git: Any, scratch_root: Path | None = None):
        self.git = git
        self.scratch_root = scratch_root

    def _run(self, args: list[str], index: Path | None = None, check: bool = True) -> str:
        extra = {"GIT_INDEX_FILE": str(index)} if index is not None else None
        done = self.git.run_git(_quiet_ctx(), args, check=check, extra_env=extra)
        return done.out().strip() if done.ok else ""

    def usable(self) -> bool:
        if self.git is None or not self.git.available()[0]:
            return False
        try:
            self.git.ensure_repo(_quiet_ctx())
        except ToolError:
            return False
        return True

    def _excludes(self) -> list[str]:
        return [f":(exclude,glob)**/{g}" for g in SECRET_GLOBS]

    def checkpoint(self, run_id: str, label: str) -> str | None:
        """Commit the working tree as it is now on the run's work branch; the commit id, or None (no repo)."""
        if not self.usable():
            return None
        branch = f"refs/heads/ff/work/{re.sub(r'[^A-Za-z0-9_-]', '-', run_id)}"
        with tempfile.TemporaryDirectory(prefix="ff-ckpt-") as tmp:
            index = Path(tmp) / "index"
            if self.git.has_head(_quiet_ctx()):
                self._run(["read-tree", "HEAD"], index)
            self.git.run_git(_quiet_ctx(), ["--no-literal-pathspecs", "add", "-A", "--", ".", *self._excludes()],
                             extra_env={"GIT_INDEX_FILE": str(index)})
            tree = self._run(["write-tree"], index)
            parent = self._run(["rev-parse", "--verify", "--quiet", branch], check=False) or \
                (self._run(["rev-parse", "HEAD"]) if self.git.has_head(_quiet_ctx()) else "")
            argv = ["commit-tree", tree, "-m", f"ff checkpoint: {label}"] + (["-p", parent] if parent else [])
            name, email = self.git.author
            env = {"GIT_INDEX_FILE": str(index), "GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email,
                   "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email}
            sha = self.git.run_git(_quiet_ctx(), argv, extra_env=env).out().strip()
            self._run(["update-ref", branch, sha])
        return sha

    def revert(self, sha: str) -> dict[str, Any]:
        """Put the working tree back to checkpoint `sha`: changed files restored, files added since moved to a
        scratch folder (nothing is lost); her branch and index stay as they are."""
        if not self.usable():
            raise ToolError("the workspace is not a git repository; nothing to revert")
        root = Path(self.git.root)
        kept = set(self._run(["ls-tree", "-r", "--name-only", sha]).splitlines())
        now = set(self._run(["--no-literal-pathspecs", "ls-files", "--cached", "--others", "--exclude-standard",
                             "--", ".", *self._excludes()]).splitlines())
        added = sorted(p for p in now - kept if p)
        moved_to = None
        if added:
            moved_to = Path(tempfile.mkdtemp(prefix="ff-reverted-", dir=self.scratch_root))
            for rel in added:
                src = root / rel
                if src.is_file():
                    dest = moved_to / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(src), str(dest))
        with tempfile.TemporaryDirectory(prefix="ff-ckpt-") as tmp:
            index = Path(tmp) / "index"
            self._run(["read-tree", sha], index)
            self._run(["checkout-index", "--all", "--force"], index)
        return {"checkpoint": sha, "restored": len(kept), "moved_aside": added,
                "moved_to": str(moved_to) if moved_to else None}


# ---- deploys ----------------------------------------------------------------------------------------------

class DeployGuard:
    """Images per deploy, and the rollback to the last healthy deploy's images (run only after her yes)."""

    def __init__(self, deploy: Any):
        self.deploy = deploy

    def images(self, file: str) -> dict[str, str]:
        """image name -> image id for the images the Compose file names (what is on this computer now)."""
        ctx = _quiet_ctx()
        names = self.deploy._run(ctx, ["compose", "-f", file, "config", "--images"], check=False).out().split()
        out = {}
        for name in sorted(set(names)):
            done = self.deploy._run(ctx, ["image", "inspect", "--format", "{{.Id}}", name], check=False)
            if done.ok and done.out().strip():
                out[name] = done.out().strip()
        return out

    def rollback(self, file: str, images: Mapping[str, str]) -> dict[str, Any]:
        ctx = _quiet_ctx()
        for name, image_id in sorted(images.items()):
            self.deploy._run(ctx, ["tag", image_id, name])
        done = self.deploy._run(ctx, ["compose", "-f", file, "up", "--detach", "--no-build"], check=False)
        return {"rolled_back": done.ok, "file": file, "images": dict(images), "exit_code": done.exit_code}

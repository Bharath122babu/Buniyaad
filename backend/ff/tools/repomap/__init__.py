"""repo.map: an Aider-style map of the repository's symbols, ranked for the task and cut to a token budget.

Instead of reading whole files, an engineering agent asks for the map: each file's top-level symbols
(functions, classes with their methods, constants, TS interfaces and types) with signatures, for the files that
matter most to the files it is working on. This is the main token saver for engineering.

How the ranking works (after Aider's repo map):

1. every Python and TS/JS file the workspace rules allow is parsed (:mod:`.symbols`); the result is cached by
   the file's modification time and size, in memory and, when ``cache_path`` is set, in a JSON file;
2. a graph links a file to every file that defines an identifier it references; an edge's weight grows with
   the square root of how often the name is used and shrinks with the number of files defining that name
   (common names say little); names the caller mentions weigh 10 times more, private names (``_x``) a tenth;
3. a personalised PageRank, restarted at the task's focus files (or at every file when there are none), ranks
   the files; each definition gets the rank flowing into it along the edges that name it;
4. the best definitions are taken, in rank order, as many as fit ``max_tokens`` (estimated at 4 characters a
   token), and printed grouped by file in source order. The focus files themselves are left out unless
   ``include_focus`` is set: the agent has them open already.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
from collections import defaultdict
from pathlib import Path
from typing import Any

from ff.tools.fs.paths import Confined
from ff.tools.spec import Hints, ToolContext, ToolError, ToolSpec
from sovereign.runtime import RuntimeFault

from .symbols import PYTHON, SCRIPT, FileSymbols, Symbol, file_symbols

MAX_FILES = 5000
MAX_FILE_BYTES = 1_000_000
DEFAULT_TOKENS = 1024
MAX_TOKENS = 8192
CHARS_PER_TOKEN = 4
_IDENT = re.compile(r"[A-Za-z_$][\w$]{2,}")


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN)


class RepoMap:
    def __init__(self, root: str | Path, *, cache_path: str | Path | None = None):
        self.confined = Confined(root)
        self.root = self.confined.root
        self.cache_path = Path(cache_path) if cache_path else None
        self._cache: dict[str, tuple[int, int, FileSymbols]] = {}
        self._lock = threading.Lock()
        self._dirty = False
        self.stats = {"parsed": 0, "cached": 0}
        self._load()

    # -- cache ---------------------------------------------------------------------------------------
    def _load(self) -> None:
        if self.cache_path is None or not self.cache_path.is_file():
            return
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            for rel, (mtime, size, record) in data.get("files", {}).items():
                self._cache[rel] = (int(mtime), int(size), FileSymbols.from_json(record))
        except (OSError, ValueError, KeyError, TypeError):
            self._cache = {}     # a damaged cache is rebuilt, never trusted

    def _save(self) -> None:
        if self.cache_path is None or not self._dirty:
            return
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.cache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": 1, "files": {
            rel: [m, s, rec.to_json()] for rel, (m, s, rec) in self._cache.items()}}), encoding="utf-8")
        os.replace(tmp, self.cache_path)
        self._dirty = False

    def symbols(self, rel: str) -> FileSymbols | None:
        """The parsed symbols of one workspace file (cached by mtime and size), or None for other file types."""
        path, rel = self.confined.resolve(rel)
        try:
            st = path.stat()
        except OSError:
            return None
        if st.st_size > MAX_FILE_BYTES:
            return None
        with self._lock:
            hit = self._cache.get(rel)
            if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
                self.stats["cached"] += 1
                return hit[2]
        try:
            text = path.read_bytes().decode("utf-8", "replace")
        except OSError:
            return None
        record = file_symbols(rel, text)
        if record is None:
            return None
        with self._lock:
            self._cache[rel] = (st.st_mtime_ns, st.st_size, record)
            self.stats["parsed"] += 1
            self._dirty = True
        return record

    def files(self, ctx: ToolContext, folder: str = ".") -> list[str]:
        suffixes = PYTHON | SCRIPT
        out = []
        try:
            for rel in self.confined.workspace._walk(None, folder, ctx.cancel):
                if os.path.splitext(rel)[1].lower() in suffixes:
                    out.append(rel)
                    if len(out) >= MAX_FILES:
                        break
        except RuntimeFault as e:
            raise ToolError(str(e)) from None
        return sorted(out)

    # -- ranking -------------------------------------------------------------------------------------
    @staticmethod
    def rank(records: dict[str, FileSymbols], focus: set[str], mentioned: set[str],
             iterations: int = 40, damping: float = 0.85) -> tuple[dict[str, float], dict[tuple[str, str], float]]:
        """(rank per file, rank per (file, symbol name)) by personalised PageRank over the reference graph."""
        definers: dict[str, set[str]] = defaultdict(set)
        for rel, rec in records.items():
            for d in rec.defs:
                definers[d.name].add(rel)
        edges: dict[str, list[tuple[str, str, float]]] = defaultdict(list)
        for rel, rec in records.items():
            for name, count in rec.refs.items():
                targets = definers.get(name)
                if not targets:
                    continue
                weight = math.sqrt(count) / len(targets)
                if name in mentioned:
                    weight *= 10
                if name.startswith("_"):
                    weight *= 0.1
                for target in targets:
                    if target != rel:
                        edges[rel].append((target, name, weight))
        nodes = list(records)
        if not nodes:
            return {}, {}
        start = {n: (1.0 if n in focus else 0.0) for n in nodes}
        if not any(start.values()):
            start = {n: 1.0 for n in nodes}
        total = sum(start.values())
        start = {n: v / total for n, v in start.items()}
        rank = dict(start)
        out_weight = {n: sum(w for _, _, w in edges.get(n, ())) for n in nodes}
        for _ in range(iterations):
            nxt = {n: (1 - damping) * start[n] for n in nodes}
            dangling = sum(rank[n] for n in nodes if out_weight[n] == 0)
            for n in nodes:
                if out_weight[n] == 0:
                    continue
                share = damping * rank[n] / out_weight[n]
                for target, _, w in edges[n]:
                    nxt[target] += share * w
            for n in nodes:
                nxt[n] += damping * dangling * start[n]
            rank = nxt
        def_rank: dict[tuple[str, str], float] = defaultdict(float)
        for n in nodes:
            if out_weight[n] == 0:
                continue
            for target, name, w in edges[n]:
                def_rank[(target, name)] += rank[n] * w / out_weight[n]
        for rel, rec in records.items():   # a little of the file's own rank, so unreferenced symbols still order
            for d in rec.defs:
                bonus = 1.0 if d.name in mentioned else 0.01
                def_rank[(rel, d.name)] += rank[rel] * bonus
        return rank, dict(def_rank)

    # -- rendering -----------------------------------------------------------------------------------
    @staticmethod
    def render(records: dict[str, FileSymbols], chosen: list[tuple[str, Symbol]]) -> str:
        by_file: dict[str, list[Symbol]] = defaultdict(list)
        order: list[str] = []
        for rel, sym in chosen:
            if rel not in by_file:
                order.append(rel)
            by_file[rel].append(sym)
        lines: list[str] = []
        for rel in order:
            wanted = {(s.name, s.line) for s in by_file[rel]}
            parents = {s.parent for s in by_file[rel] if s.parent}
            lines.append(f"{rel}:")
            for d in records[rel].defs:   # source order; a chosen method brings its class line
                if (d.name, d.line) in wanted or (d.kind == "class" and d.name in parents and d.parent is None):
                    indent = "    " if d.parent else ""
                    lines.append(f"│ {indent}{d.signature}")
            lines.append("")
        return "\n".join(lines).rstrip() + ("\n" if lines else "")

    def build(self, ctx: ToolContext, *, focus_files: list[str] | None = None, mentioned: list[str] | None = None,
              query: str | None = None, folder: str = ".", max_tokens: int = DEFAULT_TOKENS,
              include_focus: bool = False) -> dict[str, Any]:
        if not 64 <= max_tokens <= MAX_TOKENS:
            raise ToolError(f"max_tokens must be 64-{MAX_TOKENS}")
        focus = {self.confined.resolve(f)[1] for f in focus_files or []}
        names = set(mentioned or [])
        if query:
            names |= set(_IDENT.findall(query))
        self.stats = {"parsed": 0, "cached": 0}
        rels = self.files(ctx, folder)
        records: dict[str, FileSymbols] = {}
        errors = []
        for rel in sorted(set(rels) | focus):
            if ctx.cancel.is_set():
                raise ToolError("repo.map was cancelled")
            rec = self.symbols(rel)
            if rec is not None:
                records[rel] = rec
                if rec.error:
                    errors.append({"path": rel, "error": rec.error})
        for rel in records:   # a file named in the query (by path or file name) counts as focus
            base = os.path.basename(rel)
            if query and (rel in query or (len(base) > 4 and base in query)):
                focus.add(rel)
        if folder in (".", ""):   # forget files that are gone, so the cache does not grow without end
            with self._lock:
                for rel in [r for r in self._cache if r not in records]:
                    del self._cache[rel]
                    self._dirty = True
        self._save()
        _, def_rank = self.rank(records, focus, names)
        candidates: list[tuple[float, str, Symbol]] = []
        for rel, rec in records.items():
            if rel in focus and not include_focus:
                continue
            for d in rec.defs:
                candidates.append((def_rank.get((rel, d.name), 0.0), rel, d))
        candidates.sort(key=lambda c: (-c[0], c[1], c[2].line))
        # The longest prefix of the ranked candidates whose map fits the budget (binary search, as Aider does).
        lo, hi, best = 0, len(candidates), ""
        while lo < hi:
            mid = (lo + hi + 1) // 2
            text = self.render(records, [(rel, d) for _, rel, d in candidates[:mid]])
            if estimate_tokens(text) <= max_tokens:
                lo, best = mid, text
            else:
                hi = mid - 1
        shown_files = len({rel for _, rel, _ in candidates[:lo]})
        return {"map": best, "tokens": estimate_tokens(best), "max_tokens": max_tokens,
                "files_considered": len(records), "files_shown": shown_files, "symbols_shown": lo,
                "symbols_total": len(candidates), "truncated": lo < len(candidates),
                "focus_files": sorted(focus), "parse_errors": errors[:20],
                "cache": dict(self.stats),
                "note": "" if best else "no symbols to show (no Python or TS/JS files outside the focus files)"}

    def specs(self) -> list[ToolSpec]:
        def handler(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
            return self.build(ctx, focus_files=args.get("focus_files"), mentioned=args.get("mentioned"),
                              query=args.get("query"), folder=args.get("path", "."),
                              max_tokens=args.get("max_tokens", DEFAULT_TOKENS),
                              include_focus=args.get("include_focus", False))

        return [ToolSpec(
            "repo.map", "fs", "T0",
            "A compact map of the repository: the top-level functions, classes (with methods), constants and "
            "TS types of the Python and TS/JS files most related to your focus files, with signatures and no "
            "bodies, cut to max_tokens (default 1024). Use it before reading whole files; then fs.read only "
            "what you need. mentioned / query name identifiers or file names the task is about.",
            {"type": "object", "additionalProperties": False, "properties": {
                "focus_files": {"type": "array", "maxItems": 50,
                                "items": {"type": "string", "minLength": 1, "maxLength": 2048},
                                "description": "Files you are working on (the ranking starts from them)."},
                "mentioned": {"type": "array", "maxItems": 50, "items": {"type": "string", "minLength": 1,
                                                                        "maxLength": 100}},
                "query": {"type": "string", "maxLength": 2000, "description": "The task text, for identifiers."},
                "path": {"type": "string", "minLength": 1, "maxLength": 2048, "description": "Folder to map."},
                "max_tokens": {"type": "integer", "minimum": 64, "maximum": MAX_TOKENS},
                "include_focus": {"type": "boolean"}}},
            handler, Hints(read_only=True, destructive=False, idempotent=True, open_world=False))]


def tools(root: str | Path, *, cache_path: str | Path | None = None) -> list[ToolSpec]:
    return RepoMap(root, cache_path=cache_path).specs()


__all__ = ["RepoMap", "estimate_tokens", "tools"]

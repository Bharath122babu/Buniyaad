"""Incremental build and dry-run planning (design v3, B6).

build(): walk the graph level by level. For each node, hash the values of
everything it declared it reads (plus any context inputs, such as the
schemes data version). If the hash equals the last successful run's,
reuse that output (clean). Otherwise look in the memo, and only then run
the node. Early cutoff needs no special code: when a rerun produces the
same output, its dependents' input hashes are unchanged and they come out
clean.

plan(): before building, diff two state versions to leaf paths and list
the nodes whose reads intersect the diff, plus everything downstream.
It is an upper bound; early cutoff can make the real build smaller.
"""
from __future__ import annotations

import copy
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Literal, Protocol

from ..hashing import sha256
from ..state import pointer
from .graph import Graph, Node
from .tracked import MissingInput, TrackedState, UndeclaredRead

_ABSENT = {"__absent__": True}


class Outcome(str, Enum):
    RAN = "ran"
    CUTOFF = "cutoff"      # reran, output identical to last time
    CLEAN = "clean"        # inputs unchanged, last output reused
    MEMO = "memo"          # inputs seen before, output taken from memo
    WAITING = "waiting"    # a declared input is not in the state yet
    BLOCKED = "blocked"    # an input asset failed its checks; not run on bad input
    FAILED = "failed"

    @property
    def has_output(self) -> bool:
        return self in (Outcome.RAN, Outcome.CUTOFF, Outcome.CLEAN, Outcome.MEMO)


class Blocked(Exception):
    """Raised by a node whose input asset is not fit to build on."""


class Superseded(Exception):
    """Raised between levels when a newer state version makes this build obsolete."""


@dataclass
class RunRecord:
    node_id: str
    node_version: int
    inputs_hash: str
    outcome: Outcome
    output: Any = None
    output_hash: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)
    ms: int = 0
    tokens_in: int = 0
    tokens_out: int = 0


class Memo(Protocol):
    def get(self, key: str) -> tuple[Any, str] | None: ...
    def put(self, key: str, output: Any, output_hash: str) -> None: ...


class DictMemo:
    def __init__(self) -> None:
        self.data: dict[str, tuple[Any, str]] = {}

    def get(self, key: str) -> tuple[Any, str] | None:
        hit = self.data.get(key)
        return (copy.deepcopy(hit[0]), hit[1]) if hit else None

    def put(self, key: str, output: Any, output_hash: str) -> None:
        self.data[key] = (copy.deepcopy(output), output_hash)


Emit = Callable[[str, dict[str, Any]], None]


class BuildContext:
    """What LLM and data-backed nodes need beyond the state.

    `versions` feeds Node.ctx_inputs into the input hash. `usage` collects
    tokens per node; AI functions add to it through `add_usage`.
    """

    def __init__(self, versions: dict[str, Any] | None = None, emit: Emit | None = None, **services: Any):
        self.versions = versions or {}
        self.emit: Emit = emit or (lambda _type, _payload: None)
        self.services = services
        self.node_id: str | None = None
        self.usage: dict[str, list[int]] = {}

    def __getattr__(self, name: str) -> Any:
        try:
            return self.services[name]
        except KeyError:
            raise AttributeError(name) from None

    def add_usage(self, tokens_in: int, tokens_out: int) -> None:
        if self.node_id is None:
            return
        u = self.usage.setdefault(self.node_id, [0, 0])
        u[0] += tokens_in
        u[1] += tokens_out


@dataclass
class BuildResult:
    derived: dict[str, Any]
    records: dict[str, RunRecord]
    superseded: bool = False

    @property
    def stats(self) -> dict[str, Any]:
        counts = {o.value: 0 for o in Outcome}
        for r in self.records.values():
            counts[r.outcome.value] += 1
        return {
            "nodes": len(self.records),
            "rebuilt": counts["ran"] + counts["cutoff"],
            "reused": counts["clean"] + counts["memo"],
            "outcomes": counts,
            "ms": sum(r.ms for r in self.records.values()),
            "tokens_in": sum(r.tokens_in for r in self.records.values()),
            "tokens_out": sum(r.tokens_out for r in self.records.values()),
            "superseded": self.superseded,
        }


def inputs_hash(node: Node, doc: dict[str, Any], ctx: BuildContext | None = None) -> str:
    entries: list[Any] = []
    for pattern in node.reads:
        for concrete in pointer.expand(doc, pattern):
            try:
                value = pointer.get(doc, concrete)
            except pointer.PointerError:
                value = _ABSENT
            entries.append([concrete, value])
        entries.append(["#pattern", pattern])
    for key in node.ctx_inputs:
        entries.append(["#ctx", key, (ctx.versions.get(key) if ctx else None)])
    return sha256(node.id, node.version, entries)


def memo_key(node: Node, ih: str) -> str:
    return sha256("memo", node.id, node.version, ih)


def build(
    graph: Graph,
    state: dict[str, Any],
    prior: dict[str, RunRecord] | None = None,
    memo: Memo | None = None,
    mode: Literal["incremental", "full"] = "incremental",
    ctx: BuildContext | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> BuildResult:
    """Compile `state` (whose /derived is ignored) into derived outputs."""
    prior = prior or {}
    ctx = ctx or BuildContext()
    doc = copy.deepcopy(state)
    doc["derived"] = {}
    records: dict[str, RunRecord] = {}

    for level in graph.levels:
        if should_stop is not None and should_stop():
            ctx.emit("build_superseded", {"done": len(records)})
            return BuildResult(doc["derived"], records, superseded=True)
        for nid in level:
            node = graph.nodes[nid]
            record = _step(node, doc, prior.get(nid), memo, mode, ctx)
            records[nid] = record
            if record.outcome.has_output:
                doc["derived"][node.name] = copy.deepcopy(record.output)

    return BuildResult(derived=doc["derived"], records=records)


def _step(node: Node, doc: dict[str, Any], last: RunRecord | None, memo: Memo | None, mode: str,
          ctx: BuildContext) -> RunRecord:
    ih = inputs_hash(node, doc, ctx)
    same_node = last is not None and last.node_version == node.version
    if mode == "incremental" and same_node and last.inputs_hash == ih and last.outcome.has_output:
        ctx.emit("node_skipped", {"node": node.id, "reason": "clean"})
        return RunRecord(node.id, node.version, ih, Outcome.CLEAN, last.output, last.output_hash)

    key = memo_key(node, ih)
    if mode == "incremental" and memo is not None and (hit := memo.get(key)) is not None:
        ctx.emit("node_skipped", {"node": node.id, "reason": "memo"})
        return RunRecord(node.id, node.version, ih, Outcome.MEMO, hit[0], hit[1])

    ctx.emit("node_started", {"node": node.id, "kind": node.kind})
    started = time.perf_counter()
    view = TrackedState(doc, node.id, node.reads)
    ctx.node_id = node.id
    try:
        output = node.fn(view, ctx) if node.uses_ctx else node.fn(view)
    except MissingInput as exc:
        ctx.emit("node_waiting", {"node": node.id, "missing": exc.path})
        return RunRecord(node.id, node.version, ih, Outcome.WAITING, detail={"missing": exc.path})
    except Blocked as exc:
        ctx.emit("node_blocked", {"node": node.id, "reason": str(exc)})
        return RunRecord(node.id, node.version, ih, Outcome.BLOCKED, detail={"reason": str(exc)})
    except UndeclaredRead:
        raise  # a graph bug, not a runtime failure: the input hash would be wrong
    except Exception as exc:  # a failing node must not take the build down
        ctx.emit("node_failed", {"node": node.id, "error": type(exc).__name__})
        return RunRecord(node.id, node.version, ih, Outcome.FAILED,
                         detail={"error": type(exc).__name__, "message": str(exc)[:500]})
    finally:
        ctx.node_id = None
    ms = int((time.perf_counter() - started) * 1000)
    tokens_in, tokens_out = ctx.usage.get(node.id, [0, 0])

    oh = sha256(output)
    if memo is not None:
        memo.put(key, output, oh)
    cutoff = same_node and last.output_hash == oh
    outcome = Outcome.CUTOFF if cutoff else Outcome.RAN
    ctx.emit("node_done", {"node": node.id, "outcome": outcome.value, "ms": ms,
                           "tokens_in": tokens_in, "tokens_out": tokens_out})
    return RunRecord(node.id, node.version, ih, outcome, output, oh, detail={"reads": sorted(view.reads)},
                     ms=ms, tokens_in=tokens_in, tokens_out=tokens_out)


@dataclass
class Plan:
    changed_paths: list[str]
    dirty: list[dict[str, Any]]        # nodes whose own reads changed, with the paths why
    downstream: list[str]              # nodes that may rebuild because a dependency did
    reused: list[str]

    def as_dict(self) -> dict[str, Any]:
        return {
            "changed_paths": self.changed_paths,
            "dirty": self.dirty,
            "downstream_up_to": self.downstream,
            "reused": self.reused,
            "rebuild_up_to": len(self.dirty) + len(self.downstream),
        }


def plan(graph: Graph, before: dict[str, Any], after: dict[str, Any]) -> Plan:
    def strip(d: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in d.items() if k not in ("derived", "version")}

    changed = sorted(pointer.diff_paths(strip(before), strip(after)))
    dirty: dict[str, set[str]] = {}
    for node in graph.order():
        for pattern in node.reads:
            if pointer.is_prefix("/derived", pattern):
                continue
            for path in changed:
                # A changed leaf matters if it lies under a read, or if a read lies under it
                # (a whole product added or removed changes every field the pattern names).
                if pointer.covers(pattern, path) or pointer.is_structural_prefix(path, pattern):
                    dirty.setdefault(node.id, set()).add(path)
    downstream = graph.descendants(set(dirty)) - set(dirty)
    order = [n.id for n in graph.order()]
    return Plan(
        changed_paths=changed,
        dirty=[{"node": nid, "because": sorted(dirty[nid])} for nid in order if nid in dirty],
        downstream=[nid for nid in order if nid in downstream],
        reused=[nid for nid in order if nid not in dirty and nid not in downstream],
    )

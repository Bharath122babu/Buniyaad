"""Derivation nodes and the dependency graph between them (design v3, B5).

A node declares the state paths it reads (patterns, '*' matches one
token) and writes exactly one output at /derived/<name>. A node depends
on another when one of its read patterns lies under the other's output.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Literal

from ..state import pointer

NodeKind = Literal["code", "llm", "template"]


@dataclass(frozen=True)
class Node:
    id: str                      # stable short id, e.g. "D3"
    name: str                    # output key under /derived
    version: int                 # bump when the function's logic changes
    reads: tuple[str, ...]
    fn: Callable[[Any], Any] = field(compare=False, repr=False)
    kind: NodeKind = "code"
    is_asset: bool = False
    # Values from the build context that the output depends on but that are not in
    # the state, e.g. the version of the schemes data. They join the input hash.
    ctx_inputs: tuple[str, ...] = ()

    @property
    def uses_ctx(self) -> bool:
        return self.kind != "code" or bool(self.ctx_inputs)

    @property
    def output_path(self) -> str:
        return f"/derived/{self.name}"

    def __post_init__(self) -> None:
        if not self.reads:
            raise ValueError(f"{self.id} declares no reads")
        for pattern in self.reads:
            pointer.parse(pattern)


class GraphError(ValueError):
    pass


class Graph:
    def __init__(self, nodes: list[Node]):
        ids = [n.id for n in nodes]
        names = [n.name for n in nodes]
        if len(set(ids)) != len(ids) or len(set(names)) != len(names):
            raise GraphError("node ids and names must be unique")
        self.nodes: dict[str, Node] = {n.id: n for n in nodes}
        self._by_output = {n.output_path: n.id for n in nodes}
        self.deps: dict[str, set[str]] = {n.id: self._deps_of(n) for n in nodes}
        self.dependents: dict[str, set[str]] = {n.id: set() for n in nodes}
        for nid, deps in self.deps.items():
            for d in deps:
                self.dependents[d].add(nid)
        self.levels: list[list[str]] = self._topo_levels()

    def _deps_of(self, node: Node) -> set[str]:
        deps = set()
        for pattern in node.reads:
            if not pointer.is_prefix("/derived", pattern):
                continue
            tokens = pointer.parse(pattern)
            if len(tokens) < 2 or tokens[1] == pointer.WILDCARD:
                raise GraphError(f"{node.id} must name the derived output it reads: {pattern}")
            out = pointer.join(tokens[:2])
            if out not in self._by_output:
                raise GraphError(f"{node.id} reads {pattern}, which no node writes")
            if self._by_output[out] == node.id:
                raise GraphError(f"{node.id} reads its own output")
            deps.add(self._by_output[out])
        return deps

    def _topo_levels(self) -> list[list[str]]:
        remaining = {nid: set(deps) for nid, deps in self.deps.items()}
        levels: list[list[str]] = []
        while remaining:
            ready = sorted(nid for nid, deps in remaining.items() if not deps)
            if not ready:
                raise GraphError(f"cycle among {sorted(remaining)}")
            levels.append(ready)
            for nid in ready:
                del remaining[nid]
            for deps in remaining.values():
                deps.difference_update(ready)
        return levels

    def order(self) -> list[Node]:
        return [self.nodes[nid] for level in self.levels for nid in level]

    def descendants(self, ids: set[str]) -> set[str]:
        seen: set[str] = set()
        stack = list(ids)
        while stack:
            for child in self.dependents[stack.pop()]:
                if child not in seen:
                    seen.add(child)
                    stack.append(child)
        return seen

"""Read-tracking view of the state handed to every node (design v3, B6).

A node may only read what it declared. Reading anything else raises
UndeclaredRead, which tests catch, so the declared reads, and therefore
the input hash, always cover everything the node's output depends on.
"""
from __future__ import annotations

import copy
from typing import Any

from ..state import pointer


class MissingInput(Exception):
    """A declared input is not in the state yet; the node waits."""

    def __init__(self, path: str):
        super().__init__(path)
        self.path = path


class UndeclaredRead(Exception):
    def __init__(self, node_id: str, path: str):
        super().__init__(f"{node_id} read {path}, which it did not declare")
        self.node_id = node_id
        self.path = path


class TrackedState:
    def __init__(self, doc: dict[str, Any], node_id: str, patterns: tuple[str, ...]):
        self._doc = doc
        self._node_id = node_id
        self._patterns = patterns
        self.reads: set[str] = set()

    def _check_value(self, path: str) -> None:
        if not any(pointer.covers(p, path) for p in self._patterns):
            raise UndeclaredRead(self._node_id, path)

    def _check_structure(self, path: str) -> None:
        # Listing children is allowed only where a declared pattern has a wildcard
        # right below `path`; the input hash then expands over those same children.
        depth = len(pointer.parse(path))
        for p in self._patterns:
            if pointer.covers(p, path):
                return
            if pointer.is_structural_prefix(path, p) and pointer.parse(p)[depth] == pointer.WILDCARD:
                return
        raise UndeclaredRead(self._node_id, path)

    def get(self, path: str) -> Any:
        """The value at `path`; raises MissingInput when absent."""
        self._check_value(path)
        self.reads.add(path)
        try:
            # Copy so a node cannot mutate the shared document.
            return copy.deepcopy(pointer.get(self._doc, path))
        except pointer.PointerError as exc:
            raise MissingInput(path) from exc

    def get_or(self, path: str, default: Any) -> Any:
        try:
            return self.get(path)
        except MissingInput:
            return default

    def keys(self, path: str) -> list[str]:
        """Child keys (object) or indices (array) at `path`; empty when absent."""
        self._check_structure(path)
        try:
            node = pointer.get(self._doc, path)
        except pointer.PointerError:
            return []
        return pointer.children(node)

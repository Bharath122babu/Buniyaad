"""JSON Patch (RFC 6902) application and inversion (design v3, B4).

Supports add, remove, replace and test. move and copy are not needed by
any patch source (Interviewer, forms, red tests, forks) and are refused,
which keeps inversion simple and exact.
"""
from __future__ import annotations

import copy
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator

from . import pointer
from .invariants import Issue

# Paths no patch may touch: the compiler owns /derived, the store owns identity and version.
FORBIDDEN_PREFIXES = ("/derived", "/business_id", "/version", "/schema_version")


class PatchError(ValueError):
    def __init__(self, message: str, path: str = ""):
        super().__init__(message)
        self.path = path

    def issue(self) -> Issue:
        return Issue(self.path, "patch.invalid", "error", str(self))


class Op(BaseModel):
    model_config = ConfigDict(extra="forbid")

    op: Literal["add", "remove", "replace", "test"]
    path: str
    value: Any = None

    @model_validator(mode="after")
    def _value_required(self) -> "Op":
        if self.op in ("add", "replace", "test") and "value" not in self.model_fields_set:
            raise ValueError(f"'{self.op}' needs a value")
        return self


def parse_ops(raw: list[dict[str, Any]]) -> list[Op]:
    if not raw:
        raise PatchError("a patch needs at least one operation")
    return [Op.model_validate(r) for r in raw]


def check_paths(ops: list[Op]) -> None:
    for op in ops:
        pointer.parse(op.path)  # raises on malformed pointers
        if op.path == "":
            raise PatchError("a patch cannot replace the whole state", op.path)
        for prefix in FORBIDDEN_PREFIXES:
            if pointer.is_prefix(prefix, op.path):
                raise PatchError(f"{prefix} cannot be changed by a patch", op.path)


def apply(doc: dict[str, Any], ops: list[Op]) -> tuple[dict[str, Any], list[Op]]:
    """Apply ops to a copy of `doc`. Returns the new document and the inverse ops.

    Applying the inverse ops to the new document gives back `doc` exactly.
    """
    check_paths(ops)
    out = copy.deepcopy(doc)
    inverse: list[Op] = []
    for op in ops:
        inverse.insert(0, _apply_one(out, op))
    return out, [i for i in inverse if i is not None]


def _parent(doc: Any, path: str) -> tuple[Any, str]:
    tokens = pointer.parse(path)
    parent_ptr = pointer.join(tokens[:-1])
    try:
        parent = pointer.get(doc, parent_ptr)
    except pointer.PointerError as exc:
        raise PatchError("parent does not exist", path) from exc
    return parent, tokens[-1]


def _apply_one(doc: dict[str, Any], op: Op) -> Op | None:
    parent, key = _parent(doc, op.path)
    value = copy.deepcopy(op.value)

    if op.op == "test":
        try:
            current = pointer.get(doc, op.path)
        except pointer.PointerError as exc:
            raise PatchError("test failed: path missing", op.path) from exc
        if current != value:
            raise PatchError("test failed: value differs", op.path)
        return None

    if isinstance(parent, dict):
        existed = key in parent
        old = parent.get(key)
        if op.op == "add":
            parent[key] = value
            return Op(op="replace", path=op.path, value=old) if existed else Op(op="remove", path=op.path)
        if not existed:
            raise PatchError(f"{op.op}: path missing", op.path)
        if op.op == "replace":
            parent[key] = value
            return Op(op="replace", path=op.path, value=old)
        del parent[key]
        return Op(op="add", path=op.path, value=old)

    if isinstance(parent, list):
        if op.op == "add":
            if key == "-":
                parent.append(value)
                return Op(op="remove", path=_sibling(op.path, len(parent) - 1))
            index = _index(key, len(parent) + 1, op.path)
            parent.insert(index, value)
            return Op(op="remove", path=op.path)
        index = _index(key, len(parent), op.path)
        old = parent[index]
        if op.op == "replace":
            parent[index] = value
            return Op(op="replace", path=op.path, value=old)
        del parent[index]
        return Op(op="add", path=op.path, value=old)

    raise PatchError("parent is not an object or array", op.path)


def _index(token: str, bound: int, path: str) -> int:
    if not token.isdigit() or (len(token) > 1 and token.startswith("0")):
        raise PatchError("array index must be a non-negative integer", path)
    index = int(token)
    if index >= bound:
        raise PatchError("array index out of range", path)
    return index


def _sibling(path: str, index: int) -> str:
    tokens = pointer.parse(path)
    return pointer.join(tokens[:-1] + [str(index)])


def dump_ops(ops: list[Op]) -> list[dict[str, Any]]:
    return [o.model_dump(exclude_none=False) if o.op != "remove" else {"op": "remove", "path": o.path} for o in ops]

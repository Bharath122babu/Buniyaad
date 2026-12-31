"""JSON Pointer (RFC 6901) helpers over plain dict/list documents.

The compiler, the patch engine and the rebuild planner all address state
by pointer, so these functions are the single place that knows how
pointers map onto nested dicts and lists.
"""
from __future__ import annotations

from typing import Any, Iterator

WILDCARD = "*"


class PointerError(KeyError):
    """Raised when a pointer does not resolve in a document."""


def escape(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def unescape(token: str) -> str:
    return token.replace("~1", "/").replace("~0", "~")


def parse(pointer: str) -> list[str]:
    if pointer == "":
        return []
    if not pointer.startswith("/"):
        raise PointerError(f"pointer must start with '/': {pointer!r}")
    return [unescape(t) for t in pointer[1:].split("/")]


def join(tokens: list[str]) -> str:
    return "".join("/" + escape(t) for t in tokens)


def _step(node: Any, token: str, pointer: str) -> Any:
    if isinstance(node, dict):
        if token not in node:
            raise PointerError(pointer)
        return node[token]
    if isinstance(node, list):
        if not token.isdigit() or int(token) >= len(node):
            raise PointerError(pointer)
        return node[int(token)]
    raise PointerError(pointer)


def get(doc: Any, pointer: str) -> Any:
    node = doc
    for token in parse(pointer):
        node = _step(node, token, pointer)
    return node


def exists(doc: Any, pointer: str) -> bool:
    try:
        get(doc, pointer)
    except PointerError:
        return False
    return True


def is_prefix(prefix: str, pointer: str) -> bool:
    """True if `prefix` equals `pointer` or is an ancestor of it."""
    p, q = parse(prefix), parse(pointer)
    return len(p) <= len(q) and q[: len(p)] == p


def match(pattern: str, pointer: str) -> bool:
    """True if a concrete pointer matches a pattern; '*' matches one token."""
    p, q = parse(pattern), parse(pointer)
    if len(p) != len(q):
        return False
    return all(a == WILDCARD or a == b for a, b in zip(p, q))


def covers(pattern: str, pointer: str) -> bool:
    """True if `pointer` is the match of `pattern` or lies beneath one."""
    p, q = parse(pattern), parse(pointer)
    if len(q) < len(p):
        return False
    return all(a == WILDCARD or a == b for a, b in zip(p, q[: len(p)]))


def is_structural_prefix(pointer: str, pattern: str) -> bool:
    """True if `pointer` (concrete) could be an ancestor of a match of `pattern`."""
    q, p = parse(pointer), parse(pattern)
    if len(q) >= len(p):
        return False
    return all(a == WILDCARD or a == b for a, b in zip(p[: len(q)], q))


def expand(doc: Any, pattern: str) -> list[str]:
    """Concrete pointers a pattern can address in `doc`.

    Wildcards expand over the children that exist. Non-wildcard tokens are
    kept even when absent, so the caller can see (and hash) that a value
    the pattern names is missing.
    """
    results: list[str] = []

    def walk(node: Any, tokens: list[str], done: list[str]) -> None:
        if not tokens:
            results.append(join(done))
            return
        head, rest = tokens[0], tokens[1:]
        if head == WILDCARD:
            for key in children(node):
                walk(_child(node, key), rest, done + [key])
            return
        walk(_child(node, head), rest, done + [head])

    walk(doc, parse(pattern), [])
    return results


_ABSENT = object()


def _child(node: Any, key: str) -> Any:
    if node is _ABSENT:
        return _ABSENT
    try:
        return _step(node, key, key)
    except PointerError:
        return _ABSENT


def children(node: Any) -> list[str]:
    if isinstance(node, dict):
        return sorted(node.keys())
    if isinstance(node, list):
        return [str(i) for i in range(len(node))]
    return []


def leaves(doc: Any, prefix: str = "") -> Iterator[tuple[str, Any]]:
    """Yield (pointer, value) for every scalar and every empty container."""
    if isinstance(doc, dict) and doc:
        for key in sorted(doc):
            yield from leaves(doc[key], prefix + "/" + escape(key))
    elif isinstance(doc, list) and doc:
        for i, item in enumerate(doc):
            yield from leaves(item, f"{prefix}/{i}")
    else:
        yield prefix, doc


def diff_paths(before: Any, after: Any) -> set[str]:
    """Leaf pointers whose value differs, or that exist on one side only."""
    a = dict(leaves(before))
    b = dict(leaves(after))
    changed = {p for p in a.keys() | b.keys() if a.get(p, _ABSENT) != b.get(p, _ABSENT)}
    # A scalar replaced by an equal-valued scalar of another type (1 vs 1.0, True vs 1)
    # compares equal in Python; JSON treats them as different, so check types too.
    changed |= {p for p in a.keys() & b.keys() if type(a[p]) is not type(b[p])}
    return changed

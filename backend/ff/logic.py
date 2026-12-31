"""A small, strict JSON Logic evaluator for scheme eligibility (design v3, B10).

Supports: var, ==, !=, <, <=, >, >=, and, or, !, in, and literals. Unknown
operators raise, so a typo in the schemes file fails tests instead of
silently matching. `explain` returns which leaf conditions held, which the
app shows as "why it matches".
"""
from __future__ import annotations

from typing import Any

_COMPARE = {
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
    "<": lambda a, b: a is not None and b is not None and a < b,
    "<=": lambda a, b: a is not None and b is not None and a <= b,
    ">": lambda a, b: a is not None and b is not None and a > b,
    ">=": lambda a, b: a is not None and b is not None and a >= b,
}


class LogicError(ValueError):
    pass


def evaluate(rule: Any, data: dict[str, Any]) -> Any:
    if not isinstance(rule, dict):
        return [evaluate(r, data) for r in rule] if isinstance(rule, list) else rule
    if len(rule) != 1:
        raise LogicError(f"a rule has exactly one operator: {rule}")
    (op, args), = rule.items()
    if op == "var":
        name = args[0] if isinstance(args, list) else args
        return data.get(name)
    if not isinstance(args, list):
        args = [args]
    if op in _COMPARE:
        if len(args) != 2:
            raise LogicError(f"{op} takes two arguments")
        return _COMPARE[op](evaluate(args[0], data), evaluate(args[1], data))
    if op == "and":
        return all(bool(evaluate(a, data)) for a in args)
    if op == "or":
        return any(bool(evaluate(a, data)) for a in args)
    if op == "!":
        return not bool(evaluate(args[0], data))
    if op == "in":
        needle, haystack = evaluate(args[0], data), evaluate(args[1], data)
        return haystack is not None and needle in haystack
    raise LogicError(f"unknown operator {op!r}")


def explain(rule: Any, data: dict[str, Any]) -> list[dict[str, Any]]:
    """Leaf conditions of an and-tree with whether each held."""
    if rule is True:
        return []
    if isinstance(rule, dict) and set(rule) == {"and"}:
        return [c for sub in rule["and"] for c in explain(sub, data)]
    return [{"rule": rule, "held": bool(evaluate(rule, data))}]


def variables(rule: Any) -> set[str]:
    if isinstance(rule, dict):
        (op, args), = rule.items()
        if op == "var":
            return {args[0] if isinstance(args, list) else args}
        return set().union(*(variables(a) for a in (args if isinstance(args, list) else [args])))
    if isinstance(rule, list):
        return set().union(*(variables(a) for a in rule)) if rule else set()
    return set()

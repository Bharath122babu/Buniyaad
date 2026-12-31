"""The plan checker, in code (contract: "plan checker in code").

Invariants a plan must meet before any step runs: 1 to 8 steps; unique ids;
every agent is a known, enabled work agent (workspace agents only for an
operator); dependencies name steps of the
same plan and form no cycle; step tools are enabled tools of that agent;
reads are JSON pointers into the business state; success criteria are
present and code checks are well formed.
"""
from __future__ import annotations

import re
from typing import Any

from .checks import CODE_CHECK
from .config import AgentConfig
from .profiles import PROFILES
from .tools.registry import Registry

MAX_STEPS = 8
STATE_READ = re.compile(r"^/(founder|idea|money|products|segments|channels|plan|assumptions|derived)(/[A-Za-z0-9_*~-]+)*$")


def check_plan(plan: dict[str, Any], registry: Registry, config: AgentConfig, *, operator: bool = False) -> list[str]:
    """Problems with a plan; empty when it may run. `operator`: the goal's founder may use the workspace."""
    steps = plan.get("steps") or []
    errors: list[str] = []
    if not 1 <= len(steps) <= MAX_STEPS:
        errors.append(f"a plan has 1 to {MAX_STEPS} steps, not {len(steps)}")
    ids = [s.get("id") for s in steps]
    if len(ids) != len(set(ids)):
        errors.append("step ids must be unique")
    enabled_tools = {t.name for t in registry.enabled(config)}
    for s in steps:
        errors += _check_step(s, set(ids), enabled_tools, config, operator)
    if not errors:
        cycle = find_cycle(steps)
        if cycle:
            errors.append("dependencies form a cycle: " + " -> ".join(cycle))
    return errors


def _check_step(s: dict[str, Any], ids: set[str], enabled_tools: set[str], config: AgentConfig,
                operator: bool) -> list[str]:
    sid, errors = s.get("id"), []
    profile = PROFILES.get(s.get("agent", ""))
    if profile is None or profile.kind != "work":
        return [f"{sid}: {s.get('agent')!r} is not a work agent"]
    if not profile.enabled(config):
        errors.append(f"{sid}: {profile.name} is turned off in this build")
    elif profile.feature == "workspace" and not operator:
        errors.append(f"{sid}: {profile.name} works only for operators (FF_AGENT_OPERATORS)")
    for dep in s.get("depends_on", []):
        if dep not in ids or dep == sid:
            errors.append(f"{sid}: depends on unknown step {dep!r}")
    allowed = set(profile.tools) & enabled_tools
    for tool in s.get("tools") or []:
        if tool not in allowed:
            errors.append(f"{sid}: {tool!r} is not an enabled tool of {profile.name}")
    for path in s.get("reads") or []:
        if not STATE_READ.match(path):
            errors.append(f"{sid}: read {path!r} is not a path in the business state")
    if not s.get("success"):
        errors.append(f"{sid}: needs at least one success check")
    for c in s.get("success") or []:
        if c.split(":", 1)[0] in ("tool", "field", "approval") and not CODE_CHECK.match(c.strip()):
            errors.append(f"{sid}: malformed code check {c!r}")
    return errors


def find_cycle(steps: list[dict[str, Any]]) -> list[str] | None:
    """A dependency cycle as a list of ids, or None (depth-first search, colours in a dict)."""
    graph = {s["id"]: list(s.get("depends_on", [])) for s in steps}
    colour: dict[str, int] = {}

    def visit(node: str, path: list[str]) -> list[str] | None:
        colour[node] = 1
        for dep in graph.get(node, []):
            if colour.get(dep) == 1:
                return path[path.index(dep):] + [dep] if dep in path else [node, dep]
            if colour.get(dep) is None and (found := visit(dep, path + [dep])):
                return found
        colour[node] = 2
        return None

    for start in graph:
        if colour.get(start) is None and (found := visit(start, [start])):
            return found
    return None


def order(steps: list[dict[str, Any]]) -> list[str]:
    """Ids in a dependency-respecting order (stable: plan order breaks ties)."""
    done: list[str] = []
    pending = [s["id"] for s in steps]
    deps = {s["id"]: set(s.get("depends_on", [])) for s in steps}
    while pending:
        ready = [i for i in pending if deps[i] <= set(done)]
        if not ready:
            raise ValueError("dependencies form a cycle")
        done += ready
        pending = [i for i in pending if i not in ready]
    return done

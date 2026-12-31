"""Offline evaluation of measured routes. Never initiates a provider request."""
from math import isfinite


def select(registry, task, context, output, capabilities):
    candidates = []
    for model in registry["models"]:
        if not set(capabilities).issubset(model["verified"]):
            continue
        if context + output > model["context_window"] or output > model["max_output"]:
            continue
        score = model["benchmarks"].get(task)
        if not score or score["tasks"] < registry["minimum_samples"]:
            continue
        successes = score["successes"]
        if not 0 < successes <= score["tasks"] or successes / score["tasks"] < registry["minimum_success"]:
            continue
        if "tools" in capabilities and score.get("tool_accuracy", 0) < registry["minimum_tool_accuracy"]:
            continue
        # Total charge includes failed attempts, retries and escalations.
        cost = score["total_charge"] / successes
        if isfinite(cost) and cost >= 0:
            candidates.append((cost, model["id"]))
    return min(candidates)[1] if candidates else None

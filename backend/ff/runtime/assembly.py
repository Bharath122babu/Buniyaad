"""One work order per run. Child and station cursor commit together in Runtime._spawn."""

import re

STATIONS = (
    "System Designer",
    "Full-stack Builder",
    "Test Engineer",
    "Verifier",
    "Personal Assistant",
)
BUILD = re.compile(
    r"^(?:(?:please|can you|i want you to)\s+)*(?:build|create|implement|make|develop)\b.{0,150}?\b(?:app|application|site|website|webapp|dashboard|api|platform|software|service|feature)\b",
    re.I,
)
ALLOWED = (
    {"repo.map", "fs.read", "fs.glob", "fs.grep", "git.status"},
    {
        "repo.map",
        "fs.read",
        "fs.glob",
        "fs.grep",
        "fs.edit",
        "fs.write",
        "fs.apply_patch",
        "git.diff",
        "editor.diff",
    },
    {
        "fs.read",
        "fs.glob",
        "fs.grep",
        "git.diff",
        "tests.run",
        "terminal.open",
        "terminal.run",
        "terminal.read",
        "terminal.close",
    },
)
INSTRUCTIONS = (
    "Design the smallest build. Return status done, build_order (nonempty list), acceptance checks and summary.",
    "Implement the design using file tools. Report status done, changed_files and summary. Independent testing follows.",
    "Run relevant automated tests without modifying code. Return status done, passed count, failed count and summary.",
)


def gate(index, task, evidence):
    result = task.result or {}
    if task.state != "completed" or result.get("status") != "done":
        return str(result.get("summary") or task.state_reason or "incomplete station")[
            :500
        ]
    if index == 0:
        order = result.get("build_order")
        if not isinstance(order, list) or not any(
            isinstance(x, str) and x.strip() for x in order
        ):
            return "Missing build order"
    elif index == 1:
        if not any(
            x.get("ok") and x["tool"] in {"fs.write", "fs.edit", "fs.apply_patch"}
            for x in evidence
        ):
            return "No successful file change recorded"
    else:
        tests = [x for x in evidence if x["tool"] in {"tests.run", "terminal.run"}]
        if not tests or not tests[-1].get("ok") or tests[-1].get("exit_code") != 0:
            return (
                "No successful test execution: " + str(result.get("summary", ""))[:400]
            )
        counts = (
            result.get("tests") if isinstance(result.get("tests"), dict) else result
        )
        if (
            type(counts.get("passed")) is not int
            or counts["passed"] < 1
            or counts.get("failed") != 0
        ):
            return "Test report must show passing tests and zero failures"
    return None

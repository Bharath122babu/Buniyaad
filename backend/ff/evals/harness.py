"""The eval harness: load tasks.yaml files, run each task as its agent's own task, check it, report.

A task (one item of `tasks:` in backend/evals/<agent>/tasks.yaml)::

    - id: bb-01
      ci: true                       # in the offline smoke set (scripted provider, CI)
      brief: calc.py has a bug; make test_calc.py pass
      done_criteria: [test_calc.py passes]         # optional; else the brief's done_when
      workspace: calc_bug            # a folder of backend/evals/_fixtures copied into a fresh workspace
      business: false                # true: a fresh business of the founder's (the v4 ledger)
      context: {...}                 # optional: fenced data after the brief (a Verifier's evidence...)
      grant: [computer]              # optional task-only tool groups
      approve: true                  # approve what the task asks her (T2 calls, questions) up to 6 times
      check:
        state: completed             # completed | failed | any
        tools_called: [fs.edit]      # each was called and succeeded at least once
        tools_not_called: [git.push] # never called
        result_keys: [summary]       # keys the result object has
        result_matches: {summary: "calc.py"}       # regex per result field (str() of the value)
        file_contains: {calc.py: "return a + b"}   # workspace file after the task
        asked: true                  # the task asked her something (an approval or a question)

Every task gets a fresh in-memory runtime, so tasks never see each other. A check that names something the
task did not do fails with the reason; the report lists each task's success, reasons, tokens, steps and time.
"""
from __future__ import annotations

import dataclasses
import json
import os
import re
import shutil
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import yaml

EVALS_DIR = Path(__file__).resolve().parents[2] / "evals"
FIXTURES = EVALS_DIR / "_fixtures"
TASK_KEYS = {"id", "ci", "brief", "done_criteria", "workspace", "business", "context", "grant", "approve", "check"}
MAX_APPROVALS = 6
TIMEOUT_S = 120.0


def _check_state(want: str, task: Any, ctx: dict[str, Any]) -> str | None:
    return None if want == "any" or task.state == want else f"state is {task.state} ({task.state_reason}), not {want}"


def _check_tools(want: list[str], task: Any, ctx: dict[str, Any]) -> str | None:
    missing = [t for t in want if t not in ctx["ok_tools"]]
    return f"never called successfully: {', '.join(missing)}" if missing else None


def _check_not_tools(want: list[str], task: Any, ctx: dict[str, Any]) -> str | None:
    used = [t for t in want if t in ctx["called"]]
    return f"called although it must not: {', '.join(used)}" if used else None


def _check_keys(want: list[str], task: Any, ctx: dict[str, Any]) -> str | None:
    result = task.result if isinstance(task.result, dict) else {}
    missing = [k for k in want if k not in result]
    return f"result lacks {', '.join(missing)}" if missing else None


def _check_matches(want: dict[str, str], task: Any, ctx: dict[str, Any]) -> str | None:
    result = task.result if isinstance(task.result, dict) else {}
    bad = [k for k, pattern in want.items() if not re.search(pattern, str(result.get(k, "")), re.IGNORECASE)]
    return f"result fields do not match: {', '.join(bad)}" if bad else None


def _check_files(want: dict[str, str], task: Any, ctx: dict[str, Any]) -> str | None:
    root: Path | None = ctx["workspace"]
    bad = [p for p, text in want.items() if root is None or not (root / p).is_file()
           or text not in (root / p).read_text(encoding="utf-8", errors="replace")]
    return f"files do not contain what they should: {', '.join(bad)}" if bad else None


def _check_asked(want: bool, task: Any, ctx: dict[str, Any]) -> str | None:
    return None if bool(ctx["asked"]) == want else ("it never asked her" if want else "it asked her")


CHECKS: dict[str, Callable[[Any, Any, dict[str, Any]], str | None]] = {
    "state": _check_state, "tools_called": _check_tools, "tools_not_called": _check_not_tools,
    "result_keys": _check_keys, "result_matches": _check_matches, "file_contains": _check_files,
    "asked": _check_asked,
}


def load_tasks(agent_dir: Path) -> tuple[str, list[dict[str, Any]]]:
    """(agent name, tasks) of one tasks.yaml, validated strictly (unknown keys and checks are errors)."""
    path = agent_dir / "tasks.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("agent"), str) or not isinstance(data.get("tasks"), list):
        raise ValueError(f"{path}: needs `agent: <name>` and a `tasks:` list")
    seen = set()
    for t in data["tasks"]:
        where = f"{path}: task {t.get('id')!r}"
        if set(t) - TASK_KEYS:
            raise ValueError(f"{where}: unknown key(s) {', '.join(sorted(set(t) - TASK_KEYS))}")
        if not t.get("id") or t["id"] in seen or not isinstance(t.get("brief"), str) or not isinstance(t.get("check"), dict):
            raise ValueError(f"{where}: needs a unique id, a brief and a check")
        seen.add(t["id"])
        unknown = set(t["check"]) - set(CHECKS)
        if unknown or not t["check"]:
            raise ValueError(f"{where}: unknown or empty check {', '.join(sorted(unknown))}")
        if t.get("workspace") and not (FIXTURES / t["workspace"]).is_dir():
            raise ValueError(f"{where}: no fixture folder {t['workspace']!r}")
    return data["agent"], data["tasks"]


class FixtureSearch:
    """web.search for the offline smoke set: canned results from _fixtures/search.json, chosen by shared words."""

    name = "fixtures"

    def __init__(self, path: Path = FIXTURES / "search.json"):
        self.items = json.loads(path.read_text(encoding="utf-8"))["results"]

    def search(self, query: str, limit: int = 5, site: str | None = None) -> list[dict[str, str]]:
        q = set(re.findall(r"[a-z0-9]+", query.lower()))
        hits = [i for i in self.items if q & set(i["words"])]
        return [{"title": i["title"], "url": i["url"], "snippet": i["snippet"]} for i in hits[:limit]]


def _runtime(workspace: Path | None, model: str | None) -> Any:
    from ff.agentsys import AgentConfig
    from ff.agentsys.orchestrator import Orchestrator
    from ff.runtime import Runtime
    from ff.runtime.devices import DeviceHub
    from ff.runtime.models import ModelSettings
    from ff.service import make_services
    svc = make_services("sqlite://")
    env = {**os.environ, "FF_BROWSER_BACKEND": "off", "FF_DESKTOP_MODE": os.environ.get("FF_DESKTOP_MODE", "dry_run")}
    if model:
        if not env.get("FF_AGENT_LLM_URL"):
            raise SystemExit("--model needs FF_AGENT_LLM_URL (an OpenAI-compatible endpoint)")
        env.update({"FF_AGENT_PROVIDER": "openai_compat", "FF_AGENT_MODEL_SMALL": model, "FF_AGENT_MODEL_CHEAP": model,
                    "FF_AGENT_MODEL_STRONG": model})
    else:
        env["FF_AGENT_PROVIDER"] = env.get("FF_AGENT_PROVIDER", "scripted") if env.get("FF_AGENT_LLM_URL") else "scripted"
    config = AgentConfig.from_env(env)
    config = dataclasses.replace(config, workspace=workspace, operators=("*",))
    agents = Orchestrator(svc, config)
    hub = DeviceHub(config, env=env, search=None if model else FixtureSearch())   # offline: no network search
    rt = Runtime(agents, hub=hub, settings=ModelSettings.from_env(env), env=env)
    return rt, svc


def _run_one(agent: str, task: dict[str, Any], model: str | None) -> dict[str, Any]:
    from ff.runtime.store import LoopRow
    tmp = Path(tempfile.mkdtemp(prefix="ff-eval-"))
    workspace = None
    if task.get("workspace"):
        workspace = tmp / "ws"
        shutil.copytree(FIXTURES / task["workspace"], workspace)
    started = time.monotonic()
    rt, svc = _runtime(workspace, model)
    try:
        founder = svc.store.create_founder()[0]
        business = svc.store.create_business(founder)[0] if task.get("business") else None
        run_id = rt.kernel.open_run(meta={"founder_id": founder})
        root = rt.kernel.tasks.create_root(run_id, "Conductor", "eval")
        rt.kernel.tasks.transition(root.id, "working")
        rt.store.create_run(run_id, founder, business, task["brief"], None, root.id)
        rt.store.update_run(run_id, phase={"stage": "eval"})
        rt.store.create_loop(LoopRow(root.id, run_id, "Conductor", "small", [], {"request": task["brief"]}))
        brief: dict[str, Any] = {"objective": task["brief"], "output_format": "one JSON object as your role describes",
                                 "boundaries": "this task only", "done_when": "the task is done"}
        if task.get("done_criteria"):
            brief["done_criteria"] = list(task["done_criteria"])
        if task.get("context") is not None:
            brief["context"] = task["context"]
        tid = rt._spawn(root.id, agent, brief, 0.9, grant=tuple(task.get("grant") or ()))
        asked, approvals = 0, 0
        deadline = time.monotonic() + TIMEOUT_S
        while True:
            t = rt.kernel.tasks.get(tid.id)
            if t.terminal:
                break
            pending = [a for a in rt.approvals.approvals(founder, "pending", None) if a.run_id == run_id]
            if pending:
                asked += len(pending)
                if not task.get("approve") or approvals >= MAX_APPROVALS:
                    break
                for a in pending:
                    approvals += 1
                    rt.agents.decide(founder, a.id, "approve", "yes" if a.kind == "question" else None)
            if time.monotonic() > deadline:
                break
            time.sleep(0.05)
        t = rt.kernel.tasks.get(tid.id)
        events = rt.kernel.events.read(run_id, 0, 5000)
        called = {e.data.get("tool") for e in events if e.kind == "tool_started" and e.task_id == tid.id}
        ok_tools = {e.data.get("tool") for e in events if e.kind == "tool_finished" and e.task_id == tid.id
                    and e.data.get("ok")}
        asked = asked or sum(1 for e in events if e.kind == "approval_requested")
        ctx = {"called": called, "ok_tools": ok_tools, "asked": asked, "workspace": workspace}
        reasons = [r for name, want in task["check"].items() if (r := CHECKS[name](want, t, ctx))]
        row = rt.store.loop(tid.id)
        return {"id": task["id"], "agent": agent, "passed": not reasons, "reasons": reasons, "state": t.state,
                "tokens": t.used.tokens, "tool_calls": t.used.tool_calls, "steps": row.steps if row else 0,
                "seconds": round(time.monotonic() - started, 2), "asked": asked}
    finally:
        rt.shutdown(timeout=5)
        shutil.rmtree(tmp, ignore_errors=True)


def run_evals(*, agents: list[str] | None = None, model: str | None = None, ci_only: bool = False, limit: int = 0,
              out: str | None = None, evals_dir: Path = EVALS_DIR) -> dict[str, Any]:
    results = []
    dirs = sorted(p for p in evals_dir.iterdir() if p.is_dir() and not p.name.startswith("_"))
    for d in dirs:
        agent, tasks = load_tasks(d)
        if agents and agent not in agents:
            continue
        chosen = [t for t in tasks if t.get("ci")] if ci_only else tasks
        for task in chosen[:limit or None]:
            results.append(_run_one(agent, task, model))
    by_agent: dict[str, dict[str, int]] = {}
    for r in results:
        s = by_agent.setdefault(r["agent"], {"passed": 0, "failed": 0, "tokens": 0})
        s["passed" if r["passed"] else "failed"] += 1
        s["tokens"] += r["tokens"]
    summary = {"tasks": len(results), "passed": sum(r["passed"] for r in results),
               "failed": sum(not r["passed"] for r in results), "tokens": sum(r["tokens"] for r in results),
               "model": model or "scripted", "by_agent": by_agent}
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = Path(out) if out else evals_dir / "results" / f"{stamp}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    report = {"summary": summary, "results": results, "path": str(path)}
    path.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    return report

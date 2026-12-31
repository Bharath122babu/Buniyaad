"""python -m ff.evals run [--agent NAME] [--model MODEL] [--ci] [--limit N] [--out FILE]"""
from __future__ import annotations

import argparse
import json
import sys

from .harness import run_evals


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m ff.evals", description="Run the per-agent evals")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run the evals and write a JSON report")
    r.add_argument("--agent", action="append", help="only this agent (repeatable); default every agent")
    r.add_argument("--model", help="model name for every tier on FF_AGENT_LLM_URL (default: the scripted provider)")
    r.add_argument("--ci", action="store_true", help="only the tasks marked ci (the offline smoke set)")
    r.add_argument("--limit", type=int, default=0, help="at most this many tasks per agent")
    r.add_argument("--out", help="report file (default evals/results/<time>.json)")
    a = p.parse_args(argv)
    report = run_evals(agents=a.agent, model=a.model, ci_only=a.ci, limit=a.limit, out=a.out)
    s = report["summary"]
    print(json.dumps(s, indent=1))
    print(f"report: {report['path']}")
    return 0 if s["failed"] == 0 or not a.ci else 1


if __name__ == "__main__":
    sys.exit(main())

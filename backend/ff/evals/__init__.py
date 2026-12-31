"""Per-agent evals (docs/V1_01_PLAN.md section 9): `python -m ff.evals run [--agent X] [--model M]`.

Each agent has `backend/evals/<agent>/tasks.yaml`: 15 realistic tasks, each with a machine-checkable pass check.
The harness runs each task as that agent's own task (no routing), on a fresh in-memory runtime with a copy of the
task's workspace fixture, approves what the task's `approve` allows, and records success, tokens, steps and time
in a JSON report. Offline it runs against the scripted provider, whose policies are small and deterministic: a
pass there checks the harness, the tools and the wiring, not the quality of a model. Real tuning (prompts, tiers)
needs a model endpoint: FF_AGENT_PROVIDER=openai_compat, FF_AGENT_LLM_URL and `--model` (or FF_AGENT_MODEL_*).
"""
from .harness import CHECKS, EVALS_DIR, load_tasks, run_evals

__all__ = ["CHECKS", "EVALS_DIR", "load_tasks", "run_evals"]

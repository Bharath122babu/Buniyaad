Responses recorded from `uvicorn ff.api.app:create_app --factory` with the offline (scripted) providers and a copy
of `scripts/e2e-sample` as the agent workspace.

Recorded from the v1.01 backend on 2026-12-30:

- `catalog.json`: `GET /v1/catalog` (rooms, teams, the 25 agents, comms, tools).
- `code_v101.json`: `/code fix the bug in calc.py`, its terminal approval approved: `{run, events, approvals}`. The
  root task is the `Conductor`; it has `goal_set`, `goal_checked` and the `routed` L4 row with team, agent, tier and
  cascade step.

Recorded from the v5 backend on 2026-12-29, with the agent names mapped to the v1.01 roster afterwards (the event
logs, seqs and records are otherwise as recorded). The mapping: Router → Conductor (the root task), Code lead →
Engineering Lead, Coder → Backend Builder, Code reviewer → Security Reviewer, Composer → Personal Assistant,
Planner → Orchestrator, Researcher → Market Researcher, Desktop operator → QA Tester; each task's `pod` is its
agent's v1.01 team, and pod names in route decisions became team ids (code → engineering, research → marketing,
computer → engineering, business → finance):

- `code.json`: `/code fix the bug in calc.py`, its terminal approval approved: `{run, events, approvals}`.
- `code_waiting.json`: the same request while the builder waits for the terminal approval (`approvals` is the pending list).
- `code_canceled.json`: that run after `POST /v1/runs/{id}/cancel`.
- `plan.json`: `Research the PMEGP subsidy then draft a reorder message to my supplier` (a planned run, two searches approved; the search host does not resolve offline, so the run failed).
- `computer.json`: `/computer open a terminal and type hello` in dry-run, both approvals approved.
- `research_reject.json`: `/research tiffin prices in Gwalior`, the web search declined.

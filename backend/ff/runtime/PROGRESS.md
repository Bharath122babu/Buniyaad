# v5 runtime: progress log

Design: docs/V5_PLAN.md sections 3-6, 8-9; API: docs/V5_API.md.

## Module plan (backend/ff/runtime/)
- agents/defs/*.md + agents/loader.py  strict loader (tools, tier, one lead per pod)
- laws.md + prompts.py                 cached-prefix prompt assembly, untrusted text fenced
- registry.py                          ToolSpec families -> validate, tier/approval, leases, fences, events, outbox
- models.py                            tiers, retry, vision parts, record/replay cassettes, v5 OpenAI provider
- loop.py                              the agent loop (exit rule, step cap, compaction, stuck, budgets)
- devices.py                           DeviceHub from env (desktop/browser/terminal/editor/workspace/web)
- scripted.py                          deterministic policies for every agent (offline, real tools)
- router.py                            L0..L4 routing, every decision a `routed` event
- store.py                             v5_runs and v5_task_loops tables (resume after approvals/restart)
- runtime.py                           scheduler, conductor (route -> lead -> verify -> compose), approvals bridge
- api.py                               /v1/runs, /v1/devices, /v1/catalog, /v1/leases
- mcp_tools.py                         v5 tools for the MCP server

## Done
- v4 store: approvals carry run_id (business_id nullable; upgrade step for old tables); Orchestrator.decide
  hands run approvals to Runtime.decide; Orchestrator.drives; MCP server lists v5 run-free tools.
- agents/defs (17 agents) + strict loader; laws.md; prompts.py; registry.py; models.py; loop.py; store.py;
  devices.py; runtime_tools.py; router.py; scripted.py; runtime.py; api.py; mcp_tools.py; mounted in create_app.
- tests/v5/runtime/test_flows.py: flows (a)-(g) pass end to end through the HTTP API (sandbox flow on Xvfb).

- Tests passing: test_loader, test_prompts, test_registry, test_loop, test_router, test_spawn,
  test_openai_path (mock server, vision on/off, retry, overflow, record -> replay).

- test_restart (resume after restart, unknown in-flight call, outbox unknown, driver lock, table upgrade),
  test_api (shapes vs docs/V5_API.md, devices, catalog, leases, cancel, MCP v5 tools).
- openapi.json regenerated; test_api_sweep has v5 cases; full suite green (1017 passed, 1 skipped).

- Review pass: lint clean, unused helpers removed, cause_seq links results to calls, deterministic per-turn
  state and evidence (replay-stable), our ids kept out of identity-number redaction and v4 goal text.

## Review fixes (Dec 29, second review)
- Desktop: operators only outside dry_run (routing L3 and the tool gate); Enter in a terminal emulator (typed
  newline, Return/Enter/KP_Enter, ctrl+j/m, held Enter) is a `terminal_command` approval showing the exact line;
  terminals refused in FF_DESKTOP_ALLOWED_APPS unless FF_DESKTOP_ALLOW_TERMINALS=1; typing into a password field
  is refused even with her yes.
- Typed text is `{"chars": n}` in events, outbox and approvals; secret-key redaction by key words.
- Fences: task/board/business results and the conductor's context/feedback; case- and space-insensitive escape.
- Loop: an approved call that loses its lease keeps her yes (`approved_call`); a lease heartbeat every TTL/3 per
  running slice; a `notice` when another task held a device in between; business.goal parks on the v4 goal and
  resumes on v4's goal listener; stuck detectors leave memory when a task parks (history kept in the park).
- Scripted coders/testers run the edited module's test file with `-p no:cacheprovider` in their own session.
- Devices API: pause lives in the hub (holds across mode changes, never starts a desktop); Resume/mode/
  screenshot/leases for operators; device errors are 409. MCP: screenshot for operators; stdio T2 tools need
  FF_MCP_FOUNDER_ID. Model tiers resolve to the nearest configured model, which the event names.
- Tests: tests/v5/runtime/test_review_fixes.py, tests/v5/desktop/test_desktop_terminal_safety.py, and new cases
  in test_api, test_flows, test_prompts, test_router, test_openai_path, test_desktop_safety.

## Next
nothing open in this job. Untested here: a real browser (no Chromium), VS Code (no `code`), a real model.

## v1.01 runtime (Dec 30)
- Roster of 25 agents (defs/) + the Reader (system/); comms.yaml + mailbox; router L0-L4 (TF-IDF coverage or
  embeddings); office (copies, queue, spawn/retire, pins, lending parked copies); goal boards; controls and
  commands; recovery (model chain + circuit breaker + local small tier, tool-call repair, doom loop, handoffs,
  budget asks, lost devices, git checkpoints, deploy rollback, backups + migrations + rollback script); reports,
  voice, phone, cost routes; evals (ff/evals, backend/evals). Tests: tests/v101/runtime; v5 tests updated.

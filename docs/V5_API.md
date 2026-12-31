# v5 API contract (runtime, devices, Workbench)

Shared by the backend integrator and the frontend Workbench builder. Same session auth (Bearer) as the
rest of `/v1`. Times are UTC ISO 8601 with `Z`. The v4 endpoints stay as they are.

## Runs (the v5 runtime)

- `POST /v1/runs` body `{text, business_id?: str, pod?: "business"|"code"|"computer"|"browser"|"research"}`
  -> 201 `{run_id, root_task_id, status}`
- `GET /v1/runs?limit=20` -> `[{run_id, text, status, pod, created_at, finished_at, answer_preview}]`
- `GET /v1/runs/{run_id}` ->
  ```json
  {"run_id": "...", "text": "...", "status": "working|input_required|completed|failed|canceled",
   "pod": "code", "created_at": "...", "finished_at": null,
   "route": [{"level": "L0|L1|L2|L3|L4", "decision": "...", "detail": {}}],
   "tasks": [{"task_id": "...", "parent_id": null, "agent": "Code lead", "pod": "code",
              "state": "submitted|working|input_required|completed|failed|canceled|rejected",
              "brief": "...", "result": null, "budget": {"tokens": 0, "tool_calls": 0},
              "spent": {"tokens": 0, "tool_calls": 0}, "model_tier": "cheap"}],
   "answer": null, "error": null, "approvals": ["approval ids"]}
  ```
- `GET /v1/runs/{run_id}/events?after=0&limit=500` -> `[{seq, at, kind, task_id, agent, cause_seq, data}]`
  (kernel event log; kinds include `routed, task_started, model_called, tool_started, tool_finished,
  tool_refused, approval_requested, approval_decided, delegated, lease_acquired, lease_wait, die, stuck,
  compacted, task_finished, answer, run_finished`)
- `POST /v1/runs/{run_id}/cancel` -> `{status}`

Approvals for v5 tool calls use the existing inbox: `GET /v1/agents/approvals`, `POST
/v1/agents/approvals/{id}/decision`. New approval kinds: `desktop_action`, `browser_action`,
`terminal_command`, `file_change`, plus the existing `web_request`. `detail` is plain text, `payload`
has the tool name and arguments (secrets redacted: values under keys like password, secret, token, otp, pin,
aadhaar, pan, and identity or bank numbers). For a typing tool (`computer.type`, `browser.type`) the arguments
carry `{"chars": n}`, never the text. Enter in a desktop terminal window is a `terminal_command` approval whose
payload adds `command` (the exact line typed, which she approves), `window`, `via`, `unsure` (keys were pressed
that may have changed the line) and `mode`. Items from runs carry `run_id` (and `goal_id` null).

## Devices

- `GET /v1/devices` ->
  ```json
  {"operator": true,
   "desktop": {"available": true, "mode": "dry_run|sandbox|drive", "paused": false,
               "screen": {"width": 1280, "height": 800}, "drive_allowed": false, "reason": null},
   "browser": {"available": false, "reason": "no Chromium found", "profile": "default", "url": null},
   "terminal": {"available": true, "sessions": [{"id": "t1", "name": "main", "alive": true, "cwd": "."}]},
   "editor": {"available": false, "command": null, "reason": "VS Code 'code' command not found"},
   "workspace": {"enabled": true, "root_name": "sample"}}
  ```
- `GET /v1/devices/desktop/screenshot` -> `image/png` (latest observation, scaled; 404 if none yet). Operators only.
- `POST /v1/devices/desktop/pause` | `/stop` -> `{paused, mode}`: any founder (stopping never needs a permission).
  The pause holds before any agent has used the desktop and across a mode change; it never starts a desktop.
- `POST /v1/devices/desktop/resume` -> `{paused, mode}`: operators only.
- `POST /v1/devices/desktop/mode` body `{mode}` -> `{mode}`; operators only; `drive` only when `drive_allowed`; a
  paused desktop stays paused in the new mode.
- `GET /v1/devices/browser/state` -> `{url, title, tabs: [{id, title, url, current}], state_text}` (409 when no
  browser). Operators only.
- `GET /v1/devices/terminal/{session_id}/output?after=0` -> `{text, next}`. Operators only.

Operators are FF_AGENT_OPERATORS; anyone else gets 403 on the operator-only routes, and `GET /v1/devices` shows
them `browser.url: null` and no terminal sessions. A device that cannot do what was asked answers 409 with the
reason. The desktop in `sandbox` or `drive` mode is for operators only (routing refuses a non-operator's
computer run, and the tools refuse too); `dry_run` is open to every founder.

## Catalogue

- `GET /v1/catalog` -> `{pods: [{id, name, lead, agents: [names]}], agents: [{name, pod, role, description, tier, tools, max_steps, token_budget, prompt}], tools: [{name, group, tier, description, hints, input_schema, available}]}`
- `GET /v1/leases` -> `[{resource, holder_task, agent, fence, expires_at}]`. Operators only.

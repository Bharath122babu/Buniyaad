# v1.01 API contract (additions to docs/V5_API.md)

All routes are under /v1, same session auth (Bearer) as before. Operator-only rules from v5 still hold.

## Catalogue

`GET /v1/catalog` keeps its v5 shape and adds:

```json
{"rooms": [{"id": "founder|front|engineering|marketing|finance|operations|devices",
            "name": "...", "order": 1, "bays": [{"id": "plan|build|deploy|verify|test", "name": "..."}]}],
 "teams": [{"id": "front|engineering|marketing|finance|operations", "name": "...", "lead": "agent name",
            "room": "room id"}],
 "agents": [{"name": "...", "team": "team id", "room": "room id", "bay": "bay id or null",
             "role": "lead|worker|assistant|orchestrator", "description": "...", "tier": "small|cheap|strong|vision",
             "tools": ["tool names"], "max_steps": 0, "token_budget": 0, "max_copies": 1, "prompt": "..."}],
 "comms": {"edges": [["agent A", "agent B"]], "founder_can_reach_all": true,
           "inbox_from_all": true, "phone_senders": ["Personal Assistant"]}}
```

`pods` stays for one release and is derived from teams (each team is a pod), so v5/v6 code keeps working.

## Agents live state

- `GET /v1/agents/live` -> `[{"agent": "...", "copy": 0, "status": "idle|setting_up|working|waiting|paused|handoff|delivering|offline",
   "run_id": null, "task_id": null, "goal": {"text": "...", "done_criteria": ["..."], "step": "...",
   "drift": "ok|warn|off", "checked_at": "..."} | null, "last_line": "..."}]`
- `POST /v1/agents/{name}/pause` and `/resume` -> `{"status": "..."}`. Pause holds the agent's loop
  before its next step; resume continues. Any founder may pause; resume follows the same rule.
- `POST /v1/agents/{name}/flag` body `{"note": "optional text"}` -> `{"status": "paused", "flag_id": "..."}`:
  the "something is wrong" key (H). The agent stops before its next step, records the note, and asks the
  founder what to change (an `input_required` question on its task).
- `POST /v1/agents/{name}/chat` body `{"text": "..."}` -> `{"reply": "...", "voice": false, "noted": true}`:
  talk to an agent while it works. The reply comes from the small tier using the agent's current goal,
  step and last events; the text is also added as a founder note to the agent's next step when it has a
  task (`noted: true`). Rate-limited per founder.
- `GET /v1/agents/{name}/availability` -> `{"available": true, "status": "...", "reason": null | "busy|paused|offline|unknown_agent"}`.
  Used by `/go` and `/call`.

## Commands

- `POST /v1/commands` body `{"text": "/go Backend Builder"}` -> `{"ok": true, "kind": "go|call|ask|assign|pause|resume|stop|status|goals|inbox|team|route|cost|help|run",
   "result": {...}, "message": "human-readable line"}`. Unknown agents, blocked edges and unknown
  commands answer `ok: false` with the reason in `message`. Plain text (no slash) starts a run as before.
- `GET /v1/route/preview?text=...` -> `{"levels": [{"level": "L0..L4", "decision": "...", "detail": {}}],
   "team": "...", "agent": "...", "tier": "...", "estimated_tokens": 0}` (no run is created).
- `GET /v1/cost` -> `{"today": {"tokens": 0, "tool_calls": 0}, "by_agent": [{"agent": "...", "tokens": 0, "tool_calls": 0}],
   "limits": {"daily_tokens": 0}}`.

## Messages between agents

- Run events add `message_sent {from, to, kind: "handoff|question|answer|bug|report", summary}` and
  `message_refused {from, to, reason: "edge_not_allowed"}`, `goal_set`, `goal_checked {drift}`,
  `founder_note`, `flagged`, `paused`, `resumed`, `report_dropped {document_id, format}`,
  `phone_sent {topic}` (no destination), `routed` gains `{team, agent, tier, cascade_step}`.

## Reports

- `GET /v1/reports` -> `[{"id": "...", "run_id": "...", "agent": "...", "title": "...", "format": "md|pdf|docx|xlsx|csv|pptx",
   "created_at": "...", "read": false}]`
- `GET /v1/reports/{id}` -> the file (correct content type); `POST /v1/reports/{id}/read`.

## Voice

- `GET /v1/voice` -> `{"stt": "browser|whisper", "whisper_available": false, "languages": ["en", "hi"]}`
- `POST /v1/voice/transcribe` (multipart `audio`, `lang`) -> `{"text": "..."}`; 409 when no local Whisper.

## Phone

- `GET /v1/notify` -> `{"channel": "telegram|webhook|none", "configured": false, "quiet_hours": "22:00-08:00"}`
  (never the destination).
- `POST /v1/notify/test` -> `{"sent": true}`; operators only; sends one test message to the configured
  destination.

## Notes from the runtime build (v1.01)

The routes above are implemented as written. Where the contract left a detail open, or the runtime adds a field,
this is what it does (additions only; nothing above changed):

- **Roster size**: the plan's section 2 table names 25 agents (its "24 agents" line miscounts); all 25 are built.
- `GET /v1/catalog`: `teams[]` also carry `description` (the words routing L1 uses); `agents[]` also carry `pod`
  (= team), `task_tools` (tools granted per task only, e.g. the QA Tester's computer tools) and `can_spawn`; an
  agent's `prompt` is its full system prompt as the model sees it (laws, role, contacts, tools with signatures).
  Internal helpers (the Reader) are not in `agents`.
- A run's `pod` (`/v1/runs`) is now the team id (`engineering`, `finance`...), matching `pods`. The root task's
  agent is `Conductor` (the code that routes; not an agent, not in the catalogue).
- `GET /v1/agents/live` rows also carry `temp` (a spawned copy), `pinned` (the fixed copy is pinned) and `queued`
  (tasks waiting for this role, on copy 0). Another founder's run, goal and last line are hidden (operators see
  all); `status` is shown.
- `POST /v1/agents/{name}/resume` answers `{"status": "resumed"}`; an unknown agent is 404 on pause, resume, flag
  and chat (availability answers `unknown_agent` as specified).
- The flag's question is an approval of kind `question` (her answer says what to change). The other recovery asks
  (raise a budget, try a fresh copy again, replay a change after a lost device, roll back a deploy) are approvals
  of the new kind `recovery`: approve or reject, no answer needed.
- `POST /v1/agents/{name}/chat` is rate-limited per founder (429 `runtime.rate_limited`).
- `GET /v1/route/preview` also returns `question` (L1 would ask her first) or `refusal` (L3 refused) when present;
  empty text is a 400.
- `GET /v1/cost` also returns `circuits` (providers whose circuit is open, with seconds left).
- `POST /v1/reports/{id}/read` answers `{"id": "...", "read": true}`; `GET /v1/reports/{id}` sends the file with
  `Content-Disposition: attachment`.
- `POST /v1/voice/transcribe`: `lang` is optional (`en`, `hi`, or detect); recordings over 25 MB are refused (409).
- New run events beyond the list above: `recovery {kind, action, ...}`, `checkpoint {commit, branch}`,
  `agent_spawned {agent, copy}`, `agent_retired {agent, copy}`, `goal_set {goal}`; `task_started` carries `copy`.

# v4 build contract

This file is the shared contract between the backend and frontend builders for the v4 agent system.
The full design is the "Founders Factory v4: agent system spec" doc. Where this file and the spec
differ, this file wins for the build, because it is cut down to what can really run.

Pass 2 and pass 3 changes are folded in below: approval kinds, cancelling, operators and terminal rules.

## Rules for everyone

- No vibe coding: small, reviewed, typed modules. Every new public function has a test.
- Build only what really works end to end. No placeholder screens, no dead buttons, no fake data
  presented as real. Demo data stays labelled "demo".
- Agents never pay, sign, submit government forms, accept terms, or type an OTP, password, Aadhaar,
  PAN or bank number. There is no tool for any of those. T2 tools (seen by other people, or leaving
  the machine) run only after the founder approves that one item.
- Keys come only from environment variables the user sets. Never log a key.
- Offline by default: with no configuration, everything (app, tests, demo) runs with the scripted
  provider and no network.

## Backend layout (`backend/`)

- `sovereign/` vendored runtime (do not edit; see its NOTICE.md). Use `sovereign.harness.validate`
  for JSON Schema checks, `sovereign.workspace.Workspace` for safe paths and revision-checked edits,
  `sovereign.host.run_process` for subprocesses with timeouts and tree kill.
- `ff/` existing business core (state, compiler, checker, ledger, forks, facts/schemes, render,
  store, db, api). Keep it; wrap it with tools rather than rewriting.
- `ff/agentsys/` new:
  - `providers.py` ChatProvider protocol, `ChatResult`, `ScriptedProvider` (default, offline,
    deterministic), `OpenAICompatProvider` (llama.cpp, vLLM, Ollama or any OpenAI-compatible
    `/v1/chat/completions`), and a plug-in hook.
  - `profiles.py` agent profiles as data.
  - `tools/registry.py` tool definitions with tier, schema, handler and allowed agents.
  - `tools/*.py` tool handlers grouped by family.
  - `engine.py` the per-step tool loop.
  - `orchestrator.py` goal lifecycle: route, plan, check plan, execute, verify, repair, approve,
    compose.
  - `store.py` tables for goals, steps, events, approvals, usage, memory.
  - `api.py` FastAPI router mounted at `/v1/agents`.
  - `mcp.py` MCP server over the same registry: stdio (`python -m ff.agentsys.mcp`) and HTTP
    JSON-RPC at `POST /mcp` on the main app.

### Configuration (environment)

| Variable | Default | Meaning |
| --- | --- | --- |
| `FF_AGENT_PROVIDER` | `scripted` | `scripted`, `openai_compat`, or `module:factory` for a custom client |
| `FF_AGENT_LLM_URL` | unset | Base URL, e.g. `http://127.0.0.1:8080/v1` |
| `FF_AGENT_LLM_API_KEY` | unset | Optional bearer key, read from env only |
| `FF_AGENT_MODEL_SMALL`, `_CHEAP`, `_STRONG` | the server's default | Model name per tier |
| `FF_AGENT_ALLOWED_HOSTS` | `127.0.0.1,localhost,::1` | Hosts the provider may call; any other host is refused |
| `FF_AGENT_TOOL_MODE` | `native` | `native` tool calls, or `structured` JSON envelope fallback |
| `FF_AGENT_DAILY_TOKENS` | `300000` | Daily token cap per business |
| `FF_AGENT_WORKSPACE` | unset | Folder the Coder and Code reviewer may work in; unset disables them |
| `FF_AGENT_OPERATORS` | unset | Founder ids allowed code work; `*` = any founder, refused when `FF_ENV=production` |
| `FF_AGENT_TERMINAL_ALLOW` | `git status,git diff,ruff check` | Read-only commands that run without approval, in fixed safe forms; it can only narrow this set. Every other command, including test runs, needs approval each time |
| `FF_AGENT_ISOLATE_TESTS` | `0` | `1`: approved Python test runs go to Docker with no network |
| `FF_AGENT_TEST_IMAGE` | `python:3.11-slim` | Local image for isolated runs (never pulled) |
| `FF_WEB_SEARCH_PROVIDER` | unset | Search adapter name; unset disables web.search |

### Provider protocol

```python
class ChatProvider(Protocol):
    name: str
    def complete(self, *, messages: list[dict], tools: list[dict], tier: str,
                 max_tokens: int, agent: str) -> ChatResult: ...

@dataclass
class ChatResult:
    content: str | None            # final text, if any
    tool_calls: list[ToolCall]     # id, name, arguments (dict)
    tokens_in: int
    tokens_out: int
```

### Tiers of tools

T0 read; T1 reversible internal write, logged; T2 visible to others or leaves the machine: an agent
call creates an approval and the step waits; the approvals API runs the tool after "approve". No T3
tool exists.

### API (`/v1/agents`, same session auth as the rest of `/v1`)

- `GET /status` → `{provider:{kind, models:{small,cheap,strong}, tool_mode, allowed_hosts}, features:{web_search:bool, workspace:bool}, budget:{daily_limit, used_today}, mcp:{http_path:"/mcp", stdio_command:"python -m ff.agentsys.mcp"}}`
- `GET /profiles` → `[{name, purpose, tier, tools:[...], max_tool_calls, token_budget, enabled:bool}]`
- `GET /tools` → `[{name, group, tier, description, agents:[...], input_schema, enabled:bool}]`
- `POST /goals` body `{business_id, text}` → 201 `{goal_id, status}`
- `GET /goals?business_id=` → `[{goal_id, text, status, created_at, answer_preview}]`
- `GET /goals/{goal_id}` → `{goal_id, business_id, text, status, route, plan:{steps:[{step_id, agent, instruction, depends_on:[], success:[], status, attempts, result, verification:{passed, checks:[{name, passed, detail}]}}]}, answer:{text}|null, approvals:[approval_id], usage:{tokens_in, tokens_out, tool_calls, model_calls}, error:null|str, created_at, finished_at}`
  - goal status: `queued | planning | running | waiting | cancelling | done | failed | cancelled`; the detail also has `cancel_requested`
  - step status: `pending | running | verifying | waiting | done | failed | skipped`
- `GET /goals/{goal_id}/events?after=0` → `text/event-stream`; each event `{seq, at, kind, step_id, agent, data}`; stream ends after `goal_finished`.
- `GET /goals/{goal_id}/events.json?after=0` → `[event]` (poll fallback)
- Event kinds: `goal_started, routed, plan_submitted, plan_checked, step_started, model_called, tool_started, tool_finished, tool_refused, verification, repair, approval_requested, approval_decided, step_finished, answer, goal_finished, budget_stop`
- `POST /goals/{goal_id}/cancel` → 200 `{status}`
- `GET /approvals?status=pending` → `[{approval_id, goal_id, step_id, kind, title, detail, status, created_at}]`; kind is `send_message | apply_patch | run_command | handoff | question | confirm_entry | web_request`; items also carry `payload`, `answer`, `result`, `decided_at`. Decisions: question takes approve or done with `answer`; handoff takes done or reject; the rest approve or reject
- `POST /approvals/{approval_id}/decision` body `{decision: "approve"|"reject"|"done", answer?: str}` → 200 `{status}`

### MCP server

JSON-RPC 2.0 per the Model Context Protocol: `initialize`, `notifications/initialized`, `tools/list`,
`tools/call`, `ping`. Exposes enabled T0 and T1 tools; a T2 tool called through MCP returns an
approval id and does not run. Each call needs a `business_id` argument in addition to the tool's own.

## Frontend (`frontend/`)

- Theme: white background, green primary (Tailwind `green-700` buttons, `green-50` surfaces,
  `green-800` text accents), neutral grays otherwise. Simple, no gradients.
- Agent screens under the founder layout: Ask (goal box and recent goals), Goal (plan steps, live
  events, checks, answer, usage), Approvals (approve or reject each item, showing the exact draft),
  System (provider, features, budget, agents, tools by tier, MCP info). Hide what `status.features`
  says is off.
- Every button must call something that exists. Lazy-load the agent screens.

# OpenHands and Persistent Agent source study

Inputs: the two user-supplied ZIP snapshots and SOVEREIGN v4. Both upstream root LICENSE files are MIT; included under licenses/. Adaptations are independent Python implementations of architectural patterns, not a vendored upstream runtime.

## What the snapshots actually contain
OpenHands-main is Agent Canvas (React/TypeScript/Electron). Its README and docs/architecture.md explicitly assign actual agent execution, isolation and automation to separate backend services. It does not contain the Python software-agent-sdk runtime. The uploaded Persistent-Agent-main is a managed-deepagents template using `managed-deepagents==0.10.5`, LangChain provider packages and Slack/managed APIs. It is not a standalone offline inference harness. Importing either entire system would expand dependencies and compromise SOVEREIGN's one-local-backend scope.

| Source file | Pattern | v5 decision |
|---|---|---|
| OpenHands `src/stores/use-event-store.ts` | Conversation scope, event identity, paginated history | Scoped SQLite messages/runs and ordered persistent event records; no network event transport or replay. |
| OpenHands `src/hooks/use-backend-scoped-path.ts` | Explicit backend identity in routes | Canonical workspace path and conversation ID together, not global session state. |
| OpenHands `src/hooks/use-auto-refresh-files-on-edit.ts` | Refresh changed views on actual mutation/terminal observations | Selective workspace-list refresh, preserving selection. Not an external IDE watcher. |
| OpenHands `src/components/features/conversation/conversation-tabs/` | Task-specific UI surfaces | Take later: three workbenches with files/diff/terminal or sources/evidence/report; do not transplant React app. |
| OpenHands `src/hooks/use-context-window-usage.ts` | Show measured token use | Take later using actual llama.cpp metrics/tokenizer; no summarizer or LCM/RLM. |
| OpenHands `src/hooks/mutation/use-respond-to-confirmation.ts`, `src/components/shared/buttons/conversation-confirmation-buttons.tsx` | Explicit confirmation interaction | Later per-action approval; existing run permissions retained. |
| OpenHands `src/hooks/use-terminal.ts` | Terminal UI connection | Later PTY implementation; terminal backend isn't in this archive. |
| OpenHands `electron/lib/window-url-policy.mjs` | Parse URLs, avoid unsafe app navigation | Existing llama.cpp client already restricts loopback endpoint and redirects; no Electron shell added. |
| Persistent Agent `skills/goals/SKILL.md` | Durable desired outcome, active/blocked/completed lifecycle, verify outcome, permission not inherited from goal | Persist objective, latest checkpoint, actual run status, missing evidence conditions and fresh permissions; no autonomous semantic verifier. |
| Persistent Agent `skills/playbooks/SKILL.md` | Separate reusable procedure from task state/settings | Later local, built-in industrial procedures; no plugin/skill platform or schedule adoption. |
| Persistent Agent `middleware/per_user_schedules.py` | Idempotent per-user schedule initialization and duplicate suppression | No scheduler; SQLite transaction and unique active-run index instead suppress duplicate starts in a conversation. |
| Persistent Agent `memory.py` | Scope private data to owner context | Local conversation scope only; not multi-user auth or encryption. |
| Persistent Agent `heartbeat.py`, `dreaming.py`, `agent.py` | Background goals, memory consolidation, subagents | Excluded: external managed services and unnecessary autonomous complexity. |

## Remaining work
Real local inference, empirical model routing, semantic task acceptance, per-action authorization, crash-safe workspace mutation, true environment-specific frontend, Windows and Docker live tests, network isolation and independently verified zero-egress evidence remain open. Do not claim SIH compliance from regression tests alone.

## v6 harness adaptations
Re-inspected the uploaded sources: OpenCode `packages/core/src/tool/runtime.ts` and session runner source inventory; OpenHands Agent Canvas `src/types/agent-server/core/events/action-event.ts` and related observation event inventory; Persistent Agent `skills/goals/SKILL.md`. OpenCode validates decoded inputs and encoded outputs; Canvas retains original call IDs and groups related actions by response; Persistent Agent documents durable outcomes and next actions. SOVEREIGN v6 independently implements Python schema validation, per-run tool snapshots, native assistant/tool message correlation, serial bounded batches, structured observation previews, lightweight procedural guidance, and event-based workbench views. This is not a port of their entire underlying SDKs; the uploaded Canvas and Persistent Agent archives do not include all backend machinery. Existing MIT notices remain included. No upstream source code was copied verbatim for the new harness.

# Founders Factory v1.01 plan

v1.01 follows v6. It turns the agents into a small company that works inside the 3D office: real teams in
rooms, tools that any agent can be granted, routing that adapts, controlled communication, and a
simulation you can talk to. Items Bharath did not name and that this plan adds are marked **(added)**.

## 1. Principles

1. **Computer use, browser use and web search are tools, not agents.** No Computer, Browser or Research
   pod. Any agent whose job needs a device is granted that tool; agents that don't need it never get it.
2. **Only the agents a business actually needs.** Every agent has one job, one goal board and the
   smallest tool set that does that job.
3. **Hub-and-spoke communication.** Agents talk only along allowed edges. The kernel refuses any other
   message, so nothing turns into an all-to-all mess.
4. **Cost first.** Cheapest model and cheapest tool path that passes the agent's eval; escalate only on
   failure. Most spend is expected in engineering, so engineering gets the most caching and the
   smallest context.
5. **The same safety laws as v5.** T2 tools need the founder's yes; T3 (pay, sign, submit government
   forms, accept terms, type OTPs, passwords or identity numbers) has no tool at all.

## 2. Rooms and agents (factory order, front to back)

| # | Room | Agents |
|---|------|--------|
| 1 | Founder's office | Bharath (business lead, the player). Inbox tray, goal wall, phone dock. |
| 2 | Front office | **Personal Assistant** (knows the project, talks to you, splits the work), **Orchestrator** (routes, schedules, checks who is free), **Scribe** (added: turns results into reports in PDF, DOCX, XLSX, CSV, PPTX, Markdown). |
| 3 | Engineering hall (the longest room, in bays) | **Plan bay:** Engineering Lead (added: turns a goal into tickets), System Designer, API Designer, Data Designer (added: schema and migrations), Optimizer (performance and cost). **Build bay:** Frontend Builder, Backend Builder, Full-stack Builder. **Deploy bay:** DevOps / Deployer (CI, Docker, environment, release). **Verify bay:** Verifier (checks the plan, build, deploy and test stages, each with its own checklist), Security Reviewer (added). **Test bay:** Test Engineer (unit and integration), QA Tester (end-to-end through the browser tool). |
| 4 | Marketing | Marketing Lead, Market Researcher (the only place research lives), Content Writer, Growth Planner (campaign calendar; posts nothing without your yes). |
| 5 | Finance | Finance Lead / Bookkeeper (ledger, hisaab), Financial Analyst (pricing, unit economics, cash-flow forecast), Compliance Advisor (GST and schemes; schemes stay `verified=false` until checked). |
| 6 | Operations (added) | Operations Manager (suppliers, inventory, orders, scheduling), Customer Support (drafts replies; sends nothing without your yes). |
| 7 | Device room and lounge | Racks for Desktop, Browser, Terminal, Editor, Phone link. Lounge and kitchen where idle agents rest. |

24 agents in all. Each team lead may run up to 2 copies of a worker when the queue is long (concurrency
limit per role, set in the agent file).

## 3. Who may talk to whom

- **You** can talk to any agent (T, E then Y, /go).
- **Personal Assistant** ↔ you, Orchestrator, Scribe. Only the PA may message your phone.
- **Orchestrator** ↔ PA and the four team leads (Engineering, Marketing, Finance, Operations).
- **Inside Engineering:** Lead → plan bay → build bay → deploy bay, in order. The Verifier may talk to
  every engineering agent. Testers may send bug tickets to builders. Security Reviewer ↔ Verifier,
  builders, DevOps.
- **Inside other teams:** lead ↔ its workers; workers don't talk across teams.
- **Cross-team** only through the Orchestrator (for example Finance needs a pricing page built).
- **Every agent** may drop a report in your inbox.

The graph is data (`ff/runtime/comms.yaml`), enforced in the mailbox, drawn in the office, and tested.

## 4. Dynamic routing (researched: semantic routing, RouteLLM-style cost routing, FrugalGPT cascades)

1. **L0 rules:** slash commands (/go, /code, /finance and others) and exact matches.
2. **L1 semantic route:** the request is matched against each team's and agent's description and past
   requests (embeddings when a model endpoint offers them, else a TF-IDF index). Gives a team and a
   confidence.
3. **L2 difficulty estimate:** length, files touched, past failure rate for that kind of request →
   model tier.
4. **L3 load and availability:** pick a free copy of the agent; if all are busy, queue or start a second
   copy within the role's limit; paused or out-of-office agents are skipped.
5. **L4 cascade:** run on the cheapest tier; if the Verifier rejects or the agent's self-check fails,
   retry once on the next tier. Every decision and its cost is logged and shown on the router panel.
6. **Learning (added):** outcomes (pass, fail, tokens) update the route weights, so routing improves as
   you use it. Off by default until 50 runs exist.

## 5. Tools: one catalogue, granted per agent

| Group | Tools | Who gets them |
|-------|-------|---------------|
| Files | read, write, edit chain, apply_patch, glob, grep, repo map (added: Aider-style symbol map for small context) | engineering |
| Git | status, diff, log, blame, branch, add, commit, stash, revert; push and PR are T2 | builders, DevOps, Verifier (read only) |
| Editor (VS Code and language servers) | diagnostics, go to definition, references, hover/type, rename symbol, document and workspace symbols, format, code actions / quick fix, run task | builders, Optimizer, Verifier |
| Terminal | persistent sessions, run command (approval for anything outside the test allow-list) | builders, DevOps, testers |
| Tests | run targeted tests, coverage, parse failures | testers, builders, Verifier |
| Deploy | Docker build, compose up, health check; real deploy is T2 | DevOps |
| Browser (tool) | open, read page as text with numbered elements, click, type (never into password fields), screenshot only when text isn't enough | QA Tester, Market Researcher, Operations |
| Computer use (tool) | screenshot, click, type, keys, accessibility tree first | granted per task only (for example QA of a desktop app) |
| Web search | DuckDuckGo HTML (free), SearXNG if you host it (free), any key you set | Market Researcher, Compliance, System Designer |
| Documents | read PDF, DOCX, XLSX, CSV, PPTX, Markdown, HTML; write all of these | Scribe, Finance, Marketing, Operations |
| Images | OCR with Tesseract (English and Hindi), image description on the vision tier only when OCR isn't enough | Bookkeeper (bills), Operations, QA |
| Video | not now | — |
| Business | ledger, kit, what-if, schemes (v4 tools) | Finance, Marketing, Operations |
| Comms | send message along an allowed edge, drop report in inbox, ask the founder, update own goal board | all agents |
| Phone | send a message to your phone (Telegram bot, or a webhook; destination only from your config) | Personal Assistant only, rate-limited, quiet hours |

Each agent file lists its tools and each tool's function signature in its system prompt, so the model
never guesses. The audit table (which tool each agent needs, which it had, what was cut) goes in
`docs/V1_01_TOOLS.md`.

## 6. Agents in the office: a living simulation

- **Idle until given work:** an agent with no task sits back, reads, or goes to the lounge.
- **Setting up:** on a new task it walks to its desk, opens its laptop and reads its goal board.
- **Passing work:** it walks to the next agent's desk (or meets at a table) and hands over a packet;
  only along allowed edges.
- **Reports:** it walks to your office and drops the report in your inbox.
- **Talking while working:** an agent answers you with a short line from its current state (cheap tier,
  without stopping its task); your note is added to its next step.
- **Goal board per agent (anti-drift):** goal, done-criteria, current step, last check. Each step is
  compared with the goal; if it drifts, the agent stops and the Verifier or its lead pulls it back.
  You see the board above each desk.

### Keys

| Key | Action |
|-----|--------|
| W A S D / arrows | move (Shift faster) |
| Mouse | look |
| E | interact (open the agent's computer, inbox, mission board, rack) |
| I | just view what the agent is doing (screen view, no interruption) |
| E then P | pause / resume that agent |
| E then Y | type a message to that agent |
| T | talk (hold to speak; speech to text) |
| H | flag "you're doing something wrong": the agent stops, shows it heard you, asks what to change |
| Tab / 1–9 | next agent / jump to a room |
| V / F / O | first-third person / follow / overview |
| / | command box |
| M | mute, Esc release |

### Commands (all in the README)

`/go <agent>` (takes you to that agent; tells you if it is busy, paused, or out of office),
`/call <agent>` (added: the agent walks to you if free), `/ask <agent> <text>`, `/assign <agent> <task>`,
`/pause <agent>`, `/resume <agent>`, `/stop <run>`, `/status`, `/goals <agent>`, `/inbox`,
`/team <name>`, `/route <text>` (shows where a request would go and what it would cost), `/cost`,
`/help`. Unknown agents and blocked edges answer with the reason.

## 7. Voice and phone

- **Speech to text:** the browser's speech recognition (free; in Chrome the audio is processed by
  Google), or a local Whisper model on the backend if you install `faster-whisper` (free, offline).
  English and Hindi.
- **Replies:** always a text bubble over the agent's head; spoken too when you turn voice on (the
  browser's own voices, free).
- **Phone:** the Personal Assistant messages your phone when you're away from the office tab and
  something needs you (approval waiting, run finished, run failed). Channel: Telegram bot (free) or a
  webhook URL. Your chat id or number lives only in `.env`, set by you; the agents never see or change
  it. At most one message per 10 minutes per topic, none in quiet hours.

## 8. Cost plan

- **Models:** small tier for Router, chat-while-working, goal checks; cheap tier for most workers;
  strong tier only for System Designer, Verifier (raised from cheap) and escalations; vision tier only
  when a screenshot must be read.
- **Engineering:** repo map instead of whole files, diff edits, targeted tests, context compaction at
  70% of the budget, prompt caching where the provider supports it, a shared cache of tool results per
  run.
- **Browser:** text-first page state; screenshots only on request; one browser shared by leases.
- **Computer use:** accessibility tree first; screenshots scaled down; skip unchanged frames.
- **Web search:** free DuckDuckGo first, results cached for 24 hours.
- **Local hosting (added):** point the small tier at a local model (Ollama or llama.cpp via the
  OpenAI-compatible endpoint) to make routing and chatter free.
- **Budgets:** per agent, per run and per day, shown in `/cost` and on the router panel.

## 9. Tuning (evals per agent)

- 15 to 30 tasks per agent with a pass check each, in `backend/evals/<agent>/`.
- A harness runs them against the configured model and records success, tokens, steps and time.
- Results feed the prompt and tier changes. It runs offline against the scripted model in CI, and for
  real once a model endpoint is set.

## 10. What does not change

The kernel (leases, wait-die, outbox, sagas, stuck detector), the safety laws, the approvals inbox,
the founder screens, Hindi and English, PC-only 3D office.

## 11. Untestable here

No browser or GPU exists in the build environment, so the 3D view, sound, voice and pointer lock are
tested as logic and scene graph only. Phone messages are tested against a fake server; nothing is sent.

## 12. Recovery (added on Bharath's ask; scope chosen here)

| Failure | Recovery | In the office |
|---------|----------|---------------|
| Model call fails (timeout, 5xx, rate limit) | retry with backoff and jitter (v5), then the fallback model of the same tier, then the next tier up | agent drums fingers, then a small "retrying" bubble |
| Malformed tool call (bad JSON, unknown tool, schema error) | repair: parse leniently, coerce types, map near-miss tool names; else return the schema error to the model once; third failure stops the step | head shake, "fixing my call" |
| Tool error | structured error back to the model; same call 3 times = doom loop → stop and escalate to the lead | red "!" on monitor |
| Agent crash or stuck (stuck detector, step cap, no heartbeat) | checkpoint the task, hand it to a fresh copy of the role with the goal board and last checkpoint; after 2 handoffs ask the founder | agent stands up, a new copy walks in and sits |
| Server restart | tasks resume from the last checkpoint (event log + blackboard); leases expire by TTL; outbox replays only unsent effects | agents walk back to their desks |
| Database | WAL mode; daily backup file plus a backup before each migration; migration rollback script | none |
| Lost device (terminal, browser, desktop) | detect, restart the session, replay the last safe step (read-only steps only); ask before replaying a change | rack light goes amber, then green |
| Provider or network outage | circuit breaker per provider; queue tasks; switch the small tier to a local model if one is configured | lights dim in the room, "waiting for network" sign |
| Budget exhausted mid-task | checkpoint and pause, ask the founder to raise the budget or stop | agent waits with a "budget" card |
| Context loss or drift | compaction keeps the goal board and done-criteria; drift check re-reads the goal board; off-goal steps stop | goal board flashes |
| Bad code change | git checkpoint commit before each build step on a work branch; Verifier rejection reverts to the checkpoint | builder tears up a page |
| Bad deploy | health check after deploy; failure rolls back to the previous image tag (T2 to redeploy) | DevOps rack red, then green |
| 3D client disconnect | reconnect with backoff, re-read live state and events after the last seq, no replayed walks | "reconnecting" banner |

## 13. Dynamic spawning and pinning (added on Bharath's ask)

- Fixed agents stay. When a role's queue is longer than its free copies, the Orchestrator spawns a
  temporary copy (up to the role's `max_copies`, and a global cap), and retires it after 2 idle minutes.
  Spawned copies use the cheapest tier that passes for the role. In the office a temp copy walks in
  through the door, sits at a spare desk in its bay and leaves when retired.
- Pinning: `/pin <agent> <task>` makes an agent take only that work; the router skips it for anything
  else. `/unpin <agent>`. A pinned agent shows a pin badge.

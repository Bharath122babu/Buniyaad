# Founders Factory v5: how the whole system works

v4 had one orchestrator, business tools and a coding helper. Bharath's review on Dec 29 was right: it
had no computer or browser control, no editor control, no pods, no real concurrency model, and
nothing had been run against a real model. v5 is a multi-agent runtime that can work a desktop,
a browser, a terminal and an editor, organised in pods, with routing at several levels and a kernel
that makes concurrent agents safe. The business compiler from v3 and v4 stays as the business pod's
ground truth.

This file is the build contract. Every module below names its owner package, its public interface
and the tests that prove it.

## 1. What we learned from the systems that work

| System | What we take | Licence |
| --- | --- | --- |
| OpenCode (anomalyco/opencode) | The session loop and its exit rule; step cap with a text-only last turn; retry policy; doom-loop check; subagents as a `task` tool with child sessions, depth limit and narrowed permissions; agents defined as Markdown files with frontmatter; the 9-replacer `edit` chain; `apply_patch`; output truncation that spills to a file; permission rules (allow/ask/deny, last match wins); compaction template | MIT |
| OpenAI Codex | `apply_patch` grammar and the 4-pass `seek_sequence` | Apache-2.0 |
| Aider | Search/replace blocks; trying a failed hunk with less context | Apache-2.0 |
| Anthropic computer-use demo | One action per tool; xdotool commands; coordinate scaling to XGA/WXGA; typing in chunks; persistent bash with a sentinel; Xvfb setup | MIT |
| OpenAI Skydive, Freefall, Opensky | Desktop agent product shape: a small overlay, a kill switch (Esc twice), user mouse movement pauses the agent, a preview before send/delete/pay, Background (accessibility) vs Drive (real mouse) modes, numbered marks ("click 7") | Freefall and Opensky are MIT; Skydive is a closed product |
| browser-use 0.11 | Page state format (tabs, pages above/below, indexed interactive elements, new elements marked), action set, at most 3 actions per step, stop the batch when the page changes, 3 failures then a forced done | MIT |
| Playwright MCP | Accessibility snapshot with stable element refs (`[ref=e12]`) | Apache-2.0 |
| OpenHands | One append-only event stream; delegation as an action; the 4 stuck-detector rules | MIT |
| Anthropic multi-agent research | Orchestrator-worker; typed briefs (objective, output format, tools, boundaries); effort rules by task size | write-up |
| UFO2, OSWorld | Accessibility tree merged with the screenshot as numbered marks | MIT |
| Kleppmann, Temporal, DBOS | Leases with fencing tokens; outbox with idempotency keys; durable steps | concepts |

## 2. The shape: one core, five pods, four devices

```text
            Desktop window (pywebview) / browser tab / phone PWA
                         |  HTTP + SSE
  +---------------------------------------------------------------+
  | API (FastAPI)   approvals   event stream   MCP server         |
  +---------------------------------------------------------------+
  | Router  L0 rules -> L1 intent -> L2 pod -> L3 agent -> L4 model|
  +---------------------------------------------------------------+
  | Pods: Business | Code | Computer | Browser | Research          |
  |   each: a Lead agent + workers, run by the agent loop          |
  +---------------------------------------------------------------+
  | Kernel: task tree, event log, mailbox bus, blackboard,         |
  |   lease manager (deadlock-free), outbox + sagas, budgets,      |
  |   stuck detector, laws                                         |
  +---------------------------------------------------------------+
  | Tools (typed, tiered)   ->   Device actors (one per device):   |
  |   Desktop (mouse, keys, screen)  Browser (CDP)                 |
  |   Terminal sessions (PTY)        Editor (VS Code CLI + LSP)    |
  +---------------------------------------------------------------+
  | Business compiler (state, patches, compiler, ledger, schemes)  |
  | SQLite (WAL) or Postgres                                       |
  +---------------------------------------------------------------+
```

## 3. Pods and agents

A pod is a team with one Lead. The Lead plans inside its pod and is the only agent that may spawn
workers there. Every agent is a Markdown file in `backend/ff/agents/defs/` with frontmatter:
`name, pod, role (lead|worker), description, tier, tools, max_steps, token_budget, can_spawn` and a
body that is its full system prompt. The loader validates every file at start-up.

| Pod | Agents | What they do |
| --- | --- | --- |
| Business | Business lead, Bookkeeper, Analyst, Writer, Compliance, Customer desk, Sourcing | Everything from v4, now under a lead |
| Code | Code lead, Coder, Tester, Code reviewer, Project reviewer | Read, edit (edit chain or apply_patch), run approved commands in terminal sessions, open the editor at a line or a diff, read diagnostics, review |
| Computer | Desktop operator, Screen reader | Screenshot, mouse, keyboard, accessibility tree, numbered marks; work in any desktop app |
| Browser | Browser lead, Navigator, Extractor | Pages, tabs, element refs, forms as drafts, extraction to a schema |
| Research | Researcher, Reader | Web search and fetch; the Reader turns untrusted pages into quoted facts and has no tools |
| Loop (no pod) | Router, Planner, Verifier, Composer | Route, plan across pods, verify, answer |

## 4. Routing at five levels

1. **L0 rules** (code): a slash command (`/code`, `/browse`, `/computer`, `/research`), an `@pod`
   mention, or a fixed command decides at once.
2. **L1 intent** (small model): `{intent, confidence, needs:[capabilities]}`. Below 0.6 she gets one
   clarifying question.
3. **L2 pod** (code): an intent-to-pod table; a goal that needs several pods goes to the Planner,
   which writes a cross-pod plan.
4. **L3 agent** (code first, then the pod Lead): candidates are agents whose capabilities cover the
   step and whose devices are free or leasable; the Lead picks among them.
5. **L4 model tier** (code): the agent's tier by default; up one tier after a failed verification,
   two tool errors in a row, or low self-reported confidence; never above the goal's budget.

Every routing decision is an event with its inputs and scores, so it can be replayed and tuned.

## 5. The agent loop

Ported from OpenCode's session loop and adapted to the kernel:

```text
loop:
  build request: [shared laws][role prompt][tools][examples] (cached prefix) + [brief][state slice]
                 [blackboard refs][last observations] (per turn)
  call model (retry: 2s * 2^n with jitter, max 30s, honour Retry-After; never retry context overflow)
  for each tool call in order:
     validate args against the schema (bad call -> 'invalid' result the model can fix)
     law checks (tier, budget, permission rules, delegation depth)
     T2 -> approval, step waits;  T3 -> no tool exists
     acquire leases in rank order (kernel); fence token goes with the call
     commit tool_started, run, commit tool_finished (outbox for external effects)
     stop the rest of the batch if the device state changed (browser/desktop)
  stuck detector: same call+result 4x, same error 3x, 3 turns with no progress, A/B ping-pong 6x
  exit when the model answers with no tool calls and the finish guard passes
  at max_steps: one last turn with tools disabled to write the result
  context over 80%: compact (OpenCode template), keep the last 3 tool results whole
```

## 6. The kernel: concurrency, transactions and laws

- **Task tree.** States follow A2A: submitted, working, input_required, completed, failed, canceled,
  rejected. A child task gets a share of its parent's remaining budget. Delegation depth is at most
  3, and there are at most 8 children per task. An agent cannot delegate to an agent above it in its
  own chain, so the delegation graph is a tree.
- **Event log.** Append-only, one sequence per run. Every observation names the action that caused
  it. Every artifact or claim names the event that produced it.
- **Mailbox bus.** Each agent has a mailbox (a DB table plus an in-process queue). Agents exchange
  messages that carry references to the blackboard, not long text.
- **Blackboard.** Versioned keys per run. A write must give the version it read; a stale write fails
  and the agent re-reads (optimistic concurrency).
- **Leases, not locks.** Resources are the desktop (mouse and keyboard), each browser profile, each
  terminal session, each workspace file and each business ledger. A lease has a holder, a TTL that
  the holder renews on every tool call, and a fencing token. A device actor rejects any command whose
  fence is older than the newest it has seen.
- **No deadlocks.** Every resource has a global rank. An agent that needs several resources acquires
  them all at once in rank order. When it must acquire later, the kernel uses wait-die: an older task
  waits, a younger task aborts its turn and retries with its original timestamp. A watchdog checks the
  wait-for graph every 2 seconds, breaks any cycle by aborting the youngest task in it, and expires
  leases whose holder stopped renewing.
- **Device actors.** The desktop, each browser profile and each terminal session is owned by one actor
  with a queue, so two agents can never move the mouse at once. The lease decides whose commands the
  actor accepts.
- **Transactions.** A step that only touches our database commits its result and its checkpoint in one
  transaction (exactly once). A step with an outside effect writes an outbox row with an idempotency
  key `run:task:seq` in the same transaction; the dispatcher runs it and records the result. On restart
  nothing with a started-but-unfinished outside effect is replayed; it is marked unknown and shown.
  Steps with an undo record it, so a failed plan can be rolled back in reverse (saga).
- **Laws** (code, not prompts): budgets by tokens, cost, time and tool calls per task tree; tiers;
  no T3 tools; delegation depth and fan-out; stuck detector; provenance; one question to her at a time;
  her yes is per item; untrusted text is data.

## 7. Devices and their tools

All tools have JSON Schemas, a tier and MCP-style hints (read-only, destructive, idempotent,
open-world).

**Desktop** (`ff/devices/desktop`): one action per tool so any model's function calling works.
`computer.screenshot`, `computer.zoom{region}`, `computer.click{coordinate | mark, button, count,
modifiers}`, `computer.drag{start, end}`, `computer.move`, `computer.scroll{coordinate, direction,
amount}`, `computer.type{text}`, `computer.key{keys, repeat}`, `computer.hold_key`, `computer.wait`,
`computer.cursor`, `computer.elements{query}` (accessibility tree with numbered marks),
`computer.open_app{name}`. Coordinates are screenshot pixels; the backend scales them to the real
screen (XGA/WXGA targets by aspect ratio). Backends: X11 (xdotool, ImageMagick or mss, AT-SPI when
present), Windows (pyautogui and UIA when installed), macOS (pyautogui and AX when installed). Modes:
Dry-run (default), Sandbox (Xvfb display), Drive (her real screen, opt-in). Safety gate: send, pay,
delete, password fields, terms and quitting apps need her yes; Esc twice or her own mouse movement
pauses the agent.

**Browser** (`ff/devices/browser`): CDP through Playwright, launched with a dedicated profile or
attached to her Chrome with her consent. Page state: URL, title, tabs, scroll position, page stats
and interactive elements with stable refs, new ones marked. Actions: `browser.navigate`,
`browser.back`, `browser.click{ref}`, `browser.type{ref, text, clear, submit=false}`,
`browser.select{ref, values}`, `browser.press{key}`, `browser.scroll`, `browser.wait`,
`browser.tabs`, `browser.snapshot`, `browser.screenshot`, `browser.find{text}`,
`browser.extract{query, schema}`, `browser.upload{ref, path from allowed list}`,
`browser.dialog{accept}`. Domain allow-list on every navigation and redirect; submit, sign-in,
payment and terms controls are refused and handed to her; page text is untrusted.

**Terminal** (`ff/devices/terminal`): persistent shell sessions (PTY on Linux and macOS, a
subprocess shell on Windows) that the UI can show live. Read-only command shapes run at once; any
command that can run project code needs her yes for that exact command. Output over 2,000 lines or
50 KB spills to a file the agent reads with ranges.

**Editor** (`ff/devices/editor`): VS Code through its `code` CLI: open a file at a line (`-g`), show
a diff (`-d`), wait for her to close it (`-w`), and fall back to the system editor. Diagnostics come
from language servers through SOVEREIGN's LSP client, and are fed back to the Coder after each edit.

**Files** (`ff/tools/fs`): `fs.read{path, offset, limit}`, `fs.glob`, `fs.grep` (ripgrep when
present), `fs.write` (refused if the file changed since the agent read it), `fs.edit{path, old, new,
replace_all}` with OpenCode's replacer chain, `fs.apply_patch{patch}` with the Codex grammar.

**Web** (`ff/tools/web`): `web.search` through an adapter (DuckDuckGo HTML by default, keyless),
`web.fetch` through the Reader, same-host redirects only.

## 8. Prompts

Each agent's prompt has the same parts: shared laws; role and purpose; what good output looks like;
tools and when to use each; how to stop; failure handling; two worked examples. Device agents also
get their observation format. Founder-facing text keeps the v4 rules: numbers are filled by code, and
Hindi uses neutral forms.

## 9. Models

- Providers: scripted (offline, deterministic, drives the real tools), OpenAI-compatible (llama.cpp,
  vLLM, Ollama, any `/v1/chat/completions`), and a `module:factory` plug-in. Vision messages are sent
  for screenshots when the model supports images.
- Record and replay: any real-model run can be recorded to a cassette and replayed in tests, so a run
  that worked once keeps working.
- A mock OpenAI-compatible server in the tests returns real tool-call JSON, so the provider path is
  tested end to end without a model.

## 10. The desktop app

One window: the founder's app (unchanged), and a Workbench with Runs (live task tree and timeline),
Approvals, Screen (the desktop agent's latest screenshot with marks, Pause and Stop), Browser (current
page and tabs), Terminal (live sessions), Editor (open files and diffs, diagnostics), Agents and
Tools, and Settings. White and green, only what the backend really does.

## 11. What is tested, and how

- Kernel: leases, fencing, wait-die, cycle breaking, outbox replay, budget inheritance, stuck rules.
- Desktop: real Xvfb display with xdotool: click, type, drag, scroll, screenshot scaling, marks.
- Browser: the element indexer in jsdom; the CDP backend against a fake driver; a real browser where
  one is installed (not available in this build environment).
- Terminal and editor: real PTY sessions; `code` CLI calls checked against a stub binary.
- Agents: every pod's flows with the scripted provider, plus the OpenAI-compatible path against the
  mock server.
- UI: the live suite clicks every control against a real server.

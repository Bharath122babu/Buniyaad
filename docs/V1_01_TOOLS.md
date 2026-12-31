# Founders Factory v1.01 tools

The tool groups of `docs/V1_01_PLAN.md` section 5 that v1.01 adds, as built in `backend/ff/tools/` and
`backend/ff/devices/`. Every tool is a `ToolSpec` (`ff/tools/spec.py`); the runtime validates arguments against
its JSON Schema, enforces its tier and takes its leases. This file is the contract for the runtime work that
grants tools to agents.

Tiers: **T0** reads only. **T1** changes the workspace or the factory's own state, allowed inside the task. **T2**
needs the founder's yes for that exact call: the runtime asks first, and each T2 handler also refuses to run
without `ctx.approved` and raises `NeedsApproval` (title, detail, `kind`, `payload`) itself. There is no T3:
nothing here pays, signs, submits government forms, accepts terms, or types OTPs, passwords or identity numbers.

Every path a tool takes goes through the file tools' workspace guard (`ff/tools/fs/paths.py`): inside the
workspace root, no `..`, no symlink or junction, no dot-folder, secret (`.env`, `id_rsa`, `credentials.json`...)
or skipped folder (`.git`, `node_modules`, `.venv`...). Long output is cut to 2,000 lines / 50 KB and saved whole
to the run's scratch folder (`spilled_to`), which `fs.read` may read. Tools put counts, flags and `spilled_to`
before their long text fields, so a result the registry clips (8,000 characters) keeps them.

## Wiring

```python
from ff.tools.catalog_v101 import TOOL_GROUPS, V5_GROUPS, V101_GROUPS, V101_TOOLS, READ_ONLY, V101Tools, \
    build_v101_tools, group_of, search_adapter

v101 = V101Tools(root=workspace,            # Path | str | None: workspace tools need it
                 files=hub.files,           # FileTools (shared read stamps, snapshots, locks); built if None
                 terminals=hub.terminals,   # SessionManager (tests.run, editor.run_task); built if None
                 comms=port,                # CommsPort; without it the comms tools are left out
                 agent_names=[...],         # becomes the enum of comms.send_message's `to`
                 notifier=None,             # phone.Notifier; default Notifier.from_env()
                 git_author=None,           # (name, email); default FF_GIT_AUTHOR_NAME / _EMAIL
                 git_remote=None,           # default FF_GIT_REMOTE or "origin"
                 lsp_servers=None,          # {".py": ["pylsp"]}; default discovery and FF_LSP_<EXT>
                 repomap_cache=None,        # JSON file for the repo map cache; default in memory
                 docker=None,               # docker executable; default `docker` on PATH
                 env=None)                  # environment mapping; default os.environ
specs = v101.specs()                        # list[ToolSpec], names exactly V101_TOOLS (minus comms without a port)
availability = v101.availability()          # {tool: () -> (ok, reason)} for git, deploy (Docker), ocr, phone
v101.close()                                # stops language servers (and a SessionManager it built)

hub_search = search_adapter()               # FF_WEB_SEARCH_PROVIDER adapter behind the 24-hour cache
```

`build_v101_tools(**same)` returns the specs in one call (use `V101Tools` when you need `close()`).

Per-package factories, each `tools(...) -> list[ToolSpec]`:

| Package | Factory | Class |
|---------|---------|-------|
| `ff.tools.git` | `tools(root, *, scratch=None, state=None, author=None, remote=None, git=None, gh=None, env=None, timeout=60)` | `GitTools` |
| `ff.tools.repomap` | `tools(root, *, cache_path=None)` | `RepoMap` |
| `ff.devices.editor` | `tools(root, files, *, terminals=None, servers=None, idle_seconds=600)` | `LanguageTools` (`close()`) |
| `ff.tools.testing` | `tools(root, *, terminals, scratch=None, config=None, python=None)` | `TestTools` |
| `ff.tools.deploy` | `tools(root, *, scratch=None, docker=None)` | `DeployTools` |
| `ff.tools.docs` | `tools(root, *, state=None, scratch=None)`; `render_report(report, fmt, csv_table=None) -> bytes` | `DocTools` |
| `ff.tools.ocr` | `tools(root, *, scratch=None, tesseract_cmd=None, timeout=60)` | `OcrTools` |
| `ff.tools.comms` | `tools(port, *, agent_names=None)` (alias of `specs`) | `CommsPort` (Protocol) |
| `ff.tools.phone` | `tools(notifier=None)` | `Notifier`, `TelegramChannel`, `WebhookChannel` |
| `ff.devices.voice` | (no agent tool) `WhisperTranscriber(model=None, device=None, compute_type=None, env=None)`: `available()`, `transcribe(path_or_bytes, language=None)` | |
| `ff.tools.web.cache` | `CachedSearch(adapter, path=None, ttl=86400)`, `cached_adapter_from_env(env=None, cache_path=None)` | |
| `ff.tools.web.searxng` | `SearXNG(base_url)`; `FF_WEB_SEARCH_PROVIDER=searxng` in `adapter_from_env` | |

### CommsPort (implemented by the runtime)

```python
class CommsPort(Protocol):
    def send_message(self, ctx, sender, to, kind, summary, body) -> dict: ...      # kind: handoff|question|answer|bug|report
    def drop_report(self, ctx, sender, title, fmt, report) -> dict: ...           # fmt: md|pdf|docx|xlsx|csv|pptx
    def ask_founder(self, ctx, sender, question, options) -> dict: ...            # options: [] = free answer
    def update_goal(self, ctx, sender, step, done_criteria_met) -> dict: ...      # criteria by their text
```

`sender` is always `ctx.agent`. Refuse a blocked edge or unknown agent by raising `ToolError` with the reason; return
a JSON-safe dict. `drop_report` can render with `ff.tools.docs.render_report(report, fmt)`. The report model is
`ff.tools.docs.REPORT_SCHEMA`: `{title, subtitle?, author?, date?, summary?, sections: [{heading, level? 1-3,
paragraphs?, bullets?, tables?: [{title?, columns, rows}]}]}`.

### T2 approvals

The registry asks for a T2 call before it runs the handler, with a generic title and the arguments. Each T2
handler here builds a better approval when called without `ctx.approved`: it only reads (the remote's redacted URL
and the number of commits to send; the Compose services and published ports from `docker compose config`; the
Dockerfile and build-argument names; whether volumes would be deleted) and then raises `NeedsApproval` with its
`kind` (`git_push`, `pull_request`, `docker_build`, `compose_up`, `compose_down`) and `payload`. It also refuses
up front what would fail anyway (no remote, nothing to push, an invalid Compose file, a secret-looking build
argument). Calling the handler once unapproved to get that approval is safe and is the recommended wiring.

### Leases (resource ids)

`git:workspace` (every git write and push/PR), `file:<relpath>` (docs.write_report, editor.rename / format /
apply_code_action on the named file; the other files an edit touches are protected by FileState's locks and a
freshness check), `tests:workspace` (tests.run, editor.run_task), `docker:local` (build, compose up/down). Their
kinds are not in the registry's `RANKS`, so they get rank 60 (taken after desktop).

### Groups the registry should treat as operator-only

`OPERATOR_GROUPS` in `ff/runtime/registry.py` gates `fs`, `editor`, `terminal`, `browser`. `repo.map` is in group
`fs` and the editor features in `editor`, so they are gated already. The new groups `git`, `tests`, `deploy`,
`docs` and `ocr` also read or run the workspace and should be added there. `comms` and `phone` should not.

## The tools

Cost notes: "local" means no model tokens and no network beyond what is named; the token figure is what the result
costs the calling agent.

### Files

| Tool | Tier | Inputs | Output | Cost notes | Who |
|------|------|--------|--------|------------|-----|
| `repo.map` | T0 | `focus_files[]`, `mentioned[]`, `query`, `path`, `max_tokens` 64-8192 (1024), `include_focus` | `map` (file: signatures), `tokens`, `files_considered/shown`, `symbols_shown/total`, `truncated`, `focus_files`, `parse_errors`, `cache` | Local. The main saver: a 1k-token map instead of whole files. Parses cached by mtime+size (memory, optional JSON file); personalised PageRank over the reference graph | all engineering |

### Git (`ff.tools.git`)

| Tool | Tier | Inputs | Output | Cost notes | Who |
|------|------|--------|--------|------------|-----|
| `git.status` | T0 | `ignored` | `branch`, `commit`, `upstream`, `ahead`, `behind`, `detached`, `files[{path, orig_path?, index, worktree, kind}]`, `counts`, `hidden`, `clean` | Local, small | builders, DevOps, Verifier, Security Reviewer, testers |
| `git.diff` | T0 | `mode` working/staged/head/refs, `base`, `head`, `paths[]`, `context` 0-20, `max_bytes` 1K-200K (50K), `stat_only` | `files[{path, additions, deletions, binary}]`, totals, `hidden`, `truncated`, `spilled_to`, `diff` | Use `stat_only` or `paths` first | same |
| `git.log` | T0 | `n` 1-200 (20), `path`, `ref` | `commits[{commit, short, author, email, date, parents, subject, body}]` | Small | same |
| `git.blame` | T0 | `path`, `start`, `end` (max 500 lines), `ref` | `lines[{line, commit, author, date, summary, text}]` | Narrow the range | same |
| `git.show` | T0 | `ref`, `path?`, `max_bytes` | with path: `content` at ref; without: commit metadata, `files`, `diff` | Capped like diff | same |
| `git.branch` | T1 | `action` list/create/switch, `name`, `start`, `switch` | branches, or the branch made / switched to | Local | builders, DevOps |
| `git.add` | T1 | `paths[]` or `all` | `staged`, `refused` (guard-excluded, e.g. `.env`), `counts` | Never stages secrets, whatever folder is named | builders, DevOps |
| `git.commit` | T1 | `message` | `commit`, `short`, `branch`, `author`, `subject`, `files`, totals | Refuses empty commits; hooks and signing off; author from config | builders, DevOps |
| `git.stash` | T1 | `action` push/pop/list, `message`, `include_untracked`, `index` | stashed/applied, `conflicts`, `stashes` | Local | builders |
| `git.revert` | T1 | `commit`, `mainline` | new `commit` | Needs a clean tree; a conflict is aborted, nothing changes | builders, DevOps |
| `git.restore` | T1 | `paths[]`, `staged`, `worktree`, `source` | `restored`, `refused`, `backups` (scratch copies) | Overwritten files are copied to scratch first and kept as before-snapshots | builders |
| `git.push` | **T2** | (none: current branch to the configured remote) | `pushed`, `branch`, `remote`, `commits` | Network. Never forced. Approval shows remote (credentials redacted), branch, commit count | DevOps |
| `git.open_pr` | **T2** | `title`, `body`, `base`, `draft` | `opened`, `url` | Network, through `gh` only when installed; branch must be pushed | DevOps |

git runs from argument lists with `--literal-pathspecs` (except stash), hooks off, signing off, no pager or
external diff, system config skipped, an empty private HOME (her real HOME only for push and gh), and only when
the workspace is the top of its own repository.

### Editor and language servers (`ff.devices.editor.language`)

| Tool | Tier | Inputs | Output | Cost notes | Who |
|------|------|--------|--------|------------|-----|
| `editor.definition` | T0 | `path`, `line`, `col` (1-based, characters) | `definitions[{path, line, col, end_line, end_col, external, preview}]` | Local LSP; servers stay up per workspace (idle 10 min) so later calls are fast | builders, Optimizer, Verifier, Security Reviewer |
| `editor.references` | T0 | position, `include_declaration` | `count`, `files`, `references[]` (≤200) | Local | same |
| `editor.hover` | T0 | position | `text` (type, signature, docs; ≤4000 chars) | Local, cheaper than reading the definition | same |
| `editor.document_symbols` | T0 | `path` | `symbols[{name, kind, detail, line, col, end_line, depth, container}]` | Local | same |
| `editor.workspace_symbols` | T0 | `query`, `language` (.py), `include_external`, `limit` | `symbols[{name, kind, container, path, line, col, external}]` | Local | same |
| `editor.rename` | T1 | position, `new_name`, `dry_run` | `applied`, `files[{path, diff, additions, deletions}]` | All files at once, all or nothing, freshness-checked; resource operations refused | builders, Optimizer |
| `editor.format` | T1 | `path`, `dry_run`, `tab_size`, `insert_spaces` | as rename | Only when the server formats (pyright does not; pylsp with a formatter plugin, typescript-language-server do) | builders |
| `editor.code_actions` | T0 | position, `end_line`, `end_col`, `only[]` | `actions[{index, title, kind, preferred, has_edit, has_command, disabled, fixes[]}]` | Waits ≤3 s for the file's diagnostics | builders, Optimizer, Verifier |
| `editor.apply_code_action` | T1 | position, `title` or `index`, range, `only`, `dry_run` | as rename, plus `command` | Server commands' `workspace/applyEdit` goes through the same rules | builders, Optimizer |
| `editor.run_task` | T1 | `label`, `timeout` ≤900 (300) | `ok`, `steps[{label, command, exit_code, timed_out, seconds, output_tail}]` | Runs `.vscode/tasks.json` (founder-owned; agents cannot write `.vscode`) in the run's "tasks" terminal | builders, DevOps |

No language server for the file type, or a server without the feature: a ToolError that says which; nothing is
guessed. Tested for real against pyright 1.1.414; TypeScript servers were not installed here.

### Terminal (v5, unchanged)

`terminal.open/run/read/list/close`: see `docs/V5_PLAN.md`. `tests.run` and `editor.run_task` run in their own named
session per run (`ff.devices.terminal.named.NamedSessions`), visible in the terminal panel.

### Tests (`ff.tools.testing`)

| Tool | Tier | Inputs | Output | Cost notes | Who |
|------|------|--------|--------|------------|-----|
| `tests.run` | T1 | `runner` pytest/vitest, `targets[]` (node ids, files, folders, vitest patterns), `keyword`, `max_failures`, `coverage`, `timeout` 10-900 (300) | `counts{total, passed, failed, errors, skipped}`, `passed`, `exit_code`, `timed_out`, `duration_s`, `coverage{percent, least_covered[]}`, `note`, `failures[{id, kind, file, line, message, details}]` (≤50), `output_tail` | Targeted runs: the cheapest verification. Allow-listed command shapes only; pytest via JUnit XML, vitest via its JSON reporter (local `node_modules/.bin/vitest`, never npx). Coverage needs pytest-cov / @vitest/coverage-*. With `FF_AGENT_ISOLATE_TESTS=1` pytest is refused (the founder chose Docker-only Python tests) | Test Engineer, QA Tester, builders, Verifier |

### Deploy (`ff.tools.deploy`)

| Tool | Tier | Inputs | Output | Cost notes | Who |
|------|------|--------|--------|------------|-----|
| `deploy.compose_config` | T0 | `file` | `valid`, `error` or `services[{name, image, build, ports, depends_on, environment (names only), healthcheck, volumes}]`, `volumes`, `networks` | `--no-interpolate`; values hidden | DevOps, Verifier |
| `deploy.health_check` | T0 | `url` (localhost/127.0.0.1/::1 only), `expect_status`, `contains`, `timeout_s` ≤120 | `healthy`, `status`, `attempts`, `elapsed_s`, `body_snippet`, `error` | No proxy, no redirects followed | DevOps, QA Tester, Verifier |
| `deploy.docker_build` | **T2** | `tag`, `context`, `dockerfile`, `build_args{}`, `target`, `no_cache`, `pull` | `built`, `image_id`, `seconds`, `log_tail`, `spilled_to` | Runs the Dockerfile locally, may download; secret-looking build-arg names refused | DevOps |
| `deploy.compose_up` | **T2** | `file`, `services[]`, `build`, `wait_timeout` | `started`, `containers[{Service, Name, State, Health, Publishers}]`, `log_tail` | Approval lists services and published ports | DevOps |
| `deploy.compose_down` | **T2** | `file`, `remove_volumes` | `stopped`, `volumes_removed` | Approval warns when volumes (data) would be deleted | DevOps |

Docker gets only Docker's own variables. Docker missing or its daemon down: a ToolError saying which. No cloud
deploys exist.

### Browser, computer use, web search (v5)

Unchanged tools (`browser.*`, `computer.*`, `web.search`, `web.fetch`). New: `ff.tools.web.cache.CachedSearch`, a
24-hour cache keyed by provider + normalised query + site (SQLite file via `FF_WEB_SEARCH_CACHE`, else memory;
`off` disables); a miss fetches 10 results and serves smaller limits from them; errors are not cached. Approval is
unchanged (each query is still asked). `FF_WEB_SEARCH_PROVIDER=searxng` + `FF_SEARXNG_URL` uses a SearXNG instance
she hosts (JSON format must be on; the request goes only to that address, same-host redirects, 1 MB).

### Documents (`ff.tools.docs`)

| Tool | Tier | Inputs | Output | Cost notes | Who |
|------|------|--------|--------|------------|-----|
| `docs.read` | T0 | `path` (.pdf .docx .xlsx/.xlsm .csv/.tsv .pptx .md .txt .html), `pages` ("2-5"), `sheet`, `max_rows` ≤2000 (200) | `format`, `bytes`, `meta` (pages/sheets/slides/rows…), `truncated`, `spilled_to`, `text` | Local; XLSX shows cached values, never formulas; zip bombs refused; ≤25 MB | Scribe, Finance, Marketing, Operations, Market Researcher, Compliance |
| `docs.write_report` | T1 | `path` (extension = format), `format` md/pdf/docx/xlsx/csv/pptx, `report` (REPORT_SCHEMA), `overwrite`, `csv_table` | `path`, `format`, `bytes`, `created` | Local; formula-looking text is written as text (xlsx) or apostrophe-prefixed (csv); PDF embeds FreeSans/Noto/DejaVu (Devanagari unshaped in PDF: use DOCX/PPTX/MD for Hindi) | Scribe, Finance Lead, Financial Analyst, Marketing Lead, Operations Manager |

### Images (`ff.tools.ocr`)

| Tool | Tier | Inputs | Output | Cost notes | Who |
|------|------|--------|--------|------------|-----|
| `ocr.image` | T0 | `path` (png jpg tif bmp gif webp; real image, ≤20 MB, ≤40 MP), `lang` eng/hin/eng+hin, `psm` | `engine`, `mean_confidence`, `line_count`, `words`, `upscaled`, `note` (low confidence → vision tier), `text`, `lines[{text, confidence, bbox}]` | Local Tesseract; images <600 px are upscaled 2x; use the vision tier only when confidence is low | Bookkeeper (bills), Operations, QA Tester |

Video: not now.

### Business (v5, unchanged)

`business.goal`, `business.goal_status`: hand a goal to the v4 business agents (ledger, kit, what-if, schemes).

### Comms (`ff.tools.comms`, port implemented by the runtime)

| Tool | Tier | Inputs | Output | Cost notes | Who |
|------|------|--------|--------|------------|-----|
| `comms.send_message` | T1 | `to` (enum of agents), `kind` handoff/question/answer/bug/report, `summary` ≤200, `body` ≤8000 | the port's answer | Internal; refused edges come back as a ToolError with the reason | all agents |
| `comms.drop_report` | T1 | `title`, `format`, `report` | the port's answer | Internal | all agents |
| `comms.ask_founder` | T1 | `question`, `options[]` ≤6 (distinct) | the port's answer | Internal; the runtime decides whether the task waits | all agents |
| `comms.update_goal` | T1 | `step`, `done_criteria_met[]` | the port's answer (drift check) | Internal; small-tier goal check | all agents |

### Phone (`ff.tools.phone`)

| Tool | Tier | Inputs | Output | Cost notes | Who |
|------|------|--------|--------|------------|-----|
| `phone.notify` | T1 | `topic` approval_waiting/run_finished/run_failed/needs_you/daily_summary, `text` | `sent`, `topic`, `channel`, `chars`, `redacted`, or `sent: false` with `reason` quiet_hours / rate_limited (`retry_after_s`) | Free (Telegram bot or webhook). 1 per topic per 10 min (in memory), none in quiet hours, ≤1000 chars, secrets and identity numbers redacted, destination never returned, logged or in errors, redirects not followed | **Personal Assistant only** |

T1 because it reaches only the founder herself. Tested against a local fake server only; nothing was sent.

### Voice (`ff.devices.voice`)

Not an agent tool: the founder's T key. `WhisperTranscriber.available()` is `(False, reason)` unless
`faster-whisper` is installed (not installed here; its model download is large). `transcribe()` returns `{text,
language, language_probability, duration_s, segments[{start, end, text}], engine}`; languages en/hi or detect.

## Who gets what (plan roster)

| Agent | Groups / tools |
|-------|----------------|
| Personal Assistant | comms, `phone.notify`, `docs.read` |
| Orchestrator | comms |
| Scribe | comms, documents |
| Engineering Lead | comms, `repo.map`, `fs.read/glob/grep`, git read-only, `editor.document_symbols/workspace_symbols` |
| System Designer, API Designer, Data Designer | comms, `repo.map`, `fs.read/glob/grep`, git read-only, editor read-only, `web.search` (System Designer) |
| Optimizer | comms, files, editor (read + rename, apply_code_action), `tests.run`, git read-only |
| Frontend / Backend / Full-stack Builder | comms, files, git (no push/PR), editor, terminal, `tests.run` |
| DevOps / Deployer | comms, files, git (incl. push/PR), terminal, deploy, `editor.run_task`, `tests.run` |
| Verifier | comms, `repo.map`, `fs.read/glob/grep`, `code.diff`, git read-only, editor read-only, `tests.run`, `deploy.compose_config`, `deploy.health_check` |
| Security Reviewer | comms, `repo.map`, `fs.read/glob/grep`, git read-only, editor read-only |
| Test Engineer | comms, files, `tests.run`, terminal, git read-only |
| QA Tester | comms, browser, `tests.run`, `deploy.health_check`, `ocr.image` |
| Marketing Lead, Content Writer, Growth Planner | comms, documents |
| Market Researcher | comms, `web.search`, `web.fetch`, browser, documents |
| Finance Lead / Bookkeeper | comms, business, documents, `ocr.image` |
| Financial Analyst | comms, business, documents |
| Compliance Advisor | comms, business, `web.search`, `web.fetch`, `docs.read` |
| Operations Manager | comms, business, documents, browser, `ocr.image` |
| Customer Support | comms, `docs.read` (drafts only; sends nothing) |

Computer use is granted per task only (for example QA of a desktop app). Read-only subsets are in
`catalog_v101.READ_ONLY`.

## Settings (all in `backend/.env.example`)

`FF_GIT_AUTHOR_NAME`, `FF_GIT_AUTHOR_EMAIL`, `FF_GIT_REMOTE`, `FF_TEST_PYTHON`, `FF_TESSERACT_CMD`, `FF_REPORT_FONT`,
`FF_LSP_<EXT>`, `FF_WEB_SEARCH_PROVIDER=searxng`, `FF_SEARXNG_URL`, `FF_WEB_SEARCH_CACHE`,
`FF_NOTIFY_TELEGRAM_TOKEN`, `FF_NOTIFY_TELEGRAM_CHAT_ID`, `FF_NOTIFY_WEBHOOK_URL`, `FF_NOTIFY_QUIET_HOURS`
(with `FF_TZ`), `FF_WHISPER_MODEL`, `FF_WHISPER_DEVICE`, `FF_WHISPER_COMPUTE`.

## Packages

Python extra `docs` (`pip install -e '.[docs]'`, in `scripts/setup.sh`): pypdf, python-docx, openpyxl, python-pptx,
reportlab, pytesseract. System package for OCR: Tesseract with English and Hindi data
(`apt-get install tesseract-ocr tesseract-ocr-hin`). Optional, not installed: `faster-whisper`, `pytest-cov`, a
TypeScript language server.

## Tests

`backend/tests/v101/tools/`: real temporary git repositories (and a bare remote), real pyright, real pytest
through a real terminal session, real Tesseract (English and Hindi images drawn with Pillow), every report format
written and read back with the real libraries; fakes for the network (local HTTP servers for Telegram, webhooks,
SearXNG and health checks), Docker (a scripted `docker`), gh, vitest, faster-whisper, a scripted LSP server for
formatting, code actions and failure paths, and the comms port.

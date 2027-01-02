<div align="center">

# Buniyaad · बुनियाद

**A virtual office for founders to assign work to AI specialists, review the results and run daily operations.**

GHCI 27 · Founder’s Edge · Windows desktop prototype

[Quick start](#quick-start) · [Architecture](#architecture) · [Agents](#agent-coordination) · [Plan Board](#plan-board) · [Office tools](#office-tools) · [Safety](#permissions-and-approval) · [Engineering](#engineering-workflow) · [Business engine](#business-engine) · [Benchmarks](#benchmarks) · [Tech stack](#tech-stack)

</div>

![Buniyaad’s 3D office from reception, with department desks, task status and founder controls](docs/office.png)

## What Buniyaad does

A solo founder often manages planning, customer outreach, stock and cash across separate tools. A change to a price or budget can leave the plan, catalogue and sales targets out of sync.

Buniyaad keeps those records in one workspace. The founder sets the goals, delegates work and approves changes. AI specialists research and draft. Business services calculate amounts, reserve inventory and record sales.

The office has **26 defined roles across five departments**. The 3D view shows which tasks are running or waiting for a decision. Open **Menu → My businesses** to work directly with the records.

| Department | What the founder can review |
|---|---|
| Front office | Company goals, assignments, handoffs and reports |
| Engineering | Build plans, file changes, test results and verification feedback |
| Marketing | Customer research, demand tests and launch drafts |
| Finance | Setup costs, unit economics, cash requirements and alternative plans |
| Operations | Stock, pickup orders, handovers, payments and unpaid balances |

## Quick start

Install Python 3.13, Node.js 24 and npm on Windows. Python 3.12 is also supported. Run these commands from the repository root in PowerShell.

```powershell
py -3.13 -m venv backend\.venv
.\Start-Buniyaad.cmd
```

The first launch downloads dependencies, builds the frontend and opens Electron. The local API listens on <code>127.0.0.1:18573</code>.

1. Choose Hindi or English and review the consent settings.
2. Open **My businesses**. Choose **I have an idea** to develop an offer or **I already sell** to enter current costs and opening stock.
3. Preview the figures and confirm. Open **Orders & cash** for daily work, **Compare sales to plan** to check performance or **Test a change** to compare alternatives.

Manual setup, calculations and local orders work without a model key. The compiler uses scripted copy by default. Live drafting supports a configured gateway or optional Claude Code and Codex integrations. The launch coach reports usage by role. Provider billing and account limits still apply.

[Installation, provider configuration and troubleshooting](START-HERE.md)

<details>
<summary><strong>Office controls</strong></summary>

| Control | Action |
|---|---|
| WASD or arrow keys | Walk through the office |
| O | Toggle the floor overview |
| E | Inspect a nearby agent’s computer |
| Hold T | Speak to a nearby agent when voice is configured |
| K | Show the keyboard guide |
| Esc | Leave a desk or panel |

</details>

## Architecture

The application has two paths. The agent runtime coordinates assignments and tool access. Business services maintain the plan, inventory and ledger. Both expose their results through the same interface.

```mermaid
flowchart TB
    UI["Workspace and 3D office"] --> API["FastAPI"]
    API --> R["Agent runtime"]
    API --> B["Business services"]
    R --> M["Model providers"]
    R --> T["Tool registry"]
    R --> K["Task history"]
    B --> C["Plan compiler"]
    B --> L["Orders and ledger"]
    K --> DB[("SQLite")]
    C --> DB
    L --> DB
```

[Database schema, API routes and storage design](docs/Architecture.md)

## Agent coordination

The [router](backend/ff/runtime/router.py) respects direct assignments first. Otherwise it matches the request to role descriptions and prior successful work. When confidence is low, it asks the founder to clarify. The [conductor](backend/ff/runtime/runtime.py) then checks capacity, permissions and available tools before scheduling work.

```mermaid
sequenceDiagram
    actor F as Founder
    participant C as Conductor
    participant R as Router
    participant A as Specialist
    participant S as Task store
    F->>C: Submit a goal
    C->>R: Find a role and model tier
    opt More detail needed
        R-->>F: Ask for clarification
        F->>R: Refine the request
    end
    R-->>C: Return assignment
    C->>S: Record task and routing decision
    C->>A: Send brief and permitted context
    A->>S: Record results and evidence
    S-->>C: Update task status
    C-->>F: Present the result for review
```

### Shared memory

A specialist receives the context selected for its assignment. The [office memory reader](backend/ff/runtime/factory.py) retrieves the latest goal and up to four recent notes or results from each eligible stream. It uses up to 330 characters from each entry.

| Scope | Contents |
|---|---|
| Business | Founder-owned plan versions, stock, orders and sales history |
| Company | Shared goals and notes available across departments |
| Department | The assigned team’s goals, notes and recent results |
| Run | Task tree, versioned working state, messages and execution events |

## Plan Board

### Commands and tool calls

Select a business, then type either command in **Office** or **Projects**. Opening a screen or saving a document uses no model tokens. **Start live plan** sends the selected brief to the configured model provider.

| Command | What opens | What to do there |
|---|---|---|
| `/library` | Document library | Paste a brief, select Markdown or text files, or choose a folder. Review the selection and save it. |
| `/planboard` | Plan Board | Preview a saved brief, select departments and start a plan. Expand a desk to inspect its handoffs, attempts, draft and reported tokens. |

To try the [included SaaS brief](docs/service-desk-plan.md), choose **Save included SaaS plan → Use on Plan Board**. The library keeps the original document when a plan starts.

**Who calls what?** The founder uses slash commands to navigate. The [frontend](frontend/src/features/plans/PlanBoard.tsx) calls the [Plan Board API](backend/ff/runtime/plan_board.py) to save documents and control work. The scheduler calls the model with `tools=[]` and writes accepted drafts to memory. Separately, an authorized specialist on an ordinary office assignment can request [read-only tools](#office-tools) such as `sales.summary` with `scope` set to `current_business`.

<details>
<summary>Trace the API calls from document upload to founder review</summary>

All routes below use the prefix `/v1/businesses/{bid}/plan-board`. The server checks that the signed-in founder owns the selected business.

| Founder action | API call relative to the prefix | Result |
|---|---|---|
| Open Library or refresh Plan Board | `GET` at the prefix | Saved document names, departments and the five most recent plans |
| Save a document | `POST /documents` with `name` and `body` | A document ID for the saved text, up to 12,000 characters |
| Preview the brief | `GET /documents/{key}` | The document text for review |
| Start live plan | `POST` at the prefix with `document` and `teams` | A plan ID. The Orchestrator drafts the first assignment. |
| Stop plan | `POST /{pid}/stop` | Stops accepting results. A provider request already in flight may still consume tokens. |
| Resume unfinished work | `POST /{pid}/resume` | Requeues unfinished desks and retains accepted drafts. |

During a run the screen checks for updates every 2.5 seconds. Refreshing reads saved state. It does not start another model request. Once every selected desk finishes, the Orchestrator writes its review to company memory and the founder’s Inbox.

</details>

```mermaid
flowchart TD
    L["Library document"] --> O["Orchestrator writes company goal"]
    O --> F["Front office"]
    O --> E["Engineering"]
    O --> M["Marketing"]
    O --> A["Finance"]
    O --> B["Operations"]
    F & E & M & A & B --> R["Orchestrator reviews draft excerpts"]
    R --> S["Company memory and founder Inbox"]
```

### How the handoffs work

The founder chooses the participating departments. The [scheduler](backend/ff/runtime/plan_board.py) sets a fixed order within each department. The Orchestrator writes the assignment first. Each specialist receives the document, that assignment and up to three preceding drafts from its department. The final review receives up to 450 characters per earlier draft. The ordinary office memory reader can retrieve saved goals and results.

* One plan runs per business. Up to two departments draft concurrently. Each department has one active writer. Workers never hold a database transaction while waiting for the model.
* The board records a warning at 40 seconds. At 80 seconds a replacement worker can claim the same desk with the same role. The original request may still consume tokens. Its late response cannot commit after reassignment.
* Two unsuccessful attempts block a desk. Independent departments can finish. **Resume unfinished work** preserves committed drafts. **Stop plan** prevents further results from that run from being accepted until resumed.
* This workflow produces planning drafts. It cannot edit a repository, send customer messages or deploy a release. Verify calculations, date assumptions and compliance claims before acting. The scheduling limits apply inside Plan Board and do not lock external CLI sessions.

For a live run use the [gateway setup](START-HERE.md#live-office-tools) and a text-capable model. The [opt-in test](backend/tests/test_live_plan.py) uses FreeLLMAPI and a disposable database. It calls all 26 roles plus the Orchestrator a second time for final review. It can consume substantial tokens. With `FREELLMAPI_API_KEY` available, set `FF_LIVE_PLAN=1` and run `backend\.venv\Scripts\python.exe -m pytest backend/tests/test_live_plan.py -q -s` from the repository root.

## Founder summary

Open **Office → Menu → Summary** after selecting a business. **Sales & orders** separates deliveries, receipts and outstanding balances. Select an open order to jump to its payment and handover controls. **Software** shows recent office assignments and the latest desktop task result recorded on this device. The board checks the API every five seconds while open.

In **Projects**, open a trusted folder and choose an installed coding CLI. Desktop asks before each run. If a failed run reports a provider limit, inspect any partial edits and choose **Review in OpenCode** to review the same brief and attachments. Switching tools requires confirmation. A successful exit still needs code review and testing. Subscription billing and deployment monitoring are outside this view.

## Office tools

Seven roles can check the active business directly from an assignment. Sales information is shared across departments. Finance keeps access to collections and unpaid balances.

| Tool | Who can call it | What comes back |
|---|---|---|
| `sales.summary` | Marketing Lead, Market Researcher, Operations Manager, Finance Lead, Financial Analyst | Recorded sales by day over the last week and units delivered today by product |
| `marketing.capacity` | Marketing Lead, Growth Planner | Available stock, the remaining daily target after deliveries and reservations, and how much stock can cover it |
| `operations.fulfillment` | Operations Manager, Customer Support | Orders awaiting handover, reserved units, available units and stock shortfall by product |
| `finance.collections` | Finance Lead, Financial Analyst | Today’s sales, margin, expenses and net receipts by method, plus unpaid delivered orders across all dates |

```mermaid
flowchart TD
    Q["Assigned specialist"] --> R{"Role permits this tool?"}
    R -->|No| D["Reject request"]
    R -->|Yes| B{"Founder owns the active business?"}
    B -->|No| D
    B -->|Yes| O["Read the Orders board"]
    O --> S["Sales history"]
    O --> M["Promotion limits"]
    O --> F["Collections"]
    O --> P["Pending handovers"]
```

The run selects the business. The model can only request `current_business`. The [four tools](backend/ff/runtime/office_views.py) skip the activity feed and return aggregates without buyer names, order keys or payment references. They cannot publish a campaign, reserve stock or record a payment.

A daily target is a planning figure. Available stock limits what Marketing can offer, while staffing and delivery capacity still need confirmation. Finance reports integer paise and keeps earlier unpaid orders separate from today’s receipts.

## Permissions and approval

A shared conversation can expose every participant to the same information. Buniyaad checks **what a role can read, whom it can contact and which tools it can use** separately. The [communication policy](backend/ff/runtime/comms.yaml) governs messages and delegation. The [tool registry](backend/ff/runtime/registry.py) checks the role, device availability, arguments and remaining task budget before execution.

```mermaid
flowchart TD
    A["Requested tool call"] --> B{"Checks pass?"}
    B -->|No| X["Stop and report the reason"]
    B -->|Yes| C{"Needs approval?"}
    C -->|Yes| D{"Founder review"}
    D -->|Decline| X
    D -->|Approve| E["Acquire resource leases"]
    C -->|No| E
    E --> F["Run tool and log outcome"]
```

The launch researcher and planner have no execution tools. Code, terminal, browser and desktop access have additional restrictions. Keep operator access disabled for ordinary use. Review shared notes before enabling a live provider, since the provider may receive the selected context.

## Engineering workflow

The [build workflow](backend/ff/runtime/assembly.py) separates implementation from testing. The conductor checks recorded work before advancing to the next role.

```mermaid
flowchart TD
    D["System Designer"] -->|Build order| B["Full-stack Builder"]
    B -->|Recorded file change| T["Test Engineer"]
    T --> G{"Test evidence"}
    G -->|Failed tests| B
    G -->|Missing or refused| S["Stop and report"]
    G -->|Passed| V["Verifier"]
    V -->|Accepted| P["Personal Assistant handoff"]
```

A passing test stage requires a successful command, an exit code of zero, at least one passing test and no reported failures. A text summary alone cannot satisfy the check.

## Business engine

### Planning and revisions

The [compiler](backend/ff/compiler/engine.py) tracks the inputs used by each calculation and document. It produces a price board, catalogue, 30-day plan, business report and spoken summary. The founder can compare a [plan branch](backend/ff/forks.py) with the active version before proposing a change.

```mermaid
flowchart TD
    A["Approved edit"] --> B["Save plan version"]
    B --> C{"Inputs changed?"}
    C -->|No| D["Reuse saved result"]
    C -->|Yes| E["Recalculate this step"]
    E --> F{"Output changed?"}
    F -->|No| G["Stop this branch"]
    F -->|Yes| H["Check dependent steps"]
    H --> C
```

### Orders and cash

The [order service](backend/ff/operations.py) records reservations, deliveries and payments separately. Money is stored in integer paise. A request key prevents a retry from recording the same action twice.

```mermaid
stateDiagram-v2
    [*] --> Reserved: Reserve available units
    Reserved --> Reserved: Record advance or refund
    Reserved --> Cancelled: Release units after refunding any advance
    Reserved --> Delivered: Confirm handover and book sale
    Delivered --> Delivered: Record partial payment
    Delivered --> Settled: Balance reaches zero
    Cancelled --> [*]
    Settled --> [*]
```

Settled means the order was delivered and fully paid. A later collection changes receipts without creating a second sale. The [ledger](backend/ff/ledger.py) compares confirmed activity against the plan once enough observations are available.

## Benchmarks

### Live office calls

The [live integration check](backend/tests/test_live_office.py) creates synthetic orders through the API in a temporary SQLite database. Four roles each receive their permitted subset of the new tools. The model chooses a function, then Buniyaad validates and executes the call. Finance also sends the result back to the model for an exact balance check.

| Path tested | Recorded outcome |
|---|---|
| FreeLLMAPI · Kilo Nemotron 3.5 Lightning | 4 of 4 tool selections and database results passed. Finance readback passed. Five requests used 2,695 reported tokens. |
| Access checks | Marketing could not request collections or override the active business. No buyer name appeared in the four results. |
| Codex · launch coach | Research and planning both returned through `POST /v1/launch/coach` |
| Claude Code · launch coach via FreeLLMAPI | Both drafts returned using the opt-in local gateway |

These checks cover the API and registry. They do not measure full office routing or the 3D interface. The gateway rejected native tool calls on the Super VL route used for reconciliation. Lightning initially emitted malformed empty arguments. The successful run used an explicit scope.

### Live API reconciliation

The benchmark checks whether the model separates prior collections from new sales.

Buniyaad sends two synthetic shifts through FreeLLMAPI. The first call calculates reservations, refunds, deliveries and outstanding balances. The second receives the first answer, adds new stock and reconciles collections against sales. The scorer checks all 15 integers after both calls. Neither prompt includes the answer key.

| Live run · 2027-01-02 UTC | Result |
|---|---:|
| Requested model | `openrouter:nvidia/nemotron-3.5-super-vl:free` |
| Exact field matches | **15 / 15** |
| First shift | 14.28 s |
| Second shift | 6.02 s |
| Total elapsed | 20.3 s |
| Input / output tokens | 325 / 2,597 |

This is one model calculation with a handoff. It does not measure checkout throughput, database durability or general accuracy. Earlier trials on other routes returned empty answers, timed out, hit rate limits or encountered service errors. The timings above cover the two recorded calls only.

[Request and scoring code](scripts/benchmark_live.py) · [Recorded response and reference values](docs/live-reconciliation.json)

## Tech stack

| Layer | Technologies |
|---|---|
| Interface | React 19, TypeScript, Tailwind CSS, Vite |
| Client state | Zustand, TanStack Query |
| Office and desktop | Three.js, React Three Fiber, Electron |
| API and storage | Python, FastAPI, Pydantic, SQLAlchemy, SQLite |
| AI and voice | OpenAI-compatible gateway, optional Claude Code and Codex integrations, faster-whisper |
| Routing and execution | TF-IDF, optional embeddings, task queues, resource leases |
| Testing | pytest, Hypothesis, Vitest, Playwright |

## Developer guide

For live office tools, follow the [provider setup](START-HERE.md#live-office-tools). Run the opt-in check from the repository root with the gateway running and `FREELLMAPI_API_KEY` supplied by your secret manager.

```powershell
$env:FF_LIVE_OFFICE = "1"
backend\.venv\Scripts\python.exe -m pytest backend/tests/test_live_office.py -q -s
Remove-Item Env:FF_LIVE_OFFICE
```

To run the live reconciliation benchmark, install the backend dependencies and start the authorized FreeLLMAPI gateway on loopback port 31415. Supply <code>FREELLMAPI_API_KEY</code> through the process environment. The script sends the synthetic task to the selected model and prints numeric results. A missing key or failed request stops the run.

```powershell
backend\.venv\Scripts\python.exe scripts/benchmark_live.py
```

[Setup guide](START-HERE.md) · [Architecture](docs/Architecture.md) · [Role definitions](backend/ff/runtime/agents/defs/) · [Runtime tests](backend/tests/v101/runtime/) · [Office credits](frontend/public/office-assets/CREDITS.md)

## Prototype scope

Buniyaad runs on a trusted local computer. Keep the server on loopback. Intake supports Hindi and English. Some operations and technical views are English-only.

Each business starts with one offer. Payment entries reflect what the founder records. Bank verification, historical invoice imports, company registration, automatic publishing and hosted multi-user operation are outside the current prototype.

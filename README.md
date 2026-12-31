<div align="center">

<img src="docs/buniyaad.svg" width="100%" alt="Buniyaad. From the first idea to the last payment. Two simulated shifts sold 28 plates at ₹60 each.">

# Buniyaad · बुनियाद

**A business workspace for founders who are still their entire team.**

![Track](https://img.shields.io/badge/GHCI_27-Founder%27s_Edge-115e59?style=for-the-badge)
![Languages](https://img.shields.io/badge/Intake-Hindi_%2B_English-1e3a5f?style=for-the-badge)
![Status](https://img.shields.io/badge/Status-Local_prototype-b45309?style=for-the-badge)

[Start here](START-HERE.md)　·　[Shift replay](#watch-two-mornings)　·　[Architecture](docs/Architecture.md)　·　[Evidence](docs/Field-notes.md)　·　[Four-minute demo](docs/Demo.md)

</div>

## Could you run a lunch business while cooking lunch?

Sunita knows how to cook. She has a kitchen in Gwalior, four hours a day and one question. **Would students collect a home-cooked lunch for ₹60?**

Buniyaad helps her turn that question into an offer she can test. A researcher suggests a first buyer. A planner proposes a small experiment. Sunita reviews the wording, supplies the numbers and opens a workspace. When a student orders three plates and pays just ₹30, she can see exactly who still owes ₹150.

Sunita is fictional. The order, inventory and ledger paths run against a real local database.

## Two ways in

| I have an idea | I already sell |
|---|---|
| Describe a skill or an opportunity by voice or text. | Describe the current offer and a bottleneck. |
| Ask the live assistant for a buyer hypothesis, offer and test. | Ask for a retention experiment, then bring over current numbers. |
| Review price, cost, available cash, equipment and time. | Enter available stock, remaining setup costs and daily capacity. |
| Create the first plan and launch kit. | Open orders and cash without inventing historical sales. |

Start from **Office → Menu → My businesses**. Use **Guided interview** for one question at a time. Hindi and English are available for intake. Some operations and technical views remain English.

~~~mermaid
flowchart LR
    I([Idea]) --> A[Research and offer]
    X([Running shop]) --> B[Current numbers]
    A --> V{Founder review}
    B --> V
    V --> C[Business compiler]
    C --> K[Kit and pricing]
    V --> S[Opening stock]
    S --> O[Customer pickup]
    O --> L[Sales and receipts]
    L --> T[Compare with plan]
    T --> W[Try a smaller batch]
    W --> V
    classDef founder fill:#ffdb89,color:#152738,stroke:#cc9238
    classDef shop fill:#baf1db,color:#112f34,stroke:#228576
    class I,X,V founder
    class S,O,L,T,W shop
~~~

## Watch two mornings

[![Interactive replay showing Day 2, ₹840 delivered sales, ₹990 collected and zero unpaid](docs/replay-preview.png)](frontend/public/shift-replay.html)

**Try the replay** After cloning, open [shift-replay.html](frontend/public/shift-replay.html) in a browser or choose **Watch a sample business** in the app. GitHub displays the HTML source. The viewer runs locally with no credentials. Press **Play**, drag the timeline, or jump between the two closing balances. Select a role to inspect its saved output.

| Synthetic shift | Delivered | Received | Due at close | Units |
|---|---:|---:|---:|---:|
| Dec 30 | ₹840 | ₹690 | ₹150 | 14 |
| Dec 31 | ₹840 | ₹990 | ₹0 | 14 |

The second morning collected ₹300 more with identical sales. The first ended ₹150 short and the next recovered that balance. A founder who counts receipts as sales would misunderstand demand.

The replay exercised 16 orders, 14 handovers, two cancellations and a repeated submission for every order. Four role-specific calls used **7,801 reported tokens** on one free model. The five simulated hours took **153.8 seconds** on Dec 31, 2026. [Inspect all 54 events](docs/replay.json) or [read the handoffs and limitations](docs/Field-notes.md).

## What makes the plan useful tomorrow?

- **A smaller budget.** Change savings from ₹40,000 to ₹25,000. With ₹18,000 of setup expenses, cash left falls to ₹7,000. The compiler reuses nine of 13 results. The price board stays intact.
- **An unpaid order.** Checkout reserves units. Handover books the sale. Payment updates the balance. Confirming a later collection does not create another sale.
- **A private note.** The writer can receive the shared goal and Marketing’s context. The replay checks that a Finance-only entry stays outside that input.
- **A weak demand signal.** Fourteen daily sales against a target of thirty suggest a smaller preorder experiment. Two synthetic days cannot establish real demand. The longer sales checks require at least five observed days.

## Inside the workspace

| Layer | Implementation | Where to look |
|---|---|---|
| Founder experience | React 19, TypeScript, Tailwind, TanStack Query, Zustand | [Intake](frontend/src/features/intake/Launch.tsx) · [Orders](frontend/src/features/studio/Orders.tsx) |
| 3D office | Three.js, React Three Fiber, Electron | [Office](frontend/src/features/office) · [Desktop](desktop/main.cjs) |
| Model roles | Python, OpenAI-compatible loopback gateway, FreeLLMAPI, local faster-whisper | [Coach](backend/ff/launch.py) · [Runtime](backend/ff/runtime) |
| API and calculations | FastAPI, Pydantic, integer paise, dependency graph | [API](backend/ff/api/app.py) · [Finance](backend/ff/nodes/finance.py) |
| Persistence | SQLAlchemy, SQLite, versioned snapshots, department streams | [Schema](backend/ff/db.py) · [Office memory](backend/ff/runtime/factory.py) |
| Evidence | pytest, Vitest, Playwright, seeded synthetic transactions | [Generator](scripts/replay_business.py) · [Rehearsal](scripts/rehearse_forge.py) |

[View the Mermaid database map, sequence diagrams, order lifecycle and API guide →](docs/Architecture.md)

## Run on Windows

Use Python 3.13, Node.js 24 and npm. From the repository root in PowerShell, run the following for a new installation.

~~~powershell
py -3.13 -m venv backend\.venv
.\Start-Buniyaad.cmd
~~~

For the browser build, live gateway, optional voice model, test dependencies and isolated rehearsal, follow the [setup guide](START-HERE.md). No cloud credential is required for the saved replay. The default compiler copy is scripted. Live coaching is an explicit opt-in.

<details>
<summary><b>Reproduce the synthetic shifts</b></summary>

After development setup, run the local data generator with seed 27. Add --live only with an authorized FreeLLMAPI configuration.

~~~powershell
backend\.venv\Scripts\python.exe scripts/replay_business.py --seed 27 --out local-check.json
backend\.venv\Scripts\python.exe scripts/rehearse_forge.py --check --offline
~~~

The generator uses a disposable SQLite database. A different seed changes quantities. The saved viewer and its commentary are specific to seed 27.

</details>

<details>
<summary><b>What still needs a pilot?</b></summary>

Customer links work on the host computer. The founder confirms transfers and fulfilment. The simulated feed sends nothing externally. Business setup creates a local workspace with one initial offer. Legal registration, historical imports, bank feeds, live social publishing and large-scale hosting are outside the tested prototype. The next field study should measure time to first offer, end-of-day reconciliation time, unpaid balances and repeat pickup rates with consenting founders.

</details>

---

**GHCI 27 · Founder’s Edge**　 [Idea submission](docs/Founder-Edge-Pitch.md) · [Test record](VERIFICATION.md) · [Demo plan](docs/Demo.md)

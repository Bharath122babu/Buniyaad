# Two mornings at Sunita Tiffins

**Field notes · Buniyaad · Founder’s Edge**

[Raw replay report](replay.json) · [Open the viewer locally](../frontend/public/shift-replay.html) · [Generator](../scripts/replay_business.py) · [Architecture](Architecture.md)

## The question

Sunita thinks she can sell 30 vegetarian lunches a day. She has four working hours, each plate takes six minutes, and she charges ₹60. She can prepare 30 plates in three hours. Will customers buy them? And if an order is part-paid, can she tell the difference between sales and cash in hand?

This is a reproducible software exercise with synthetic buyers. It cannot measure real demand. A founder should validate the offer with customers before purchasing extra equipment.

## Run card

| Measure | Recorded value |
|---|---|
| Executed | 31 Dec 2026 at 10:14:51 UTC, 15:44:51 IST |
| Scenario clock | 30 and 31 Dec 2026, 09:00–11:30 IST each day |
| Execution time | 153.8 seconds measured by a monotonic clock |
| Synthetic generator | Python seed 27, two shifts, 54 timeline events |
| Inference | FreeLLMAPI on loopback → Kilo → kilo:nvidia/nemotron-3.5-lightning:free |
| Completed outputs | Four roles, one model, 786 input and 7,015 output tokens, 7,801 total |
| External effects | No real buyers, payments, messages or social posts |

The dates inside the event list are scenario timestamps. The test overrides the business date in a disposable database and assigns virtual minutes to events. It executes the real API with FastAPI TestClient. The SQLite record timestamps and the model usage clock remain on actual run time.

## The working handoff

~~~mermaid
sequenceDiagram
    actor S as Synthetic founder
    participant R as Market researcher
    participant L as Launch planner
    participant M as Office memory
    participant W as Content writer
    participant B as Order service
    participant A as Operations analyst
    S->>M: Shared pickup idea and separate Finance note
    S->>R: Home cooked lunch for students in Gwalior
    R->>L: Buyer hypothesis and demand question
    L->>M: Offer and proposed experiment in Marketing
    M->>W: Shared and Marketing context only
    W->>M: Draft saved in Marketing
    S->>B: Approve fictional inputs and open stock
    loop Two simulated mornings
        B->>B: Reserve, collect, deliver or cancel
    end
    B->>A: Two aggregate summaries
    A-->>S: Try one student group and count claims
~~~

The replay harness moves messages between calls. It uses the actual department memory reader and inspects its return value before constructing the writer’s prompt. The writer sees the shared idea and Marketing’s note. The Finance note with ₹40,000 is absent. The founder persona and customer actions are scripted. The launch coach in the app uses the first two roles, while this run adds two more.

| Role | Input → output tokens | Work product |
|---|---:|---|
| Market researcher | 100 → 1,169 | Suggested a cost-conscious undergraduate as a possible first buyer and asked how pickup compares with hostel food. This is a hypothesis. |
| Launch planner | 173 → 2,674 | Suggested a lunch plate, a campus demand experiment and a weekly menu vote. Its suggested cutoff and pickup time need founder confirmation. |
| Content writer | 216 → 1,333 | Produced the simulated feed entry below. The run checked the price and city before storing the text. |
| Operations analyst | 297 → 1,839 | Found a 16-unit daily gap and proposed testing pickup interest with one student group. |

> Sunita Tiffins lunch ₹60 Gwalior pickup only.

The full role outputs are under agent_outputs in the JSON. These are task results, not a reconstructed chat transcript. Output usage comes from the provider’s completion counters and can exceed visible words. The local usage meter has a configured ceiling of 250 million tokens. That ceiling is a spending guard, not evidence of usage or provider credit. The recorded run supports 7,801 tokens. The ledger also contains earlier tests and incomplete requests, excluded here.

## 30 December · the unpaid lunch

At 09:00 the founder confirms 30 units. At 09:10 Buyer 1 requests three plates. The order is submitted twice with the same request key. Only three plates leave available stock. At 09:15 the seller records ₹30 by UPI. At 09:20 the seller confirms handover. The ledger now contains ₹180 in sales and ₹150 remains collectible. One later customer cancels. Reserved inventory returns to the available count.

## 31 December · the balance comes back

The morning begins with a restock of 14 units and receipt of the outstanding ₹150. That collection does not create a second sale. The simulated inventory counts available units, with no spoilage model. For perishable meals the available units should be interpreted as production slots. The test does not establish that yesterday’s food can be resold.

| At 11:30 IST | Dec 30 | Dec 31 | Both shifts |
|---|---:|---:|---:|
| Orders accepted / cancelled | 8 / 1 | 8 / 1 | 16 / 2 |
| Handovers | 7 | 7 | 14 |
| Plates delivered | 14 | 14 | 28 |
| Delivered sales | ₹840 | ₹840 | ₹1,680 |
| Receipts | ₹690 | ₹990 | ₹1,680 |
| Unpaid at close | ₹150 | ₹0 | ₹0 final |
| Direct cost at ₹23 each | ₹322 | ₹322 | ₹644 |
| Contribution before overhead | ₹518 | ₹518 | ₹1,036 |
| Separate market trip | ₹35 | ₹35 | ₹70 |

**Why the second morning collected ₹300 more.** Day one was ₹150 below its sales. Day two was ₹150 above its sales after the old balance came in. The two shifts had identical delivered sales. The cost estimates do not establish net profit.

## When the prototype pushed back

An earlier writer call failed through the gateway. An earlier 6,068-token run returned a visibly incomplete planner draft. The final pipeline rejects answers that reach its 3,000-token output cap. The synthetic harness permits one retry per role. The final report counts the four returned outputs only. The first two shifts are insufficient to trigger the default five-day sales checks.

The growth experiment is to ask one student group for preorders before cooking. Track confirmed pickups, repeat demand and unsold capacity. Compare with another group at the same price. The test data alone does not justify expanding production.

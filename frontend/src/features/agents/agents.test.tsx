import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { sendLink, type AgentStatus, type AgentTool, type Approval, type Goal, type GoalEvent } from "../../lib/api/agents";
import { installFetch, Status, type Routes } from "../../test/fetchMock";
import { renderAt } from "../../test/render";
import { EXAMPLE_GOALS, isShown, summarizeEvent } from "./AgentScreens";
import { INITIAL_EVENTS, MAX_EVENTS, POLL_MS, SLOW_POLL_MS, appendEvents, pollDelay } from "./useGoalEvents";

const goal = (over: Partial<Goal> = {}): Goal => ({
  goal_id: "g1",
  business_id: "b_1",
  text: "Should I rent a stall at the weekly market?",
  status: "running",
  route: { agent: "planner" },
  plan: {
    steps: [
      {
        step_id: "s1",
        agent: "analyst",
        instruction: "Compare the stall with the current plan",
        depends_on: [],
        success: [],
        status: "done",
        attempts: 2,
        result: null,
        verification: { passed: false, checks: [{ name: "numbers_from_tools", passed: true, detail: "every number came from a tool" }, { name: "no_promises", passed: false, detail: "said 'guaranteed'" }] },
      },
    ],
  },
  answer: null,
  approvals: [],
  usage: { tokens_in: 1200, tokens_out: 340, tool_calls: 3, model_calls: 4 },
  error: null,
  created_at: "2026-12-29T09:00:00Z",
  finished_at: null,
  ...over,
});

const ev = (seq: number, kind: GoalEvent["kind"], data: Record<string, unknown> = {}): GoalEvent => ({
  seq,
  at: "2026-12-29T09:00:0" + (seq % 10) + "Z",
  kind,
  step_id: "s1",
  agent: "analyst",
  data,
});

const approval = (over: Partial<Approval>): Approval => ({
  approval_id: "a1",
  goal_id: "g1",
  step_id: "s1",
  kind: "send_message",
  title: "Reorder from Ramesh Traders",
  detail: { to: "Ramesh Traders (WhatsApp)", text: "Namaste, please send 10 kg rice by Friday." },
  status: "pending",
  created_at: "2026-12-29T09:00:00Z",
  ...over,
});

const status: AgentStatus = {
  provider: { kind: "scripted", models: { small: null, cheap: "scripted-cheap", strong: "scripted-strong" }, tool_mode: "native", allowed_hosts: ["127.0.0.1", "localhost"] },
  features: { web_search: false, workspace: false },
  budget: { daily_limit: 300000, used_today: 75000 },
  mcp: { http_path: "/mcp", stdio_command: "python -m ff.agentsys.mcp" },
};

const tool = (name: string, group: string, tier: AgentTool["tier"], description = name): AgentTool => ({
  name, group, tier, description, agents: ["analyst"], input_schema: {}, enabled: true,
});

let net: ReturnType<typeof installFetch>;
afterEach(() => vi.unstubAllGlobals());

function base(extra: Routes = []): Routes {
  return [
    ...extra,
    ["GET /v1/config", { offline_ai: true, speech: "FakeSpeech", env: "test", facts_version: "x", schemes_version: "y", demo_facts: true }],
    ["GET /v1/agents/approvals", []],
    ["GET /v1/agents/goals", []],
  ];
}

describe("Ask", () => {
  beforeEach(() => {
    net = installFetch(
      base([
        ["GET /v1/agents/goals", [{ goal_id: "g0", text: "How did this week go?", status: "done", created_at: "2026-12-28T10:00:00Z", answer_preview: "Sales were 12% above plan." }]],
        ["POST /v1/agents/goals", { goal_id: "g1", status: "queued" }],
        ["GET /v1/agents/goals/g1", goal({ status: "queued", plan: null })],
        [/GET \/v1\/agents\/goals\/g1\/events\.json/, []],
      ]),
    );
  });

  it("lists recent goals and sends a typed goal with the business id", async () => {
    const router = renderAt("/agents");
    expect(await screen.findByText("Sales were 12% above plan.")).toBeTruthy();
    expect(net.to("GET /v1/agents/goals")[0]!.url).toBe("/v1/agents/goals?business_id=b_1");
    expect(net.to("GET /v1/agents/goals")[0]!.headers.Authorization).toBe("Bearer t");
    const ask = screen.getByRole("button", { name: /^✦?\s*Ask$/ });
    expect((ask as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("What should be done?"), { target: { value: "  Price my new sweets  " } });
    fireEvent.click(ask);
    await waitFor(() => expect(router.state.location.pathname).toBe("/agents/goals/g1"));
    expect(net.to("POST /v1/agents/goals")[0]!.body).toEqual({ business_id: "b_1", text: "Price my new sweets" });
  });

  it("sends an example goal in one tap", async () => {
    renderAt("/agents");
    fireEvent.click(await screen.findByRole("button", { name: EXAMPLE_GOALS[1] }));
    await waitFor(() => expect(net.to("POST /v1/agents/goals")).toHaveLength(1));
    expect(net.to("POST /v1/agents/goals")[0]!.body).toEqual({ business_id: "b_1", text: "Aaj 25 thali biki, 300 ka gas bhara" });
  });

  it("shows the screen in Hindi with the Ask tab", async () => {
    renderAt("/agents", "hi");
    expect(await screen.findByRole("heading", { name: "पूछें" })).toBeTruthy();
    expect(screen.getByRole("link", { name: /पूछें/ })).toBeTruthy();
    expect(screen.getByRole("link", { name: "मंज़ूरी" })).toBeTruthy();
  });
});

describe("Goal", () => {
  it("shows plan, checks and usage, appends polled events, and stops at goal_finished", async () => {
    let finished = false;
    net = installFetch(
      base([
        ["GET /v1/agents/goals/g1", () => (finished ? goal({ status: "done", answer: { text: "Yes: the stall pays back in 3 weeks." }, finished_at: "2026-12-29T09:01:00Z" }) : goal())],
        [
          /GET \/v1\/agents\/goals\/g1\/events\.json/,
          (c: { url: string }) => {
            const after = Number(new URL(c.url, "http://x").searchParams.get("after"));
            if (after === 0) return [ev(1, "goal_started"), ev(2, "tool_finished", { tool: "ledger.summary", status: "ok" })];
            finished = true;
            return [ev(3, "answer"), ev(4, "goal_finished", { status: "done" })];
          },
        ],
        ["POST /v1/agents/goals/g1/cancel", { status: "cancelled" }],
      ]),
    );
    renderAt("/agents/goals/g1");
    expect(await screen.findByText("Compare the stall with the current plan")).toBeTruthy();
    expect(screen.getByText("Attempts: 2")).toBeTruthy();
    expect(screen.getByText("every number came from a tool", { exact: false })).toBeTruthy();
    expect(screen.getByText("said 'guaranteed'", { exact: false })).toBeTruthy();
    expect(screen.getByText("1,200")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Cancel this goal/ })).toBeTruthy();

    const timeline = await screen.findByRole("list", { name: "What happened" });
    expect(await within(timeline).findByText("ledger.summary · ok")).toBeTruthy();
    // The second poll asks only for what came after the last seq, then the stream is over.
    expect(await screen.findByText("Goal finished", {}, { timeout: 3000 })).toBeTruthy();
    const polls = net.calls.filter((c) => c.path.endsWith("/events.json"));
    expect(polls.map((c) => c.url)).toEqual(["/v1/agents/goals/g1/events.json?after=0", "/v1/agents/goals/g1/events.json?after=2"]);
    expect(within(screen.getByRole("list", { name: "What happened" })).getAllByRole("listitem")).toHaveLength(4);
    expect(await screen.findByText("Yes: the stall pays back in 3 weeks.")).toBeTruthy();
    // Done: no cancel, and no more polling.
    expect(screen.queryByRole("button", { name: /Cancel this goal/ })).toBeNull();
    await new Promise((r) => setTimeout(r, 1300));
    expect(net.calls.filter((c) => c.path.endsWith("/events.json"))).toHaveLength(2);
  });

  it("cancels a running goal", async () => {
    net = installFetch(
      base([
        ["GET /v1/agents/goals/g1", goal()],
        [/GET \/v1\/agents\/goals\/g1\/events\.json/, []],
        ["POST /v1/agents/goals/g1/cancel", { status: "cancelled" }],
      ]),
    );
    renderAt("/agents/goals/g1");
    fireEvent.click(await screen.findByRole("button", { name: /Cancel this goal/ }));
    await waitFor(() => expect(net.to("POST /v1/agents/goals/g1/cancel")).toHaveLength(1));
  });

  it("shows no cancel button for a finished goal and stops after one empty poll", async () => {
    net = installFetch(
      base([
        ["GET /v1/agents/goals/g1", goal({ status: "failed", error: "budget_stop" })],
        [/GET \/v1\/agents\/goals\/g1\/events\.json/, []],
      ]),
    );
    renderAt("/agents/goals/g1");
    expect(await screen.findByText("Error: budget_stop")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Cancel this goal/ })).toBeNull();
    await new Promise((r) => setTimeout(r, 1300));
    expect(net.calls.filter((c) => c.path.endsWith("/events.json")).length).toBeLessThanOrEqual(2);
    expect(await screen.findByText("Finished")).toBeTruthy();
  });

  it("shows this goal's approvals inline and decides them there", async () => {
    let pending = [approval({}), approval({ approval_id: "a2", goal_id: "other", title: "Another goal's item" })];
    net = installFetch([
      ["GET /v1/agents/approvals", () => pending],
      ["POST /v1/agents/approvals/a1/decision", () => ((pending = pending.slice(1)), { status: "approved" })],
      ["GET /v1/agents/goals/g1", goal({ status: "waiting", approvals: ["a1"] })],
      [/GET \/v1\/agents\/goals\/g1\/events\.json/, []],
    ]);
    renderAt("/agents/goals/g1");
    expect(await screen.findByText("Namaste, please send 10 kg rice by Friday.")).toBeTruthy();
    expect(screen.queryByText("Another goal's item")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Approve/ }));
    await waitFor(() => expect(net.to("POST /v1/agents/approvals/a1/decision")[0]?.body).toEqual({ decision: "approve" }));
    await waitFor(() => expect(screen.queryByText("Namaste, please send 10 kg rice by Friday.")).toBeNull());
  });
});

describe("Approvals", () => {
  it("shows each item exactly and sends the right decision for each kind", async () => {
    let pending: Approval[] = [
      approval({}),
      approval({ approval_id: "a2", kind: "apply_patch", title: "Raise thali price", detail: { readback: "Thali price ₹60 → ₹65. Is that right?", patch_id: "p7" } }),
      approval({ approval_id: "a3", kind: "handoff", title: "Register on Udyam", detail: { steps: ["Open udyamregistration.gov.in", "Enter your Aadhaar yourself"] } }),
      approval({ approval_id: "a4", kind: "question", title: "Which market day?", detail: { question: "Is the weekly market on Sunday or Monday?" } }),
      approval({ approval_id: "a5", kind: "run_command", title: "Run tests", detail: { command: "npm test", cwd: "frontend" } }),
    ];
    net = installFetch([
      ["GET /v1/agents/approvals", () => pending],
      [/POST \/v1\/agents\/approvals\/a\d\/decision/, (c: { path: string }) => {
        const id = c.path.split("/")[4];
        pending = pending.filter((a) => a.approval_id !== id);
        return { status: "decided" };
      }],
    ]);
    renderAt("/agents/approvals");
    const card = (title: string) => screen.getByRole("article", { name: title });

    // send_message: recipient and the draft, word for word.
    expect(await screen.findByText("Ramesh Traders (WhatsApp)")).toBeTruthy();
    expect(within(card("Reorder from Ramesh Traders")).getByText("Namaste, please send 10 kg rice by Friday.")).toBeTruthy();
    // apply_patch readback, and the rest of the detail too.
    expect(within(card("Raise thali price")).getByText("Thali price ₹60 → ₹65. Is that right?")).toBeTruthy();
    expect(within(card("Raise thali price")).getByText("p7")).toBeTruthy();
    // run_command
    expect(within(card("Run tests")).getByText("npm test")).toBeTruthy();
    // handoff steps in order
    const steps = within(card("Register on Udyam")).getAllByRole("listitem").map((li) => li.textContent);
    expect(steps).toEqual(["Open udyamregistration.gov.in", "Enter your Aadhaar yourself"]);

    fireEvent.click(within(card("Raise thali price")).getByRole("button", { name: /Reject/ }));
    await waitFor(() => expect(net.to("POST /v1/agents/approvals/a2/decision")[0]?.body).toEqual({ decision: "reject" }));
    await waitFor(() => expect(screen.queryByRole("article", { name: "Raise thali price" })).toBeNull());

    fireEvent.click(within(card("Register on Udyam")).getByRole("button", { name: /I've done it/ }));
    await waitFor(() => expect(net.to("POST /v1/agents/approvals/a3/decision")[0]?.body).toEqual({ decision: "done" }));

    const q = card("Which market day?");
    const send = within(q).getByRole("button", { name: "Send answer" }) as HTMLButtonElement;
    expect(send.disabled).toBe(true);
    fireEvent.change(within(q).getByLabelText("Your answer"), { target: { value: "Sunday" } });
    fireEvent.click(send);
    await waitFor(() => expect(net.to("POST /v1/agents/approvals/a4/decision")[0]?.body).toEqual({ decision: "approve", answer: "Sunday" }));

    fireEvent.click(within(card("Reorder from Ramesh Traders")).getByRole("button", { name: /Approve message/ }));
    await waitFor(() => expect(net.to("POST /v1/agents/approvals/a1/decision")[0]?.body).toEqual({ decision: "approve" }));
    fireEvent.click(within(card("Run tests")).getByRole("button", { name: /Run command/ }));
    await waitFor(() => expect(net.to("POST /v1/agents/approvals/a5/decision")[0]?.body).toEqual({ decision: "approve" }));
    // Each decision refreshed the list; now nothing is left.
    expect(await screen.findByText("Nothing is waiting for you.")).toBeTruthy();
    expect(net.to("GET /v1/agents/approvals").length).toBeGreaterThanOrEqual(6);
    expect(net.to("GET /v1/agents/approvals")[0]!.url).toBe("/v1/agents/approvals?status=pending");
  });
});

describe("Approvals as the backend sends them", () => {
  it("shows a text detail word for word, the recipient from the payload, and the extra kind", async () => {
    net = installFetch([
      ["GET /v1/agents/approvals", [
        approval({ detail: "Namaste Ramesh ji,\nplease send 10 kg rice by Friday.", payload: { to: "+91 98xxxxxx10", channel: "whatsapp" } }),
        approval({ approval_id: "a9", goal_id: null, kind: "confirm_entry", title: "Save today's sales", detail: "25 thali sold, ₹300 spent on gas. Save it?", payload: {} }),
      ]],
      ["POST /v1/agents/approvals/a9/decision", { status: "approved" }],
    ]);
    renderAt("/agents/approvals");
    const msg = await screen.findByRole("article", { name: "Reorder from Ramesh Traders" });
    expect(within(msg).getByText("+91 98xxxxxx10")).toBeTruthy();
    expect(within(msg).getByText((_, el) => el?.tagName === "P" && el.textContent === "Namaste Ramesh ji,\nplease send 10 kg rice by Friday.")).toBeTruthy();
    const entry = screen.getByRole("article", { name: "Save today's sales" });
    expect(within(entry).getByText("Save a sales entry")).toBeTruthy();
    // An MCP approval has no goal, so there is no goal link to a page that does not exist.
    expect(within(entry).queryByRole("link")).toBeNull();
    fireEvent.click(within(entry).getByRole("button", { name: /Save entry/ }));
    await waitFor(() => expect(net.to("POST /v1/agents/approvals/a9/decision")[0]?.body).toEqual({ decision: "approve" }));
  });
});

describe("System", () => {
  it("shows provider, budget, agents, tools by tier and MCP, hiding what the server reports off", async () => {
    net = installFetch([
      ["GET /v1/agents/status", status],
      ["GET /v1/agents/profiles", [
        { name: "analyst", purpose: "Works out numbers with tools", tier: "cheap", tools: ["ledger.summary"], max_tool_calls: 8, token_budget: 20000, enabled: true },
        { name: "coder", purpose: "Edits code in the workspace", tier: "strong", tools: ["workspace.read", "terminal.run"], max_tool_calls: 20, token_budget: 60000, enabled: false },
        { name: "Researcher", purpose: "Finds public information on the web", tier: "cheap", tools: ["web.search", "web.fetch"], max_tool_calls: 6, token_budget: 20000, enabled: false },
      ]],
      ["GET /v1/agents/tools", [
        tool("ledger.summary", "ledger", "T0", "Totals of recent sales"),
        tool("plan.propose_patch", "plan", "T1", "Propose a change to the plan"),
        tool("message.send", "message", "T2", "Send a message after approval"),
        { ...tool("workspace.read", "workspace", "T0"), enabled: false },
        { ...tool("terminal.run", "terminal", "T2"), enabled: false },
        { ...tool("web.search", "web", "T2"), enabled: false },
        // web.fetch has no feature flag: it stays on, and shown, with web search off.
        tool("web.fetch", "web", "T2", "Read one public page after approval"),
      ]],
    ]);
    renderAt("/agents/system");
    expect(await screen.findByText("scripted")).toBeTruthy();
    expect(screen.getByText("scripted-strong")).toBeTruthy();
    // No model set for a tier: the provider's server picks, and the screen says so instead of a blank.
    expect(screen.getByText("server default")).toBeTruthy();
    expect(screen.getByText("127.0.0.1, localhost")).toBeTruthy();
    expect(screen.getByRole("progressbar", { name: "Today's token budget" }).getAttribute("aria-valuenow")).toBe("25");
    expect(screen.getByText("75,000 of 3,00,000 used")).toBeTruthy();
    expect(await screen.findByText("Totals of recent sales")).toBeTruthy();
    expect(screen.getByText("T2 · seen by others or leave this device; run only after you approve")).toBeTruthy();
    expect(screen.getByText("Send a message after approval")).toBeTruthy();
    expect(screen.queryByText("workspace.read")).toBeNull();
    expect(screen.queryByText("terminal.run")).toBeNull();
    expect(screen.queryByText("web.search")).toBeNull();
    expect(screen.getByText("web.fetch")).toBeTruthy();
    expect(screen.queryByText("coder")).toBeNull();
    expect(screen.queryByText("Researcher")).toBeNull();
    expect(screen.getByText("analyst")).toBeTruthy();
    expect(screen.getByText("POST /mcp")).toBeTruthy();
    expect(screen.getByText("python -m ff.agentsys.mcp")).toBeTruthy();
  });
});

describe("agent helpers", () => {
  it("appends only new events, in order, capped at the last 300", () => {
    let s = appendEvents(INITIAL_EVENTS, [ev(2, "routed"), ev(1, "goal_started")]);
    expect(s.events.map((e) => e.seq)).toEqual([1, 2]);
    const same = appendEvents(s, [ev(2, "routed")]);
    expect(same).toBe(s);
    const kept = s.events[0];
    s = appendEvents(s, Array.from({ length: MAX_EVENTS + 5 }, (_, i) => ev(i + 3, "model_called")));
    expect(s.events).toHaveLength(MAX_EVENTS);
    expect(s.total).toBe(MAX_EVENTS + 7);
    expect(s.events.at(-1)!.seq).toBe(MAX_EVENTS + 7);
    expect(s.events).not.toContain(kept);
    expect(s.finished).toBe(false);
    expect(appendEvents(s, [ev(9999, "goal_finished")]).finished).toBe(true);
  });

  it("summarises event data, shows only what is enabled, and picks the poll interval", () => {
    expect(summarizeEvent({ tool: "ledger.summary", passed: false, reason: "no data" })).toBe("ledger.summary · ✕ · no data");
    expect(summarizeEvent({ n: 1 })).toBe('{"n":1}');
    expect(summarizeEvent({})).toBe("");
    expect(summarizeEvent({ text: "x".repeat(300) })).toHaveLength(200);
    expect(isShown(tool("web.fetch", "web", "T2"))).toBe(true);
    expect(isShown({ ...tool("web.search", "web", "T2"), enabled: false })).toBe(false);
    expect(pollDelay(false, false)).toBe(POLL_MS);
    expect(pollDelay(true, false)).toBe(SLOW_POLL_MS);
    expect(pollDelay(false, true)).toBe(SLOW_POLL_MS);
  });

  it("offers only a wa.me or mailto link from an approved message's result", () => {
    const r = (result: unknown) => ({ result: result as Approval["result"] });
    expect(sendLink(r({ ok: true, result: { link: "https://wa.me/919876543210?text=hi" } }))).toBe("https://wa.me/919876543210?text=hi");
    expect(sendLink(r({ ok: true, result: { link: "mailto:a@b.in?subject=x" } }))).toBe("mailto:a@b.in?subject=x");
    expect(sendLink(r({ ok: true, result: { link: "https://evil.example/wa.me/" } }))).toBeNull();
    expect(sendLink(r({ ok: true, result: { link: "javascript:alert(1)" } }))).toBeNull();
    expect(sendLink(r({ ok: false, error: "x", result: { link: "https://wa.me/1" } }))).toBeNull();
    expect(sendLink(r(null))).toBeNull();
    expect(sendLink(r(undefined))).toBeNull();
  });
});

// ---- pass 2 fixes ------------------------------------------------------------------------------

const KIND_BUTTONS: [Approval["kind"], string, string][] = [
  ["send_message", "Approve message", "संदेश मंज़ूर करें"],
  ["apply_patch", "Apply change", "बदलाव लागू करें"],
  ["run_command", "Run command", "कमांड चलाएँ"],
  ["handoff", "I've done it", "हो गया"],
  ["confirm_entry", "Save entry", "हिसाब सेव करें"],
  ["web_request", "Allow", "इजाज़त दें"],
];

describe("every approval kind has its own label and main button", () => {
  it.each(["en", "hi"] as const)("in %s", async (lang) => {
    net = installFetch([
      ["GET /v1/agents/approvals", (c: { url: string }) =>
        c.url.includes("status=pending")
          ? [
              ...KIND_BUTTONS.map(([kind], i) => approval({ approval_id: `a${i}`, kind, title: `Item ${kind}`, detail: `Detail of ${kind}` })),
              approval({ approval_id: "aq", kind: "question", title: "Item question", detail: "Which day?" }),
            ]
          : []],
    ]);
    renderAt("/agents/approvals", lang);
    for (const [kind, en, hi] of KIND_BUTTONS) {
      const card = await screen.findByRole("article", { name: `Item ${kind}` });
      // The kind is named in words, never as its raw name.
      expect(within(card).queryByText(kind)).toBeNull();
      expect(within(card).getByRole("button", { name: new RegExp(`^✔?\\s*${lang === "en" ? en : hi}$`) })).toBeTruthy();
    }
    const q = screen.getByRole("article", { name: "Item question" });
    expect(within(q).getByRole("button", { name: lang === "en" ? "Send answer" : "जवाब भेजें" })).toBeTruthy();
  });

  it("shows a web request as what will be looked up, and Allow approves it", async () => {
    net = installFetch([
      ["GET /v1/agents/approvals", (c: { url: string }) =>
        c.url.includes("status=pending")
          ? [approval({ approval_id: "w1", kind: "web_request", title: "Open msme.gov.in to read it?", detail: "Page: https://msme.gov.in/schemes\nLooking for: Udyam fee", payload: { url: "https://msme.gov.in/schemes" } })]
          : []],
      ["POST /v1/agents/approvals/w1/decision", { status: "approved" }],
    ]);
    renderAt("/agents/approvals");
    const card = await screen.findByRole("article", { name: "Open msme.gov.in to read it?" });
    expect(within(card).getByText("Look something up on the web")).toBeTruthy();
    expect(within(card).getByText("What will be looked up")).toBeTruthy();
    expect(within(card).queryByText("Message")).toBeNull();
    fireEvent.click(within(card).getByRole("button", { name: /Allow/ }));
    await waitFor(() => expect(net.to("POST /v1/agents/approvals/w1/decision")[0]?.body).toEqual({ decision: "approve" }));
  });
});

const WA = "https://wa.me/919876543210?text=Namaste";
const sent = (over: Partial<Approval> = {}) =>
  approval({ status: "approved", decided_at: "2026-12-29T09:01:00Z", result: { ok: true, result: { draft_id: "d1", status: "ready_to_send", channel: "whatsapp", link: WA } }, ...over });

function approvalsRoute(lists: () => { pending: Approval[]; approved: Approval[] }): Routes[number] {
  return ["GET /v1/agents/approvals", (c: { url: string }) => (c.url.includes("status=approved") ? lists().approved : lists().pending)];
}

describe("the link that sends an approved message", () => {
  it("is on the Approvals screen as a real link that opens in a new tab, never an unsafe one", async () => {
    net = installFetch([
      approvalsRoute(() => ({
        pending: [],
        approved: [
          sent(),
          sent({ approval_id: "a2", title: "Odd link", result: { ok: true, result: { link: "https://evil.example/?wa.me" } } }),
          approval({ approval_id: "a3", kind: "apply_patch", title: "Raised a price", status: "approved", result: { ok: true, result: { status: "approved" } } }),
        ],
      })),
    ]);
    renderAt("/agents/approvals");
    const link = await screen.findByRole("link", { name: /Open WhatsApp to send/ });
    expect(link.getAttribute("href")).toBe(WA);
    expect(link.getAttribute("target")).toBe("_blank");
    expect(link.getAttribute("rel")).toBe("noopener noreferrer");
    expect(screen.getByRole("heading", { name: "Ready to send" })).toBeTruthy();
    expect(screen.getAllByRole("link", { name: /Open WhatsApp to send|Open email to send/ })).toHaveLength(1);
    expect(screen.queryByRole("article", { name: "Odd link" })).toBeNull();
    expect(screen.queryByRole("article", { name: "Raised a price" })).toBeNull();
    // A decided card has nothing left to decide.
    const card = screen.getByRole("article", { name: "Reorder from Ramesh Traders" });
    expect(within(card).queryByRole("button")).toBeNull();
    expect(within(card).getByText("Nothing has been sent yet. Open the link to send it from your own phone.")).toBeTruthy();
  });

  it("appears on the goal page right after she approves the message there", async () => {
    let decided = false;
    net = installFetch([
      approvalsRoute(() => ({
        pending: decided ? [] : [approval({})],
        approved: decided ? [sent({ result: { ok: true, result: { link: "mailto:ramesh@example.in?subject=Reorder" } } }), sent({ approval_id: "a9", goal_id: "other", title: "Another goal's message" })] : [],
      })),
      ["POST /v1/agents/approvals/a1/decision", () => ((decided = true), { status: "approved" })],
      ["GET /v1/agents/goals/g1", () => goal({ status: decided ? "done" : "waiting", approvals: ["a1"] })],
      [/GET \/v1\/agents\/goals\/g1\/events\.json/, []],
    ]);
    renderAt("/agents/goals/g1");
    fireEvent.click(await screen.findByRole("button", { name: /Approve message/ }));
    const link = await screen.findByRole("link", { name: /Open email to send/ });
    expect(link.getAttribute("href")).toBe("mailto:ramesh@example.in?subject=Reorder");
    expect(link.getAttribute("rel")).toBe("noopener noreferrer");
    expect(screen.queryByText("Another goal's message")).toBeNull();
  });
});

describe("a cancelled goal", () => {
  it("is shown as cancelled, not as an error", async () => {
    net = installFetch(base([
      ["GET /v1/agents/goals/g1", goal({ status: "cancelled", error: "cancelled by the founder", finished_at: "2026-12-29T09:02:00Z" })],
      [/GET \/v1\/agents\/goals\/g1\/events\.json/, []],
    ]));
    renderAt("/agents/goals/g1");
    expect(await screen.findByText("This goal was cancelled. Nothing more will happen for it.")).toBeTruthy();
    expect(screen.getByText("Cancelled")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText(/cancelled by the founder/)).toBeNull();
    expect(screen.queryByRole("button", { name: /Cancel this goal/ })).toBeNull();
  });

  it("while it stops, says Stopping… with no Cancel button and no error", async () => {
    net = installFetch(base([
      ["GET /v1/agents/goals/g1", goal({ status: "cancelling", error: null })],
      [/GET \/v1\/agents\/goals\/g1\/events\.json/, []],
    ]));
    renderAt("/agents/goals/g1");
    expect(await screen.findByText("Stopping…")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Cancel this goal/ })).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByText("Updating every second")).toBeTruthy();
  });

  it("once a cancel is requested, a running goal reads Stopping… and Cancel does not come back", async () => {
    net = installFetch(base([
      ["GET /v1/agents/goals/g1", goal({ status: "running", cancel_requested: true, error: null })],
      [/GET \/v1\/agents\/goals\/g1\/events\.json/, []],
    ]));
    renderAt("/agents/goals/g1");
    expect(await screen.findByText("Stopping…")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Cancel this goal/ })).toBeNull();
  });
});

describe("how often the goal page asks for events", () => {
  const polls = () => net.calls.filter((c) => c.path.endsWith("/events.json")).length;
  afterEach(() => {
    delete (document as { visibilityState?: unknown }).visibilityState;
  });

  it("every 5 s while the goal waits for her, and at once when it runs again", async () => {
    let decided = false;
    net = installFetch([
      approvalsRoute(() => ({ pending: decided ? [] : [approval({})], approved: [] })),
      ["POST /v1/agents/approvals/a1/decision", () => ((decided = true), { status: "approved" })],
      ["GET /v1/agents/goals/g1", () => goal({ status: decided ? "running" : "waiting", approvals: ["a1"] })],
      [/GET \/v1\/agents\/goals\/g1\/events\.json/, []],
    ]);
    renderAt("/agents/goals/g1");
    expect(await screen.findByText("Checking every few seconds")).toBeTruthy();
    await new Promise((r) => setTimeout(r, 1300));
    expect(polls()).toBe(1);
    fireEvent.click(screen.getByRole("button", { name: /Approve message/ }));
    // Running again: the next poll goes out now, not at the end of the 5 s wait.
    await waitFor(() => expect(polls()).toBe(2), { timeout: 800 });
    expect(screen.getByText("Updating every second")).toBeTruthy();
  });

  it("every 5 s while the tab is hidden, and at once when it is shown", async () => {
    let vis: DocumentVisibilityState = "hidden";
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => vis });
    net = installFetch(base([
      ["GET /v1/agents/goals/g1", goal()],
      [/GET \/v1\/agents\/goals\/g1\/events\.json/, []],
    ]));
    renderAt("/agents/goals/g1");
    await waitFor(() => expect(polls()).toBe(1));
    await new Promise((r) => setTimeout(r, 1300));
    expect(polls()).toBe(1);
    vis = "visible";
    act(() => void document.dispatchEvent(new Event("visibilitychange")));
    await waitFor(() => expect(polls()).toBe(2), { timeout: 500 });
    await new Promise((r) => setTimeout(r, 1200));
    expect(polls()).toBe(3);
  });
});

describe("a refused goal or answer shows the server's reason", () => {
  const refusal = (detail: string) => new Status(400, { code: "agents.sensitive_number", status: 400, detail });

  it("in the Ask box", async () => {
    net = installFetch(base([["POST /v1/agents/goals", refusal("Please don't type an Aadhaar, PAN or bank number here.")]]));
    const router = renderAt("/agents");
    fireEvent.change(await screen.findByLabelText("What should be done?"), { target: { value: "my PAN is ABCDE1234F" } });
    fireEvent.click(screen.getByRole("button", { name: /^✦?\s*Ask$/ }));
    expect((await screen.findByRole("alert")).textContent).toContain("Please don't type an Aadhaar, PAN or bank number here.");
    expect(router.state.location.pathname).toBe("/agents");
  });

  it("in the answer to a question", async () => {
    net = installFetch([
      approvalsRoute(() => ({ pending: [approval({ approval_id: "aq", kind: "question", title: "Your details", detail: "Which phone number?" })], approved: [] })),
      ["POST /v1/agents/approvals/aq/decision", refusal("Please don't type an Aadhaar, PAN or bank number here.")],
    ]);
    renderAt("/agents/approvals");
    const card = await screen.findByRole("article", { name: "Your details" });
    fireEvent.change(within(card).getByLabelText("Your answer"), { target: { value: "1234 5678 9012" } });
    fireEvent.click(within(card).getByRole("button", { name: "Send answer" }));
    expect((await within(card).findByRole("alert")).textContent).toContain("Please don't type an Aadhaar, PAN or bank number here.");
    // Her answer stays, so she can change it.
    expect((within(card).getByLabelText("Your answer") as HTMLTextAreaElement).value).toBe("1234 5678 9012");
  });
});

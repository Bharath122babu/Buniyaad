// Every route renders, and every enabled button on it has an accessible name, so no control is a
// mystery to a screen reader (and none is an unlabeled leftover). fetch is mocked with one realistic
// answer per endpoint the screens call.
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { screen, waitFor } from "@testing-library/react";

import { builtBusiness } from "../test/fixtures";
import { installFetch, type Routes } from "../test/fetchMock";
import { renderAt } from "../test/render";

const B = "/v1/businesses/b_1";
const ROUTES: Routes = [
  ["GET /v1/voice", { stt: "whisper", whisper_available: true, languages: ["en", "hi"] }],
  ["GET /v1/config", { offline_ai: true, speech: "FakeSpeech", env: "test", facts_version: "x", schemes_version: "y", demo_facts: true }],
  ["GET /v1/graph", { levels: [["D1"], ["A2"]], nodes: [
    { id: "D1", name: "unit_economics", kind: "derive", is_asset: false, reads: ["/products"], deps: [] },
    { id: "A2", name: "catalog", kind: "asset", is_asset: true, reads: [], deps: ["D1"] },
  ] }],
  [`GET ${B}`, builtBusiness],
  [`GET ${B}/assets`, { assets: [{ kind: "catalog", node: "A2", status: "ready", version: 3, lang: "en", title: null, formats: ["text", "json"], checks_failed: [] }], build_id: "bd_1" }],
  [`GET ${B}/assets/catalog`, { kind: "catalog", lang: "en", status: "ready", whatsapp_text: "Thali — ₹60", checks: [] }],
  [`GET ${B}/next-question`, { path: "/money/savings", text: "How much have you saved?", audio_url: "", missing_fields: ["/money/savings"], progress: 0.5, done: false, version: 3, skippable: true }],
  [`GET ${B}/turns`, { turns: [{ turn_id: "t1", role: "assistant", text: "Hello", lang: "en", patch_id: null, audio_url: null, at: "2026-12-29T09:00:00Z" }] }],
  [`GET ${B}/ledger`, { entries: [{ entry_id: "l1", date: "2026-12-28", units: { thali: 20 }, sales_paise: 120000, expenses_paise: null, via: "keypad", status: "confirmed", confidence: {}, raw_text: null }], today: "2026-12-29" }],
  [`GET ${B}/tests`, { tests: [{ assumption_id: "units_thali", label: "Thali a day", metric: "avg_daily_units", product_id: "thali", planned: 30, observed: 18, status: "red", days_of_data: 7, min_days: 5, window_days: 7, snoozed_until: null, proposal_id: "p9", series: [{ date: "2026-12-28", value: 18 }] }], proposals: [{ patch_id: "p9", assumption_id: "units_thali", ops: [], warnings: [] }], scale: { unlocked: false, needs_green_days: 14, green_days: 0, profit_positive: true, runway_ok: true } }],
  [`GET ${B}/forks`, { forks: [{ fork_id: "f1", template: "raise_price", label: { en: "Raise prices by Rs 5", hi: "दाम बढ़ाएँ" } }] }],
  [`GET ${B}/schemes`, { matches: [{ id: "udyam", name: { en: "Udyam Registration", hi: "उद्यम" }, level: "likely", benefit: { en: "Free registration.", hi: "मुफ़्त" }, documents: { en: ["Aadhaar"], hi: ["आधार"] }, why: [], source_name: "MSME", source_url: "https://udyamregistration.gov.in", verified: false }], hidden: [], data_version: "d", verified: false }],
  [`GET ${B}/events`, { events: [{ seq: 1, type: "patch_approved", payload: {}, at: "2026-12-29T09:00:00Z" }], chain_ok: true, patches: [{ patch_id: "p1", business_id: "b_1", base_version: 2, ops: [], source: "voice", status: "approved", applied_version: 3, warnings: [], rationale: null }] }],
  ["GET /v1/builds/bd_1/nodes", { build_id: "bd_1", nodes: [{ node: "D1", outcome: "ran", inputs_hash: "a".repeat(64), output_hash: "b".repeat(64), ms: 1, tokens_in: 0, tokens_out: 0, detail: null }] }],
  ["GET /v1/metrics/summary", { builds: [{ build_id: "bd_1", version: 3, mode: "full", rebuilt: 13, reused: 0, tokens: 15, tokens_full_rerun_estimate: 15, tokens_saved_pct: 0, ms: 5, facts_reused: 0, failed: 0, blocked: 0 }], offline_ai: true }],
  ["GET /v1/agents/goals", [{ goal_id: "g1", text: "How did this week go?", status: "done", created_at: "2026-12-29T09:00:00Z", answer_preview: "Good week." }]],
  ["GET /v1/agents/goals/g1", { goal_id: "g1", business_id: "b_1", text: "How did this week go?", status: "running", route: null, plan: { steps: [] }, answer: null, approvals: ["a1"], usage: { tokens_in: 1, tokens_out: 1, tool_calls: 0, model_calls: 1 }, error: null, created_at: "2026-12-29T09:00:00Z", finished_at: null }],
  [/GET \/v1\/agents\/goals\/g1\/events\.json/, [{ seq: 1, at: "2026-12-29T09:00:00Z", kind: "goal_started", step_id: null, agent: null, data: {} }]],
  ["GET /v1/agents/approvals", [
    { approval_id: "a1", goal_id: "g1", step_id: "s1", kind: "send_message", title: "Reorder", detail: { to: "Supplier", text: "Please send rice." }, status: "pending", created_at: "2026-12-29T09:00:00Z" },
    { approval_id: "a2", goal_id: "g1", step_id: "s1", kind: "question", title: "Market day", detail: { question: "Which day?" }, status: "pending", created_at: "2026-12-29T09:00:00Z" },
    { approval_id: "a3", goal_id: "g1", step_id: "s1", kind: "handoff", title: "Register", detail: { steps: ["Open the site"] }, status: "pending", created_at: "2026-12-29T09:00:00Z" },
    { approval_id: "a9", goal_id: null, run_id: "r1", step_id: null, kind: "terminal_command", title: "Run tests", detail: "pytest -q", payload: { tool: "terminal.run" }, status: "pending", created_at: "2026-12-29T09:00:00Z" },
  ]],
  ["GET /v1/agents/status", { provider: { kind: "scripted", models: { small: "s", cheap: "c", strong: "x" }, tool_mode: "native", allowed_hosts: ["localhost"] }, features: { web_search: false, workspace: false }, budget: { daily_limit: 100, used_today: 10 }, mcp: { http_path: "/mcp", stdio_command: "python -m ff.agentsys.mcp" } }],
  ["GET /v1/agents/profiles", [{ name: "analyst", purpose: "Numbers", tier: "cheap", tools: ["ledger.summary"], max_tool_calls: 8, token_budget: 1000, enabled: true }]],
  ["GET /v1/agents/tools", [{ name: "ledger.summary", group: "ledger", tier: "T0", description: "Totals", agents: ["analyst"], input_schema: {}, enabled: true }]],
  // v5 (docs/V5_API.md): the Workbench.
  ["GET /v1/runs", [{ run_id: "r1", text: "/code fix the bug in calc.py", status: "working", pod: "code", created_at: "2026-12-29T09:00:00Z", finished_at: null, answer_preview: null }]],
  ["GET /v1/runs/r1", { run_id: "r1", text: "/code fix the bug in calc.py", status: "working", pod: "code", created_at: "2026-12-29T09:00:00Z", finished_at: null,
    route: [{ level: "L0", decision: "slash command /code", detail: { command: "/code" } }],
    tasks: [{ task_id: "t1", parent_id: null, agent: "Code lead", pod: "code", state: "working", brief: "Fix it", result: null, budget: { tokens: 1000, tool_calls: 10 }, spent: { tokens: 10, tool_calls: 1 }, model_tier: "cheap" }],
    answer: null, error: null, approvals: ["a9"] }],
  [/GET \/v1\/runs\/r1\/events/, [{ seq: 1, at: "2026-12-29T09:00:00Z", kind: "routed", task_id: "t1", agent: "Router", cause_seq: null, data: { level: "L0" } }]],
  ["GET /v1/devices", { operator: true, desktop: { available: true, mode: "dry_run", paused: false, screen: { width: 1280, height: 800 }, drive_allowed: false, reason: null },
    browser: { available: true, reason: null, profile: "default", url: "http://127.0.0.1:8765/" }, terminal: { available: true, sessions: [{ id: "t1", name: "main", alive: true, cwd: "." }] },
    editor: { available: false, command: null, reason: "no code" }, workspace: { enabled: true, root_name: "sample" } }],
  ["GET /v1/devices/desktop/screenshot", "png"],
  ["GET /v1/devices/browser/state", { url: "http://127.0.0.1:8765/", title: "Demo", tabs: [{ id: "p1", title: "Demo", url: "http://127.0.0.1:8765/", current: true }], state_text: "[e1] link 'Contact'" }],
  [/GET \/v1\/devices\/terminal\/t1\/output/, { text: "$ ls\n", next: 5 }],
  ["GET /v1/catalog", { pods: [{ id: "code", name: "Code", lead: "Code lead", agents: ["Coder"] }],
    agents: [{ name: "Code lead", pod: "code", role: "lead", description: "Plans", tier: "strong", tools: [], max_steps: 5, token_budget: 100, prompt: "Lead." },
      { name: "Coder", pod: "code", role: "worker", description: "Edits", tier: "cheap", tools: ["fs.edit"], max_steps: 5, token_budget: 100, prompt: "Code." }],
    tools: [{ name: "fs.edit", group: "fs", tier: "T1", description: "Edit", hints: { destructive: true }, input_schema: {}, available: true }] }],
  ["GET /v1/leases", [{ resource: "desktop:0", holder_task: "t1", agent: "Desktop operator", fence: 1, expires_at: "2026-12-29T09:05:00Z" }]],
];

const PATHS = [
  "/welcome",
  "/consent",
  "/home",
  "/talk",
  "/kit/catalog",
  "/change",
  "/hisaab",
  "/checks",
  "/whatif",
  "/schemes",
  "/settings",
  "/offline",
  "/agents",
  "/agents/goals/g1",
  "/agents/approvals",
  "/agents/system",
  "/studio",
  "/studio/b_1",
  "/studio/b_1/history",
  "/studio/eval",
  "/workbench",
  "/workbench/runs/r1",
  "/workbench/screen",
  "/workbench/browser",
  "/workbench/terminal",
  "/workbench/agents",
  "/office",
];

beforeAll(() => {
  // The Workbench shows the desktop screenshot through an object URL; jsdom has none.
  URL.createObjectURL = () => "blob:test/shot";
  URL.revokeObjectURL = () => undefined;
  // React Flow (Studio graph) measures its box; jsdom has no layout.
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
});

describe.each(["en", "hi"] as const)("every route (%s)", (lang) => {
  it.each(PATHS)("%s renders and every enabled button has a name", async (path) => {
    const net = installFetch(ROUTES);
    const router = renderAt(path, lang);
    await waitFor(() => {
      expect(document.querySelector('[aria-busy="true"]')).toBeNull();
      expect(screen.queryByText("Loading…")).toBeNull();
      expect(document.querySelector("main, section")).not.toBeNull();
    });
    // Give the last queries a tick to land.
    await new Promise((r) => setTimeout(r, 20));
    expect(router.state.location.pathname).toBe(path);
    expect(screen.queryByRole("alert")).toBeNull();
    const nameless = screen
      .queryAllByRole("button", { name: (name) => name.trim() === "" })
      .filter((b) => !(b as HTMLButtonElement).disabled);
    expect(nameless.map((b) => b.outerHTML)).toEqual([]);
    // Every call a screen made is to an endpoint that exists (the mock answers 404 otherwise).
    const unknown = net.calls.filter((c) => !ROUTES.some(([m]) => (typeof m === "string" ? m === `${c.method} ${c.path}` : m.test(`${c.method} ${c.url}`))));
    expect(unknown.map((c) => `${c.method} ${c.url}`)).toEqual([]);
  });
});

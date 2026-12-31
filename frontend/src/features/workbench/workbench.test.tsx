// The Workbench against a mocked fetch: every screen, every button's request and body, the polling
// cadence and its stop, object URL handling, and the states when a device is not available.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";

import type { Approval } from "../../lib/api/agents";
import type { Catalog, Devices, Run, RunEvent, RunSummary, RunTask } from "../../lib/api/runtime";
import { useSession } from "../../lib/session";
import { installFetch, Status, type Call, type Routes } from "../../test/fetchMock";
import { renderAt } from "../../test/render";
import { INITIAL_RUN_EVENTS, MAX_RUN_EVENTS, RUN_POLL_MS, RUN_SLOW_MS, appendOutput, appendRunEvents, runPollDelay } from "./polling";
import { EXAMPLE_RUNS, summarizeRunEvent, treeOrder } from "./RunScreens";

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

const task = (over: Partial<RunTask>): RunTask => ({
  task_id: "t1",
  parent_id: null,
  agent: "Code lead",
  pod: "code",
  state: "working",
  brief: "Fix the bug in calc.py",
  result: null,
  budget: { tokens: 20000, tool_calls: 30 },
  spent: { tokens: 1200, tool_calls: 3 },
  model_tier: "cheap",
  ...over,
});

const run = (over: Partial<Run> = {}): Run => ({
  run_id: "r1",
  text: "/code fix the bug in calc.py",
  status: "working",
  pod: "code",
  created_at: "2026-12-29T09:00:00Z",
  finished_at: null,
  route: [
    { level: "L0", decision: "slash command /code", detail: { command: "/code" } },
    { level: "L4", decision: "cheap", detail: { reason: "agent default", budget_left: 18800 } },
  ],
  tasks: [
    task({}),
    task({ task_id: "t2", parent_id: "t1", agent: "Coder", brief: "Edit calc.py", spent: { tokens: 300, tool_calls: 2 }, budget: { tokens: 8000, tool_calls: 12 } }),
    task({ task_id: "t3", parent_id: "t2", agent: "Tester", state: "completed", brief: "Run the tests", model_tier: "small" }),
  ],
  answer: null,
  error: null,
  approvals: [],
  ...over,
});

const ev = (seq: number, kind: string, data: Record<string, unknown> = {}): RunEvent => ({
  seq,
  at: "2026-12-29T09:00:0" + (seq % 10) + "Z",
  kind,
  task_id: "t1",
  agent: "Code lead",
  cause_seq: seq > 1 ? seq - 1 : null,
  data,
});

const devices = (over: { operator?: boolean; desktop?: Partial<Devices["desktop"]>; browser?: Partial<Devices["browser"]>; terminal?: Partial<Devices["terminal"]> } = {}): Devices => ({
  operator: over.operator ?? true,
  desktop: { available: true, mode: "dry_run", paused: false, screen: { width: 1280, height: 800 }, drive_allowed: false, reason: null, ...over.desktop },
  browser: { available: true, reason: null, profile: "default", url: "http://127.0.0.1:8765/contact", ...over.browser },
  terminal: { available: true, sessions: [{ id: "t1", name: "main", alive: true, cwd: "." }], ...over.terminal },
  editor: { available: false, command: null, reason: "VS Code 'code' command not found" },
  workspace: { enabled: true, root_name: "sample" },
});

const approval = (over: Partial<Approval>): Approval => ({
  approval_id: "a1",
  goal_id: null,
  run_id: "r1",
  step_id: null,
  kind: "terminal_command",
  title: "Run the tests",
  detail: "pytest -q tests/test_calc.py",
  payload: { tool: "terminal.run", arguments: { command: "pytest -q tests/test_calc.py" } },
  status: "pending",
  created_at: "2026-12-29T09:00:00Z",
  ...over,
});

let net: ReturnType<typeof installFetch>;
let urls: string[];
let revoked: string[];

beforeEach(() => {
  urls = [];
  revoked = [];
  let n = 0;
  URL.createObjectURL = vi.fn(() => {
    const u = `blob:test/${++n}`;
    urls.push(u);
    return u;
  });
  URL.revokeObjectURL = vi.fn((u: string) => void revoked.push(u));
});
afterEach(() => {
  vi.unstubAllGlobals();
  Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
});

const base = (extra: Routes = []): Routes => [
  ...extra,
  ["GET /v1/config", { offline_ai: true, speech: "FakeSpeech", env: "test", facts_version: "x", schemes_version: "y", demo_facts: true }],
  ["GET /v1/agents/approvals", []],
  ["GET /v1/runs", []],
  ["GET /v1/devices", devices()],
];
const main = () => screen.getByRole("main");
const query = (c: Call) => new URL(c.url, "http://x").searchParams;

// ---- Runs ------------------------------------------------------------------------------------

describe("Runs", () => {
  const recent: RunSummary[] = [
    { run_id: "r0", text: "/research tiffin prices in Gwalior", status: "completed", pod: "research", created_at: "2026-12-28T10:00:00Z", finished_at: "2026-12-28T10:01:00Z", answer_preview: "Tiffins cost ₹60 to ₹90." },
  ];

  it("lists recent runs and starts a typed run with the chosen pod", async () => {
    net = installFetch(base([["GET /v1/runs", recent], ["POST /v1/runs", new Status(201, { run_id: "r9", root_task_id: "t1", status: "working" })], ["GET /v1/runs/r9", run({ run_id: "r9" })], [/GET \/v1\/runs\/r9\/events/, []]]));
    const router = renderAt("/workbench");
    expect(await screen.findByText("Tiffins cost ₹60 to ₹90.")).toBeTruthy();
    expect(net.to("GET /v1/runs")[0]!.url).toBe("/v1/runs?limit=20");
    expect(net.to("GET /v1/runs")[0]!.headers.Authorization).toBe("Bearer t");
    expect(screen.getByRole("link", { name: /tiffin prices in Gwalior/ }).getAttribute("href")).toBe("/workbench/runs/r0");

    const start = screen.getByRole("button", { name: "Start the run" }) as HTMLButtonElement;
    expect(start.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("What should be done?"), { target: { value: "  fix the failing test  " } });
    fireEvent.change(screen.getByLabelText("Pod"), { target: { value: "engineering" } });
    fireEvent.click(start);
    await waitFor(() => expect(router.state.location.pathname).toBe("/workbench/runs/r9"));
    expect(net.to("POST /v1/runs")[0]!.body).toEqual({ text: "fix the failing test", business_id: "b_1", pod: "engineering" });
  });

  it("leaves the pod to the router on Auto, and starts an example in one press", async () => {
    net = installFetch(base([["POST /v1/runs", new Status(201, { run_id: "r9", root_task_id: "t1", status: "working" })], ["GET /v1/runs/r9", run({ run_id: "r9" })], [/GET \/v1\/runs\/r9\/events/, []]]));
    renderAt("/workbench");
    expect(await screen.findByText("No runs yet.")).toBeTruthy();
    for (const ex of EXAMPLE_RUNS) expect(screen.getByRole("button", { name: ex })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: EXAMPLE_RUNS[1] }));
    await waitFor(() => expect(net.to("POST /v1/runs")).toHaveLength(1));
    expect(net.to("POST /v1/runs")[0]!.body).toEqual({ text: "/computer open a terminal and type hello", business_id: "b_1" });
  });

  it("shows the server's error when a run cannot start", async () => {
    net = installFetch(base([["POST /v1/runs", new Status(400, { code: "runs.empty", status: 400, detail: "Say what should be done." })]]));
    renderAt("/workbench");
    fireEvent.click(await screen.findByRole("button", { name: EXAMPLE_RUNS[0] }));
    expect((await screen.findByRole("alert")).textContent).toContain("Say what should be done.");
  });

  it("reads again while a recent run is still working", async () => {
    net = installFetch(base([["GET /v1/runs", [{ ...recent[0]!, status: "working" }]]]));
    renderAt("/workbench");
    expect(await screen.findByText("Working")).toBeTruthy();
    await waitFor(() => expect(net.to("GET /v1/runs").length).toBeGreaterThanOrEqual(2), { timeout: 4000 });
  });

  it("offers to start a session when there is none, then shows the runs", async () => {
    net = installFetch(base([["POST /v1/sessions", { founder_id: "f_2", token: "t2", language: "en" }]]));
    renderAt("/workbench");
    act(() => useSession.setState({ token: null }));
    fireEvent.click(await screen.findByRole("button", { name: "Start a session" }));
    await waitFor(() => expect(net.to("POST /v1/sessions")[0]?.body).toEqual({ language: "en" }));
    expect(await screen.findByText("No runs yet.")).toBeTruthy();
    expect(net.to("GET /v1/runs").at(-1)!.headers.Authorization).toBe("Bearer t2");
  });

  it("is in Hindi with the Hindi screen names", async () => {
    installFetch(base());
    renderAt("/workbench", "hi");
    expect(await screen.findByRole("heading", { name: "रन" })).toBeTruthy();
    for (const name of ["स्क्रीन", "ब्राउज़र", "टर्मिनल", "एजेंट"]) expect(screen.getByRole("link", { name })).toBeTruthy();
    expect(screen.getByRole("button", { name: "रन शुरू करें" })).toBeTruthy();
  });
});

// ---- One run ---------------------------------------------------------------------------------

describe("Run detail", () => {
  it("shows routing, the task tree with spend, polls events after the last seq, and stops at run_finished", async () => {
    let finished = false;
    net = installFetch(
      base([
        ["GET /v1/runs/r1", () => (finished ? run({ status: "completed", answer: "Fixed: calc.add returned a - b.", finished_at: "2026-12-29T09:01:00Z" }) : run())],
        [
          /GET \/v1\/runs\/r1\/events/,
          (c: Call) => {
            if (query(c).get("after") === "0") return [ev(1, "routed", { level: "L0", decision: "code" }), ev(2, "tool_finished", { tool: "fs.edit", status: "ok" })];
            finished = true;
            return [ev(3, "answer"), ev(4, "run_finished", { status: "completed" })];
          },
        ],
      ]),
    );
    renderAt("/workbench/runs/r1");
    expect(await screen.findByRole("heading", { name: "/code fix the bug in calc.py" })).toBeTruthy();
    const route = screen.getByRole("list", { name: "Routing" });
    expect(within(route).getByText("L0 rules")).toBeTruthy();
    expect(within(route).getByText("slash command /code")).toBeTruthy();
    expect(within(route).getByText("budget_left")).toBeTruthy();
    expect(within(route).getByText("18800")).toBeTruthy();
    const tasks = within(screen.getByRole("list", { name: "Tasks" })).getAllByRole("listitem");
    expect(tasks.map((li) => li.getAttribute("data-depth"))).toEqual(["0", "1", "2"]);
    expect(within(tasks[0]!).getByText("Tokens 1,200 / 20,000")).toBeTruthy();
    expect(within(tasks[1]!).getByText("Tool calls 2 / 12")).toBeTruthy();
    expect(within(tasks[2]!).getByText("Completed")).toBeTruthy();
    expect(within(tasks[2]!).getByText(/small/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Cancel this run" })).toBeTruthy();

    const timeline = await screen.findByRole("list", { name: "Events" });
    expect(await within(timeline).findByText("fs.edit · ok")).toBeTruthy();
    expect(await screen.findByText("Run finished", {}, { timeout: 3000 })).toBeTruthy();
    expect(await screen.findByText("Fixed: calc.add returned a - b.")).toBeTruthy();
    const polls = net.to("GET /v1/runs/r1/events").map((c) => c.url);
    expect(polls).toEqual(["/v1/runs/r1/events?after=0&limit=500", "/v1/runs/r1/events?after=2&limit=500"]);
    expect(within(screen.getByRole("list", { name: "Events" })).getAllByRole("listitem")).toHaveLength(4);
    expect(screen.queryByRole("button", { name: "Cancel this run" })).toBeNull();
    await sleep(1300);
    expect(net.to("GET /v1/runs/r1/events")).toHaveLength(2);
  });

  it("polls every second while the run works", async () => {
    net = installFetch(base([["GET /v1/runs/r1", run()], [/GET \/v1\/runs\/r1\/events/, []]]));
    renderAt("/workbench/runs/r1");
    expect(await screen.findByText("Checking every second")).toBeTruthy();
    await sleep(2500);
    const n = net.to("GET /v1/runs/r1/events").length;
    expect(n).toBeGreaterThanOrEqual(3);
    expect(n).toBeLessThanOrEqual(4);
  });

  it("polls every 5 s while the run waits for input", async () => {
    net = installFetch(base([["GET /v1/runs/r1", run({ status: "input_required" })], [/GET \/v1\/runs\/r1\/events/, []]]));
    renderAt("/workbench/runs/r1");
    expect(await screen.findByText("Checking every few seconds")).toBeTruthy();
    expect(screen.getAllByText("Waiting for you").length).toBeGreaterThan(0);
    await sleep(1800);
    expect(net.to("GET /v1/runs/r1/events")).toHaveLength(1);
  });

  it("stops after one empty poll for a finished run and shows its error", async () => {
    net = installFetch(base([["GET /v1/runs/r1", run({ status: "failed", error: "budget exhausted", finished_at: "2026-12-29T09:02:00Z" })], [/GET \/v1\/runs\/r1\/events/, []]]));
    renderAt("/workbench/runs/r1");
    expect(await screen.findByText("Error: budget exhausted")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Cancel this run" })).toBeNull();
    expect(await screen.findByText("Finished", { selector: "[role=status]" })).toBeTruthy();
    await sleep(1300);
    expect(net.to("GET /v1/runs/r1/events")).toHaveLength(1);
  });

  it("cancels a working run", async () => {
    let canceled = false;
    net = installFetch(base([["GET /v1/runs/r1", () => run(canceled ? { status: "canceled" } : {})], [/GET \/v1\/runs\/r1\/events/, []], ["POST /v1/runs/r1/cancel", () => ((canceled = true), { status: "canceled" })]]));
    renderAt("/workbench/runs/r1");
    fireEvent.click(await screen.findByRole("button", { name: "Cancel this run" }));
    await waitFor(() => expect(net.to("POST /v1/runs/r1/cancel")).toHaveLength(1));
    expect(net.to("POST /v1/runs/r1/cancel")[0]!.body).toBeUndefined();
    await waitFor(() => expect(screen.queryByRole("button", { name: "Cancel this run" })).toBeNull());
    expect(screen.getAllByText("Canceled").length).toBeGreaterThan(0);
  });

  it("shows this run's approvals inline with the v5 kinds' buttons, and decides them", async () => {
    let pending: Approval[] = [
      approval({}),
      approval({ approval_id: "a2", kind: "desktop_action", title: "Click Send", detail: "Click the Send button at (640, 410)", payload: { tool: "computer.click", arguments: { coordinate: [640, 410] } } }),
      approval({ approval_id: "a3", kind: "browser_action", title: "Type into the form", detail: "Type 'hello' into the message box", payload: { tool: "browser.type", arguments: { ref: "e4" } } }),
      approval({ approval_id: "a4", kind: "file_change", title: "Edit calc.py", detail: "--- calc.py\n+++ calc.py\n-return a - b\n+return a + b", payload: { tool: "fs.edit" } }),
      approval({ approval_id: "a5", run_id: "r2", title: "Another run's item" }),
      approval({ approval_id: "a6", run_id: null, goal_id: "g1", kind: "send_message", title: "A goal's message", detail: "Hello" }),
    ];
    net = installFetch(
      base([
        ["GET /v1/agents/approvals", () => pending],
        [/POST \/v1\/agents\/approvals\/a\d\/decision/, (c: Call) => ((pending = pending.filter((a) => a.approval_id !== c.path.split("/")[4])), { status: "approved" })],
        ["GET /v1/runs/r1", run({ status: "input_required", approvals: ["a1", "a2", "a3", "a4"] })],
        [/GET \/v1\/runs\/r1\/events/, []],
      ]),
    );
    renderAt("/workbench/runs/r1");
    const card = (title: string) => screen.getByRole("article", { name: title });
    expect(await screen.findByText("pytest -q tests/test_calc.py")).toBeTruthy();
    expect(screen.queryByText("Another run's item")).toBeNull();
    expect(screen.queryByText("A goal's message")).toBeNull();
    expect(within(card("Run the tests")).getByText("terminal.run")).toBeTruthy();
    expect(within(card("Run the tests")).getByText("A command in the terminal")).toBeTruthy();
    expect(within(card("Click Send")).getByText("Click the Send button at (640, 410)")).toBeTruthy();
    expect(within(card("Edit calc.py")).getByText(/\+return a \+ b/)).toBeTruthy();
    expect(within(card("Click Send")).getByRole("button", { name: /Allow action/ })).toBeTruthy();
    expect(within(card("Type into the form")).getByRole("button", { name: /Allow action/ })).toBeTruthy();
    expect(within(card("Edit calc.py")).getByRole("button", { name: /Apply change/ })).toBeTruthy();

    fireEvent.click(within(card("Run the tests")).getByRole("button", { name: /Run command/ }));
    await waitFor(() => expect(net.to("POST /v1/agents/approvals/a1/decision")[0]?.body).toEqual({ decision: "approve" }));
    await waitFor(() => expect(screen.queryByRole("article", { name: "Run the tests" })).toBeNull());
    // The decision reads the run again.
    await waitFor(() => expect(net.to("GET /v1/runs/r1").length).toBeGreaterThanOrEqual(2));

    fireEvent.click(within(card("Click Send")).getByRole("button", { name: /Reject/ }));
    await waitFor(() => expect(net.to("POST /v1/agents/approvals/a2/decision")[0]?.body).toEqual({ decision: "reject" }));
    fireEvent.click(within(card("Edit calc.py")).getByRole("button", { name: /Apply change/ }));
    await waitFor(() => expect(net.to("POST /v1/agents/approvals/a4/decision")[0]?.body).toEqual({ decision: "approve" }));
  });

  it("names the v5 approval buttons in Hindi", async () => {
    installFetch(
      base([
        ["GET /v1/agents/approvals", [approval({}), approval({ approval_id: "a2", kind: "desktop_action", title: "Click" }), approval({ approval_id: "a3", kind: "file_change", title: "Edit" })]],
        ["GET /v1/runs/r1", run({ status: "input_required" })],
        [/GET \/v1\/runs\/r1\/events/, []],
      ]),
    );
    renderAt("/workbench/runs/r1", "hi");
    expect(await screen.findByRole("button", { name: /कमांड चलाएँ/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /काम की इजाज़त दें/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /बदलाव लागू करें/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: "यह रन रद्द करें" })).toBeTruthy();
  });

  it("reads approvals again when an approval event arrives", async () => {
    let calls = 0;
    net = installFetch(
      base([
        ["GET /v1/runs/r1", run()],
        [/GET \/v1\/runs\/r1\/events/, () => (++calls === 2 ? [ev(1, "approval_requested", { tool: "terminal.run" })] : [])],
      ]),
    );
    renderAt("/workbench/runs/r1");
    await screen.findByText("Approval asked", {}, { timeout: 3000 });
    await waitFor(() => expect(net.to("GET /v1/agents/approvals").length).toBeGreaterThanOrEqual(2));
  });

  it("shows the server's error for a run that does not exist", async () => {
    installFetch(base([["GET /v1/runs/nope", new Status(404, { code: "runs.not_found", status: 404, detail: "No such run." })], [/GET \/v1\/runs\/nope\/events/, new Status(404, { code: "runs.not_found", status: 404, detail: "No such run." })]]));
    renderAt("/workbench/runs/nope");
    expect((await screen.findByRole("alert")).textContent).toContain("No such run.");
    expect(screen.getByRole("link", { name: /All runs/ })).toBeTruthy();
  });
});

describe("run polling helpers", () => {
  it("waits 1 s while working, 5 s while waiting or hidden, and stops when finished", () => {
    expect(runPollDelay("working", false)).toBe(RUN_POLL_MS);
    expect(runPollDelay(undefined, false)).toBe(RUN_POLL_MS);
    expect(runPollDelay("input_required", false)).toBe(RUN_SLOW_MS);
    expect(runPollDelay("working", true)).toBe(RUN_SLOW_MS);
    for (const s of ["completed", "failed", "canceled"] as const) expect(runPollDelay(s, false)).toBeNull();
  });

  it("appends in seq order without repeats, keeps the newest 500 and reuses event objects", () => {
    const first = Array.from({ length: 300 }, (_, i) => ev(i + 1, "model_called"));
    let s = appendRunEvents(INITIAL_RUN_EVENTS, first);
    const kept = s.events[299];
    s = appendRunEvents(s, [...first.slice(-5), ...Array.from({ length: 300 }, (_, i) => ev(301 + i, "tool_started"))].reverse());
    expect(s.total).toBe(600);
    expect(s.events).toHaveLength(MAX_RUN_EVENTS);
    expect(s.events[0]!.seq).toBe(101);
    expect(s.events.at(-1)!.seq).toBe(600);
    expect(s.lastSeq).toBe(600);
    expect(s.events[199]).toBe(kept);
    expect(appendRunEvents(s, first)).toBe(s);
    expect(appendRunEvents(s, [ev(601, "run_finished")]).finished).toBe(true);
  });

  it("orders tasks as a tree and keeps orphans and loops", () => {
    const order = treeOrder([
      task({ task_id: "c", parent_id: "a" }),
      task({ task_id: "a" }),
      task({ task_id: "o", parent_id: "missing" }),
      task({ task_id: "d", parent_id: "c" }),
      task({ task_id: "x", parent_id: "y" }),
      task({ task_id: "y", parent_id: "x" }),
    ]);
    expect(order.map((r) => `${r.task.task_id}:${r.depth}`)).toEqual(["a:0", "c:1", "d:2", "o:0", "x:0", "y:0"]);
  });

  it("summarises an event's data", () => {
    expect(summarizeRunEvent({ tool: "fs.edit", status: "ok", args: { path: "x" } })).toBe("fs.edit · ok");
    expect(summarizeRunEvent({ resource: "desktop:0", fence: 3 })).toBe("desktop:0");
    expect(summarizeRunEvent({ a: [1] })).toBe('{"a":[1]}');
    expect(summarizeRunEvent(null)).toBe("");
  });

  it("keeps the last part of a long terminal output", () => {
    const s = appendOutput({ text: "abc", trimmed: false, error: false, done: false }, "defgh", 5);
    expect(s).toEqual({ text: "defgh", trimmed: true, error: false, done: false });
  });
});

// ---- Screen ----------------------------------------------------------------------------------

describe("Screen", () => {
  it("fetches the screenshot with the session header every second, swaps object URLs and revokes the old ones", async () => {
    const bodies = ["png-a", "png-a", "png-b"];
    let n = 0;
    net = installFetch(base([["GET /v1/devices/desktop/screenshot", () => bodies[Math.min(n++, bodies.length - 1)]]]));
    renderAt("/workbench/screen");
    const img = (await screen.findByRole("img", { name: "Latest screenshot of the desktop agent" })) as HTMLImageElement;
    expect(img.getAttribute("src")).toBe("blob:test/1");
    const first = net.to("GET /v1/devices/desktop/screenshot")[0]!;
    expect(first.headers.Authorization).toBe("Bearer t");
    expect(first.headers.Accept).toBe("image/png");
    expect(screen.getByText("Screen 1280 × 800")).toBeTruthy();
    // The same picture keeps its URL; a new one gets a new URL and the old one is revoked.
    await waitFor(() => expect(net.to("GET /v1/devices/desktop/screenshot").length).toBeGreaterThanOrEqual(3), { timeout: 4000 });
    await waitFor(() => expect(screen.getByRole("img").getAttribute("src")).toBe("blob:test/2"));
    expect(urls).toEqual(["blob:test/1", "blob:test/2"]);
    expect(revoked).toEqual(["blob:test/1"]);
    // Leaving the screen revokes the last one and stops fetching.
    act(() => screen.getByRole("link", { name: "Runs" }).click());
    await screen.findByText("No runs yet.");
    expect(revoked).toEqual(["blob:test/1", "blob:test/2"]);
    const count = net.to("GET /v1/devices/desktop/screenshot").length;
    await sleep(1200);
    expect(net.to("GET /v1/devices/desktop/screenshot")).toHaveLength(count);
  });

  it("does not fetch while the tab is hidden, and fetches again at once when it is shown", async () => {
    net = installFetch(base([["GET /v1/devices/desktop/screenshot", "png"]]));
    renderAt("/workbench/screen");
    await screen.findByRole("img");
    Object.defineProperty(document, "visibilityState", { value: "hidden", configurable: true });
    act(() => void document.dispatchEvent(new Event("visibilitychange")));
    const count = net.to("GET /v1/devices/desktop/screenshot").length;
    await sleep(1300);
    expect(net.to("GET /v1/devices/desktop/screenshot")).toHaveLength(count);
    Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
    act(() => void document.dispatchEvent(new Event("visibilitychange")));
    await waitFor(() => expect(net.to("GET /v1/devices/desktop/screenshot")).toHaveLength(count + 1));
  });

  it("says when there is no screenshot yet (404), without an error", async () => {
    installFetch(base([["GET /v1/devices/desktop/screenshot", new Status(404, { code: "devices.no_screenshot", status: 404, detail: "none yet" })]]));
    renderAt("/workbench/screen");
    expect(await screen.findByText(/No screenshot yet/)).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByRole("img")).toBeNull();
  });

  it("pauses, resumes and stops the desktop agent, and changes its mode", async () => {
    let state = devices();
    const set = (d: Partial<Devices["desktop"]>) => {
      state = { ...state, desktop: { ...state.desktop, ...d } };
      return { paused: state.desktop.paused, mode: state.desktop.mode };
    };
    net = installFetch(
      base([
        ["GET /v1/devices", () => state],
        ["GET /v1/devices/desktop/screenshot", "png"],
        ["POST /v1/devices/desktop/pause", () => set({ paused: true })],
        ["POST /v1/devices/desktop/resume", () => set({ paused: false })],
        ["POST /v1/devices/desktop/stop", () => set({ paused: true })],
        ["POST /v1/devices/desktop/mode", (c: Call) => (set({ mode: (c.body as { mode: Devices["desktop"]["mode"] }).mode }), { mode: state.desktop.mode })],
      ]),
    );
    renderAt("/workbench/screen");
    fireEvent.click(await screen.findByRole("button", { name: "Pause" }));
    await waitFor(() => expect(net.to("POST /v1/devices/desktop/pause")).toHaveLength(1));
    fireEvent.click(await screen.findByRole("button", { name: "Resume" }));
    await waitFor(() => expect(net.to("POST /v1/devices/desktop/resume")).toHaveLength(1));
    fireEvent.click(await screen.findByRole("button", { name: "Pause" }));
    await waitFor(() => expect(net.to("POST /v1/devices/desktop/pause")).toHaveLength(2));
    fireEvent.click(await screen.findByRole("button", { name: "Stop" }));
    await waitFor(() => expect(net.to("POST /v1/devices/desktop/stop")).toHaveLength(1));
    expect(await screen.findByText("Paused")).toBeTruthy();

    const select = screen.getByLabelText("Mode") as HTMLSelectElement;
    const drive = within(select).getByRole("option", { name: "Drive (this screen)" }) as HTMLOptionElement;
    expect(drive.disabled).toBe(true);
    expect(screen.getByText("Drive is switched off on the server.")).toBeTruthy();
    fireEvent.change(select, { target: { value: "sandbox" } });
    await waitFor(() => expect(net.to("POST /v1/devices/desktop/mode")[0]?.body).toEqual({ mode: "sandbox" }));
    await waitFor(() => expect((screen.getByLabelText("Mode") as HTMLSelectElement).value).toBe("sandbox"));
    for (const c of net.calls.filter((x) => x.method === "POST")) expect(c.headers.Authorization).toBe("Bearer t");
  });

  it("offers Drive when the server allows it", async () => {
    net = installFetch(base([["GET /v1/devices", devices({ desktop: { drive_allowed: true } })], ["GET /v1/devices/desktop/screenshot", "png"], ["POST /v1/devices/desktop/mode", { mode: "drive" }]]));
    renderAt("/workbench/screen");
    const select = (await screen.findByLabelText("Mode")) as HTMLSelectElement;
    expect((within(select).getByRole("option", { name: "Drive (this screen)" }) as HTMLOptionElement).disabled).toBe(false);
    expect(screen.queryByText("Drive is switched off on the server.")).toBeNull();
    fireEvent.change(select, { target: { value: "drive" } });
    await waitFor(() => expect(net.to("POST /v1/devices/desktop/mode")[0]?.body).toEqual({ mode: "drive" }));
  });

  it("shows the backend's reason and no buttons when the desktop is not available", async () => {
    net = installFetch(base([["GET /v1/devices", devices({ desktop: { available: false, reason: "no display: set DISPLAY or use sandbox" } })]]));
    renderAt("/workbench/screen");
    expect(await screen.findByText("no display: set DISPLAY or use sandbox")).toBeTruthy();
    expect(screen.getByText("The desktop agent is not available.")).toBeTruthy();
    expect(within(main()).queryAllByRole("button")).toEqual([]);
    expect(within(main()).queryByRole("combobox")).toBeNull();
    await sleep(50);
    expect(net.to("GET /v1/devices/desktop/screenshot")).toHaveLength(0);
  });
});

// ---- Browser ---------------------------------------------------------------------------------

describe("Browser", () => {
  it("shows the page, its tabs and what the agent sees, read-only", async () => {
    net = installFetch(
      base([
        [
          "GET /v1/devices/browser/state",
          {
            url: "http://127.0.0.1:8765/contact",
            title: "Contact us",
            tabs: [
              { id: "p1", title: "Contact us", url: "http://127.0.0.1:8765/contact", current: true },
              { id: "p2", title: "Home", url: "http://127.0.0.1:8765/", current: false },
            ],
            state_text: "[e1] textbox 'Your name'\n[e2] button 'Send' (refused: submit)",
          },
        ],
      ]),
    );
    renderAt("/workbench/browser");
    expect(await screen.findByText(/\[e2\] button 'Send'/)).toBeTruthy();
    expect(screen.getAllByText("http://127.0.0.1:8765/contact").length).toBeGreaterThan(0);
    expect(screen.getByText("default")).toBeTruthy();
    const current = screen.getAllByRole("listitem").find((li) => li.getAttribute("aria-current") === "true")!;
    expect(within(current).getByText("current")).toBeTruthy();
    expect(screen.getByText("Home")).toBeTruthy();
    expect(within(main()).queryAllByRole("button")).toEqual([]);
    expect(net.to("GET /v1/devices/browser/state")[0]!.headers.Authorization).toBe("Bearer t");
  });

  it("shows the backend's reason and asks nothing more when there is no browser", async () => {
    net = installFetch(base([["GET /v1/devices", devices({ browser: { available: false, reason: "no Chromium found" } })]]));
    renderAt("/workbench/browser");
    expect(await screen.findByText("no Chromium found")).toBeTruthy();
    expect(within(main()).queryAllByRole("button")).toEqual([]);
    await sleep(50);
    expect(net.to("GET /v1/devices/browser/state")).toHaveLength(0);
  });

  it("shows the server's reason when the browser went away (409)", async () => {
    installFetch(base([["GET /v1/devices/browser/state", new Status(409, { code: "devices.no_browser", status: 409, detail: "The browser was closed." })]]));
    renderAt("/workbench/browser");
    expect(await screen.findByText("The browser was closed.")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(within(main()).queryAllByRole("button")).toEqual([]);
  });
});

// ---- Terminal --------------------------------------------------------------------------------

describe("Terminal", () => {
  const sessions = [
    { id: "t1", name: "main", alive: true, cwd: "." },
    { id: "t2", name: "tests", alive: false, cwd: "sample" },
  ];

  it("follows the selected session's output from where it left off, and switches sessions", async () => {
    net = installFetch(
      base([
        ["GET /v1/devices", devices({ terminal: { sessions } })],
        [/GET \/v1\/devices\/terminal\/t1\/output/, (c: Call) => (query(c).get("after") === "0" ? { text: "$ echo hello\n", next: 13 } : { text: query(c).get("after") === "13" ? "hello\n" : "", next: 19 })],
        [/GET \/v1\/devices\/terminal\/t2\/output/, (c: Call) => (query(c).get("after") === "0" ? { text: "3 passed\n", next: 9 } : { text: "", next: 9 })],
      ]),
    );
    renderAt("/workbench/terminal");
    const out = await screen.findByLabelText("Output of main", { selector: "pre" });
    await waitFor(() => expect(out.textContent).toBe("$ echo hello\nhello\n"), { timeout: 3000 });
    const t1 = net.to("GET /v1/devices/terminal/t1/output").map((c) => c.url);
    expect(t1.slice(0, 2)).toEqual(["/v1/devices/terminal/t1/output?after=0", "/v1/devices/terminal/t1/output?after=13"]);
    expect(screen.getByRole("button", { name: /main/ }).getAttribute("aria-pressed")).toBe("true");
    // Read-only: nothing to type into.
    expect(within(main()).queryByRole("textbox")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /tests/ }));
    expect((await screen.findByLabelText("Output of tests", { selector: "pre" })).textContent).toBe("3 passed\n");
    // An ended session stops after a poll that brings nothing new.
    await waitFor(() => expect(net.to("GET /v1/devices/terminal/t2/output")).toHaveLength(2), { timeout: 3000 });
    await sleep(1300);
    expect(net.to("GET /v1/devices/terminal/t2/output")).toHaveLength(2);
    const t1Count = net.to("GET /v1/devices/terminal/t1/output").length;
    await sleep(1100);
    expect(net.to("GET /v1/devices/terminal/t1/output")).toHaveLength(t1Count);
  });

  it("says so when there are no sessions, or no terminal", async () => {
    installFetch(base([["GET /v1/devices", devices({ terminal: { sessions: [] } })]]));
    renderAt("/workbench/terminal");
    expect(await screen.findByText("No terminal sessions yet.")).toBeTruthy();
  });

  it("shows no session buttons when the terminal is not available", async () => {
    installFetch(base([["GET /v1/devices", devices({ terminal: { available: false, sessions: [], reason: "no shell" } })]]));
    renderAt("/workbench/terminal");
    expect(await screen.findByText("The terminal is not available.")).toBeTruthy();
    expect(screen.getByText("no shell")).toBeTruthy();
    expect(within(main()).queryAllByRole("button")).toEqual([]);
  });
});

// ---- Agents ----------------------------------------------------------------------------------

describe("Agents", () => {
  const catalog: Catalog = {
    rooms: [],
    teams: [],
    comms: { edges: [], founder_can_reach_all: true, inbox_from_all: true, phone_senders: [] },
    pods: [{ id: "code", name: "Code", lead: "Code lead", agents: ["Coder", "Tester"] }],
    agents: [
      { name: "Code lead", pod: "code", team: "engineering", room: "engineering", bay: null, max_copies: 1, role: "lead", description: "Plans code work", tier: "strong", tools: ["fs.read", "agent.spawn"], max_steps: 20, token_budget: 60000, prompt: "You are the Code lead." },
      { name: "Coder", pod: "code", team: "engineering", room: "engineering", bay: null, max_copies: 1, role: "worker", description: "Edits files", tier: "cheap", tools: ["fs.read", "fs.edit"], max_steps: 30, token_budget: 40000, prompt: "You are the Coder.\nRead before you edit." },
      { name: "Tester", pod: "code", team: "engineering", room: "engineering", bay: null, max_copies: 1, role: "worker", description: "Runs tests", tier: "small", tools: [], max_steps: 10, token_budget: 8000, prompt: "You are the Tester." },
      { name: "Router", pod: null, team: "engineering", room: "engineering", bay: null, max_copies: 1, role: "worker", description: "Routes runs", tier: "small", tools: [], max_steps: 1, token_budget: 2000, prompt: "You route." },
    ],
    tools: [
      { name: "fs.read", group: "fs", tier: "T0", description: "Read a file", hints: { read_only: true, destructive: false, idempotent: true, open_world: false }, input_schema: {}, available: true },
      { name: "fs.edit", group: "fs", tier: "T1", description: "Edit a file", hints: { read_only: false, destructive: true }, input_schema: {}, available: true },
      { name: "computer.click", group: "computer", tier: "T2", description: "Click", hints: { open_world: true }, input_schema: {}, available: false },
    ],
  };

  it("lists pods with their lead and agents, each agent's full prompt, tools by tier, and the leases", async () => {
    net = installFetch(
      base([
        ["GET /v1/catalog", catalog],
        ["GET /v1/leases", [{ resource: "file:calc.py", holder_task: "t2", agent: "Coder", fence: 7, expires_at: "2026-12-29T09:05:00Z" }]],
      ]),
    );
    renderAt("/workbench/agents");
    const pod = await screen.findByRole("region", { name: "Code" });
    expect(within(pod).getByText("Plans code work")).toBeTruthy();
    expect(within(pod).getAllByRole("listitem").map((li) => li.querySelector("span span")?.textContent)).toEqual(["Code lead", "Coder", "Tester"]);
    expect(screen.getByRole("region", { name: "Other agents" }).textContent).toContain("Router");

    const show = screen.getByRole("button", { name: "Show details · Coder" });
    expect(show.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(show);
    expect(screen.getByLabelText("System prompt · Coder").textContent).toBe("You are the Coder.\nRead before you edit.");
    expect(screen.getByText("Up to 30 steps, 40,000 tokens")).toBeTruthy();
    expect(screen.getByText("fs.read, fs.edit")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Hide details · Coder" }));
    expect(screen.queryByLabelText("System prompt · Coder")).toBeNull();

    const t0 = screen.getByRole("region", { name: "T0 · read only" });
    expect(within(t0).getByText("fs.read")).toBeTruthy();
    expect(within(t0).getByText("read-only")).toBeTruthy();
    expect(within(t0).getByText("idempotent")).toBeTruthy();
    expect(within(t0).queryByText("destructive")).toBeNull();
    const t2 = screen.getByRole("region", { name: /^T2/ });
    expect(within(t2).getByText("not available here")).toBeTruthy();
    expect(within(t2).getByText("open world")).toBeTruthy();

    const leases = await screen.findByRole("list", { name: "Leases held now" });
    expect(within(leases).getByText("file:calc.py")).toBeTruthy();
    expect(within(leases).getByText("fence 7")).toBeTruthy();
    await waitFor(() => expect(net.to("GET /v1/leases").length).toBeGreaterThanOrEqual(2), { timeout: 4000 });
    expect(net.to("GET /v1/catalog")).toHaveLength(1);
  });

  it("does not request private leases for a non-operator", async () => {
    net = installFetch(base([["GET /v1/catalog", catalog], ["GET /v1/devices", devices({ operator: false })]]));
    renderAt("/workbench/agents");
    expect(await screen.findByText("Device leases are visible only to operators.")).toBeTruthy();
    expect(net.to("GET /v1/leases")).toHaveLength(0);
  });

  it("says when no leases are held", async () => {
    installFetch(base([["GET /v1/catalog", catalog], ["GET /v1/leases", []]]));
    renderAt("/workbench/agents", "hi");
    expect(await screen.findByText("अभी कोई लीज़ नहीं।")).toBeTruthy();
    expect(screen.getByRole("button", { name: "पूरी जानकारी देखें · Coder" })).toBeTruthy();
  });
});

// ---- Ways in ---------------------------------------------------------------------------------

describe("links to the Workbench", () => {
  it("from the Studio header", async () => {
    installFetch(base());
    const router = renderAt("/studio/eval");
    fireEvent.click(await screen.findByRole("link", { name: "Workbench" }));
    await waitFor(() => expect(router.state.location.pathname).toBe("/workbench"));
    expect(await screen.findByRole("heading", { name: "Runs" })).toBeTruthy();
  });

  it("from the founder's System screen", async () => {
    installFetch(
      base([
        ["GET /v1/agents/status", { provider: { kind: "scripted", models: { small: null, cheap: null, strong: null }, tool_mode: "native", allowed_hosts: [] }, features: { web_search: false, workspace: false }, budget: { daily_limit: 1, used_today: 0 }, mcp: { http_path: "/mcp", stdio_command: "x" } }],
        ["GET /v1/agents/profiles", []],
        ["GET /v1/agents/tools", []],
      ]),
    );
    const router = renderAt("/agents/system");
    fireEvent.click(await screen.findByRole("link", { name: "Open the Workbench (for a desktop screen)" }));
    await waitFor(() => expect(router.state.location.pathname).toBe("/workbench"));
  });
});

describe("the Screen for a founder who is not an operator", () => {
  it("offers Pause and Stop only, and never asks for the screenshot", async () => {
    net = installFetch(base([["GET /v1/devices", devices({ operator: false, desktop: { paused: true } })]]));
    renderAt("/workbench/screen");
    expect(await screen.findByText(/Only operators can see the screen/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Resume" })).toBeNull();
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.getByRole("button", { name: "Stop" })).toBeTruthy();
    expect(net.calls.some((c) => c.path.includes("/screenshot"))).toBe(false);
  });
});


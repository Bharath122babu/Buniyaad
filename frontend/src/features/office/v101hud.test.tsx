// v1.01's keys and windows on /office, against the fetch mock (the canvas stood in for, as in hud.test.tsx):
// E then P pauses or resumes the agent whose computer is open, E then Y types a message (its reply in the window
// and over its head, spoken when voice replies are on), H flags the agent with an optional note, T held talks
// (the browser's speech recognition), I looks without interrupting, /go and /call from the command box, the
// phone panel (never a destination; the test for operators only), the "reconnecting" banner, the inbox's files,
// a recovery approval's yes and no, and the computer's Goal and Messages tabs. Agent names in URLs are encoded.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";

import type { LiveAgent } from "../../lib/api/runtime";
import { initI18n } from "../../lib/i18n";
import { useSession } from "../../lib/session";
import { installFetch, Status, type Call, type Routes } from "../../test/fetchMock";
import { renderAt } from "../../test/render";
import { catalog, codeV101, codeWaiting, summary } from "./__fixtures__/fixtures";
import { useOffice } from "./state/store";
import { registerOfficeStrings } from "./strings";

vi.mock("./scene/proximity",()=>({recipient:(_layout:unknown,name:string|null)=>name,resetBody:()=>false}));
vi.mock("./scene/OfficeCanvas", () => ({
  supportsWebGL2: () => true,
  OfficeCanvas: (p: Record<string, unknown>) => <div data-testid="canvas" aria-label={String(p.label)} />,
}));

const BB = "Backend%20Builder";
const goal = { text: "fix the bug in calc.py", done_criteria: ["the tests pass"], step: "read calc.py", drift: "ok" as const, checked_at: "2026-12-30T01:00:00Z" };
let live: LiveAgent[] = [];
const devices = (operator: boolean) => ({ operator, desktop: { available: false, mode: "dry_run", paused: false, screen: null, drive_allowed: false, reason: "off" }, browser: { available: false, reason: "off", profile: null, url: null }, terminal: { available: false, sessions: [], reason: "off" }, editor: { available: false, command: null, reason: "off" }, workspace: { enabled: false, root_name: null } });
const routes = (over: Routes = [], operator = false): Routes => [
  ...over,
  ["GET /v1/catalog", catalog],
  ["GET /v1/agents/approvals", []],
  ["GET /v1/devices", devices(operator)],
  ["GET /v1/leases", []],
  ["GET /v1/runs", [summary(codeV101.run)]],
  [/^GET \/v1\/runs\/[^/]+\/events/, codeV101.events],
  [/^GET \/v1\/runs\/[^/]+$/, codeV101.run],
  ["GET /v1/agents/live", () => live],
  ["GET /v1/voice", { stt: "browser", whisper_available: false, languages: ["en", "hi"] }],
  ["GET /v1/reports", []],
  ["GET /v1/notify", { channel: "telegram", configured: true, quiet_hours: "22:00-08:00" }],
  [`POST /v1/agents/${BB}/pause`, { status: "paused" }],
  [`POST /v1/agents/${BB}/resume`, { status: "resumed" }],
  [`POST /v1/agents/${BB}/chat`, { reply: "Reading calc.py now.", voice: false, noted: true }],
  [`POST /v1/agents/${BB}/flag`, { status: "paused", flag_id: "fl_1" }],
];

const aimAt = (agent: string) => act(() => useOffice.getState().setTarget({ id: `desk:${agent}`, kind: "agent", agent, x: 0, z: 0 }));
async function openOffice(r: Routes = routes()) {
  const net = installFetch(r);
  renderAt("/office");
  await screen.findByTestId("canvas");
  await screen.findByRole("status", { name: "Office status" });
  return net;
}

beforeEach(() => {
  vi.stubGlobal("WebGL2RenderingContext", class {});
  initI18n("en");
  registerOfficeStrings();
  live = [];
  useSession.setState({ token: "t", businessId: "b_1", founderId: "f_1", language: "en" });
  useOffice.setState({ read: {}, introSeen: true, camera: { mode: "first", base: "first" }, muted: false, quality: "auto", voiceReplies: false });
  useOffice.getState().resetScene();
});
afterEach(() => vi.unstubAllGlobals());

describe("E then P, E then Y", () => {
  it("E opens the agent's computer; P there pauses it (its name encoded in the URL), and resumes it once the live state says it is paused", async () => {
    const net = await openOffice();
    aimAt("Backend Builder");
    fireEvent.keyDown(window, { code: "KeyE", key: "e" });
    await screen.findByRole("dialog", { name: "Backend Builder's computer" });
    fireEvent.keyDown(window, { code: "KeyP", key: "p" });
    await waitFor(() => expect(net.to(`POST /v1/agents/${BB}/pause`)).toHaveLength(1));
    // The live state now says paused: P resumes, and the button says so too.
    live = [{ agent: "Backend Builder", copy: 0, status: "paused", run_id: null, task_id: null, goal: null, last_line: "", temp: false, pinned: false, queued: 0 }];
    await waitFor(() => expect(screen.getByRole("button", { name: "Resume (P)" })).toBeTruthy(), { timeout: 4000 });
    fireEvent.keyDown(window, { code: "KeyP", key: "p" });
    await waitFor(() => expect(net.to(`POST /v1/agents/${BB}/resume`)).toHaveLength(1));
    // P alone, with no computer open, does nothing.
    fireEvent.keyDown(window, { code: "Escape", key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.keyDown(window, { code: "KeyP", key: "p" });
    expect(net.to(`POST /v1/agents/${BB}/pause`)).toHaveLength(1);
  }, 10_000);

  it("Y there opens the message box: the reply shows in the window and over the agent's head, and is spoken when voice replies are on", async () => {
    const spoken: string[] = [];
    class Utterance {
      lang = "";
      voice: unknown = null;
      constructor(readonly text: string) {}
    }
    vi.stubGlobal("SpeechSynthesisUtterance", Utterance);
    vi.stubGlobal("speechSynthesis", { getVoices: () => [{ lang: "en-IN" }], cancel: () => undefined, speak: (u: Utterance) => spoken.push(`${u.lang}:${u.text}`) });
    useOffice.setState({ voiceReplies: true });
    const net = await openOffice();
    aimAt("Backend Builder");
    fireEvent.keyDown(window, { code: "KeyE", key: "e" });
    await screen.findByRole("dialog", { name: "Backend Builder's computer" });
    fireEvent.keyDown(window, { code: "KeyY", key: "y" });
    const chat = await screen.findByRole("dialog", { name: "Message Backend Builder" });
    fireEvent.change(within(chat).getByRole("textbox", { name: "Your message" }), { target: { value: "use the second test" } });
    fireEvent.click(within(chat).getByRole("button", { name: "Send" }));
    expect((await within(chat).findByRole("region", { name: "Backend Builder says" })).textContent).toContain("Reading calc.py now.");
    expect(within(chat).getByText("Added to its next step.")).toBeTruthy();
    expect(net.to(`POST /v1/agents/${BB}/chat`)[0]!.body).toEqual({ text: "use the second test" });
    expect(useOffice.getState().replies["Backend Builder"]?.text).toBe("Reading calc.py now.");
    expect(spoken).toEqual(["en-IN:Reading calc.py now."]);
  });

  it("a chat that comes too fast (429) says to wait", async () => {
    await openOffice(routes([[`POST /v1/agents/${BB}/chat`, new Status(429, { code: "runtime.rate_limited", status: 429, detail: "slow down" })]]));
    act(() => useOffice.getState().open({ kind: "chat", agent: "Backend Builder" }));
    const chat = await screen.findByRole("dialog", { name: "Message Backend Builder" });
    fireEvent.change(within(chat).getByRole("textbox"), { target: { value: "hi" } });
    fireEvent.click(within(chat).getByRole("button", { name: "Send" }));
    expect((await within(chat).findByRole("alert")).textContent).toBe("You are writing too fast. Wait a moment and send again.");
  });
});

describe("H, T and I", () => {
  it("H asks for an optional note and flags the agent she is at; it stops and asks her (POST /flag)", async () => {
    const net = await openOffice();
    aimAt("Backend Builder");
    fireEvent.keyDown(window, { code: "KeyH", key: "h" });
    const dialog = await screen.findByRole("dialog", { name: "Something is wrong with Backend Builder's work" });
    fireEvent.change(within(dialog).getByRole("textbox", { name: "What is wrong (optional)" }), { target: { value: "wrong file" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Stop and ask me" }));
    expect((await within(dialog).findByRole("status")).textContent).toContain("Backend Builder stopped.");
    expect(net.to(`POST /v1/agents/${BB}/flag`)[0]!.body).toEqual({ note: "wrong file" });
  });

  it("T held listens with the browser's speech recognition; letting go sends what she said to the agent she is at", async () => {
    const recs: { lang: string; onresult: ((e: unknown) => void) | null; onend: (() => void) | null; started: boolean }[] = [];
    class Rec {
      lang = "";
      interimResults = true;
      continuous = false;
      onresult: ((e: unknown) => void) | null = null;
      onerror: ((e: unknown) => void) | null = null;
      onend: (() => void) | null = null;
      started = false;
      constructor() {
        recs.push(this);
      }
      start() {
        this.started = true;
      }
      stop() {
        this.onresult?.({ results: [[{ transcript: "how is it going" }]] });
        this.onend?.();
      }
    }
    vi.stubGlobal("SpeechRecognition", Rec);
    const net = await openOffice();
    aimAt("Backend Builder");
    fireEvent.keyDown(window, { code: "KeyT", key: "t" });
    expect(recs).toHaveLength(1);
    expect([recs[0]!.started, recs[0]!.lang]).toEqual([true, "en-IN"]);
    expect(useOffice.getState().talking).toBe(true);
    expect(screen.getByText("Listening… let go of T to send to Backend Builder")).toBeTruthy();
    // Holding T does not start a second recognition.
    fireEvent.keyDown(window, { code: "KeyT", key: "t", repeat: true });
    expect(recs).toHaveLength(1);
    fireEvent.keyUp(window, { code: "KeyT", key: "t" });
    await waitFor(() => expect(net.to(`POST /v1/agents/${BB}/chat`)).toHaveLength(1));
    expect(net.to(`POST /v1/agents/${BB}/chat`)[0]!.body).toEqual({ text: "how is it going" });
    await waitFor(() => expect(useOffice.getState().replies["Backend Builder"]?.text).toBe("Reading calc.py now."));
    expect(useOffice.getState().talking).toBe(false);
  });

  it("T says so when there is no way to listen (no recognition, no Whisper), and when there is nobody to talk to", async () => {
    const net = await openOffice();
    fireEvent.keyDown(window, { code: "KeyT", key: "t" });
    expect((await screen.findByRole("alert")).textContent).toBe("Go to an agent (or look at one) to talk to it.");
    aimAt("Scribe");
    fireEvent.keyDown(window, { code: "KeyT", key: "t" });
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Speech to text is not available"));
    expect(net.calls.some((c) => c.path.endsWith("/chat"))).toBe(false);
  });

  it("I shows what the agent does in a card that leaves her walking; I again closes it", async () => {
    live = [{ agent: "Backend Builder", copy: 0, status: "working", run_id: codeV101.run.run_id, task_id: null, goal, last_line: "reading calc.py", temp: false, pinned: false, queued: 0 }];
    await openOffice();
    aimAt("Backend Builder");
    await waitFor(() => expect(useOffice.getState()).toBeTruthy());
    fireEvent.keyDown(window, { code: "KeyI", key: "i" });
    const card = await screen.findByRole("region", { name: "Watching Backend Builder" });
    await waitFor(() => expect(card.textContent).toContain("fix the bug in calc.py"), { timeout: 4000 });
    expect(card.textContent).toContain("reading calc.py");
    // Not a window: the office keys still work.
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.keyDown(window, { code: "KeyI", key: "i" });
    await waitFor(() => expect(screen.queryByRole("region", { name: "Watching Backend Builder" })).toBeNull());
  });
});

describe("commands, the phone, reconnecting", () => {
  it("/go moves her to the agent's desk when it is free; /call brings the agent to where she stands", async () => {
    const net = await openOffice(
      routes([
        ["POST /v1/commands", (c: Call) => ((c.body as { text: string }).text.startsWith("/go") ? { ok: true, kind: "go", result: { agent: "Scribe", available: true, status: "idle", reason: null }, message: "Going to Scribe (Front office); it is free." } : { ok: true, kind: "call", result: { agent: "Verifier", coming: true, available: true }, message: "Verifier is walking to you." })],
      ]),
    );
    const box = screen.getByRole("textbox", { name: "Commands and tasks" });
    fireEvent.change(box, { target: { value: "/go Scribe" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(useOffice.getState().glide).not.toBeNull());
    expect(net.to("POST /v1/commands")[0]!.body).toEqual({ text: "/go Scribe", business_id: "b_1" });
    act(() => useOffice.getState().setYou(5, 6));
    fireEvent.change(box, { target: { value: "/call Verifier" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(useOffice.getState().calls).toEqual([{ id: "call:Verifier:1", agent: "Verifier", x: 5, z: 6 }]));
    expect(screen.getByText("Verifier is walking to you.")).toBeTruthy();
  });

  it("the phone panel says how the Personal Assistant reaches her phone, never where; only an operator may send a test", async () => {
    const net = await openOffice(routes([["POST /v1/notify/test", { sent: true }]], true));
    fireEvent.click(screen.getByRole("button", { name: "Phone" }));
    const panel = await screen.findByRole("dialog", { name: "Your phone" });
    expect(await within(panel).findByText("Channel: Telegram")).toBeTruthy();
    expect(within(panel).getByText("Quiet hours: 22:00-08:00")).toBeTruthy();
    fireEvent.click(within(panel).getByRole("button", { name: "Send a test message" }));
    expect(await within(panel).findByText("A test message was sent.")).toBeTruthy();
    expect(net.to("POST /v1/notify/test")).toHaveLength(1);
  });

  it("without operator rights the phone panel has no test button", async () => {
    await openOffice(routes([], false));
    fireEvent.click(screen.getByRole("button", { name: "Phone" }));
    const panel = await screen.findByRole("dialog", { name: "Your phone" });
    await waitFor(() => expect(within(panel).getByText("Only an operator may send a test message.")).toBeTruthy());
    expect(within(panel).queryByRole("button", { name: "Send a test message" })).toBeNull();
  });

  it("shows 'reconnecting' while the server cannot be reached, and goes when it is back", async () => {
    let down = false;
    await openOffice(routes([["GET /v1/runs", () => (down ? new Status(503, { detail: "down" }) : [summary(codeWaiting.run)])]]));
    down = true;
    expect(await screen.findByText(/Reconnecting to the server… \(try 1\)/, undefined, { timeout: 5000 })).toBeTruthy();
    down = false;
    await waitFor(() => expect(screen.queryByText(/Reconnecting/)).toBeNull(), { timeout: 12_000 });
  }, 20_000);
});

describe("the agent's computer and the inbox", () => {
  it("Goal shows the goal board, criteria, step and drift check; Messages its messages and refusals", async () => {
    live = [{ agent: "Engineering Lead", copy: 0, status: "working", run_id: codeWaiting.run.run_id, task_id: null, goal: { ...goal, drift: "warn" }, last_line: "", temp: false, pinned: true, queued: 1 }];
    // An unfinished run, so the feed reads its events.
    const last = codeWaiting.events.at(-1)!;
    const events = [
      ...codeWaiting.events,
      { seq: last.seq + 1, at: last.at, kind: "message_sent", task_id: null, agent: "Engineering Lead", cause_seq: null, data: { from: "Engineering Lead", to: "Backend Builder", kind: "question", summary: "which test fails?" } },
      { seq: last.seq + 2, at: last.at, kind: "message_refused", task_id: null, agent: "Engineering Lead", cause_seq: null, data: { from: "Engineering Lead", to: "Content Writer", reason: "edge_not_allowed" } },
    ];
    await openOffice(routes([["GET /v1/runs", [summary(codeWaiting.run)]], [/^GET \/v1\/runs\/[^/]+\/events/, events], [/^GET \/v1\/runs\/[^/]+$/, codeWaiting.run]]));
    act(() => useOffice.getState().open({ kind: "agent", agent: "Engineering Lead", tab: "goal" }));
    const dialog = await screen.findByRole("dialog", { name: "Engineering Lead's computer" });
    await waitFor(() => expect(within(dialog).getByRole("tabpanel").textContent).toContain("fix the bug in calc.py"), { timeout: 4000 });
    const panel = within(dialog).getByRole("tabpanel");
    for (const text of ["the tests pass", "read calc.py", "Drifting", "Pinned to one task", "1 task waiting for this role"]) expect(panel.textContent).toContain(text);
    fireEvent.click(within(dialog).getByRole("tab", { name: "Messages" }));
    await waitFor(() => expect(within(dialog).getByRole("tabpanel").textContent).toContain("Engineering Lead may not message Content Writer"));
    const msgs = within(dialog).getByRole("tabpanel");
    expect(msgs.textContent).toContain("Engineering Lead → Backend Builder");
    expect(msgs.textContent).toContain("which test fails?");
    expect(msgs.textContent).toContain("Question");
  });

  it("a recovery approval is a yes or no", async () => {
    const ap = { approval_id: "ap_r", goal_id: null, run_id: codeV101.run.run_id, step_id: codeV101.run.tasks.find((t) => t.agent === "Backend Builder")!.task_id, kind: "recovery", title: "The terminal restarted. Run fs.edit again?", detail: "It was a change, so it waits for you.", payload: {}, status: "pending", created_at: "2026-12-30T01:00:00Z" };
    const net = await openOffice(routes([["GET /v1/agents/approvals", [ap]], ["POST /v1/agents/approvals/ap_r/decision", { status: "approved" }]]));
    act(() => useOffice.getState().open({ kind: "agent", agent: "Backend Builder", tab: "approvals" }));
    const dialog = await screen.findByRole("dialog", { name: "Backend Builder's computer" });
    const card = await within(dialog).findByRole("article", { name: ap.title });
    expect(within(card).getByText("It was a change, so it waits for you.")).toBeTruthy();
    fireEvent.click(within(card).getByRole("button", { name: "Yes" }));
    await waitFor(() => expect(net.to("POST /v1/agents/approvals/ap_r/decision")[0]!.body).toEqual({ decision: "approve" }));
    fireEvent.click(within(card).getByRole("button", { name: "No" }));
    await waitFor(() => expect(net.to("POST /v1/agents/approvals/ap_r/decision")[1]!.body).toEqual({ decision: "reject" }));
  });

  it("the inbox lists the dropped files: download in their own format, and mark them read", async () => {
    const reports = [{ id: "rep_1", run_id: codeV101.run.run_id, agent: "Scribe", title: "Weekly summary", format: "pdf", created_at: "2026-12-30T01:00:00Z", read: false }];
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => undefined }));
    const net = await openOffice(routes([["GET /v1/reports", () => reports], ["GET /v1/reports/rep_1", "%PDF"], ["POST /v1/reports/rep_1/read", () => ((reports[0]!.read = true), { id: "rep_1", read: true })]]));
    fireEvent.click(screen.getByRole("button", { name: /^Inbox/ }));
    const inbox = await screen.findByRole("dialog", { name: "Your inbox" });
    const files = await within(inbox).findByRole("region", { name: "Files" });
    expect(files.textContent).toContain("Weekly summary");
    expect(files.textContent).toContain("From Scribe");
    fireEvent.click(within(files).getByRole("button", { name: "Download (PDF)" }));
    await waitFor(() => expect(net.to("GET /v1/reports/rep_1")).toHaveLength(1));
    await waitFor(() => expect(net.to("POST /v1/reports/rep_1/read")).toHaveLength(1));
    expect(useOffice.getState().read["report:rep_1"]).toBe(true);
    await waitFor(() => expect(within(files).queryByRole("button", { name: "Mark as read" })).toBeNull());
  });
});

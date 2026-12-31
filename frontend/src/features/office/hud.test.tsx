// The office's DOM in jsdom: the screen with the WebGL canvas stood in for (jsdom cannot draw),
// the status bar, prompt, command box, dock and keys card, an agent's computer (with approvals
// decided through the real endpoint) and the inbox. The scene itself is tested in scene.test.tsx.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { useState, type ReactNode } from "react";

import { initI18n } from "../../lib/i18n";
import { useSession } from "../../lib/session";
import { installFetch, type Call, type Routes } from "../../test/fetchMock";
import { renderAt } from "../../test/render";
import { catalog, code, codeWaiting, summary } from "./__fixtures__/fixtures";
import { AgentComputer, agentTabs } from "./hud/AgentComputer";
import { Aim, CommandBox, Dock, HelpCard, TopBar } from "./hud/Hud";
import { Inbox } from "./hud/Inbox";
import { buildOfficeLayout } from "./state/layout";
import { deriveOffice, runDocuments } from "./state/reducer";
import { rolesOf } from "./state/roles";
import { useOffice } from "./state/store";
import { registerOfficeStrings } from "./strings";

// jsdom cannot draw WebGL: the canvas is stood in for by a marker that hands the scene's trip
// callback to the test, and the WebGL check says yes.
const scene = vi.hoisted(() => ({ onTrip: null as null | ((id: string) => void), props: null as null | Record<string, unknown> }));
vi.mock("./scene/OfficeCanvas", () => ({
  supportsWebGL2: () => true,
  OfficeCanvas: (p: Record<string, unknown>) => {
    scene.onTrip = p.onTrip as (id: string) => void;
    scene.props = p;
    return <div data-testid="canvas" aria-label={String(p.label)} />;
  },
}));

const RUN = codeWaiting.run.run_id;
const routes = (over: Routes = []): Routes => [
  ...over,
  ["GET /v1/catalog", catalog],
  ["GET /v1/agents/approvals", codeWaiting.approvals],
  ["GET /v1/devices", { operator: false, desktop: { available: false, mode: "dry_run", paused: false, screen: null, drive_allowed: false, reason: "off" }, browser: { available: false, reason: "off", profile: null, url: null }, terminal: { available: false, sessions: [], reason: "off" }, editor: { available: false, command: null, reason: "off" }, workspace: { enabled: false, root_name: null } }],
  ["GET /v1/runs", [summary(codeWaiting.run)]],
  [/^GET \/v1\/runs\/[^/]+\/events/, codeWaiting.events],
  [/^GET \/v1\/runs\/[^/]+$/, codeWaiting.run],
  ["POST /v1/runs", { run_id: "run_new", root_task_id: "t_new", status: "working" }],
  [/^POST \/v1\/agents\/approvals\/[^/]+\/decision$/, { status: "approved" }],
  ["GET /v1/agents/live", []],
  ["GET /v1/voice", { stt: "browser", whisper_available: false, languages: ["en", "hi"] }],
  ["GET /v1/reports", []],
];

function wrap(ui: ReactNode, path = "/office") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  // The route checks for WebGL before loading the already mocked canvas.
  vi.stubGlobal("WebGL2RenderingContext", class {});
  initI18n("en");
  registerOfficeStrings();
  useSession.setState({ token: "t", businessId: "b_1", founderId: "f_1", language: "en" });
  useOffice.setState({ read: {}, introSeen: true, camera: { mode: "first", base: "first" }, muted: false, quality: "auto" });
  useOffice.getState().resetScene();
});
afterEach(() => vi.unstubAllGlobals());

describe("/office", () => {
  it("draws the office from the real runs: status counts, the canvas, the dock; E opens what is aimed at; Esc closes", async () => {
    const net = installFetch(routes());
    renderAt("/office");
    expect(await screen.findByTestId("canvas")).toBeTruthy();
    const status = await screen.findByRole("status", { name: "Office status" });
    await waitFor(() => expect(status.textContent).toContain("1 waiting for you"));
    expect(status.textContent).toContain("1 working");
    expect(status.textContent).not.toContain("Cannot reach");
    expect(net.to("GET /v1/runs").length).toBeGreaterThan(0);
    // Aim at the Backend Builder's desk (the scene does this from the camera): the prompt shows, E opens its computer.
    useOffice.getState().setTarget({ id: "desk:Backend Builder", kind: "agent", agent: "Backend Builder", x: 0, z: 0 });
    expect(await screen.findByText("Press E to see Backend Builder's computer")).toBeTruthy();
    fireEvent.keyDown(window, { code: "KeyE", key: "e" });
    const dialog = await screen.findByRole("dialog", { name: "Backend Builder's computer" });
    // It waits for her, so the Approvals tab is open, with the approval's own detail.
    expect(within(dialog).getByRole("tab", { name: /Approvals/ }).getAttribute("aria-selected")).toBe("true");
    expect(within(dialog).getByText(/Command: python -m pytest/)).toBeTruthy();
    fireEvent.keyDown(window, { code: "Escape", key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    // The inbox from its tray, and from the dock.
    useOffice.getState().setTarget({ id: "inbox", kind: "inbox", agent: null, x: 0, z: 0 });
    expect(await screen.findByText("Press E to open your inbox")).toBeTruthy();
    fireEvent.keyDown(window, { code: "KeyE", key: "e" });
    expect(await screen.findByRole("dialog", { name: "Your inbox" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: /^Inbox/ }));
    expect(await screen.findByRole("dialog", { name: "Your inbox" })).toBeTruthy();
  });

  it("the Keys button shows the keys and the rooms; / focuses the command box, where keys type instead", async () => {
    installFetch(routes());
    renderAt("/office");
    await screen.findByTestId("canvas");
    fireEvent.click(screen.getByRole("button", { name: "Keys" }));
    const help = await screen.findByRole("region", { name: "Keys" });
    for (const room of ["1 · Your office", "3 · Engineering hall", "7 · Device room and lounge"]) expect(within(help).getByText(room)).toBeTruthy();
    expect(within(help).getByText(/Tab \/ Shift\+Tab/)).toBeTruthy();
    expect(within(help).getByText(/E then P/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Keys" }));
    await waitFor(() => expect(screen.queryByRole("region", { name: "Keys" })).toBeNull());
    fireEvent.keyDown(window, { code: "Slash", key: "/" });
    const box = screen.getByRole("textbox", { name: "Commands and tasks" });
    expect(document.activeElement).toBe(box);
    // While typing, H and E are letters, not office keys.
    fireEvent.keyDown(box, { code: "KeyH", key: "h" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("a walk that ends in the scene is recorded: the document reaches the tray and the unread count", async () => {
    installFetch(routes([["GET /v1/runs", [summary(code.run)]], [/^GET \/v1\/runs\/[^/]+\/events/, code.events], [/^GET \/v1\/runs\/[^/]+$/, code.run], ["GET /v1/agents/approvals", []]]));
    renderAt("/office");
    // The run was already finished when the office opened: its documents are in the tray.
    const status = await screen.findByRole("status", { name: "Office status" });
    await waitFor(() => expect(status.textContent).toContain("3 unread"));
    fireEvent.click(screen.getByRole("button", { name: /^Inbox/ }));
    const dialog = await screen.findByRole("dialog", { name: "Your inbox" });
    const items = within(dialog).getAllByRole("button").filter((b) => b.textContent?.includes("fix the bug"));
    expect(items).toHaveLength(3);
    fireEvent.click(items[0]!);
    expect(await within(dialog).findByRole("link", { name: "Open the run in the Workbench" })).toBeTruthy();
    await waitFor(() => expect(status.textContent).toContain("2 unread"));
    expect(typeof scene.onTrip).toBe("function");
  });
});

describe("/office, a run that finishes while she watches", () => {
  it("its agents' walks are reported by the scene; a walk that never ends still reaches the tray after a minute", async () => {
    let runs: ReturnType<typeof summary>[] = [];
    installFetch(routes([["GET /v1/runs", () => runs], [/^GET \/v1\/runs\/[^/]+\/events/, code.events], [/^GET \/v1\/runs\/[^/]+$/, code.run], ["GET /v1/agents/approvals", []]]));
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      renderAt("/office");
      await screen.findByTestId("canvas");
      const status = await screen.findByRole("status", { name: "Office status" });
      runs = [summary(code.run)]; // it appears and finishes between two polls: all of it is live
      await vi.advanceTimersByTimeAsync(2500);
      await waitFor(() => expect(status.textContent).toContain("3 on the way"));
      // The scene reports the Backend Builder's walk to the tray: its report is in.
      const office = () => scene.props!.office as ReturnType<typeof deriveOffice>;
      const trip = office().agents["Backend Builder"]!.trip!;
      expect(trip.kind).toBe("deliver");
      act(() => scene.onTrip!(trip.id));
      await waitFor(() => expect(status.textContent).toContain("1 unread"));
      expect(status.textContent).toContain("2 on the way");
      // The others never arrive (say the tab was hidden): after a minute they are put in the tray.
      await vi.advanceTimersByTimeAsync(61_000);
      await waitFor(() => expect(status.textContent).toContain("3 unread"));
      expect(status.textContent).not.toContain("on the way");
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("windows over the office", () => {
  const question = { ...codeWaiting.approvals[0]!, kind: "question" as const, title: "Which folder should I use?", detail: "Pick the folder for the tests." };

  it("the view and the HUD behind an open window are inert; Esc in one of its fields leaves the field, the next Esc closes it", async () => {
    installFetch(routes([["GET /v1/agents/approvals", [question]]]));
    renderAt("/office");
    await screen.findByTestId("canvas");
    const hud = screen.getByTestId("office-hud");
    expect(hud.hasAttribute("inert")).toBe(false);
    act(() => useOffice.getState().setTarget({ id: "desk:Backend Builder", kind: "agent", agent: "Backend Builder", x: 0, z: 0 }));
    await screen.findByText("Press E to see Backend Builder's computer");
    fireEvent.keyDown(window, { code: "KeyE", key: "e" });
    const dialog = await screen.findByRole("dialog", { name: "Backend Builder's computer" });
    expect(hud.hasAttribute("inert")).toBe(true);
    expect(hud.contains(dialog)).toBe(false);
    const field = within(dialog).getByRole("textbox");
    field.focus();
    fireEvent.change(field, { target: { value: "tests/" } });
    fireEvent.keyDown(field, { code: "Escape", key: "Escape" });
    expect(screen.getByRole("dialog", { name: "Backend Builder's computer" })).toBe(dialog);
    expect(document.activeElement).toBe(dialog);
    expect((field as HTMLTextAreaElement).value).toBe("tests/");
    fireEvent.keyDown(document.activeElement!, { code: "Escape", key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(hud.hasAttribute("inert")).toBe(false);
  });

  it("the keys card and the graphics card take turns in their corner", async () => {
    installFetch(routes());
    renderAt("/office");
    await screen.findByTestId("canvas");
    fireEvent.click(screen.getByRole("button", { name: "Keys" }));
    expect(await screen.findByRole("region", { name: "Keys" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Graphics and sound" }));
    expect(await screen.findByRole("region", { name: "Graphics and sound" })).toBeTruthy();
    expect(screen.queryByRole("region", { name: "Keys" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Keys" }));
    expect(await screen.findByRole("region", { name: "Keys" })).toBeTruthy();
    expect(screen.queryByRole("region", { name: "Graphics and sound" })).toBeNull();
    // Closing one does not bring the other back.
    fireEvent.click(screen.getByRole("button", { name: "Keys" }));
    await waitFor(() => expect(screen.queryByRole("region", { name: "Keys" })).toBeNull());
    expect(screen.queryByRole("region", { name: "Graphics and sound" })).toBeNull();
  });
});

describe("the HUD pieces", () => {
  it("the status bar is read out when a count changes, not on a poll that changes nothing", async () => {
    const counts = { working: 2, waiting: 1, unread: 0, incoming: 0 };
    const { rerender } = wrap(<TopBar counts={counts} error={false} />);
    const bar = screen.getByRole("status", { name: "Office status" });
    const changes: MutationRecord[] = [];
    const watch = new MutationObserver((m) => changes.push(...m));
    watch.observe(bar, { subtree: true, childList: true, characterData: true, attributes: true });
    const again = (c: typeof counts, error = false) =>
      rerender(
        <QueryClientProvider client={new QueryClient()}>
          <MemoryRouter>
            <TopBar counts={c} error={error} />
          </MemoryRouter>
        </QueryClientProvider>,
      );
    // Polls give a new counts object with the same numbers: the live region is not touched.
    for (let i = 0; i < 5; i++) again({ ...counts });
    await new Promise((r) => setTimeout(r, 0));
    expect(changes).toHaveLength(0);
    again({ ...counts, waiting: 2 });
    await new Promise((r) => setTimeout(r, 0));
    expect(changes.length).toBeGreaterThan(0);
    expect(bar.textContent).toContain("2 waiting for you");
    watch.disconnect();
  });

  it("the status bar counts; the prompt names the agent or the inbox", () => {
    wrap(<TopBar counts={{ working: 3, waiting: 2, unread: 1, incoming: 4 }} error />);
    const s = screen.getByRole("status", { name: "Office status" });
    expect(s.textContent).toContain("3 working");
    expect(s.textContent).toContain("2 waiting for you");
    expect(s.textContent).toContain("1 unread");
    expect(s.textContent).toContain("4 on the way");
    expect(s.textContent).toContain("Cannot reach the server");
    useOffice.getState().setTarget({ id: "desk:Backend Builder", kind: "agent", agent: "Backend Builder", x: 0, z: 0 });
    wrap(<Aim />);
    expect(screen.getByText("Press E to see Backend Builder's computer")).toBeTruthy();
  });

  it("the dock opens the inbox, the keys and every founder screen and the Workbench", () => {
    const onInbox = vi.fn();
    const onHelp = vi.fn();
    wrap(<Dock unread={2} onInbox={onInbox} onHelp={onHelp} />);
    fireEvent.click(screen.getByRole("button", { name: /Inbox/ }));
    fireEvent.click(screen.getByRole("button", { name: "Keys" }));
    expect([onInbox.mock.calls.length, onHelp.mock.calls.length]).toEqual([1, 1]);
    const links = screen.getAllByRole("link").map((a) => a.getAttribute("href"));
    expect(links).toEqual(["/launch", "/studio/b_1/orders", "/studio/b_1", "/home", "/talk", "/hisaab", "/checks", "/agents", "/settings", "/workbench"]);
  });

  it("the keys card lists every key, the rooms and the commands", () => {
    const layout = buildOfficeLayout(catalog);
    wrap(<HelpCard rooms={layout.rooms.filter((r) => r.key !== null)} onClose={() => undefined} />);
    // Seventeen keys, and the seven numbered rooms in factory order.
    expect(screen.getAllByRole("listitem").length).toBe(17 + 7);
    for (const k of ["I: see what", "E then P", "E then Y", "T (hold)", "H: tell the agent", "/: the command box", "N: sound", "M: nearest agent"]) expect(screen.getByText(new RegExp(k.replace(/[()/]/g, "\\$&")))).toBeTruthy();
    expect(screen.getByText(/\/go \/call \/ask/)).toBeTruthy();
  });

  it("a plain task starts a run with her business, as before, and says so", async () => {
    const net = installFetch(routes());
    const onEffect = vi.fn();
    const ref = { current: null as HTMLInputElement | null };
    wrap(<CommandBox inputRef={ref} agents={[]} onEffect={onEffect} />);
    const box = screen.getByRole("textbox", { name: "Commands and tasks" });
    const send = screen.getByRole("button", { name: "Send" }) as HTMLButtonElement;
    expect(send.disabled).toBe(true);
    fireEvent.change(box, { target: { value: "  fix the bug in calc.py " } });
    fireEvent.click(send);
    await waitFor(() => expect(onEffect).toHaveBeenCalledWith({ kind: "run", runId: "run_new" }, "fix the bug in calc.py"));
    expect(net.to("POST /v1/runs")[0]!.body).toEqual({ text: "fix the bug in calc.py", business_id: "b_1" });
    expect(screen.getByRole("status").textContent).toBe("Started: fix the bug in calc.py");
    expect((box as HTMLInputElement).value).toBe("");
  });

  it("a slash command goes to POST /v1/commands; its message is shown, /go with an available agent moves her, a refusal is an alert", async () => {
    const answers: Record<string, unknown> = {
      "/go Backend Builder": { ok: true, kind: "go", result: { agent: "Backend Builder", room: "engineering", bay: "build", available: true, status: "idle", reason: null }, message: "Going to Backend Builder (Engineering hall, build bay); it is free." },
      "/go Verifier": { ok: true, kind: "go", result: { agent: "Verifier", available: false, status: "paused", reason: "paused" }, message: "Verifier is paused." },
      "/go Nobody": { ok: false, kind: "go", result: {}, message: "there is no agent called 'Nobody'" },
      "/call Verifier": { ok: true, kind: "call", result: { agent: "Verifier", coming: true, available: true }, message: "Verifier is walking to you." },
    };
    const net = installFetch([["POST /v1/commands", (c: Call) => answers[(c.body as { text: string }).text]]]);
    const onEffect = vi.fn();
    wrap(<CommandBox inputRef={{ current: null }} agents={["Backend Builder", "Verifier"]} onEffect={onEffect} />);
    const box = screen.getByRole("textbox", { name: "Commands and tasks" });
    const run = async (text: string) => {
      fireEvent.change(box, { target: { value: text } });
      fireEvent.click(screen.getByRole("button", { name: "Send" }));
      await waitFor(() => expect(net.to("POST /v1/commands").at(-1)?.body).toEqual({ text, business_id: "b_1" }));
    };
    await run("/go Backend Builder");
    await waitFor(() => expect(onEffect).toHaveBeenLastCalledWith({ kind: "go", agent: "Backend Builder" }, "/go Backend Builder"));
    expect(screen.getByRole("status").textContent).toBe("Going to Backend Builder (Engineering hall, build bay); it is free.");
    await run("/go Verifier");
    await waitFor(() => expect(onEffect).toHaveBeenLastCalledWith({ kind: "none" }, "/go Verifier"));
    expect(screen.getByRole("status").textContent).toBe("Verifier is paused.");
    await run("/call Verifier");
    await waitFor(() => expect(onEffect).toHaveBeenLastCalledWith({ kind: "call", agent: "Verifier" }, "/call Verifier"));
    await run("/go Nobody");
    expect((await screen.findByRole("alert")).textContent).toBe("there is no agent called 'Nobody'");
  });

  it("autocompletes the commands, then the catalogue's agent names; Tab takes the picked one", () => {
    installFetch([]);
    wrap(<CommandBox inputRef={{ current: null }} agents={catalog.agents.map((a) => a.name)} onEffect={() => undefined} />);
    const box = screen.getByRole("textbox", { name: "Commands and tasks" });
    fireEvent.change(box, { target: { value: "/g" } });
    const list = screen.getByRole("listbox", { name: "Suggestions" });
    expect(within(list).getAllByRole("option").map((o) => o.textContent)).toEqual(["/go", "/goals", "/gemini"]);
    fireEvent.keyDown(box, { key: "Tab" });
    expect((box as HTMLInputElement).value).toBe("/go ");
    fireEvent.change(box, { target: { value: "/go ba" } });
    expect(within(screen.getByRole("listbox")).getAllByRole("option").map((o) => o.textContent)).toEqual(["/go Backend Builder"]);
    fireEvent.keyDown(box, { key: "Tab" });
    expect((box as HTMLInputElement).value).toBe("/go Backend Builder");
    expect(screen.queryByRole("listbox")).toBeNull();
  });
});

describe("an agent's computer", () => {
  const office = deriveOffice({ catalog, runs: [summary(codeWaiting.run)], details: { [RUN]: codeWaiting.run }, events: { [RUN]: codeWaiting.events }, approvals: codeWaiting.approvals, history: {}, seen: { trips: new Set(), delivered: new Set(), read: new Set() } });
  const coder = catalog.agents.find((a) => a.name === "Backend Builder")!;

  it("has device tabs only for the devices its tools use", () => {
    const tabs = (n: string, operator = true) => agentTabs(catalog.agents.find((a) => a.name === n), operator);
    const base = ["run", "goal", "messages", "approvals"];
    expect(tabs("Backend Builder")).toEqual([...base, "terminal", "prompt"]);
    // Its computer tools are granted per task, and still give it a screen.
    expect(tabs("QA Tester")).toEqual([...base, "screen", "browser", "terminal", "prompt"]);
    expect(tabs("Market Researcher")).toEqual([...base, "browser", "prompt"]);
    expect(tabs("Personal Assistant")).toEqual([...base, "prompt"]);
    // The browser's page is for operators only.
    expect(tabs("Market Researcher", false)).toEqual([...base, "prompt"]);
    expect(tabs("QA Tester", false)).toEqual([...base, "screen", "terminal", "prompt"]);
  });

  it("Approve and Decline call the real decision endpoint for that approval", async () => {
    const net = installFetch(routes());
    const ap = codeWaiting.approvals[0]!;
    wrap(<AgentComputer name="Backend Builder" activity={office.agents["Backend Builder"]} agent={coder} run={codeWaiting.run} events={codeWaiting.events} approvals={codeWaiting.approvals} operator onClose={() => undefined} />);
    const card = screen.getByRole("article", { name: ap.title });
    // The approval's own detail, as the server words it.
    expect(within(card).getByText(/Command: python -m pytest -q -p no:cacheprovider test_calc.py/)).toBeTruthy();
    fireEvent.click(within(card).getByRole("button", { name: /Run command/ }));
    await waitFor(() => expect(net.to(`POST /v1/agents/approvals/${ap.approval_id}/decision`)).toHaveLength(1));
    expect(net.to(`POST /v1/agents/approvals/${ap.approval_id}/decision`)[0]!.body).toEqual({ decision: "approve" });
    fireEvent.click(within(card).getByRole("button", { name: /Decline/ }));
    await waitFor(() => expect(net.to(`POST /v1/agents/approvals/${ap.approval_id}/decision`)).toHaveLength(2));
    expect(net.to(`POST /v1/agents/approvals/${ap.approval_id}/decision`)[1]!.body).toEqual({ decision: "reject" });
  });

  it("Run shows the request, its task, spend and steps, with a link to the Workbench; arrows move between tabs", () => {
    installFetch(routes());
    wrap(<AgentComputer name="Backend Builder" activity={office.agents["Backend Builder"]} agent={coder} run={codeWaiting.run} events={codeWaiting.events} approvals={[]} operator onClose={() => undefined} />);
    const run = screen.getByRole("tab", { name: "Run" });
    expect(run.getAttribute("aria-selected")).toBe("true");
    const panel = screen.getByRole("tabpanel");
    expect(within(panel).getByText(codeWaiting.run.text)).toBeTruthy();
    const steps = within(panel).getByRole("region", { name: "Steps" });
    expect(within(steps).getAllByRole("listitem").length).toBeGreaterThan(5);
    expect(steps.textContent).toContain("fs.edit");
    expect(within(panel).getByRole("link", { name: "Open this run in the Workbench" }).getAttribute("href")).toBe(`/workbench/runs/${RUN}`);
    fireEvent.keyDown(run, { key: "ArrowLeft" });
    expect(screen.getByRole("tab", { name: "Prompt" }).getAttribute("aria-selected")).toBe("true");
    expect(document.activeElement).toBe(screen.getByRole("tab", { name: "Prompt" }));
    expect(screen.getByLabelText("System prompt").textContent).toBe(coder.prompt);
    fireEvent.click(screen.getByRole("tab", { name: "Approvals" }));
    expect(screen.getByText("Nothing from Backend Builder is waiting for you.")).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: "Terminal" }));
    expect(screen.getByRole("heading", { name: "Terminal" })).toBeTruthy(); // the Workbench's own screen
  });

  it("says so when the agent has no task yet", () => {
    installFetch(routes());
    wrap(<AgentComputer name="Content Writer" activity={office.agents["Content Writer"]} agent={catalog.agents.find((a) => a.name === "Content Writer")} run={undefined} events={[]} approvals={[]} operator onClose={() => undefined} />);
    expect(screen.getByText("Content Writer has not worked on a run yet.")).toBeTruthy();
  });
});

describe("the inbox", () => {
  const docs = runDocuments(code.run, code.events, rolesOf(catalog)).map((d, i) => ({ ...d, delivered: i !== 2 }));

  it("lists the documents in the tray, newest first, and those on their way; opens one", () => {
    const onOpen = vi.fn();
    const { rerender } = wrap(<Inbox documents={docs} read={{ [docs[1]!.id]: true }} open={undefined} onOpen={onOpen} onClose={() => undefined} />);
    expect(screen.getByRole("region", { name: "On the way" }).textContent).toContain(`${docs[2]!.agent}`);
    const list = screen.getByRole("list", { name: "Your inbox" });
    const items = within(list).getAllByRole("button");
    expect(items).toHaveLength(2);
    expect(items[0]!.textContent).toContain("New");
    expect(items[1]!.textContent).not.toContain("New");
    fireEvent.click(items[0]!);
    expect(onOpen).toHaveBeenCalledWith(docs[0]!.id);
    rerender(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <Inbox documents={docs} read={{}} open={docs[0]!.id} onOpen={onOpen} onClose={() => undefined} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const doc = screen.getByRole("article");
    expect(doc.textContent).toContain(String(code.run.answer));
    expect(doc.textContent).toContain(`From ${docs[0]!.agent}`);
    fireEvent.click(within(doc).getByRole("button", { name: /All documents/ }));
    expect(onOpen).toHaveBeenLastCalledWith(undefined);
  });

  it("a failed run's document says what failed; a canceled one says it was canceled", () => {
    const failed = { ...docs[0]!, failed: true, status: "failed", error: "the result did not pass verification", body: "This did not work." };
    const { unmount } = wrap(<Inbox documents={[failed]} read={{}} open={failed.id} onOpen={() => undefined} onClose={() => undefined} />);
    expect(screen.getByText(/What failed:/).parentElement!.textContent).toContain("the result did not pass verification");
    unmount();
    const canceled = { ...docs[0]!, failed: true, status: "canceled", error: null, body: "" };
    wrap(<Inbox documents={[canceled]} read={{}} open={canceled.id} onOpen={() => undefined} onClose={() => undefined} />);
    expect(screen.getByText("The run was canceled.")).toBeTruthy();
  });

  it("opening a document puts the focus on its title; going back puts it on that document's button", () => {
    function Tray() {
      const [open, setOpen] = useState<string | undefined>(undefined);
      return <Inbox documents={docs} read={{}} open={open} onOpen={setOpen} onClose={() => undefined} />;
    }
    wrap(<Tray />);
    const second = within(screen.getByRole("list", { name: "Your inbox" })).getAllByRole("button")[1]!;
    second.focus();
    fireEvent.click(second);
    const title = screen.getByRole("heading", { level: 3, name: docs[1]!.title });
    expect(document.activeElement).toBe(title);
    expect(screen.getByRole("article", { name: docs[1]!.title })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /All documents/ }));
    const back = within(screen.getByRole("list", { name: "Your inbox" })).getAllByRole("button")[1]!;
    expect(document.activeElement).toBe(back);
  });

  it("is empty with a word on how documents arrive", () => {
    wrap(<Inbox documents={[]} read={{}} open={undefined} onOpen={() => undefined} onClose={() => undefined} />);
    expect(screen.getByText(/When an agent finishes, it brings you one/)).toBeTruthy();
  });
});

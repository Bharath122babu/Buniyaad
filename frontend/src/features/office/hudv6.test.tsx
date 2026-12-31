// The office's newer DOM in jsdom, the canvas stood in for: the camera keys and their chip, sound
// on and off (M, the dock), the graphics and sound card (quality kept in localStorage), the intro's
// hint and its skip, the mission board (pick a run: its agents are framed and lit), a rack's device
// panel (the Workbench's own screens, the editor's status, who holds and waits), the edge arrow,
// the handover of her task to the Orchestrator, the racks given to the scene, and the chime when an
// approval comes in.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { initI18n } from "../../lib/i18n";
import { useSession } from "../../lib/session";
import { installFetch, type Routes } from "../../test/fetchMock";
import { renderAt } from "../../test/render";
import { catalog, code, codeWaiting, summary } from "./__fixtures__/fixtures";
import { setOfficeAudio, type OfficeAudio, type SoundKind } from "./audio/engine";
import type { RackState } from "./state/devices";
import { useOffice } from "./state/store";
import { registerOfficeStrings } from "./strings";

const scene = vi.hoisted(() => ({ props: null as null | Record<string, unknown> }));
vi.mock("./scene/OfficeCanvas", () => ({
  supportsWebGL2: () => true,
  OfficeCanvas: (p: Record<string, unknown>) => {
    scene.props = p;
    return <div data-testid="canvas" aria-label={String(p.label)} />;
  },
}));

const devices = (operator: boolean) => ({
  operator,
  desktop: { available: true, mode: "dry_run", paused: false, screen: null, drive_allowed: false, reason: null },
  browser: { available: false, reason: "no Chromium here", profile: null, url: null },
  terminal: { available: true, sessions: [] },
  editor: { available: false, command: null, reason: "VS Code 'code' command not found" },
  workspace: { enabled: true, root_name: "e2e-sample" },
});
const lease = { resource: "file:calc.py", holder_task: code.run.tasks.find((t) => t.agent === "Backend Builder")!.task_id, agent: "Backend Builder", fence: 1, expires_at: "2026-12-29T00:00:00Z" };

let approvals: unknown[] = [];
const routes = (over: Routes = [], operator = true): Routes => [
  ...over,
  ["GET /v1/catalog", catalog],
  ["GET /v1/agents/approvals", () => approvals],
  ["GET /v1/devices", devices(operator)],
  ["GET /v1/leases", [lease]],
  ["GET /v1/runs", [summary(codeWaiting.run)]],
  [/^GET \/v1\/runs\/[^/]+\/events/, codeWaiting.events],
  [/^GET \/v1\/runs\/[^/]+$/, codeWaiting.run],
  ["POST /v1/runs", { run_id: "run_new", root_task_id: "t_new", status: "working" }],
  ["GET /v1/agents/live", []],
  ["GET /v1/voice", { stt: "browser", whisper_available: false, languages: ["en", "hi"] }],
  ["GET /v1/reports", []],
];

let sounds: SoundKind[] = [];
const mockAudio = (): OfficeAudio => {
  let muted = false;
  return {
    unlock: () => undefined,
    unlocked: true,
    setMuted: (m) => {
      muted = m;
    },
    get muted() {
      return muted;
    },
    play: (kind) => {
      if (muted) return false;
      sounds.push(kind);
      return true;
    },
    dispose: () => undefined,
  };
};

beforeEach(() => {
  // The route checks for WebGL before loading the already mocked canvas.
  vi.stubGlobal("WebGL2RenderingContext", class {});
  localStorage.clear();
  initI18n("en");
  registerOfficeStrings();
  useSession.setState({ token: "t", businessId: "b_1", founderId: "f_1", language: "en" });
  useOffice.setState({ read: {}, introSeen: true, camera: { mode: "first", base: "first" }, muted: false, quality: "auto" });
  useOffice.getState().resetScene();
  approvals = [];
  sounds = [];
  setOfficeAudio(mockAudio());
});
afterEach(() => {
  setOfficeAudio(null);
  vi.unstubAllGlobals();
});

describe("/office: cameras, sound and settings", () => {
  it("V, O and F change the camera, and the chip says which; M and the dock turn sound off and on", async () => {
    approvals = codeWaiting.approvals;
    installFetch(routes());
    renderAt("/office");
    await screen.findByTestId("canvas");
    await waitFor(() => expect((scene.props!.office as { agents: Record<string, { kind: string }> }).agents["Backend Builder"]!.kind).toBe("waiting"));
    fireEvent.keyDown(window, { code: "KeyV", key: "v" });
    expect(await screen.findByText("Third person")).toBeTruthy();
    fireEvent.keyDown(window, { code: "KeyO", key: "o" });
    expect(await screen.findByText("Overview")).toBeTruthy();
    fireEvent.keyDown(window, { code: "KeyO", key: "o" });
    expect(await screen.findByText("Third person")).toBeTruthy();
    // F with nothing aimed at follows the agent waiting for her.
    fireEvent.keyDown(window, { code: "KeyF", key: "f" });
    expect(await screen.findByText("Following Backend Builder")).toBeTruthy();
    // A walking key comes back.
    fireEvent.keyDown(window, { code: "KeyW", key: "w" });
    fireEvent.keyUp(window, { code: "KeyW", key: "w" });
    act(() => useOffice.getState().cameraKey("move"));
    await waitFor(() => expect(screen.queryByText("Following Backend Builder")).toBeNull());
    // Sound: N, then the dock's button.
    const dock = screen.getByRole("navigation", { name: "Go to" });
    expect(within(dock).getByRole("button", { name: "Sound on" }).getAttribute("aria-pressed")).toBe("true");
    fireEvent.keyDown(window, { code: "KeyN", key: "n" });
    expect(useOffice.getState().muted).toBe(true);
    fireEvent.click(within(dock).getByRole("button", { name: "Sound off" }));
    expect(useOffice.getState().muted).toBe(false);
  });

  it("the graphics and sound card picks the quality tier, kept for the next visit", async () => {
    installFetch(routes());
    renderAt("/office");
    await screen.findByTestId("canvas");
    fireEvent.click(screen.getByRole("button", { name: "Graphics and sound" }));
    const card = await screen.findByRole("region", { name: "Graphics and sound" });
    const auto = within(card).getByRole("radio", { name: "Auto (now Medium)" }) as HTMLInputElement;
    expect(auto.checked).toBe(true);
    fireEvent.click(within(card).getByRole("radio", { name: "Low" }));
    expect(useOffice.getState().quality).toBe("low");
    expect(JSON.parse(localStorage.getItem("ff-office")!).state.quality).toBe("low");
    const sound = within(card).getByRole("group", { name: "Sound" });
    fireEvent.click(within(sound).getByRole("button", { name: "Off" }));
    expect(useOffice.getState().muted).toBe(true);
    // Voice replies: off until she turns them on, kept for the next visit.
    const voice = within(card).getByRole("group", { name: "Voice replies" });
    expect(within(voice).getByRole("button", { name: "Off" }).getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(within(voice).getByRole("button", { name: "On" }));
    expect(useOffice.getState().voiceReplies).toBe(true);
    expect(JSON.parse(localStorage.getItem("ff-office")!).state.voiceReplies).toBe(true);
    fireEvent.click(within(card).getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("region", { name: "Graphics and sound" })).toBeNull());
  });

  it("the first visit opens with the intro; any key skips it and it is not shown again", async () => {
    useOffice.setState({ introSeen: false });
    useOffice.getState().resetScene();
    installFetch(routes());
    renderAt("/office");
    expect(await screen.findByText("Press any key to skip")).toBeTruthy();
    const body = document.body;
    // A modifier alone and a browser shortcut leave the intro playing.
    fireEvent.keyDown(body, { code: "ShiftLeft", key: "Shift", shiftKey: true });
    fireEvent.keyDown(body, { code: "KeyR", key: "r", ctrlKey: true });
    expect(useOffice.getState().camera.mode).toBe("intro");
    // I skips it, and only that: the look card does not open, and holding I does not toggle it.
    useOffice.getState().setTarget({ id: "desk:Backend Builder", kind: "agent", agent: "Backend Builder", x: 0, z: 0 });
    fireEvent.keyDown(body, { code: "KeyI", key: "i" });
    fireEvent.keyDown(body, { code: "KeyI", key: "i", repeat: true });
    await waitFor(() => expect(screen.queryByText("Press any key to skip")).toBeNull());
    expect(useOffice.getState().peek).toBeNull();
    fireEvent.keyUp(body, { code: "KeyI", key: "i" });
    // The next press of I is the office's.
    fireEvent.keyDown(body, { code: "KeyI", key: "i" });
    expect(await screen.findByRole("region", { name: "Watching Backend Builder" })).toBeTruthy();
    expect(JSON.parse(localStorage.getItem("ff-office")!).state.introSeen).toBe(true);
  });

  it("Tab and Esc skip the intro too, and do nothing else (no focus moves, no mute from M)", async () => {
    for (const [code, key] of [["Tab", "Tab"], ["Escape", "Escape"], ["KeyM", "m"]] as const) {
      useOffice.setState({ introSeen: false });
      useOffice.getState().resetScene();
      installFetch(routes());
      renderAt("/office");
      await screen.findByText("Press any key to skip");
      const ev = new KeyboardEvent("keydown", { code, key, bubbles: true, cancelable: true });
      act(() => void document.body.dispatchEvent(ev));
      expect(useOffice.getState().camera.mode, code).toBe("first");
      expect(ev.defaultPrevented, code).toBe(true);
      expect(useOffice.getState().muted, code).toBe(false);
      expect(await screen.findByText("Click to walk around")).toBeTruthy();
      cleanup();
    }
  });

  it("an approval that comes in while she is here chimes; the ones already waiting do not", async () => {
    approvals = codeWaiting.approvals;
    installFetch(routes());
    renderAt("/office");
    await screen.findByTestId("canvas");
    const status = await screen.findByRole("status", { name: "Office status" });
    await waitFor(() => expect(status.textContent).toContain("1 waiting for you"));
    expect(sounds).not.toContain("chime");
    approvals = [...codeWaiting.approvals, { ...codeWaiting.approvals[0]!, approval_id: "ap_new" }];
    await waitFor(() => expect(status.textContent).toContain("2 waiting for you"), { timeout: 5000 });
    expect(sounds.filter((s) => s === "chime")).toHaveLength(1);
  });
});

describe("/office: the mission board, the racks, the arrow and the handover", () => {
  it("E at the mission board lists the runs; picking one frames and lights its agents; Stop takes the light off", async () => {
    approvals = codeWaiting.approvals;
    installFetch(routes());
    renderAt("/office");
    await screen.findByTestId("canvas");
    act(() => useOffice.getState().setTarget({ id: "mission", kind: "mission", agent: null, x: 0, z: 0 }));
    expect(await screen.findByText("Press E to open the mission board")).toBeTruthy();
    fireEvent.keyDown(window, { code: "KeyE", key: "e" });
    const dialog = await screen.findByRole("dialog", { name: "Mission board" });
    const active = within(dialog).getByRole("region", { name: "Active" });
    expect(within(active).getByText(codeWaiting.run.text)).toBeTruthy();
    expect(within(active).getByText("1 waiting for you")).toBeTruthy();
    expect(within(active).getByText(/Agents: Orchestrator, Engineering Lead, Backend Builder/)).toBeTruthy();
    fireEvent.click(within(active).getByRole("button", { name: "Show its agents" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Mission board" })).toBeNull());
    expect(useOffice.getState()).toMatchObject({ focusRun: codeWaiting.run.run_id, camera: { mode: "focus" } });
    expect(await screen.findByText("Run view")).toBeTruthy();
    fireEvent.keyDown(window, { code: "KeyE", key: "e" });
    const again = await screen.findByRole("dialog", { name: "Mission board" });
    expect(within(again).getByRole("button", { name: "Shown" }).getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(within(again).getByRole("button", { name: "Stop lighting them up" }));
    expect(useOffice.getState().focusRun).toBeNull();
  });

  it("E at a rack opens its device panel: who holds it, and the Workbench's own screen; the editor's status from /v1/devices", async () => {
    installFetch(routes());
    renderAt("/office");
    await screen.findByTestId("canvas");
    // The scene gets the racks: the editor rack is busy with the Backend Builder's file lease.
    await waitFor(() => expect((scene.props!.racks as RackState[]).find((r) => r.id === "editor")!.light).toBe("busy"));
    const racks = scene.props!.racks as RackState[];
    expect(racks.map((r) => r.light)).toEqual(["ready", "off", "ready", "busy"]);
    act(() => useOffice.getState().setTarget({ id: "rack:editor", kind: "rack", agent: null, rack: "editor", x: 0, z: 0 }));
    expect(await screen.findByText("Press E to open the Editor panel")).toBeTruthy();
    fireEvent.keyDown(window, { code: "KeyE", key: "e" });
    const dialog = await screen.findByRole("dialog", { name: "Editor rack" });
    expect(within(dialog).getByText("In use: Backend Builder")).toBeTruthy();
    expect(within(dialog).getByText("No editor: VS Code 'code' command not found")).toBeTruthy();
    expect(within(dialog).getByText("Workspace folder: e2e-sample")).toBeTruthy();
    expect(within(dialog).getByText("calc.py · Backend Builder")).toBeTruthy();
    fireEvent.keyDown(window, { code: "Escape", key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    act(() => useOffice.getState().setTarget({ id: "rack:terminal", kind: "rack", agent: null, rack: "terminal", x: 0, z: 0 }));
    fireEvent.keyDown(window, { code: "KeyE", key: "e" });
    const term = await screen.findByRole("dialog", { name: "Terminal rack" });
    // The Workbench's terminal screen, with its own title.
    expect(within(term).getByRole("heading", { level: 2, name: "Terminal rack" })).toBeTruthy();
    expect(within(term).getAllByRole("heading").length).toBeGreaterThan(1);
  });

  it("for a founder who is not an operator, no leases are read and the panel says why", async () => {
    const net = installFetch(routes([], false));
    renderAt("/office");
    await screen.findByTestId("canvas");
    await waitFor(() => expect(net.to("GET /v1/devices").length).toBeGreaterThan(0));
    act(() => useOffice.getState().setTarget({ id: "rack:desktop", kind: "rack", agent: null, rack: "desktop", x: 0, z: 0 }));
    fireEvent.keyDown(window, { code: "KeyE", key: "e" });
    const dialog = await screen.findByRole("dialog", { name: "Desktop rack" });
    expect(within(dialog).getByText("Who holds a device is shown to operators only.")).toBeTruthy();
    expect(net.to("GET /v1/leases")).toHaveLength(0);
  });

  it("the browser's page is asked for only for an operator: not from a rack, an agent's computer or the Workbench", async () => {
    const withBrowser = (operator: boolean) => ({ ...devices(operator), browser: { available: true, reason: null, profile: "default", url: null } });
    const state = { url: "https://example.com/", title: "Example", tabs: [], state_text: "a page" };
    const net = installFetch(routes([["GET /v1/devices", withBrowser(false)], ["GET /v1/devices/browser/state", state]], false));
    renderAt("/office");
    await screen.findByTestId("canvas");
    await waitFor(() => expect(net.to("GET /v1/devices").length).toBeGreaterThan(0));
    act(() => useOffice.getState().setTarget({ id: "rack:browser", kind: "rack", agent: null, rack: "browser", x: 0, z: 0 }));
    fireEvent.keyDown(window, { code: "KeyE", key: "e" });
    const rack = await screen.findByRole("dialog", { name: "Browser rack" });
    expect(within(rack).getByText("Only operators can see the browser agent's page and tabs.")).toBeTruthy();
    fireEvent.keyDown(window, { code: "Escape", key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    act(() => useOffice.getState().setTarget({ id: "desk:Market Researcher", kind: "agent", agent: "Market Researcher", x: 0, z: 0 }));
    fireEvent.keyDown(window, { code: "KeyE", key: "e" });
    const computer = await screen.findByRole("dialog", { name: "Market Researcher's computer" });
    expect(within(computer).queryByRole("tab", { name: "Browser" })).toBeNull();
    // An agent's computer may still be asked for the browser tab (a stale overlay): it is not shown.
    act(() => useOffice.getState().open({ kind: "agent", agent: "Market Researcher", tab: "browser" }));
    expect(within(await screen.findByRole("dialog", { name: "Market Researcher's computer" })).getByRole("tab", { name: "Run" }).getAttribute("aria-selected")).toBe("true");
    await new Promise((r) => setTimeout(r, 50));
    expect(net.to("GET /v1/devices/browser/state")).toHaveLength(0);
  });

  it("the Workbench's browser screen does not ask a non-operator's server for the page; an operator's does", async () => {
    const withBrowser = (operator: boolean) => ({ ...devices(operator), browser: { available: true, reason: null, profile: "default", url: null } });
    const state = { url: "https://example.com/", title: "Example", tabs: [], state_text: "a page" };
    let net = installFetch(routes([["GET /v1/devices", withBrowser(false)], ["GET /v1/devices/browser/state", state]], false));
    renderAt("/workbench/browser");
    expect(await screen.findByText("Only operators can see the browser agent's page and tabs.")).toBeTruthy();
    await new Promise((r) => setTimeout(r, 50));
    expect(net.to("GET /v1/devices/browser/state")).toHaveLength(0);
    cleanup();
    net = installFetch(routes([["GET /v1/devices", withBrowser(true)], ["GET /v1/devices/browser/state", state]], true));
    renderAt("/workbench/browser");
    expect(await screen.findByText("a page")).toBeTruthy();
    expect(net.to("GET /v1/devices/browser/state").length).toBeGreaterThan(0);
  });

  it("the edge arrow names the agent waiting for her; starting a task hands her paper to the Orchestrator", async () => {
    installFetch(routes());
    renderAt("/office");
    await screen.findByTestId("canvas");
    act(() => useOffice.getState().pointAt("Backend Builder", Math.PI, 50, 94));
    expect(await screen.findByRole("img", { name: "Backend Builder is waiting for you" })).toBeTruthy();
    fireEvent.change(screen.getByRole("textbox", { name: "Commands and tasks" }), { target: { value: "fix calc.py" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(useOffice.getState().handovers).toEqual(["run_new"]));
  });
});

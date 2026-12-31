// What draws again when the store changes, and what the office lets go of when she leaves. The
// player writes the aim's target and the edge arrow's place many times a second while she turns;
// only the crosshair's prompt and the arrow read them, so the 3D scene is not drawn again for them. The real screen and canvas component are
// mounted; only the WebGL canvas itself, drei's frame-rate monitor, the post-processing and the
// scene's insides are stood in for (jsdom has no WebGL), the scene by a counter of its renders.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";

import { useSession } from "../../lib/session";
import { installFetch } from "../../test/fetchMock";
import { renderAt } from "../../test/render";
import { catalog, codeWaiting, summary } from "./__fixtures__/fixtures";
import { setOfficeAudio, type OfficeAudio } from "./audio/engine";
import { watchContextLoss } from "./scene/OfficeCanvas";
import { useOffice } from "./state/store";

const counts = vi.hoisted(() => ({ scene: 0, gl: null as null | HTMLCanvasElement }));
vi.mock("@react-three/fiber", async (importOriginal) => {
  const { useEffect } = await import("react");
  return {
    ...(await importOriginal<typeof import("@react-three/fiber")>()),
    // The canvas element the renderer would draw on, handed to onCreated as react-three-fiber does.
    Canvas: function Canvas({ children, onCreated }: { children: ReactNode; onCreated?: (s: { gl: { domElement: HTMLCanvasElement } }) => void }) {
      useEffect(() => {
        counts.gl = document.createElement("canvas");
        onCreated?.({ gl: { domElement: counts.gl } });
      }, []); // eslint-disable-line react-hooks/exhaustive-deps
      return <div data-testid="webgl">{children}</div>;
    },
  };
});
vi.mock("@react-three/drei", async (importOriginal) => ({ ...(await importOriginal<typeof import("@react-three/drei")>()), PerformanceMonitor: () => null }));
vi.mock("./scene/Effects", () => ({ Effects: () => null }));
// Not memoised here: any render of the screen or the canvas that reaches the scene is counted.
vi.mock("./scene/OfficeScene", () => ({
  OfficeScene: function OfficeScene() {
    counts.scene += 1;
    return null;
  },
}));

const routes = () =>
  installFetch([
    ["GET /v1/catalog", catalog],
    ["GET /v1/agents/approvals", codeWaiting.approvals],
    ["GET /v1/devices", { operator: false, desktop: { available: false, mode: "dry_run", paused: false, screen: null, drive_allowed: false, reason: "off" }, browser: { available: false, reason: "off", profile: null, url: null }, terminal: { available: false, sessions: [], reason: "off" }, editor: { available: false, command: null, reason: "off" }, workspace: { enabled: false, root_name: null } }],
    ["GET /v1/runs", [summary(codeWaiting.run)]],
    [/^GET \/v1\/runs\/[^/]+\/events/, codeWaiting.events],
    [/^GET \/v1\/runs\/[^/]+$/, codeWaiting.run],
  ]);
let audio: OfficeAudio & { disposed: number };

beforeEach(() => {
  // A browser with WebGL 2 (the check makes a context and lets it go at once).
  vi.stubGlobal("WebGL2RenderingContext", class {});
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({ getExtension: () => null } as unknown as RenderingContext);
  useSession.setState({ token: "t", businessId: "b_1", founderId: "f_1", language: "en" });
  useOffice.setState({ read: {}, introSeen: true, camera: { mode: "first", base: "first" }, muted: false, quality: "auto" });
  useOffice.getState().resetScene();
  audio = {
    disposed: 0,
    unlock: () => undefined,
    unlocked: false,
    setMuted: () => undefined,
    muted: false,
    play: () => false,
    dispose: () => {
      audio.disposed += 1;
    },
  };
  setOfficeAudio(audio);
  counts.scene = 0;
});
afterEach(() => {
  cleanup();
  setOfficeAudio(null);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("the scene is not drawn again for the HUD", () => {
  it("turning (the aim's target and the edge arrow, many times a second) leaves the scene alone; the prompt and the arrow follow", async () => {
    routes();
    renderAt("/office");
    await screen.findByTestId("webgl");
    // Let the first polls settle: the scene draws for each new derived office, which is expected.
    await waitFor(() => expect(screen.getByRole("status", { name: "Office status" }).textContent).toContain("1 waiting for you"));
    await new Promise((r) => setTimeout(r, 100));
    const before = counts.scene;
    expect(before).toBeGreaterThan(0);
    const s = useOffice.getState();
    act(() => {
      for (let i = 0; i < 60; i++) {
        s.pointAt("Backend Builder", (i / 60) * Math.PI, 10 + i, 90);
        s.setTarget(i % 2 === 0 ? { id: "desk:Backend Builder", kind: "agent", agent: "Backend Builder", x: 0, z: 0 } : { id: "inbox", kind: "inbox", agent: null, x: 0, z: 0 });
      }
    });
    expect(useOffice.getState().attention?.left).toBe(69);
    expect(screen.getByRole("img", { name: "Backend Builder is waiting for you" })).toBeTruthy();
    expect(screen.getByText("Press E to open your inbox")).toBeTruthy();
    act(() => {
      s.pointAt(null);
      s.setTarget(null);
    });
    expect(screen.queryByRole("img", { name: "Backend Builder is waiting for you" })).toBeNull();
    expect(counts.scene).toBe(before);
  });
});

describe("leaving the office", () => {
  it("a lost WebGL context is reported while the office is open; leaving stops listening and closes the audio", async () => {
    routes();
    renderAt("/office");
    await screen.findByTestId("webgl");
    const gl = counts.gl!;
    const removed = vi.spyOn(gl, "removeEventListener");
    expect(audio.disposed).toBe(0);
    cleanup();
    expect(removed.mock.calls.map((c) => c[0])).toContain("webglcontextlost");
    expect(audio.disposed).toBe(1);
  });

  it("the canvas says when the context is lost (and keeps the browser from giving up on it), until told to stop", () => {
    const canvas = document.createElement("canvas");
    const lost = vi.fn();
    const stop = watchContextLoss(canvas, lost);
    const e = new Event("webglcontextlost", { cancelable: true });
    canvas.dispatchEvent(e);
    expect(lost).toHaveBeenCalledTimes(1);
    expect(e.defaultPrevented).toBe(true);
    stop();
    canvas.dispatchEvent(new Event("webglcontextlost", { cancelable: true }));
    expect(lost).toHaveBeenCalledTimes(1);
  });

  it("a lost context while she is here says the 3D view stopped, with Try again", async () => {
    routes();
    renderAt("/office");
    await screen.findByTestId("webgl");
    act(() => void counts.gl!.dispatchEvent(new Event("webglcontextlost", { cancelable: true })));
    expect(await screen.findByRole("heading", { name: "The 3D view stopped" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
  });
});

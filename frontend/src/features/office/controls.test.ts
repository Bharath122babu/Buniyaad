// The office's cameras, quality tiers and their effects, sound scheduling and engine (on a mock
// AudioContext), and the store's settings, camera keys and play marks.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Bloom, EffectComposer, ToneMapping, Vignette } from "@react-three/postprocessing";
import { ToneMappingMode } from "postprocessing";
import type { ReactElement } from "react";

import { catalog } from "./__fixtures__/fixtures";
import { MAX_TICKS_PER_S, createOfficeAudio } from "./audio/engine";
import { CLICK_GAP, HEAR_RADIUS, NEAR_RADIUS, STRIDE, WORD_PAUSE, distanceGain, newApprovals, panOf, stepsFor, typingTick } from "./audio/schedule";
import { INTRO_S, THIRD_BACK, WALL_GAP, blendShot, cameraKey, edgeArrow, firstPersonShot, focusShot, followShot, introShot, newShot, overviewShot, rayToWalls, shotGap, thirdPersonShot, type CamState } from "./player/camera";
import { EYE_HEIGHT } from "./player/controller";
import { keyAction } from "./player/interaction";
import { Effects, effectChain } from "./scene/Effects";
import { AUTO_START, QUALITY, effectiveTier, isQualitySetting, stepTier } from "./scene/quality";
import { buildOfficeLayout } from "./state/layout";
import { useOffice } from "./state/store";

const layout = buildOfficeLayout(catalog);

describe("camera keys", () => {
  const first: CamState = { mode: "first", base: "first" };
  it("V switches first and third person, and from any other view goes back to walking", () => {
    expect(cameraKey(first, "V")).toEqual({ mode: "third", base: "third" });
    expect(cameraKey({ mode: "third", base: "third" }, "V")).toEqual({ mode: "first", base: "first" });
    expect(cameraKey({ mode: "overview", base: "third" }, "V")).toEqual({ mode: "third", base: "third" });
  });
  it("F follows (when there is someone to follow) and F again comes back; O flies up and back", () => {
    expect(cameraKey(first, "F", true)).toEqual({ mode: "follow", base: "first" });
    expect(cameraKey(first, "F", false)).toBe(first);
    expect(cameraKey({ mode: "follow", base: "third" }, "F")).toEqual({ mode: "third", base: "third" });
    expect(cameraKey(first, "O")).toEqual({ mode: "overview", base: "first" });
    expect(cameraKey({ mode: "overview", base: "first" }, "O")).toEqual(first);
  });
  it("a walking key ends following, the overview and a focus; any key ends the intro, which O and F leave alone", () => {
    for (const m of ["follow", "overview", "focus"] as const) expect(cameraKey({ mode: m, base: "third" }, "move")).toEqual({ mode: "third", base: "third" });
    expect(cameraKey(first, "move")).toBe(first);
    expect(cameraKey({ mode: "intro", base: "first" }, "skip")).toEqual(first);
    expect(cameraKey({ mode: "intro", base: "first" }, "O").mode).toBe("intro");
    expect(cameraKey({ mode: "intro", base: "first" }, "F").mode).toBe("intro");
  });
  it("the keys V, F, O and M are the office's, except while typing or in a window", () => {
    const ctx = { overlay: false, typing: false, locked: false };
    const press = (code: string, key: string) => ({ code, key, shiftKey: false, ctrlKey: false, metaKey: false, altKey: false, repeat: false });
    expect(["KeyV", "KeyF", "KeyO", "KeyN"].map((c) => keyAction(press(c, ""), ctx))).toEqual([{ type: "camera", key: "V" }, { type: "camera", key: "F" }, { type: "camera", key: "O" }, { type: "mute" }]);
    expect(keyAction(press("KeyV", "v"), { ...ctx, typing: true })).toBeNull();
    expect(keyAction(press("KeyO", "o"), { ...ctx, overlay: true })).toBeNull();
  });
});

describe("camera shots", () => {
  const wall = { x1: 0, z1: 5, x2: 10, z2: 5.2 };
  it("finds the first wall along a ray, or the full distance when none is in the way", () => {
    expect(rayToWalls(5, 2, 0, 1, 10, [wall])).toBeCloseTo(3, 9);
    expect(rayToWalls(5, 2, 0, -1, 10, [wall])).toBe(10);
    expect(rayToWalls(12, 2, 0, 1, 10, [wall])).toBe(10);
  });
  it("first person looks from the eye along yaw and pitch", () => {
    const s = firstPersonShot(3, 4, 0, 0, newShot());
    expect([s.px, s.py, s.pz, s.tx, s.ty, s.tz]).toEqual([3, EYE_HEIGHT, 4, 3, EYE_HEIGHT, 3]);
  });
  it("third person sits behind her and over her head, pulled in short of a wall", () => {
    const open = thirdPersonShot(5, 1, 0, [], newShot());
    expect(open.pz - 1).toBeCloseTo(THIRD_BACK, 9);
    expect(open.py).toBeGreaterThan(EYE_HEIGHT);
    expect(open.tz).toBeLessThan(1); // looking ahead of her, north
    const near = thirdPersonShot(5, 4, 0, [wall], newShot());
    expect(near.pz).toBeCloseTo(5 - WALL_GAP, 9);
  });
  it("following stands behind the agent's back", () => {
    const s = followShot(5, 5, 0, [], newShot()); // the agent faces +z
    expect(s.pz).toBeLessThan(5);
    expect(s.tz).toBeGreaterThan(5);
  });
  it("the overview sees the whole floor from above the entrance; a focus frames the run's agents", () => {
    const o = overviewShot(layout, newShot());
    expect(o.py).toBeGreaterThan(layout.wallHeight * 5);
    expect([o.tx, o.tz]).toEqual([layout.width / 2, layout.depth * 0.45]);
    const pts = [layout.deskByAgent["Engineering Lead"]!.seat, layout.deskByAgent["Backend Builder"]!.seat];
    const f = focusShot(pts, newShot());
    expect(f.tx).toBeCloseTo((pts[0]!.x + pts[1]!.x) / 2, 9);
    expect(f.py).toBeGreaterThan(layout.wallHeight);
    expect(f.pz).toBeGreaterThan(f.tz);
  });
  it("the intro sweeps from high over the floor down to her eye at the entrance", () => {
    const a = introShot(layout, 0, newShot());
    const b = introShot(layout, 1, newShot());
    expect(a.py).toBeGreaterThan(10);
    expect([b.px, b.py, b.pz]).toEqual([layout.spawn.x, EYE_HEIGHT, layout.spawn.z]);
    expect(INTRO_S).toBeGreaterThan(3);
    const mid = introShot(layout, 0.5, newShot());
    expect(mid.py).toBeLessThan(a.py);
  });
  it("blends toward a shot and measures the gap", () => {
    const c = newShot();
    const t = { px: 10, py: 0, pz: 0, tx: 0, ty: 0, tz: -1 };
    blendShot(c, t, 0.5);
    expect(c.px).toBe(5);
    expect(shotGap(c, t)).toBe(5);
  });
  it("the edge arrow points to a waiting agent off screen, and not to one on screen", () => {
    const o = { angle: 0, left: 0, top: 0 };
    expect(edgeArrow(0.2, 0.3, false, o)).toBe(false);
    expect(edgeArrow(3, 0, false, o)).toBe(true);
    expect(o.angle).toBeCloseTo(Math.PI / 2, 9); // to the right
    expect(o.left).toBeCloseTo(97, 9);
    expect(o.top).toBeCloseTo(50, 9);
    // Behind the camera: mirrored, so it points the way to turn.
    expect(edgeArrow(0.5, 0, true, o)).toBe(true);
    expect(o.left).toBeLessThan(50);
    expect(edgeArrow(0, 0, true, o)).toBe(true);
    expect(o.top).toBeCloseTo(97, 9); // straight behind: the bottom edge
  });
});

describe("quality tiers", () => {
  it("Low has no post-processing and a pixel ratio of 1; Medium bloom; High bloom, vignette and room lamps", () => {
    expect(QUALITY.low).toMatchObject({ post: false, dpr: [1, 1], roomLights: false });
    expect(QUALITY.medium.post).toBe(true);
    expect(QUALITY.medium.bloom.intensity).toBeGreaterThan(0);
    expect(QUALITY.high).toMatchObject({ post: true, vignette: true, roomLights: true });
    expect(QUALITY.high.dpr[1]).toBeGreaterThan(QUALITY.medium.dpr[1]);
  });
  it("Medium and High end with ACES tone mapping (the composer turns the renderer's off); Low has no composer and keeps the canvas's own ACES", () => {
    expect(effectChain("low")).toEqual([]);
    expect(effectChain("medium")).toEqual(["bloom", "toneMapping"]);
    expect(effectChain("high")).toEqual(["bloom", "vignette", "toneMapping"]);
    expect(Effects({ tier: "low" })).toBeNull();
    for (const [tier, types] of [["medium", [Bloom, ToneMapping]], ["high", [Bloom, Vignette, ToneMapping]]] as const) {
      const composer = Effects({ tier }) as ReactElement<{ children: ReactElement<{ mode?: ToneMappingMode }>[] }>;
      expect(composer.type).toBe(EffectComposer);
      const effects = composer.props.children;
      expect(effects.map((e) => e.type)).toEqual(types);
      expect(effects.at(-1)!.props.mode).toBe(ToneMappingMode.ACES_FILMIC);
    }
  });
  it("steps one tier at a time within Low and High; a manual choice wins over auto", () => {
    expect(stepTier("medium", -1)).toBe("low");
    expect(stepTier("low", -1)).toBe("low");
    expect(stepTier("medium", 1)).toBe("high");
    expect(stepTier("high", 1)).toBe("high");
    expect(effectiveTier("auto", "low")).toBe("low");
    expect(effectiveTier("high", "low")).toBe("high");
    expect(AUTO_START).toBe("medium");
    expect(["auto", "low", "medium", "high", "ultra", 3].map(isQualitySetting)).toEqual([true, true, true, true, false, false]);
  });
});

describe("sound scheduling", () => {
  it("types in bursts: short gaps between keys and now and then a pause; a clock far behind starts again without a flood", () => {
    let i = 0;
    const seq = [0.5, 0.9, 0.1, 0.5];
    const rng = () => seq[i++ % seq.length]!;
    const c = { next: 0 };
    expect(typingTick(c, 0, rng)).toBe(true);
    const gap = c.next;
    expect(gap).toBeGreaterThanOrEqual(CLICK_GAP[0]);
    expect(gap).toBeLessThanOrEqual(WORD_PAUSE[1]);
    expect(typingTick(c, gap / 2, rng)).toBe(false);
    let clicks = 0;
    for (let t = 0; t < 10; t += 1 / 60) if (typingTick(c, t, Math.random)) clicks++;
    expect(clicks).toBeGreaterThan(10);
    expect(clicks).toBeLessThan(10 / CLICK_GAP[0]);
    // A minute later (a hidden tab): one late tick is skipped and the clock restarts from now.
    expect(typingTick(c, 70, rng)).toBe(false);
    expect(c.next).toBeGreaterThan(70);
  });
  it("is full loudness near, quieter with distance, silent far away; placed left or right of the listener", () => {
    expect(distanceGain(0.5)).toBe(1);
    expect(distanceGain(NEAR_RADIUS)).toBe(1);
    expect(distanceGain(6)).toBeGreaterThan(distanceGain(10));
    expect(distanceGain(HEAR_RADIUS)).toBe(0);
    // Looking north (yaw 0): east is right, west is left.
    expect(panOf(0, 0, 0, 5, 0)).toBeCloseTo(1, 9);
    expect(panOf(0, 0, 0, -5, 0)).toBeCloseTo(-1, 9);
    expect(panOf(0, 0, 0, 0, -5)).toBeCloseTo(0, 9);
    expect(panOf(0, 0, Math.PI / 2, 0, -5)).toBeCloseTo(1, 9); // looking west, north is right
  });
  it("steps once per stride; a chime only for approvals that came in after the first look", () => {
    const s = { acc: 0 };
    expect(stepsFor(s, STRIDE / 2)).toBe(0);
    expect(stepsFor(s, STRIDE / 2)).toBe(1);
    expect(stepsFor(s, STRIDE * 2.5)).toBe(2);
    expect(newApprovals(null, ["a", "b"])).toEqual([]);
    expect(newApprovals(new Set(["a"]), ["a", "b"])).toEqual(["b"]);
    expect(newApprovals(new Set(["a", "b"]), ["a"])).toEqual([]);
  });
});

/** A small AudioContext stand-in that records the nodes made and the sources started. */
function mockContext() {
  const started: { kind: string; at: number }[] = [];
  const param = () => ({ value: 0, setValueAtTime: vi.fn(), exponentialRampToValueAtTime: vi.fn() });
  const node = (kind: string) => ({ kind, connect: vi.fn(), start: vi.fn((at = 0) => started.push({ kind, at })), stop: vi.fn(), gain: param(), pan: param(), frequency: param(), Q: param(), type: "", buffer: null as unknown });
  const ctx = {
    state: "running" as AudioContextState,
    currentTime: 1,
    sampleRate: 8000,
    destination: node("destination"),
    createGain: vi.fn(() => node("gain")),
    createStereoPanner: vi.fn(() => node("pan")),
    createBiquadFilter: vi.fn(() => node("filter")),
    createBufferSource: vi.fn(() => node("noise")),
    createOscillator: vi.fn(() => node("osc")),
    createBuffer: vi.fn((_c: number, n: number) => ({ getChannelData: () => new Float32Array(n) })),
    resume: vi.fn(() => Promise.resolve()),
    close: vi.fn(() => Promise.resolve()),
  };
  return { ctx, started };
}

describe("the sound engine (WebAudio, no files)", () => {
  it("makes no audio context until the first click or key press unlocks it", () => {
    const { ctx } = mockContext();
    const make = vi.fn(() => ctx as unknown as AudioContext);
    const a = createOfficeAudio(make);
    expect(a.play("click")).toBe(false);
    expect(make).not.toHaveBeenCalled();
    a.unlock();
    a.unlock();
    expect(make).toHaveBeenCalledTimes(1);
    expect(a.unlocked).toBe(true);
  });
  it("plays a click as filtered noise, a ding and a chime as tones, panned and as loud as asked", () => {
    const { ctx, started } = mockContext();
    const a = createOfficeAudio(() => ctx as unknown as AudioContext);
    a.unlock();
    expect(a.play("click", 0.5, -0.4)).toBe(true);
    expect(started.map((s) => s.kind)).toEqual(["noise"]);
    const gains = ctx.createGain.mock.results.map((r) => r.value as { gain: { value: number } });
    expect(gains.some((g) => g.gain.value === 0.5)).toBe(true);
    const pans = ctx.createStereoPanner.mock.results.map((r) => r.value as { pan: { value: number } });
    expect(pans.at(-1)!.pan.value).toBe(-0.4);
    started.length = 0;
    a.play("ding");
    expect(started.map((s) => s.kind)).toEqual(["osc", "osc"]);
    started.length = 0;
    a.play("chime");
    expect(started.map((s) => s.kind)).toEqual(["osc", "osc", "osc"]);
    // The chime's notes are spread out in time.
    expect(new Set(started.map((s) => s.at)).size).toBe(3);
  });
  it("muted, it makes nothing; a suspended context plays nothing until resumed; too many clicks a second are dropped", () => {
    const { ctx, started } = mockContext();
    let now = 0;
    const a = createOfficeAudio(() => ctx as unknown as AudioContext, () => now);
    a.unlock();
    a.setMuted(true);
    expect(a.play("ding")).toBe(false);
    a.setMuted(false);
    ctx.state = "suspended";
    expect(a.play("click")).toBe(false);
    a.unlock();
    expect(ctx.resume).toHaveBeenCalled();
    ctx.state = "running";
    let played = 0;
    for (let i = 0; i < MAX_TICKS_PER_S + 10; i++) if (a.play("click", 1)) played++;
    expect(played).toBe(MAX_TICKS_PER_S);
    now = 1.5;
    expect(a.play("click", 1)).toBe(true);
    expect(a.play("click", 0)).toBe(false); // silent: not worth a node
    expect(started.length).toBe(MAX_TICKS_PER_S + 1);
    a.dispose();
    expect(ctx.close).toHaveBeenCalled();
    expect(a.unlocked).toBe(false);
  });
});

describe("the office store", () => {
  beforeEach(() => {
    localStorage.clear();
    useOffice.setState({ introSeen: true, camera: { mode: "first", base: "first" }, quality: "auto", muted: false });
    useOffice.getState().resetScene();
  });
  afterEach(() => localStorage.clear());

  it("keeps quality, sound, the intro and the walking view across visits (and the read marks), nothing else", () => {
    const s = useOffice.getState();
    s.setQuality("low");
    s.setMuted(true);
    s.cameraKey("V");
    s.markPlayed("pkt:r:1");
    s.handover("r");
    const saved = JSON.parse(localStorage.getItem("ff-office")!).state;
    expect(saved).toEqual({ read: {}, quality: "low", muted: true, voiceReplies: false, introSeen: true, base: "third" });
  });

  it("a new visit forgets the scene's marks, the handovers and any focus; the first visit starts with the intro", () => {
    const s = useOffice.getState();
    s.markPlayed("g:r:2");
    s.handover("r2");
    s.focusOn("r2");
    expect(useOffice.getState().camera.mode).toBe("focus");
    s.resetScene();
    expect(useOffice.getState()).toMatchObject({ played: {}, handovers: [], focusRun: null, camera: { mode: "first" } });
    useOffice.setState({ introSeen: false });
    useOffice.getState().resetScene();
    expect(useOffice.getState().camera.mode).toBe("intro");
    useOffice.getState().seeIntro();
    expect(useOffice.getState()).toMatchObject({ introSeen: true, camera: { mode: "first" } });
  });

  it("F follows the agent given, and a walking key brings the camera back; focusing a run and clearing it", () => {
    const s = useOffice.getState();
    s.cameraKey("F", null);
    expect(useOffice.getState().camera.mode).toBe("first"); // nobody to follow
    s.cameraKey("F", "Backend Builder");
    expect(useOffice.getState()).toMatchObject({ camera: { mode: "follow" }, follow: "Backend Builder" });
    s.cameraKey("move");
    expect(useOffice.getState().camera.mode).toBe("first");
    s.focusOn("run_1");
    expect(useOffice.getState()).toMatchObject({ focusRun: "run_1", camera: { mode: "focus" } });
    s.focusOn(null);
    expect(useOffice.getState()).toMatchObject({ focusRun: null, camera: { mode: "first" } });
  });

  it("points the edge arrow only when it moved, and marks plays and handovers once", () => {
    const s = useOffice.getState();
    s.pointAt("Backend Builder", 1, 10, 20);
    const a = useOffice.getState().attention;
    s.pointAt("Backend Builder", 1.001, 10.1, 20.1);
    expect(useOffice.getState().attention).toBe(a);
    s.pointAt("Backend Builder", 2, 10, 20);
    expect(useOffice.getState().attention).not.toBe(a);
    s.pointAt(null);
    expect(useOffice.getState().attention).toBeNull();
    s.markPlayed("x");
    const p = useOffice.getState().played;
    s.markPlayed("x");
    expect(useOffice.getState().played).toBe(p);
    s.handover("r");
    s.handover("r");
    expect(useOffice.getState().handovers).toEqual(["r"]);
  });
});

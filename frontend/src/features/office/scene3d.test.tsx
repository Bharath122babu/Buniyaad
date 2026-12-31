// The new 3D objects as scene graph, without WebGL (@react-three/test-renderer), frames stepped by
// hand: the device room's racks and beams, task packets on the floor tracks, the plan boards, the
// route panel, the mission board, the Verifier's stamp, the beacon over a waiting agent, her paper
// to the Orchestrator, what the agents act out (thinking, stuck, a tapping foot, a refusal's head shake,
// the Orchestrator turned to its pod, the Orchestrator at its board), the chairs' pod colours, the cameras
// (third person, overview, follow, a run's focus, the intro), the edge arrow and typing sounds.
import { useMemo } from "react";
import { useThree } from "@react-three/fiber";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import ReactThreeTestRenderer from "@react-three/test-renderer";
import type { ReactThreeTest } from "@react-three/test-renderer";
import * as THREE from "three";

import type { Devices, Lease, Run, RunEvent } from "../../lib/api/runtime";
import { initI18n } from "../../lib/i18n";
import { catalog, code, codeWaiting, plan, replay, summary, type Recorded } from "./__fixtures__/fixtures";
import { setOfficeAudio, type OfficeAudio, type SoundKind } from "./audio/engine";
import { useIntroSkip } from "./player/useIntroSkip";
import { GESTURE_S } from "./scene/AgentModel";
import { CLOCK_HOUR, CLOCK_MINUTE } from "./scene/Environment";
import { createBus } from "./scene/bus";
import { PACKET_LINGER_S, PACKET_MAX_S, PACKET_WAIT_S, Packets, newFlight, stepFlight } from "./scene/Flow";
import { OfficeScene, type OfficeSceneProps } from "./scene/OfficeScene";
import { STAMP_S } from "./scene/Papers";
import { podColor, tierColor } from "./scene/palette";
import { rackStates } from "./state/devices";
import { buildOfficeLayout } from "./state/layout";
import { deriveOffice, type OfficeInput } from "./state/reducer";
import { useOffice } from "./state/store";
import { registerOfficeStrings } from "./strings";

const layout = buildOfficeLayout(catalog);
const none = { trips: new Set<string>(), delivered: new Set<string>(), read: new Set<string>(), played: new Set<string>() };

function input(runs: { run: Run; events: RunEvent[] }[], over: Partial<OfficeInput> = {}): OfficeInput {
  return {
    catalog,
    runs: runs.map((r) => summary(r.run)),
    details: Object.fromEntries(runs.map((r) => [r.run.run_id, r.run])),
    events: Object.fromEntries(runs.map((r) => [r.run.run_id, r.events])),
    approvals: [],
    history: {},
    seen: none,
    ...over,
  };
}
const seqOf = (rec: Recorded, kind: string, agent?: string, nth = 0) => rec.events.filter((e) => e.kind === kind && (agent === undefined || e.agent === agent))[nth]!.seq;
const walked = (rec: Recorded) => new Set(rec.events.filter((e) => e.kind === "delegated").map((e) => `handoff:${rec.run.run_id}:${e.seq}`));
const coderTask = code.run.tasks.find((t) => t.agent === "Backend Builder")!.task_id;
function withEvents(seq: number, extra: Omit<RunEvent, "seq" | "at" | "cause_seq">[]) {
  const r = replay(code, seq);
  const last = r.events[r.events.length - 1]!;
  return { run: r.run, events: [...r.events, ...extra.map((e, i) => ({ ...e, seq: last.seq + i + 1, at: last.at, cause_seq: null }))] };
}

type Renderer = Awaited<ReturnType<typeof ReactThreeTestRenderer.create>>;
type Node = ReactThreeTest.ReactThreeTestInstance;
async function frames(r: Renderer, n: number, dt: number) {
  for (let i = 0; i < n; i++) await r.advanceFrames(1, dt);
}
const byName = (root: Node, name: string) => root.findAll((n: Node) => (n.instance as THREE.Object3D | undefined)?.isObject3D === true && (n.instance as THREE.Object3D).name === name);
const one = (root: Node, name: string) => {
  const hits = byName(root, name);
  expect(hits, name).toHaveLength(1);
  return hits[0]!.instance as THREE.Object3D;
};
const named = (root: Node, re: RegExp) => root.findAll((n: Node) => re.test((n.instance as THREE.Object3D | undefined)?.name ?? "")).map((n) => n.instance as THREE.Object3D);

/** The scene with the office derived live from the store's marks, as useOfficeState does. */
function Live({ runs, over = {}, racks, player = false }: { runs: { run: Run; events: RunEvent[] }[]; over?: Partial<OfficeInput>; racks?: OfficeSceneProps["racks"]; player?: boolean }) {
  const trips = useOffice((s) => s.trips);
  const delivered = useOffice((s) => s.delivered);
  const played = useOffice((s) => s.played);
  const handovers = useOffice((s) => s.handovers);
  const office = useMemo(() => {
    const base = over.seen ?? none;
    const seen = { trips: new Set([...base.trips, ...Object.keys(trips)]), delivered: new Set([...base.delivered, ...Object.keys(delivered)]), read: base.read, played: new Set([...(base.played ?? []), ...Object.keys(played)]) };
    return deriveOffice(input(runs, { ...over, seen, handovers: over.handovers ?? handovers }));
  }, [runs, over, trips, delivered, played, handovers]);
  return (
    <OfficeScene
      layout={layout}
      office={office}
      racks={racks}
      shot={null}
      onTrip={(id) => useOffice.getState().completeTrip(Object.values(office.agents).find((a) => a.trip?.id === id)?.trip ?? { id, kind: "handoff", docIds: [] })}
      assets={false}
      player={player}
    />
  );
}

let sounds: { kind: SoundKind; gain: number }[] = [];
const mockAudio: OfficeAudio = {
  unlock: () => undefined,
  unlocked: true,
  setMuted: () => undefined,
  muted: false,
  play: (kind, gain = 1) => {
    sounds.push({ kind, gain });
    return true;
  },
  dispose: () => undefined,
};

beforeAll(() => {
  HTMLCanvasElement.prototype.getContext = (() => null) as unknown as HTMLCanvasElement["getContext"];
  initI18n("en");
  registerOfficeStrings();
});
beforeEach(() => {
  useOffice.setState({ introSeen: true, camera: { mode: "first", base: "first" } });
  useOffice.getState().resetScene();
  sounds = [];
  setOfficeAudio(mockAudio);
});
afterEach(() => setOfficeAudio(null));

describe("the device room", () => {
  const devices: Devices = {
    operator: true,
    desktop: { available: true, mode: "sandbox", paused: false, screen: null, drive_allowed: false, reason: null },
    browser: { available: false, reason: "no Chromium", profile: null, url: null },
    terminal: { available: true, sessions: [] },
    editor: { available: true, command: "code", reason: null },
    workspace: { enabled: true, root_name: "ws" },
  };
  const leases: Lease[] = [{ resource: "terminal:t2", holder_task: coderTask, agent: "Backend Builder", fence: 2, expires_at: "2026-12-29T00:00:00Z" }];

  it("draws a rack per device lit from the device status, a beam per lease, an amber dashed beam that crawls for a wait, and a red one for wait-die", async () => {
    const waits = [{ agent: "Test Engineer", runId: "r", taskId: "t", resource: "terminal:t2", holder: "Backend Builder", rule: "wait (older)" }];
    const dies = [{ id: "g:r:9", agent: "QA Tester", kind: "die" as const, resource: "desktop:0" }];
    const racks = rackStates(devices, leases, waits, dies);
    const r = await ReactThreeTestRenderer.create(<Live runs={[replay(code, 3)]} racks={racks} />);
    expect(one(r.scene, "rack-desktop").userData).toMatchObject({ light: "ready", mode: "sandbox" });
    expect(one(r.scene, "rack-browser").userData.light).toBe("off");
    expect(one(r.scene, "rack-terminal").userData).toMatchObject({ light: "busy", holders: 1, waiters: 1 });
    expect((one(r.scene, "rack-leds") as THREE.InstancedMesh).count).toBe(4 * 8 * 3);
    const held = one(r.scene, "beam-held-terminal-Backend Builder");
    const wait = one(r.scene, "beam-wait-terminal-Test Engineer") as THREE.Mesh;
    one(r.scene, "beam-die-desktop-QA Tester");
    // The held beam starts at the rack's light and ends over the Backend Builder's desk.
    const pos = (held as THREE.Mesh).geometry.getAttribute("instanceStart") as THREE.InterleavedBufferAttribute;
    const rack = layout.racks.find((x) => x.id === "terminal")!;
    expect(pos.getX(0)).toBeCloseTo(rack.light.x, 4);
    expect(pos.getY(0)).toBeCloseTo(rack.light.y, 4);
    expect(pos.getZ(0)).toBeCloseTo(rack.light.z, 4);
    const before = (wait.material as THREE.Material & { dashOffset: number }).dashOffset;
    await frames(r, 10, 1 / 30);
    expect((wait.material as THREE.Material & { dashOffset: number }).dashOffset).toBeLessThan(before);
    expect((wait.material as THREE.Material & { defines: Record<string, unknown> }).defines.USE_DASH).toBe("");
    // The LEDs of a busy rack blink: the colours change from one tenth of a second to the next.
    const leds = one(r.scene, "rack-leds") as THREE.InstancedMesh;
    const snap = () => Array.from(leds.instanceColor!.array as Float32Array).join(",");
    const a = snap();
    await frames(r, 4, 1 / 20);
    expect(snap()).not.toBe(a);
    await r.unmount();
  });
});

describe("task packets and the floor tracks", () => {
  it("a packet rides the Engineering Lead's walk to the Backend Builder's desk, in step with it, on the glowing tracks", async () => {
    const at = seqOf(code, "delegated", "Engineering Lead");
    // The Conductor's own packet (from the Orchestrator's desk) is played already.
    const first = `pkt:${code.run.run_id}:${seqOf(code, "delegated", "Conductor")}`;
    const r = await ReactThreeTestRenderer.create(<Live runs={[replay(code, at)]} over={{ seen: { ...none, played: new Set([first]) } }} />);
    useOffice.getState().markPlayed(first);
    expect(one(r.scene, "tracks").userData.busy).toBe(true);
    const pkt = one(r.scene, "packet-0");
    const router = one(r.scene, "agent-Engineering Lead");
    const progress: number[] = [];
    const heights = new Set<string>();
    for (let i = 0; i < 600 && Object.keys(useOffice.getState().trips).length === 0; i++) {
      await frames(r, 1, 1 / 30);
      if (pkt.visible) progress.push(pkt.userData.progress as number);
      heights.add(router.position.y.toFixed(3));
      // Riding with the walk: the packet is never ahead of where the lead has got to.
      // (The track runs down to the hall's lane while the walk cuts between the rows, so they part by a few metres.)
      if (pkt.visible && progress.length > 20) expect(Math.hypot(pkt.position.x - router.position.x, pkt.position.z - router.position.z)).toBeLessThan(12);
    }
    expect(progress.length).toBeGreaterThan(10);
    for (let i = 1; i < progress.length; i++) expect(progress[i]!).toBeGreaterThanOrEqual(progress[i - 1]!);
    expect(progress.at(-1)!).toBeGreaterThan(0.95);
    // It got up from its chair and walked with a bob: many heights on the way.
    expect(heights.size).toBeGreaterThan(10);
    // The walk is over: the packet is gone with it and the tracks calm down.
    await frames(r, 2, 1 / 30);
    expect(one(r.scene, "packet-0").visible).toBe(false);
    expect(one(r.scene, "tracks").userData.busy).toBe(false);
    await r.unmount();
  });

  it("packets back to the parents travel on their own and are played once", async () => {
    const r = await ReactThreeTestRenderer.create(<Live runs={[code]} over={{ seen: { ...none, trips: walked(code), delivered: new Set(deriveOffice(input([code])).documents.map((d) => d.id)) } }} />);
    const pkt = one(r.scene, "packet-0");
    await frames(r, 4, 1 / 30);
    expect(pkt.visible).toBe(true);
    const start = pkt.position.clone();
    await frames(r, 10, 1 / 30);
    expect(pkt.position.distanceTo(start)).toBeGreaterThan(0.5);
    // Five back, and the Conductor's three out from the Orchestrator's desk (no walk carries those).
    for (let i = 0; i < 900 && Object.keys(useOffice.getState().played).filter((k) => k.startsWith("pkt:")).length < 8; i++) await frames(r, 1, 1 / 30);
    expect(Object.keys(useOffice.getState().played).filter((k) => k.startsWith("pkt:"))).toHaveLength(8);
    await frames(r, 2, 1 / 30);
    expect(named(r.scene, /^packet-\d+$/).every((g) => !g.visible)).toBe(true);
    await r.unmount();
  });
});

describe("a packet whose walk does not come", () => {
  it("waits at the sender's desk a moment, then travels on its own and arrives (the sender is waiting for her)", async () => {
    const bus = createBus(layout);
    // The Orchestrator waits for her at its desk: its walk (the trip the packet should ride) never starts.
    bus.actors.get("Orchestrator")!.goalKey = "desk:Orchestrator:sit";
    const played: string[] = [];
    const packet = { id: "pkt:r:7", runId: "r", dir: "out" as const, from: "Orchestrator", to: "Engineering Lead", trip: "handoff:r:7", walk: "handoff:r:7", ok: true };
    const r = await ReactThreeTestRenderer.create(<Packets layout={layout} packets={[packet]} bus={bus} onPlayed={(id) => played.push(id)} />);
    const pkt = one(r.scene, "packet-0");
    await frames(r, Math.floor(PACKET_WAIT_S * 30) - 2, 1 / 30);
    expect(pkt.userData.progress).toBe(0);
    const progress: number[] = [];
    for (let i = 0; i < (PACKET_MAX_S + PACKET_LINGER_S + 1) * 30 && played.length === 0; i++) {
      await frames(r, 1, 1 / 30);
      progress.push(pkt.userData.progress as number);
    }
    expect(played).toEqual(["pkt:r:7"]);
    expect(progress.at(-1)).toBe(1);
    for (let i = 1; i < progress.length; i++) expect(progress[i]!).toBeGreaterThanOrEqual(progress[i - 1]!);
    await r.unmount();
  });

  it("rides the walk while it is on; if the walk stops halfway it finishes on its own, never going back", () => {
    const f = newFlight(2);
    expect(stepFlight(f, null, true, 0.5)).toBe(false);
    expect(f.k).toBe(0); // waiting for the walk
    stepFlight(f, 0.4, true, 0.1);
    expect(f.k).toBeCloseTo(0.4);
    stepFlight(f, 0.3, true, 0.1); // never back
    expect(f.k).toBeCloseTo(0.4);
    // The walk is over before the desk (the sender turned to something else): on its own from here.
    stepFlight(f, null, true, 0.5);
    expect(f.k).toBeCloseTo(0.65);
    let reported = 0;
    for (let i = 0; i < 100; i++) if (stepFlight(f, null, true, 0.05)) reported += 1;
    expect(f.k).toBe(1);
    expect(reported).toBe(1);
  });
});

describe("boards, panels and the review table", () => {
  it("the code room's board draws the live run's task tree; the Orchestrator's board its plan; the route panel lights L0, L3 and L4 with pod and agent", async () => {
    const live = replay(code, seqOf(code, "tool_started", "Backend Builder"));
    const r = await ReactThreeTestRenderer.create(<Live runs={[live, plan]} over={{ seen: { ...none, trips: new Set([...walked(code), ...walked(plan)]) } }} />);
    expect(one(r.scene, "board-engineering").userData).toMatchObject({ runId: code.run.run_id, nodes: live.run.tasks.length, states: live.run.tasks.map((t) => t.state) });
    expect(one(r.scene, "board-front").userData).toMatchObject({ runId: plan.run.run_id, nodes: plan.run.tasks.length });
    expect(one(r.scene, "board-finance").userData.nodes).toBe(0);
    expect(one(r.scene, "route-panel").userData).toMatchObject({ runId: code.run.run_id, lit: 3, pod: "engineering", agent: "Engineering Lead", levels: ["engineering", null, null, "Engineering Lead", "cheap"] });
    // The live run's rows glow as they light up.
    expect(one(r.scene, "route-flash-0").visible).toBe(false);
    await frames(r, 1, 1 / 30);
    expect(one(r.scene, "route-flash-0").visible).toBe(true);
    expect(one(r.scene, "route-flash-1").visible).toBe(false);
    await frames(r, 40, 1 / 30);
    expect(one(r.scene, "route-flash-0").visible).toBe(false);
    // The mission board lists both runs, the active one first.
    expect(one(r.scene, "mission-board").userData.rows).toEqual([code.run.run_id, plan.run.run_id]);
    await r.unmount();
  });

  it("the Verifier's verdict comes in: the stamp comes down onto the document and leaves PASS, once", async () => {
    const r = await ReactThreeTestRenderer.create(<Live runs={[replay(code, seqOf(code, "task_finished", "Verifier"))]} over={{ seen: { ...none, trips: walked(code) } }} />);
    const s = one(r.scene, "review-stamp");
    expect(s.userData).toMatchObject({ verdict: "pass", animate: true });
    const tool = one(r.scene, "stamp-tool");
    let lowest = Infinity;
    for (let i = 0; i < Math.ceil((STAMP_S * 30) / 1) + 5; i++) {
      await frames(r, 1, 1 / 30);
      lowest = Math.min(lowest, tool.position.y);
    }
    expect(lowest).toBeLessThan(0.02);
    expect(one(r.scene, "stamp-ink").visible).toBe(true);
    expect(one(r.scene, "stamp-ink").userData.word).toBe("PASS");
    expect(useOffice.getState().played[s.userData.id as string]).toBe(true);
    expect(one(r.scene, "review-stamp").userData.animate).toBe(false);
    await r.unmount();
  });

  it("a Verifier that ended without a verdict leaves a grey UNCHECKED, not REJECTED (and in Hindi too)", async () => {
    const rec = replay(code, seqOf(code, "task_finished", "Verifier"));
    const run = { ...rec.run, tasks: rec.run.tasks.map((t) => (t.agent === "Verifier" ? { ...t, state: "failed" as const, result: null } : t)) };
    const r = await ReactThreeTestRenderer.create(<Live runs={[{ run, events: rec.events }]} over={{ seen: { ...none, trips: walked(code) } }} />);
    expect(one(r.scene, "review-stamp").userData.verdict).toBe("unchecked");
    await frames(r, Math.ceil(STAMP_S * 30) + 5, 1 / 30);
    const ink = one(r.scene, "stamp-ink");
    expect(ink.visible).toBe(true);
    expect(ink.userData.word).toBe("UNCHECKED");
    await r.unmount();
    initI18n("hi");
    registerOfficeStrings();
    const hi = await ReactThreeTestRenderer.create(<Live runs={[{ run, events: rec.events }]} over={{ seen: { ...none, trips: walked(code) } }} />);
    expect(one(hi.scene, "stamp-ink").userData.word).toBe("बिना जाँच");
    await hi.unmount();
    initI18n("en");
    registerOfficeStrings();
  });
});

describe("the wall clock", () => {
  it("each hand turns about the face's centre and reaches out to its tip (at 3:00, the hour hand points east, the minute hand up)", async () => {
    const now = vi.spyOn(Date, "now").mockReturnValue(new Date(2026, 11, 29, 3, 0, 0).getTime());
    const r = await ReactThreeTestRenderer.create(<Live runs={[]} />);
    await frames(r, 1, 1 / 30);
    const clock = one(r.scene, "clock");
    const tip = (pivot: string) => {
      const hand = one(r.scene, pivot).children[0]!;
      clock.updateMatrixWorld(true);
      return clock.worldToLocal(hand.getWorldPosition(new THREE.Vector3()));
    };
    // The middle of each hand is half its length out from the centre, toward the hour it shows.
    const h = tip("clock-hour");
    expect(h.x).toBeCloseTo(CLOCK_HOUR / 2, 4);
    expect(h.y).toBeCloseTo(0, 4);
    const m = tip("clock-minute");
    expect(m.x).toBeCloseTo(0, 4);
    expect(m.y).toBeCloseTo(CLOCK_MINUTE / 2, 4);
    now.mockRestore();
    await r.unmount();
  });
});

describe("what the agents act out", () => {
  it("a waiting agent has a beacon over it, drawn over the walls; nobody else does", async () => {
    const r = await ReactThreeTestRenderer.create(<Live runs={[codeWaiting]} over={{ approvals: codeWaiting.approvals, history: { [codeWaiting.run.run_id]: codeWaiting.events.at(-1)!.seq } }} />);
    const beacon = one(r.scene, "beacon-Backend Builder");
    const gem = beacon.children[0] as THREE.Mesh;
    expect((gem.material as THREE.Material).depthTest).toBe(false);
    const y0 = beacon.rotation.y;
    await frames(r, 5, 1 / 30);
    expect(beacon.rotation.y).not.toBe(y0);
    expect(named(r.scene, /^beacon-/)).toHaveLength(1);
    await r.unmount();
  });

  it("thinking shows a thought bubble in the tier's colour; stuck a red '?'; waiting for a lease a tapping foot", async () => {
    const at = seqOf(code, "tool_finished", "Backend Builder");
    const thinking = await ReactThreeTestRenderer.create(<Live runs={[replay(code, at)]} over={{ seen: { ...none, trips: walked(code) } }} />);
    const cloud = one(thinking.scene, "thought-Backend Builder");
    expect(cloud.visible).toBe(true);
    expect(one(thinking.scene, "agent-Backend Builder").userData.thinking).toBe("cheap");
    const puff = (cloud.children[0] as THREE.Mesh).material as THREE.MeshStandardMaterial;
    expect(puff.color.getHexString()).toBe(new THREE.Color(tierColor("cheap")).getHexString());
    expect(one(thinking.scene, "thought-Content Writer").visible).toBe(false);
    await thinking.unmount();

    const stuck = await ReactThreeTestRenderer.create(<Live runs={[withEvents(at, [{ task_id: coderTask, agent: "Backend Builder", kind: "stuck", data: { stuck: true, rule: "repeat", detail: "", severity: "nudge" } }])]} over={{ seen: { ...none, trips: walked(code) } }} />);
    one(stuck.scene, "stuck-Backend Builder");
    expect(one(stuck.scene, "bubble-Backend Builder").userData.text).toBe("Stuck");
    await frames(stuck, 3, 1 / 30);
    expect(one(stuck.scene, "armR-Backend Builder").rotation.x).toBeLessThan(-2.5); // scratching the head
    await stuck.unmount();

    const wait = { task_id: coderTask, agent: "Backend Builder", kind: "lease_wait", data: { resource: "terminal:t2", holder_task: "t", holder_agent: "Test Engineer", older: true, rule: "wait (older)" } };
    const tap = await ReactThreeTestRenderer.create(<Live runs={[withEvents(at, [wait])]} over={{ seen: { ...none, trips: walked(code) } }} />);
    const leg = one(tap.scene, "legR-Backend Builder");
    const angles = new Set<string>();
    for (let i = 0; i < 12; i++) {
      await frames(tap, 1, 1 / 30);
      angles.add(leg.rotation.x.toFixed(3));
    }
    expect(angles.size).toBeGreaterThan(3);
    await tap.unmount();
  });

  it("a refused tool call shakes the agent's head once, then the gesture is played", async () => {
    const at = seqOf(code, "tool_finished", "Backend Builder");
    const r = await ReactThreeTestRenderer.create(<Live runs={[withEvents(at, [{ task_id: coderTask, agent: "Backend Builder", kind: "tool_refused", data: { call_id: "c", tool: "fs.write", reason: "no" } }])]} over={{ seen: { ...none, trips: walked(code) } }} />);
    const head = one(r.scene, "head-Backend Builder");
    const ys: number[] = [];
    for (let i = 0; i < GESTURE_S.shake * 30 + 3; i++) {
      await frames(r, 1, 1 / 30);
      ys.push(head.rotation.y);
    }
    expect(Math.max(...ys) - Math.min(...ys)).toBeGreaterThan(0.3);
    expect(Object.keys(useOffice.getState().played).some((k) => k.startsWith("g:"))).toBe(true);
    await r.unmount();
  });

  it("the Orchestrator turns its chair toward the agent it routed to; the Orchestrator stands at its board while it plans", async () => {
    const r = await ReactThreeTestRenderer.create(<Live runs={[replay(code, seqOf(code, "tool_started", "Backend Builder"))]} over={{ seen: { ...none, trips: walked(code) } }} />);
    await frames(r, 60, 1 / 30);
    const router = one(r.scene, "agent-Orchestrator");
    const seat = layout.deskByAgent.Orchestrator!.seat;
    const lead = layout.deskByAgent["Engineering Lead"]!.center;
    const want = Math.atan2(lead.x - seat.x, lead.z - seat.z);
    expect(Math.abs(Math.atan2(Math.sin(router.rotation.y - want), Math.cos(router.rotation.y - want)))).toBeLessThan(0.05);
    await r.unmount();

    const p = await ReactThreeTestRenderer.create(<Live runs={[replay(plan, seqOf(plan, "delegated", "Orchestrator"))]} over={{ seen: { ...none, trips: walked(plan) } }} />);
    await frames(p, 240, 1 / 30);
    const planner = one(p.scene, "agent-Orchestrator");
    const stand = layout.boards.find((b) => b.stand)!.stand!;
    expect(Math.hypot(planner.position.x - stand.x, planner.position.z - stand.z)).toBeLessThan(0.05);
    expect(planner.position.y).toBeLessThan(0.05);
    await p.unmount();
  });

  it("her paper flies from her desk to the Orchestrator, who has stood up to take it", async () => {
    const r = await ReactThreeTestRenderer.create(<Live runs={[replay(code, 3)]} over={{ handovers: [code.run.run_id] }} />);
    const paper = one(r.scene, "handover-paper");
    let flew = false;
    let highest = 0;
    for (let i = 0; i < 90 && !useOffice.getState().played[`handover:${code.run.run_id}`]; i++) {
      await frames(r, 1, 1 / 30);
      if (paper.visible) {
        flew = true;
        highest = Math.max(highest, paper.position.y);
      }
    }
    expect(flew).toBe(true);
    expect(highest).toBeGreaterThan(1.2); // an arc
    expect(useOffice.getState().played[`handover:${code.run.run_id}`]).toBe(true);
    await r.unmount();
  });

  it("chairs at pod desks take the pod's colour", async () => {
    const r = await ReactThreeTestRenderer.create(<Live runs={[]} />);
    const chairs = one(r.scene, "box-chair") as THREE.InstancedMesh;
    const items = layout.furniture.filter((f) => f.kind === "chair");
    const i = items.findIndex((f) => f.teamId === "engineering");
    const c = new THREE.Color();
    chairs.getColorAt(i, c);
    expect(c.getHexString()).toBe(new THREE.Color(podColor("engineering")).getHexString());
    await r.unmount();
  });

  it("an agent typing near her makes key clicks, louder the nearer it is", async () => {
    const at = seqOf(code, "tool_started", "Backend Builder", 1);
    const r = await ReactThreeTestRenderer.create(
      <>
        <Live runs={[replay(code, at)]} over={{ seen: { ...none, trips: walked(code) } }} player />
      </>,
    );
    // Glide to the Backend Builder's desk (Tab while walking), then listen.
    useOffice.getState().setLocked(true);
    const idx = layout.desks.findIndex((d) => d.agent === "Backend Builder");
    for (let i = 0; i <= idx; i++) window.dispatchEvent(new KeyboardEvent("keydown", { code: "Tab", key: "Tab" }));
    await frames(r, 60, 1 / 60);
    sounds = [];
    await frames(r, 120, 1 / 60);
    const clicks = sounds.filter((s) => s.kind === "click");
    expect(clicks.length).toBeGreaterThan(4);
    expect(Math.max(...clicks.map((c) => c.gain))).toBeGreaterThan(0.4);
    // She is right behind its chair: it turns its head toward her (a little, not all the way round).
    const turn = one(r.scene, "head-Backend Builder").rotation.y;
    expect(Math.abs(turn)).toBeGreaterThan(0.5);
    expect(Math.abs(turn)).toBeLessThanOrEqual(0.76);
    expect(Math.abs(one(r.scene, "head-Content Writer").rotation.y)).toBe(0);
    // Its screen glows brighter than white and flickers while it types; an idle agent's does not.
    const screen = (one(r.scene, "screen-Backend Builder") as THREE.Mesh).material as THREE.MeshBasicMaterial;
    const a = screen.color.r;
    await frames(r, 3, 1 / 60);
    expect(screen.color.r).toBeGreaterThan(1.05);
    expect(screen.color.r).not.toBe(a);
    expect(((one(r.scene, "screen-Content Writer") as THREE.Mesh).material as THREE.MeshBasicMaterial).color.r).toBe(1);
    useOffice.getState().setLocked(false);
    await r.unmount();
  });
});

describe("the cameras", () => {
  function Probe({ onCamera }: { onCamera: (c: THREE.Camera) => void }) {
    onCamera(useThree((s) => s.camera));
    return null;
  }
  const key = (code: string) => window.dispatchEvent(new KeyboardEvent("keydown", { code, key: code }));

  it("V shows her body from behind, O flies up over the floor, a walking key comes back; F follows an agent", async () => {
    let cam: THREE.Camera | null = null;
    const r = await ReactThreeTestRenderer.create(
      <>
        <Probe onCamera={(c) => (cam = c)} />
        <Live runs={[replay(code, 3)]} player />
      </>,
    );
    const camera = () => cam as unknown as THREE.PerspectiveCamera;
    await frames(r, 2, 1 / 60);
    expect(one(r.scene, "you").visible).toBe(false);
    useOffice.getState().cameraKey("V");
    await frames(r, 90, 1 / 60);
    expect(one(r.scene, "you").visible).toBe(true);
    expect(camera().position.x).toBeLessThan(layout.spawn.x); // behind her (she looks east, down the corridor)
    expect(camera().position.y).toBeGreaterThan(2);
    useOffice.getState().cameraKey("O");
    await frames(r, 150, 1 / 60);
    expect(camera().position.y).toBeGreaterThan(layout.wallHeight * 4);
    key("KeyW");
    await frames(r, 2, 1 / 60);
    window.dispatchEvent(new KeyboardEvent("keyup", { code: "KeyW", key: "KeyW" }));
    expect(useOffice.getState().camera.mode).toBe("third");
    await frames(r, 150, 1 / 60);
    expect(camera().position.y).toBeLessThan(3);
    useOffice.getState().cameraKey("F", "Orchestrator");
    await frames(r, 150, 1 / 60);
    const router = one(r.scene, "agent-Orchestrator");
    expect(Math.hypot(camera().position.x - router.position.x, camera().position.z - router.position.z)).toBeLessThan(3.5);
    expect(useOffice.getState().target?.agent).toBe("Orchestrator"); // E opens the followed agent's computer
    await r.unmount();
  });

  it("picking a run frames its agents from above; the first visit's intro ends at her eye", async () => {
    let cam: THREE.Camera | null = null;
    useOffice.setState({ introSeen: false });
    useOffice.getState().resetScene();
    const r = await ReactThreeTestRenderer.create(
      <>
        <Probe onCamera={(c) => (cam = c)} />
        <Live runs={[code]} over={{ history: { [code.run.run_id]: "all" } }} player />
      </>,
    );
    const camera = () => cam as unknown as THREE.PerspectiveCamera;
    await frames(r, 2, 1 / 30);
    expect(useOffice.getState().camera.mode).toBe("intro");
    expect(camera().position.y).toBeGreaterThan(8);
    await frames(r, 220, 1 / 30);
    expect(useOffice.getState()).toMatchObject({ introSeen: true, camera: { mode: "first" } });
    await frames(r, 2, 1 / 30);
    expect(camera().position.y).toBeCloseTo(1.6, 3);
    useOffice.getState().focusOn(code.run.run_id);
    await frames(r, 200, 1 / 30);
    const lead = layout.deskByAgent["Engineering Lead"]!.seat;
    expect(camera().position.y).toBeGreaterThan(layout.wallHeight);
    expect(Math.abs(camera().position.x - lead.x)).toBeLessThan(12);
    // Its agents are lit up.
    one(r.scene, "ring-Engineering Lead");
    one(r.scene, "ring-Orchestrator");
    expect(byName(r.scene, "ring-Content Writer")).toHaveLength(0);
    await r.unmount();
  });

  it("the key that skips the intro does nothing else: Digit 2 ends the sweep without gliding, the next Digit 2 glides", async () => {
    function IntroSkip() {
      useIntroSkip();
      return null;
    }
    let cam: THREE.Camera | null = null;
    useOffice.setState({ introSeen: false });
    useOffice.getState().resetScene();
    const r = await ReactThreeTestRenderer.create(
      <>
        <IntroSkip />
        <Probe onCamera={(c) => (cam = c)} />
        <Live runs={[]} player />
      </>,
    );
    const camera = () => cam as unknown as THREE.PerspectiveCamera;
    await frames(r, 2, 1 / 30);
    expect(useOffice.getState().camera.mode).toBe("intro");
    const press = (code: string, key: string) => document.body.dispatchEvent(new KeyboardEvent("keydown", { code, key, bubbles: true, cancelable: true }));
    press("Digit2", "2");
    expect(useOffice.getState().camera.mode).toBe("first");
    // The camera eases down from the sweep to her eye.
    await frames(r, 150, 1 / 30);
    // At her eye at the entrance, not at the code room's door.
    expect(Math.hypot(camera().position.x - layout.spawn.x, camera().position.z - layout.spawn.z)).toBeLessThan(0.05);
    document.body.dispatchEvent(new KeyboardEvent("keyup", { code: "Digit2", key: "2", bubbles: true }));
    press("Digit2", "2");
    await frames(r, 40, 1 / 30);
    const door = layout.rooms.find((room) => room.key === 2)!.entry;
    expect(Math.hypot(camera().position.x - door.x, camera().position.z - door.z)).toBeLessThan(0.05);
    await r.unmount();
  });

  it("walking keys with Ctrl, Cmd or Alt do not walk; held keys are let go when the tab is hidden or the window loses focus", async () => {
    let cam: THREE.Camera | null = null;
    const r = await ReactThreeTestRenderer.create(
      <>
        <Probe onCamera={(c) => (cam = c)} />
        <Live runs={[]} player />
      </>,
    );
    const at = () => (cam as unknown as THREE.PerspectiveCamera).position.clone();
    await frames(r, 2, 1 / 30);
    const down = (over: KeyboardEventInit = {}) => window.dispatchEvent(new KeyboardEvent("keydown", { code: "KeyW", key: "w", ...over }));
    // Cmd+W, Ctrl+W, Alt+W: the browser's, never a step (macOS sends no keyup after Cmd+W).
    for (const mod of ["ctrlKey", "metaKey", "altKey"] as const) {
      const start = at();
      down({ [mod]: true });
      await frames(r, 10, 1 / 30);
      expect(at().distanceTo(start), mod).toBeLessThan(1e-6);
    }
    const walksThenStops = async (letGo: () => void) => {
      down();
      await frames(r, 5, 1 / 30);
      const walking = at();
      await frames(r, 5, 1 / 30);
      expect(at().distanceTo(walking)).toBeGreaterThan(0.1);
      letGo();
      await frames(r, 1, 1 / 30);
      const stopped = at();
      await frames(r, 10, 1 / 30);
      expect(at().distanceTo(stopped)).toBeLessThan(1e-6);
    };
    const hidden = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    await walksThenStops(() => void document.dispatchEvent(new Event("visibilitychange")));
    hidden.mockRestore();
    await walksThenStops(() => void window.dispatchEvent(new Event("blur")));
    await r.unmount();
  });

  it("the edge arrow points at the nearest agent waiting for her when it is off screen, and goes when she looks at it", async () => {
    const r = await ReactThreeTestRenderer.create(<Live runs={[codeWaiting]} over={{ approvals: codeWaiting.approvals, history: { [codeWaiting.run.run_id]: codeWaiting.events.at(-1)!.seq } }} player />);
    await frames(r, 5, 1 / 30);
    useOffice.getState().setLocked(true);
    const glideTo = async (agent: string) => {
      // Tab glides from desk to desk in order; count from the start each time.
      useOffice.getState().cameraKey("move");
      const steps = layout.desks.findIndex((d) => d.agent === agent) + 1;
      for (let i = 0; i < steps; i++) window.dispatchEvent(new KeyboardEvent("keydown", { code: "Tab", key: "Tab" }));
    };
    // Behind the Frontend Builder's chair she looks south; the Backend Builder stands to her west, off screen.
    await glideTo("Frontend Builder");
    await frames(r, 40, 1 / 30);
    const a = useOffice.getState().attention!;
    expect(a.agent).toBe("Backend Builder");
    expect(a.left).toBeGreaterThan(50); // Looking south, west is on the right.
    // Inside the engineering hall, looking in: the Backend Builder is on screen, so no arrow.
    window.dispatchEvent(new KeyboardEvent("keydown", { code: "Digit3", key: "3" }));
    await frames(r, 40, 1 / 30);
    expect(useOffice.getState().attention).toBeNull();
    useOffice.getState().setLocked(false);
    await r.unmount();
  });
});

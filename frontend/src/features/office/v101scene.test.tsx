// v1.01's 3D parts as scene graph, without WebGL (@react-three/test-renderer), frames stepped by hand: a
// temporary copy walking in from the door to its spare desk and out again when retired, the goal boards over
// the desks (and their flash on drift), the goal wall, a "not allowed" sign over a refused sender, the phone
// dock lit by the Personal Assistant's message, the rack lights of a restart and a rollback, a fresh copy
// walking back in, the paused pose, the pin badge, the budget card, "fixing my call", the torn page and the
// monitor's red "!".
import { useMemo } from "react";
import { afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";
import ReactThreeTestRenderer from "@react-three/test-renderer";
import type { ReactThreeTest } from "@react-three/test-renderer";
import * as THREE from "three";

import type { LiveAgent, Run, RunEvent } from "../../lib/api/runtime";
import { initI18n } from "../../lib/i18n";
import { catalog, codeV101, replay, summary } from "./__fixtures__/fixtures";
import { setOfficeAudio, type OfficeAudio } from "./audio/engine";
import { OfficeScene } from "./scene/OfficeScene";
import { FLASH_S } from "./scene/Office101";
import { buildOfficeLayout } from "./state/layout";
import { spareDeskOf } from "./state/live";
import { deriveOffice, type OfficeInput } from "./state/reducer";
import { useOffice } from "./state/store";
import { registerOfficeStrings } from "./strings";

const layout = buildOfficeLayout(catalog);
const none = { trips: new Set<string>(), delivered: new Set<string>(), read: new Set<string>(), played: new Set<string>() };
const RUN = codeV101.run.run_id;
const walked = new Set(codeV101.events.filter((e) => e.kind === "delegated").map((e) => `handoff:${RUN}:${e.seq}`));
const at = codeV101.events.find((e) => e.kind === "goal_set" && e.agent === "Backend Builder")!.seq;
const bbTask = codeV101.run.tasks.find((t) => t.agent === "Backend Builder")!.task_id;

function withEvents(extra: Omit<RunEvent, "seq" | "at" | "cause_seq">[]) {
  const r = replay(codeV101, at);
  const last = r.events[r.events.length - 1]!;
  return { run: r.run, events: [...r.events, ...extra.map((e, i) => ({ ...e, seq: last.seq + i + 1, at: last.at, cause_seq: null }))] };
}
const row = (agent: string, over: Partial<LiveAgent> = {}): LiveAgent => ({ agent, copy: 0, status: "idle", run_id: null, task_id: null, goal: null, last_line: "", temp: false, pinned: false, queued: 0, ...over });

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

/** The scene with the office derived live from the store's marks, as useOfficeState does. */
function Live({ runs, over = {} }: { runs: { run: Run; events: RunEvent[] }[]; over?: Partial<OfficeInput> }) {
  const trips = useOffice((s) => s.trips);
  const played = useOffice((s) => s.played);
  const office = useMemo(() => {
    const base = over.seen ?? none;
    const seen = { trips: new Set([...base.trips, ...Object.keys(trips)]), delivered: base.delivered, read: base.read, played: new Set([...(base.played ?? []), ...Object.keys(played)]) };
    return deriveOffice({ catalog, runs: runs.map((r) => summary(r.run)), details: Object.fromEntries(runs.map((r) => [r.run.run_id, r.run])), events: Object.fromEntries(runs.map((r) => [r.run.run_id, r.events])), approvals: [], history: {}, ...over, seen });
  }, [runs, over, trips, played]);
  return <OfficeScene layout={layout} office={office} shot={null} onTrip={(id) => useOffice.getState().completeTrip({ id, kind: "handoff", docIds: [] })} assets={false} player={false} />;
}

const silent: OfficeAudio = { unlock: () => undefined, unlocked: false, setMuted: () => undefined, muted: true, play: () => false, dispose: () => undefined };
beforeAll(() => {
  initI18n("en");
  registerOfficeStrings();
});
beforeEach(() => {
  setOfficeAudio(silent);
  useOffice.getState().resetScene();
});
afterEach(() => setOfficeAudio(null));

describe("temporary copies in the scene", () => {
  it("a copy spawned while she watched walks in from the door and sits at its spare desk; retired, it walks out and is gone", async () => {
    const spawned = withEvents([{ task_id: null, agent: "Backend Builder", kind: "agent_spawned", data: { agent: "Backend Builder", copy: 1 } }]);
    const live = [row("Backend Builder", { copy: 1, temp: true, status: "working", last_line: "reading calc.py" })];
    const r = await ReactThreeTestRenderer.create(<Live runs={[spawned]} over={{ live, seen: { ...none, trips: walked } }} />);
    await frames(r, 1, 1 / 30);
    const body = one(r.scene, "agent-Backend Builder#1");
    expect(Math.hypot(body.position.x - layout.door.x, body.position.z - layout.door.z)).toBeLessThan(0.5);
    one(r.scene, "plate-Backend Builder#1");
    const desk = layout.spares.find((d) => d.id === spareDeskOf(catalog, "Backend Builder", 1))!;
    for (let i = 0; i < 90 && Math.hypot(body.position.x - desk.seat.x, body.position.z - desk.seat.z) > 0.01; i++) await frames(r, 30, 1 / 30);
    await frames(r, 30, 1 / 30);
    expect([body.position.x, body.position.z]).toEqual([desk.seat.x, desk.seat.z]);
    expect(body.userData.kind).toBe("working");
    // Retired: gone from the live list; it walks to the door, and once it is out its body is gone.
    const retired = withEvents([
      { task_id: null, agent: "Backend Builder", kind: "agent_spawned", data: { agent: "Backend Builder", copy: 1 } },
      { task_id: null, agent: "Backend Builder", kind: "agent_retired", data: { agent: "Backend Builder", copy: 1 } },
    ]);
    await r.update(<Live runs={[retired]} over={{ live: [], seen: { ...none, trips: walked } }} />);
    const leaving = one(r.scene, "agent-Backend Builder#1");
    expect(leaving.userData.kind).toBe("handoff");
    for (let i = 0; i < 90 && byName(r.scene, "agent-Backend Builder#1").length > 0; i++) await frames(r, 30, 1 / 30);
    expect(byName(r.scene, "agent-Backend Builder#1")).toHaveLength(0);
    expect(Object.keys(useOffice.getState().trips).some((k) => k.startsWith(`leave:${RUN}:`))).toBe(true);
    await r.unmount();
  });

  it("a copy already at work when the office opened is drawn seated at its spare desk", async () => {
    const live = [row("Verifier", { copy: 1, temp: true, status: "working" })];
    const r = await ReactThreeTestRenderer.create(<Live runs={[]} over={{ live }} />);
    const desk = layout.spares.find((d) => d.id === spareDeskOf(catalog, "Verifier", 1))!;
    const body = one(r.scene, "agent-Verifier#1");
    await frames(r, 2, 1 / 30);
    expect([body.position.x, body.position.z]).toEqual([desk.seat.x, desk.seat.z]);
    await r.unmount();
  });
});

describe("goal boards, the goal wall and the agents' signs", () => {
  const goal = { text: "fix the bug in calc.py", done_criteria: ["tests pass"], step: "read calc.py", drift: "warn" as const, checked_at: null };

  it("draws a goal board over every desk with the agent's goal, step and drift, the goal wall in her office, and a pin badge on a pinned agent", async () => {
    const live = [row("Backend Builder", { goal, pinned: true, status: "working" })];
    const r = await ReactThreeTestRenderer.create(<Live runs={[replay(codeV101, at)]} over={{ live, seen: { ...none, trips: walked } }} />);
    for (const d of layout.desks) one(r.scene, `goal-${d.agent}`);
    expect(one(r.scene, "goal-Backend Builder").userData).toEqual({ goal: goal.text, step: goal.step, drift: "warn" });
    expect(one(r.scene, "goal-Scribe").userData.goal).toBeNull();
    expect(one(r.scene, "goal-wall").userData.rows).toEqual(["Backend Builder"]);
    one(r.scene, "pin-Backend Builder");
    expect(byName(r.scene, "pin-Scribe")).toHaveLength(0);
    await r.unmount();
  });

  it("a paused agent sits back with its hands behind its head", async () => {
    const live = [row("Scribe", { status: "paused" })];
    const r = await ReactThreeTestRenderer.create(<Live runs={[]} over={{ live }} />);
    await frames(r, 3, 1 / 30);
    expect(one(r.scene, "agent-Scribe").userData.kind).toBe("paused");
    expect(one(r.scene, "armL-Scribe").rotation.x).toBeCloseTo(-2.9, 6);
    expect(one(r.scene, "bubble-Scribe").userData.text).toBe("Paused");
    await r.unmount();
  });

  it("a drift check that fails flashes the agent's goal board red, once", async () => {
    const run = withEvents([{ task_id: bbTask, agent: "Backend Builder", kind: "goal_checked", data: { drift: "off", how: "overlap 0.0", step: "edit README" } }]);
    const r = await ReactThreeTestRenderer.create(<Live runs={[run]} over={{ seen: { ...none, trips: walked } }} />);
    const frame = one(r.scene, "goal-Backend Builder").children[0] as THREE.Mesh;
    const colours = new Set<string>();
    for (let i = 0; i < 20; i++) {
      await frames(r, 1, 1 / 60);
      colours.add((frame.material as THREE.MeshBasicMaterial).color.getHexString());
    }
    expect(colours.has("ef4444")).toBe(true);
    await frames(r, Math.ceil(FLASH_S.drift * 30) + 5, 1 / 30);
    expect(Object.keys(useOffice.getState().played).filter((k) => k.startsWith("drift:"))).toHaveLength(1);
    await r.unmount();
  });

  it("a refused message puts a red 'not allowed' sign over the sender, for a moment, once", async () => {
    const run = withEvents([{ task_id: bbTask, agent: "Backend Builder", kind: "message_refused", data: { from: "Backend Builder", to: "Marketing Lead", reason: "edge_not_allowed" } }]);
    const r = await ReactThreeTestRenderer.create(<Live runs={[run]} over={{ seen: { ...none, trips: walked } }} />);
    await frames(r, 2, 1 / 30);
    const sign = one(r.scene, "refusal-Backend Builder");
    expect(sign.userData).toEqual({ from: "Backend Builder", to: "Marketing Lead" });
    expect(sign.visible).toBe(true);
    const body = one(r.scene, "agent-Backend Builder");
    expect(sign.position.x).toBeCloseTo(body.position.x, 6);
    await frames(r, Math.ceil(FLASH_S.refusal * 30) + 5, 1 / 30);
    expect(Object.keys(useOffice.getState().played).filter((k) => k.startsWith("refusal:"))).toHaveLength(1);
    expect(byName(r.scene, "refusal-Backend Builder")).toHaveLength(0);
    await r.unmount();
  });

  it("the phone dock lights while the Personal Assistant's phone message plays", async () => {
    const run = withEvents([{ task_id: null, agent: "Personal Assistant", kind: "phone_sent", data: { topic: "approval" } }]);
    const r = await ReactThreeTestRenderer.create(<Live runs={[run]} />);
    await frames(r, 2, 1 / 30);
    expect(one(r.scene, "phone-dock").userData.lit).toBe(true);
    await frames(r, Math.ceil(FLASH_S.phone * 30) + 5, 1 / 30);
    expect(one(r.scene, "phone-dock").userData.lit).toBe(false);
    expect(Object.keys(useOffice.getState().played).filter((k) => k.startsWith("phone:"))).toHaveLength(1);
    await r.unmount();
  });
});

describe("recovery in the scene", () => {
  const bb = (kind: string, data: Record<string, unknown>) => ({ task_id: bbTask, agent: "Backend Builder", kind, data });

  it("a lost device's rack goes amber then green; a rolled-back deploy turns the deploy rack red then green", async () => {
    const run = withEvents([bb("recovery", { kind: "lost_device", device: "terminal", action: "replayed" }), { task_id: null, agent: "DevOps Deployer", kind: "recovery", data: { kind: "bad_deploy", action: "rolled_back" } }]);
    const r = await ReactThreeTestRenderer.create(<Live runs={[run]} />);
    one(r.scene, "deploy-rack");
    await frames(r, 3, 1 / 30);
    const term = one(r.scene, "rack-light-terminal") as THREE.Mesh;
    const deploy = one(r.scene, "rack-light-deploy") as THREE.Mesh;
    expect((term.material as THREE.MeshBasicMaterial).userData.color).toBe("#f59e0b");
    expect((deploy.material as THREE.MeshBasicMaterial).userData.color).toBe("#ef4444");
    expect(term.visible).toBe(true);
    await frames(r, Math.ceil(FLASH_S.restart * 30 * 0.7), 1 / 30);
    expect((term.material as THREE.MeshBasicMaterial).userData.color).toBe("#22c55e");
    expect((deploy.material as THREE.MeshBasicMaterial).userData.color).toBe("#22c55e");
    await frames(r, Math.ceil(FLASH_S.restart * 30), 1 / 30);
    expect(term.visible).toBe(false);
    expect(Object.keys(useOffice.getState().played).filter((k) => k.startsWith("restart:") || k.startsWith("rollback:"))).toHaveLength(2);
    await r.unmount();
  });

  it("a handoff to a fresh copy: the agent's body walks back in from the door to its desk", async () => {
    const run = withEvents([bb("recovery", { kind: "stuck", action: "handoff", copy: 1, handoffs: 1 })]);
    const r = await ReactThreeTestRenderer.create(<Live runs={[run]} over={{ seen: { ...none, trips: walked } }} />);
    await frames(r, 2, 1 / 30);
    const body = one(r.scene, "agent-Backend Builder");
    expect(Math.hypot(body.position.x - layout.door.x, body.position.z - layout.door.z)).toBeLessThan(0.5);
    const seat = layout.deskByAgent["Backend Builder"]!.seat;
    for (let i = 0; i < 90 && Math.hypot(body.position.x - seat.x, body.position.z - seat.z) > 0.01; i++) await frames(r, 30, 1 / 30);
    expect(Math.hypot(body.position.x - seat.x, body.position.z - seat.z)).toBeLessThan(0.01);
    expect(Object.keys(useOffice.getState().played).some((k) => k.startsWith("g:"))).toBe(true);
    await r.unmount();
  });

  it("budget: it holds up a 'budget' card; a doom loop: a red '!' on its monitor; a repaired call: 'fixing my call' while it shakes its head; a reverted change: a torn page", async () => {
    const run = withEvents([bb("recovery", { kind: "doom_loop", action: "escalated" }), bb("recovery", { kind: "budget", action: "paused", dimension: "tokens" })]);
    const r = await ReactThreeTestRenderer.create(<Live runs={[run]} over={{ seen: { ...none, trips: walked } }} />);
    one(r.scene, "budget-Backend Builder");
    one(r.scene, "monitor-alert-Backend Builder");
    expect(byName(r.scene, "budget-Scribe")).toHaveLength(0);
    await r.unmount();
    const fix = withEvents([bb("recovery", { kind: "malformed_call", action: "repaired" })]);
    const f = await ReactThreeTestRenderer.create(<Live runs={[fix]} over={{ seen: { ...none, trips: walked } }} />);
    await frames(f, 3, 1 / 30);
    expect(one(f.scene, "fixing-Backend Builder").visible).toBe(true);
    await frames(f, 60, 1 / 30);
    expect(one(f.scene, "fixing-Backend Builder").visible).toBe(false);
    await f.unmount();
    // The torn page's event has the same seq in its own run: a new visit's marks.
    useOffice.getState().resetScene();
    const tear = withEvents([bb("recovery", { kind: "bad_code_change", action: "reverted", checkpoint: "abc" })]);
    const t = await ReactThreeTestRenderer.create(<Live runs={[tear]} over={{ seen: { ...none, trips: walked } }} />);
    await frames(t, 3, 1 / 30);
    expect(one(t.scene, "torn-Backend Builder").visible).toBe(true);
    await t.unmount();
  });
});

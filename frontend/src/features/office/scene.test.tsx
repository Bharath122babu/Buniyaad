// The 3D scene graph, without WebGL (@react-three/test-renderer): it mounts from the real
// catalogue, has a character and a desk per agent, animates typing, shows a waiting agent's bubble,
// and walks a finished run's documents to the tray. Frames are stepped by hand.
import { useMemo } from "react";
import { useThree } from "@react-three/fiber";
import { beforeAll, beforeEach, describe, expect, it } from "vitest";
import ReactThreeTestRenderer from "@react-three/test-renderer";
import type { ReactThreeTest } from "@react-three/test-renderer";
import * as THREE from "three";

import { initI18n } from "../../lib/i18n";
import { catalog, code, codeWaiting, replay, summary } from "./__fixtures__/fixtures";
import { OfficeScene } from "./scene/OfficeScene";
import { SIT_LIFT } from "./scene/AgentModel";
import { drawScreen } from "./scene/Desks";
import { buildOfficeLayout } from "./state/layout";
import { deriveOffice, type OfficeInput } from "./state/reducer";
import { useOffice } from "./state/store";
import { registerOfficeStrings } from "./strings";

const layout = buildOfficeLayout(catalog);
const none = { trips: new Set<string>(), delivered: new Set<string>(), read: new Set<string>() };

function input(rec: { run: OfficeInput["details"][string]; events: OfficeInput["events"][string] }, over: Partial<OfficeInput> = {}): OfficeInput {
  return {
    catalog,
    runs: [summary(rec.run)],
    details: { [rec.run.run_id]: rec.run },
    events: { [rec.run.run_id]: rec.events },
    approvals: [],
    history: {},
    seen: none,
    ...over,
  };
}

/** Step frames one at a time, as a browser does (advanceFrames(n) runs each subscriber n times in turn). */
async function frames(r: Awaited<ReturnType<typeof ReactThreeTestRenderer.create>>, n: number, dt: number) {
  for (let i = 0; i < n; i++) await r.advanceFrames(1, dt);
}

type Node = ReactThreeTest.ReactThreeTestInstance;
const byName = (root: Node, name: string) => root.findAll((n: Node) => (n.instance as THREE.Object3D | undefined)?.name === name);
const one = (root: Node, name: string) => {
  const hits = byName(root, name);
  expect(hits, name).toHaveLength(1);
  return hits[0]!.instance as THREE.Object3D;
};

beforeAll(() => {
  // jsdom has no 2D canvas: labels and screens are drawn blank (the textures still exist).
  HTMLCanvasElement.prototype.getContext = (() => null) as unknown as HTMLCanvasElement["getContext"];
  initI18n("en");
  registerOfficeStrings();
});

beforeEach(() => {
  // Past the first visit's intro sweep: the camera starts at the entrance.
  useOffice.setState({ introSeen: true, camera: { mode: "first", base: "first" } });
  useOffice.getState().resetScene();
});

describe("the office scene", () => {
  it("mounts from the catalogue with one character, one desk and one screen per agent", async () => {
    const office = deriveOffice(input(replay(code, 3)));
    const r = await ReactThreeTestRenderer.create(<OfficeScene layout={layout} office={office} shot={null} onTrip={() => undefined} assets={false} player={false} />);
    for (const a of catalog.agents) {
      one(r.scene, `agent-${a.name}`);
      one(r.scene, `desk-${a.name}`);
      one(r.scene, `screen-${a.name}`);
      one(r.scene, `plate-${a.name}`);
    }
    const bodies = r.scene.findAll((n: Node) => /^agent-/.test((n.instance as THREE.Object3D | undefined)?.name ?? "")).map((n) => (n.instance as THREE.Object3D).name);
    expect(bodies.sort()).toEqual(catalog.agents.map((a) => `agent-${a.name}`).sort());
    // Walls, floor and the furniture boxes (models are off in tests), and a sign per pod room.
    one(r.scene, "walls");
    one(r.scene, "floor");
    expect(byName(r.scene, "box-desk")).toHaveLength(1);
    // Every desk but the review table, the spare desks, and the founder's.
    expect((one(r.scene, "box-desk") as THREE.InstancedMesh).count).toBe(layout.desks.filter((d) => d.surface === "desk").length + layout.spares.length + 1);
    expect((one(r.scene, "box-table") as THREE.InstancedMesh).count).toBe(layout.furniture.filter(f=>f.kind==="table").length);
    expect(layout.desks.filter(d=>d.kind==="review")).toHaveLength(1);
    // A sign per room, and one per bay of the engineering hall.
    for (const room of layout.rooms.filter((x) => x.kind === "team")) one(r.scene, `sign-${room.id}`);
    for (const bay of ["plan", "build", "deploy", "verify", "test"]) one(r.scene, `sign-bay-${bay}`);
    one(r.scene, "sign-office");
    one(r.scene, "sign-devices");
    await r.unmount();
  });

  it("a working agent sits at its desk and its hands move over the keyboard frame by frame", async () => {
    // The Backend Builder reads a file: kind "tool" (typing at the desk).
    const at = code.events.find((e) => e.kind === "tool_started" && e.agent === "Backend Builder" && e.data?.tool === "fs.read")!.seq;
    const trips = new Set(code.events.filter((e) => e.kind === "delegated").map((e) => `handoff:${code.run.run_id}:${e.seq}`));
    const office = deriveOffice(input(replay(code, at), { seen: { ...none, trips } }));
    expect(office.agents["Backend Builder"]!.kind).toBe("tool");
    const r = await ReactThreeTestRenderer.create(<OfficeScene layout={layout} office={office} shot={null} onTrip={() => undefined} assets={false} player={false} />);
    await frames(r, 2, 1 / 60);
    const body = one(r.scene, "agent-Backend Builder");
    const desk = layout.deskByAgent["Backend Builder"]!;
    expect([body.position.x, body.position.y, body.position.z]).toEqual([desk.seat.x, SIT_LIFT, desk.seat.z]);
    const arm = one(r.scene, "armL-Backend Builder");
    const angles: number[] = [];
    for (let i = 0; i < 6; i++) {
      await frames(r, 1, 1 / 60);
      angles.push(arm.rotation.x);
    }
    expect(new Set(angles.map((a) => a.toFixed(4))).size).toBeGreaterThan(3);
    // Forward over the desk, not hanging down.
    for (const a of angles) expect(a).toBeLessThan(-0.7);
    // An idle agent's arms rest still.
    const idle = one(r.scene, "armL-Content Writer");
    const before = idle.rotation.x;
    await frames(r, 5, 1 / 60);
    expect(idle.rotation.x).toBe(before);
    await r.unmount();
  });

  it("a waiting agent stands beside its desk with a '!' and the approval's words", async () => {
    const office = deriveOffice(input(codeWaiting, { approvals: codeWaiting.approvals, history: { [codeWaiting.run.run_id]: codeWaiting.events.at(-1)!.seq } }));
    const r = await ReactThreeTestRenderer.create(<OfficeScene layout={layout} office={office} shot={null} onTrip={() => undefined} assets={false} player={false} />);
    await frames(r, 120, 1 / 30);
    one(r.scene, "wait-Backend Builder");
    expect(one(r.scene, "bubble-Backend Builder").userData.text).toBe("Run this command in the terminal?");
    const body = one(r.scene, "agent-Backend Builder");
    const desk = layout.deskByAgent["Backend Builder"]!;
    expect(body.position.x).toBeCloseTo(desk.visit.x, 3);
    expect(body.position.z).toBeCloseTo(desk.visit.z, 3);
    expect(body.position.y).toBeLessThan(0.05); // standing, not seated
    // Nobody else waits.
    expect(byName(r.scene, "wait-Content Writer")).toHaveLength(0);
    await r.unmount();
  });

  it("when a run finishes, the agents walk its documents to the founder's tray, and the papers appear there", async () => {
    const r = await ReactThreeTestRenderer.create(<LiveFinish />);
    const tray = one(r.scene, "inbox");
    expect(tray.userData.delivered).toBe(0);
    // The Personal Assistant brings her answer.
    const lead = one(r.scene, "agent-Personal Assistant");
    const drop = layout.founder.drop;
    let closest = Infinity;
    let carried = false;
    let flew = false;
    for (let i = 0; i < 2400 && one(r.scene, "inbox").userData.delivered < 3; i++) {
      await frames(r, 1, 1 / 30);
      closest = Math.min(closest, Math.hypot(lead.position.x - drop.x, lead.position.z - drop.z));
      if (one(r.scene, "paper-Personal Assistant").visible) carried = true;
      flew ||= byName(r.scene, "drop-0")[0]!.instance.visible;
    }
    expect(one(r.scene, "inbox").userData.delivered).toBe(3);
    expect(closest).toBeLessThan(1.4); // it walked over to the tray
    expect(carried).toBe(true); // with the paper in its hands
    // Each sheet arcs from the agent's hands into the tray and joins the stack when it lands.
    for (let i = 0; i < 60 && !flew; i++) {
      await frames(r, 1, 1 / 30);
      flew ||= byName(r.scene, "drop-0")[0]!.instance.visible;
    }
    expect(flew).toBe(true);
    await frames(r, 45, 1 / 30);
    expect((one(r.scene, "inbox-stack").userData as { sheets: number }).sheets).toBe(3);
    expect(Object.keys(useOffice.getState().played).filter((k) => k.startsWith("drop:"))).toHaveLength(3);
    expect(Object.keys(useOffice.getState().delivered).sort()).toEqual([`run:${code.run.run_id}`, ...code.run.tasks.filter((t) => t.agent === "Backend Builder" || t.agent === "Security Reviewer").map((t) => `task:${t.task_id}`)].sort());
    // Then it goes to the lounge (at the back of the building) for a break, out of its chair at the desk.
    const toSeat = () => Math.min(...layout.lounge.seats.map((s) => Math.hypot(s.x - lead.position.x, s.z - lead.position.z)));
    for (let i = 0; i < 120 && toSeat() >= 0.05; i++) await frames(r, 30, 1 / 30);
    expect(toSeat()).toBeLessThan(0.05);
    await r.unmount();
  });

  it("shows a red marker on the desk of an agent whose failure is unread", async () => {
    const canceled = { ...code.run, status: "canceled" as const, answer: null, error: "she cancelled the run" };
    const office = deriveOffice(input({ run: canceled, events: [] }, { history: { [code.run.run_id]: "all" } }));
    const r = await ReactThreeTestRenderer.create(<OfficeScene layout={layout} office={office} shot={null} onTrip={() => undefined} assets={false} player={false} />);
    one(r.scene, "marker-Personal Assistant");
    expect(byName(r.scene, "marker-Backend Builder")).toHaveLength(0);
    await r.unmount();
  });
});

describe("the player in the scene", () => {
  it("Tab glides to the next desk while walking and E then points at that agent; a digit goes to a room; W walks", async () => {
    const office = deriveOffice(input(replay(code, 3)));
    let cam: THREE.Camera | null = null;
    const r = await ReactThreeTestRenderer.create(
      <>
        <CameraProbe onCamera={(c) => (cam = c)} />
        <OfficeScene layout={layout} office={office} shot={null} onTrip={() => undefined} assets={false} player />
      </>,
    );
    await frames(r, 1, 1 / 60);
    const camera = () => cam as unknown as THREE.PerspectiveCamera;
    expect([camera().position.x, camera().position.y, camera().position.z]).toEqual([layout.spawn.x, 1.6, layout.spawn.z]);
    expect(useOffice.getState().target).toBeNull(); // at the entrance
    const key = (type: "keydown" | "keyup", code: string, shiftKey = false) => window.dispatchEvent(new KeyboardEvent(type, { code, key: code, shiftKey }));
    // Not walking (pointer free): Tab is left to the page.
    key("keydown", "Tab");
    await frames(r, 60, 1 / 60);
    expect(useOffice.getState().target).toBeNull();
    useOffice.getState().setLocked(true);
    key("keydown", "Tab");
    await frames(r, 60, 1 / 60);
    expect(useOffice.getState().target?.agent).toBe(layout.desks[0]!.agent);
    key("keydown", "Tab", true);
    await frames(r, 60, 1 / 60);
    expect(useOffice.getState().target?.agent).toBe(layout.desks[layout.desks.length - 1]!.agent);
    // 2: outside the second room's door, looking in.
    key("keydown", "Digit2");
    await frames(r, 60, 1 / 60);
    const room = layout.rooms.find((x) => x.key === 2)!;
    expect(camera().position.x).toBeCloseTo(room.entry.x, 3);
    expect(camera().position.z).toBeCloseTo(room.entry.z, 3);
    // W for half a second walks north at walking speed, through the open door.
    key("keydown", "KeyW");
    await frames(r, 30, 1 / 60);
    key("keyup", "KeyW");
    expect(room.entry.z - camera().position.z).toBeCloseTo(1.2, 1);
    useOffice.getState().setLocked(false);
    await r.unmount();
  });
});

function CameraProbe({ onCamera }: { onCamera: (c: THREE.Camera) => void }) {
  onCamera(useThree((s) => s.camera));
  return null;
}

/** A finished /code run seen live, its handoffs already walked: three documents to bring. */
function LiveFinish() {
  const walked = useMemo(() => code.events.filter((e) => e.kind === "delegated").map((e) => `handoff:${code.run.run_id}:${e.seq}`), []);
  const trips = useOffice((s) => s.trips);
  const delivered = useOffice((s) => s.delivered);
  const played = useOffice((s) => s.played);
  const office = useMemo(
    () => deriveOffice(input(code, { seen: { trips: new Set([...walked, ...Object.keys(trips)]), delivered: new Set(Object.keys(delivered)), read: new Set(), played: new Set(Object.keys(played)) } })),
    [walked, trips, delivered, played],
  );
  return <OfficeScene layout={layout} office={office} shot={null} onTrip={(id) => useOffice.getState().completeTrip(Object.values(office.agents).find((a) => a.trip?.id === id)!.trip!)} assets={false} player={false} />;
}

describe("a monitor's screen", () => {
  /** A 2D context that records what is written, measuring 9 px a character. */
  function recorder() {
    const texts: { text: string; y: number; font: string; fill: string }[] = [];
    const ctx = {
      font: "",
      fillStyle: "",
      textBaseline: "",
      fillRect: () => undefined,
      measureText: (s: string) => ({ width: s.length * 9 }),
      fillText(text: string, _x: number, y: number) {
        texts.push({ text, y, font: ctx.font, fill: String(ctx.fillStyle) });
      },
    };
    const canvas = { width: 256, height: 150, getContext: () => ctx } as unknown as HTMLCanvasElement;
    return { canvas, texts };
  }

  it("shows the agent's name, its state and its work wrapped to three lines; a waiting agent's state in amber", () => {
    const { canvas, texts } = recorder();
    const long = "Fix the failing test in calc.py and run the whole suite again, then report what changed and why it broke";
    expect(drawScreen(canvas, { name: "Backend Builder", state: "Working", detail: long, kind: "working" })).toBe(true);
    expect(texts[0]).toMatchObject({ text: "Backend Builder", y: 18 });
    expect(texts[0]!.font).toContain("700");
    expect(texts[1]).toMatchObject({ text: "Working", y: 58, fill: "#d1fae5" });
    const lines = texts.slice(2);
    expect(lines).toHaveLength(3);
    expect(lines.map((l) => l.y)).toEqual([92, 114, 136]);
    expect(lines.every((l) => l.text.length * 9 <= 256 - 24)).toBe(true);
    expect(lines[2]!.text.endsWith("…")).toBe(true);
    const waiting = recorder();
    drawScreen(waiting.canvas, { name: "Backend Builder", state: "Waiting for you", detail: "", kind: "waiting" });
    expect(waiting.texts[1]!.fill).toBe("#fde68a");
  });

  it("draws nothing without a 2D context (and says so)", () => {
    const canvas = { width: 256, height: 150, getContext: () => null } as unknown as HTMLCanvasElement;
    expect(drawScreen(canvas, { name: "Backend Builder", state: "Working", detail: "x", kind: "working" })).toBe(false);
  });
});

// The office's pure parts: the floor built from the catalogue, the grid and its paths, walking
// agents, the player's movement and collision, what E points at, and the keys.
import { describe, expect, it } from "vitest";

import type { Catalog } from "../../lib/api/runtime";
import { catalog, code, plan, summary } from "./__fixtures__/fixtures";
import { EYE_HEIGHT, MAX_STEP, NO_KEYS, PLAYER_RADIUS, RUN_FACTOR, WALK_SPEED, collide, look, moveKeyOf, moveStep } from "./player/controller";
import { focusedAgent, isTyping, keyAction, keyUpAction, officeTargets, pickTarget, segmentHits, skipsIntro, type KeyPress } from "./player/interaction";
import { buildOfficeLayout, findPath, type OfficeLayout } from "./state/layout";
import { astar, buildNavGrid, isFree, simplifyPath, type Rect } from "./state/navigation";
import { createActor, goalFor, stepActor } from "./state/motion";
import { deriveOffice, idle, type AgentActivity } from "./state/reducer";
import { markInFeed, useOffice } from "./state/store";

const overlaps = (a: Rect, b: Rect) => a.x1 < b.x2 && b.x1 < a.x2 && a.z1 < b.z2 && b.z1 < a.z2;
const inside = (p: { x: number; z: number }, r: Rect) => p.x >= r.x1 && p.x <= r.x2 && p.z >= r.z1 && p.z <= r.z2;

describe("buildOfficeLayout (the real v1.01 catalogue)", () => {
  const layout = buildOfficeLayout(catalog);
  const roomOrder = [...catalog.rooms].sort((a, b) => a.order - b.order).map((r) => r.id);

  it("gives every agent exactly one desk, and no desk to anyone else", () => {
    const names = catalog.agents.map((a) => a.name).sort();
    expect(names).toHaveLength(25);
    expect(layout.desks.map((d) => d.agent).sort()).toEqual(names);
    expect(new Set(layout.desks.map((d) => d.id)).size).toBe(names.length);
    for (const n of names) expect(layout.deskByAgent[n]?.agent).toBe(n);
    expect(layout.desks.some((d) => d.agent === "Conductor")).toBe(false);
  });

  it("keeps catalogue shortcuts and separates the two wings without overlaps", () => {
    const rooms = layout.rooms.filter((r) => r.kind !== "lounge");
    expect(rooms.map((r) => r.id)).toEqual(roomOrder);
    expect(rooms.map((r) => r.key)).toEqual([1, 2, 3, 4, 5, 6, 7]);
    expect(rooms[0]!.kind).toBe("founder");
    expect(rooms.at(-1)!.kind).toBe("devices");
    expect(rooms.some(r => r.bounds.z1 > layout.tracks.spineZ)).toBe(true);
    for(const [i,a] of rooms.entries()) for(const b of rooms.slice(i+1)) {
      expect(a.bounds.x2 <= b.bounds.x1 || b.bounds.x2 <= a.bounds.x1 || a.bounds.z2 < b.bounds.z1 || b.bounds.z2 < a.bounds.z1).toBe(true);
    }
    // The entrance is in the west wall, by her office.
    const entrance = layout.doors.find((d) => d.closed)!;
    expect([entrance.x, entrance.along]).toEqual([0, "z"]);
    expect(layout.spawn.x).toBeLessThan(rooms[0]!.bounds.x2);
  });

  it("makes the engineering hall the longest room, with its five bays in order, each with its own door and sign", () => {
    const hall = layout.rooms.find((r) => r.id === "engineering")!;
    const w = (r: { bounds: Rect }) => r.bounds.x2 - r.bounds.x1;
    for (const r of layout.rooms) if (r.id !== "engineering" && r.kind === "team") expect(w(hall), r.id).toBeGreaterThan(w(r));
    expect(hall.bays.map((b) => b.id)).toEqual(["plan", "build", "deploy", "verify", "test"]);
    for (let i = 1; i < hall.bays.length; i++) expect(hall.bays[i]!.bounds.x1).toBeCloseTo(hall.bays[i - 1]!.bounds.x2, 5);
    for (const b of hall.bays) {
      expect(layout.doors.some((d) => !d.closed && Math.abs(d.x - b.doorX) < 1e-6), b.id).toBe(true);
      expect(inside({ x: b.sign.x, z: b.sign.z }, hall.bounds), b.id).toBe(true);
    }
  });

  it("puts each desk in its agent's room and bay, the lead first, the Verifier at the review table", () => {
    for (const a of catalog.agents) {
      const d = layout.deskByAgent[a.name]!;
      const room = layout.rooms.find((r) => r.id === d.roomId)!;
      expect(d.roomId, a.name).toBe(a.room);
      expect(d.bay, a.name).toBe(a.bay);
      expect(inside(d.seat, room.bounds) && inside(d.center, room.bounds), a.name).toBe(true);
      const bay = room.bays.find((b) => b.id === a.bay);
      if (bay) expect(inside(d.center, bay.bounds), a.name).toBe(true);
    }
    for (const team of catalog.teams) expect(layout.desks.find((d) => d.roomId === team.room)?.agent, team.id).toBe(team.lead);
    expect(layout.deskByAgent.Verifier!.kind).toBe("review");
    expect(layout.deskByAgent.Verifier!.surface).toBe("table");
    // The route panel hangs over the Orchestrator's desk.
    const od = layout.deskByAgent.Orchestrator!;
    expect(layout.routePanel).not.toBeNull();
    expect(layout.routePanel!.x).toBe(od.center.x);
  });

  it("keeps a spare desk for every temporary copy an agent may run, in its room and bay", () => {
    const want = new Map<string, number>();
    for (const a of catalog.agents) want.set(`${a.room}:${a.bay ?? "-"}`, Math.min(4, (want.get(`${a.room}:${a.bay ?? "-"}`) ?? 0) + a.max_copies - 1));
    const got = new Map<string, number>();
    for (const sp of layout.spares) got.set(`${sp.roomId}:${sp.bay ?? "-"}`, (got.get(`${sp.roomId}:${sp.bay ?? "-"}`) ?? 0) + 1);
    for (const [k, n] of want) expect(got.get(k) ?? 0, k).toBe(n);
    expect(layout.spares.length).toBeGreaterThan(0);
    for (const sp of layout.spares) {
      expect(sp.agent).toBe("");
      expect(sp.kind).toBe("spare");
      expect(inside(sp.center, layout.rooms.find((r) => r.id === sp.roomId)!.bounds), sp.id).toBe(true);
      expect(findPath(layout, layout.door, sp.seat).length, sp.id).toBeGreaterThan(0);
    }
  });

  it("puts her desk, inbox tray, phone dock, goal wall and mission board in her office", () => {
    const office = layout.rooms.find((r) => r.kind === "founder")!;
    expect(inside(layout.founder.center, office.bounds)).toBe(true);
    expect(inside(layout.founder.tray, office.bounds)).toBe(true);
    expect(inside(layout.founder.phone, office.bounds)).toBe(true);
    expect(inside(layout.goalWall, office.bounds)).toBe(true);
    expect(inside(layout.mission, office.bounds)).toBe(true);
    expect(layout.deployRack).not.toBeNull();
    const deploy = layout.rooms.find((r) => r.id === "engineering")!.bays.find((b) => b.id === "deploy")!;
    expect(inside(layout.deployRack!, deploy.bounds)).toBe(true);
    const devices = layout.rooms.find((r) => r.kind === "devices")!;
    for (const s of layout.lounge.seats) expect(inside(s, devices.bounds)).toBe(true);
  });

  it("has no two desks, tables or bulky pieces overlapping, and none in a wall", () => {
    const solid = [...[...layout.desks, ...layout.spares].map((d) => ({ id: d.id, b: d.bounds })), { id: "founder", b: layout.founder.bounds }, ...layout.furniture.filter((f) => f.blocks && f.kind !== "desk" && f.kind !== "table").map((f, i) => ({ id: `${f.kind}${i}`, b: f.bounds }))];
    for (let i = 0; i < solid.length; i++) {
      for (let j = i + 1; j < solid.length; j++) expect(overlaps(solid[i]!.b, solid[j]!.b), `${solid[i]!.id} / ${solid[j]!.id}`).toBe(false);
      for (const w of layout.walls) expect(overlaps(solid[i]!.b, w), `${solid[i]!.id} in a wall`).toBe(false);
    }
  });

  it("reaches every seat, view spot and visit spot, the tray, the call spot, every board's stand and every lounge seat from the entrance", () => {
    const { spawn } = layout;
    expect(isFree(layout.nav, spawn.x, spawn.z)).toBe(true);
    const goals = [
      ...layout.desks.flatMap((d) => [
        [`${d.agent} seat`, d.seat],
        [`${d.agent} view`, d.view],
        [`${d.agent} visit`, d.visit],
      ] as const),
      ["drop", layout.founder.drop] as const,
      ["visit", layout.founder.visit] as const,
      ...layout.boards.map((b) => [`${b.id} stand`, b.stand] as const),
      ...layout.lounge.seats.map((s, i) => [`lounge ${i}`, s] as const),
    ];
    for (const [what, p] of goals) {
      const path = findPath(layout, spawn, p);
      expect(path.length, what).toBeGreaterThan(0);
      const end = path[path.length - 1]!;
      expect([end.x, end.z], what).toEqual([p.x, p.z]);
    }
    // The view and visit spots themselves are walkable (a player is put there by Tab).
    for (const d of layout.desks) {
      expect(isFree(layout.nav, d.view.x, d.view.z), `${d.agent} view`).toBe(true);
      expect(isFree(layout.nav, d.visit.x, d.visit.z), `${d.agent} visit`).toBe(true);
    }
  });

  it("is deterministic and does not depend on the order agents are listed in", () => {
    const again = buildOfficeLayout(JSON.parse(JSON.stringify(catalog)) as Catalog);
    expect(again.desks).toEqual(layout.desks);
    const shuffled = { ...catalog, agents: [...catalog.agents].reverse() };
    const other = buildOfficeLayout(shuffled);
    for (const d of layout.desks) expect([other.deskByAgent[d.agent]!.roomId, other.deskByAgent[d.agent]!.bay]).toEqual([d.roomId, d.bay]);
    expect(other.spares.map((d) => d.id).sort()).toEqual(layout.spares.map((d) => d.id).sort());
  });

  it("seats an agent whose room the catalogue does not list in its team's room, and copes with one room or none", () => {
    const base = catalog.agents.find((a) => a.name === "Backend Builder")!;
    const extra: Catalog = { ...catalog, agents: [...catalog.agents, { ...base, name: "Translator", room: "nowhere", bay: "nowhere", team: "marketing", max_copies: 1 }] };
    const l = buildOfficeLayout(extra);
    expect([l.deskByAgent.Translator!.roomId, l.deskByAgent.Translator!.bay]).toEqual(["marketing", null]);
    expect(l.desks).toHaveLength(extra.agents.length);
    const tiny: Catalog = { ...catalog, rooms: [{ id: "engineering", name: "Engineering hall", order: 1, bays: [] }], teams: [{ id: "engineering", name: "Engineering", lead: "Backend Builder", room: "engineering" }], agents: [{ ...base, role: "lead", bay: null }] };
    const t = buildOfficeLayout(tiny);
    expect(t.desks.map((d) => d.agent)).toEqual(["Backend Builder"]);
    expect(findPath(t, t.spawn, t.deskByAgent["Backend Builder"]!.seat).length).toBeGreaterThan(0);
    const none = buildOfficeLayout({ ...catalog, rooms: [], teams: [], agents: [] });
    expect(none.desks).toEqual([]);
    expect(isFree(none.nav, none.spawn.x, none.spawn.z)).toBe(true);
  });
});

describe("navigation", () => {
  const grid = buildNavGrid(10, 10, 0.5, [{ x1: 4, z1: 0, x2: 5, z2: 8 }], 0.2);

  it("blocks the grown obstacle and the border, and finds a path around a wall", () => {
    expect(isFree(grid, 4.5, 4)).toBe(false);
    expect(isFree(grid, 0.1, 5)).toBe(false); // border
    expect(isFree(grid, 2, 2)).toBe(true);
    const path = astar(grid, 2, 2, 7, 2);
    expect(path.length).toBeGreaterThan(0);
    expect(path[path.length - 1]).toEqual({ x: 7, z: 2 });
    // It went below the wall's end at z = 8.
    expect(Math.max(...path.map((p) => p.z))).toBeGreaterThan(8);
    for (const p of path.slice(0, -1)) expect(isFree(grid, p.x, p.z)).toBe(true);
  });

  it("returns nothing when the goal is walled off, and one step when start and goal share a cell", () => {
    const shut = buildNavGrid(10, 10, 0.5, [{ x1: 4, z1: 0, x2: 5, z2: 10 }], 0.2);
    expect(astar(shut, 2, 2, 7, 2)).toEqual([]);
    expect(astar(grid, 2, 2, 2.1, 2.1)).toEqual([{ x: 2.1, z: 2.1 }]);
  });

  it("simplifies straight runs to their corners", () => {
    expect(simplifyPath([{ x: 0, z: 0 }, { x: 1, z: 0 }, { x: 2, z: 0 }, { x: 2, z: 1 }, { x: 2, z: 2 }])).toEqual([{ x: 0, z: 0 }, { x: 2, z: 0 }, { x: 2, z: 2 }]);
  });
});

const activity = (agent: string, over: Partial<AgentActivity> = {}): AgentActivity => ({ ...idle(agent), ...over });

describe("walking agents", () => {
  const layout: OfficeLayout = buildOfficeLayout(catalog);

  it("sits at the desk to work, stands beside it to wait, sits in the lounge on a break", () => {
    const desk = layout.deskByAgent["Backend Builder"]!;
    expect(goalFor(activity("Backend Builder", { kind: "working" }), layout)).toMatchObject({ x: desk.seat.x, z: desk.seat.z, pose: "sit", tripId: null });
    expect(goalFor(activity("Backend Builder", { kind: "waiting" }), layout)).toMatchObject({ x: desk.visit.x, z: desk.visit.z, pose: "stand" });
    expect(goalFor(activity("Backend Builder", { kind: "lounge", loungeSeat: 2 }), layout)).toMatchObject({ x: layout.lounge.seats[2]!.x, pose: "sit" });
    expect(goalFor(activity("Nobody"), layout)).toBeNull();
  });

  it("walks a handoff to the colleague's desk, reports it once after standing there, then walks back", () => {
    const trip = { id: "handoff:r:8", kind: "handoff" as const, agent: "Engineering Lead", to: "Backend Builder", docIds: [] };
    const a = createActor("Engineering Lead", layout);
    const goal = goalFor(activity("Engineering Lead", { kind: "handoff", trip }), layout)!;
    const reports: string[] = [];
    let walked = false;
    for (let i = 0; i < 600 && reports.length === 0; i++) {
      const r = stepActor(a, goal, layout, 1 / 60);
      if (a.pose === "walk") walked = true;
      if (r) reports.push(r);
    }
    expect(walked).toBe(true);
    expect(reports).toEqual(["handoff:r:8"]);
    expect([a.x, a.z]).toEqual([layout.deskByAgent["Backend Builder"]!.visit.x, layout.deskByAgent["Backend Builder"]!.visit.z]);
    for (let i = 0; i < 30; i++) expect(stepActor(a, goal, layout, 1 / 60)).toBeNull(); // reported once
    const home = goalFor(activity("Engineering Lead", { kind: "working" }), layout)!;
    for (let i = 0; i < 600 && a.pose !== "sit"; i++) stepActor(a, home, layout, 1 / 60);
    expect([a.x, a.z, a.pose]).toEqual([layout.deskByAgent["Engineering Lead"]!.seat.x, layout.deskByAgent["Engineering Lead"]!.seat.z, "sit"]);
  });

  it("never walks through a blocked cell on its way to the tray", () => {
    const trip = { id: "deliver:Backend Builder:run:r", kind: "deliver" as const, agent: "Backend Builder", to: null, docIds: ["run:r"] };
    const a = createActor("Backend Builder", layout);
    const goal = goalFor(activity("Backend Builder", { kind: "delivering", trip }), layout)!;
    stepActor(a, goal, layout, 0);
    for (const p of a.path.slice(0, -1)) expect(isFree(layout.nav, p.x, p.z), `${p.x},${p.z}`).toBe(true);
    let done: string | null = null;
    for (let i = 0; i < 3000 && !done; i++) done = stepActor(a, goal, layout, 1 / 30);
    expect(done).toBe(trip.id);
  });
});

describe("the player", () => {
  it("walks at walking speed, twice as fast with Shift, and no faster on a diagonal", () => {
    const one = (keys: Partial<typeof NO_KEYS>, yaw = 0) => {
      let d = 0;
      for (let i = 0; i < 60; i++) {
        const s = moveStep({ ...NO_KEYS, ...keys }, yaw, 1 / 60);
        d += Math.hypot(s.dx, s.dz);
      }
      return d;
    };
    expect(one({ forward: true })).toBeCloseTo(WALK_SPEED, 5);
    expect(one({ forward: true, run: true })).toBeCloseTo(WALK_SPEED * RUN_FACTOR, 5);
    expect(one({ forward: true, right: true })).toBeCloseTo(WALK_SPEED, 5);
    expect(one({ forward: true, back: true })).toBe(0);
    expect(one({})).toBe(0);
    // Forward at yaw 0 is north (-z); right is east (+x).
    expect(moveStep({ ...NO_KEYS, forward: true }, 0, 0.01).dz).toBeLessThan(0);
    expect(moveStep({ ...NO_KEYS, right: true }, 0, 0.01).dx).toBeGreaterThan(0);
    expect(moveStep({ ...NO_KEYS, forward: true }, Math.PI / 2, 0.01).dx).toBeLessThan(0); // turned left: forward is west
    // A long frame is cut, so a stall cannot carry the player through a wall.
    expect(Math.hypot(moveStep({ ...NO_KEYS, forward: true, run: true }, 0, 1).dz)).toBeCloseTo(WALK_SPEED * RUN_FACTOR * MAX_STEP, 6);
    expect(EYE_HEIGHT).toBeCloseTo(1.6);
  });

  it("stops at a wall and slides along it", () => {
    const wall: Rect = { x1: 0, z1: -0.1, x2: 10, z2: 0.1 };
    const r = PLAYER_RADIUS;
    expect(collide(5, 1, 0, -2, r, [wall]).z).toBeCloseTo(0.1 + r, 3);
    const slide = collide(5, 1, 0.5, -2, r, [wall]);
    expect(slide.x).toBeCloseTo(5.5);
    expect(slide.z).toBeCloseTo(0.1 + r, 3);
    expect(collide(5, 1, 0, 0.5, r, [wall])).toEqual({ x: 5, z: 1.5 });
  });

  it("cannot walk into a desk from any side, and no step of a long walk ends inside one", () => {
    const desk: Rect = { x1: 4, z1: 4, x2: 5.5, z2: 4.8 };
    const r = PLAYER_RADIUS;
    for (const [x, z, dx, dz] of [[2, 4.4, 1, 0], [7, 4.4, -1, 0], [4.7, 2, 0, 1], [4.7, 7, 0, -1]] as const) {
      let p: { x: number; z: number } = { x, z };
      for (let i = 0; i < 200; i++) p = collide(p.x, p.z, dx * 0.03, dz * 0.03, r, [desk]);
      expect(p.x > desk.x1 - r && p.x < desk.x2 + r && p.z > desk.z1 - r && p.z < desk.z2 + r, `${x},${z}`).toBe(false);
    }
  });

  it("cannot leave the real floor through any wall, whichever way it walks", () => {
    const layout = buildOfficeLayout(catalog);
    for (const [dx, dz] of [[0, 0.04], [0.04, 0], [-0.04, 0], [0, -0.04], [0.03, 0.03], [-0.03, 0.03]] as const) {
      let p = { x: layout.spawn.x + 0.4, z: layout.spawn.z };
      for (let i = 0; i < 2000; i++) p = collide(p.x, p.z, dx, dz, PLAYER_RADIUS, layout.obstacles);
      expect(p.x, `${dx},${dz}`).toBeGreaterThan(0);
      expect(p.x).toBeLessThan(layout.width);
      expect(p.z).toBeGreaterThan(0);
      expect(p.z).toBeLessThan(layout.depth);
    }
  });

  it("looks around: yaw turns freely, pitch stops short of straight up and down", () => {
    expect(look(0, 0, 100, 0).yaw).toBeLessThan(0);
    expect(look(0, 0, 0, -1e6).pitch).toBeCloseTo(1.35);
    expect(look(0, 0, 0, 1e6).pitch).toBeCloseTo(-1.35);
  });

  it("maps WASD, the arrows and Shift to movement", () => {
    expect(["KeyW", "ArrowUp", "KeyS", "ArrowDown", "KeyA", "ArrowLeft", "KeyD", "ArrowRight", "ShiftLeft", "KeyQ"].map(moveKeyOf)).toEqual([
      "forward", "forward", "back", "back", "left", "left", "right", "right", "run", null,
    ]);
  });
});

describe("what E points at", () => {
  const layout = buildOfficeLayout(catalog);
  const targets = officeTargets(layout);

  it("lists one target per desk, the inbox, each rack and the mission board", () => {
    expect(targets).toHaveLength(catalog.agents.length + 1 + 4 + 1);
    expect(targets.filter((t) => t.kind === "inbox")).toHaveLength(1);
    expect(targets.filter((t) => t.kind === "rack").map((t) => t.rack)).toEqual(["desktop", "browser", "terminal", "editor"]);
    expect(targets.filter((t) => t.kind === "mission")).toHaveLength(1);
  });

  it("finds the agent's desk from the view spot behind its chair, looking at the monitor", () => {
    for (const d of layout.desks) {
      const yaw = d.facing + Math.PI; // the camera looks the way the seated agent does
      expect(pickTarget(d.view.x, d.view.z, yaw, targets, layout.walls)?.agent, d.agent).toBe(d.agent);
    }
  });

  it("finds nothing looking away from a desk 1.8 m off, but something when standing right by it", () => {
    // The last row with an agent in the build bay: behind it are spare desks only (no targets).
    const d = layout.deskByAgent["Full-stack Builder"]!;
    expect(pickTarget(d.view.x, d.view.z, d.facing, targets, layout.walls)).toBeNull();
    expect(pickTarget(d.seat.x, d.seat.z + 0.1, d.facing, targets, layout.walls)?.agent).toBe("Full-stack Builder");
  });

  it("finds the inbox from the founder's chair, and nothing from the entrance", () => {
    const f = layout.founder;
    // She sits north of her desk, facing the door (south).
    expect(pickTarget(f.center.x, f.center.z - 0.8, Math.PI, targets, layout.walls)?.kind).toBe("inbox");
    expect(pickTarget(layout.spawn.x, layout.spawn.z, 0, targets, layout.walls)).toBeNull();
  });

  it("never picks a desk behind a wall", () => {
    const wall: Rect = { x1: 0, z1: 4.9, x2: 10, z2: 5.1 };
    expect(segmentHits(1, 4, 1, 6, wall)).toBe(true);
    expect(segmentHits(1, 4, 3, 4.5, wall)).toBe(false);
    const t = [{ id: "desk:X", kind: "agent" as const, agent: "X", x: 1, z: 6 }];
    expect(pickTarget(1, 4.5, Math.PI, t, [wall])).toBeNull();
    expect(pickTarget(1, 4.5, Math.PI, t, [])?.agent).toBe("X");
  });
});

/** A key press as the browser sends it: no modifiers, not a repeat, unless `over` says so. */
const press = (code: string, key: string, over: Partial<KeyPress> = {}): KeyPress => ({ code, key, shiftKey: false, ctrlKey: false, metaKey: false, altKey: false, repeat: false, ...over });

describe("keys", () => {
  const play = { overlay: false, typing: false, locked: true };
  it("E, I, T, H, Tab, digits and / act while walking; Esc closes an overlay", () => {
    expect(keyAction(press("KeyE", "e"), play)).toEqual({ type: "interact" });
    expect(keyAction(press("Tab", "Tab"), play)).toEqual({ type: "desk", step: 1 });
    expect(keyAction(press("Tab", "Tab", { shiftKey: true }), play)).toEqual({ type: "desk", step: -1 });
    expect(keyAction(press("Digit3", "3"), play)).toEqual({ type: "room", key: 3 });
    expect(keyAction(press("Digit0", "0"), play)).toBeNull();
    expect(keyAction(press("KeyI", "i"), play)).toEqual({ type: "view" });
    expect(keyAction(press("KeyH", "h"), play)).toEqual({ type: "flag" });
    expect(keyAction(press("KeyT", "t"), play)).toEqual({ type: "talk" });
    expect(keyUpAction({ code: "KeyT" })).toEqual({ type: "talkEnd" });
    expect(keyUpAction({ code: "KeyW" })).toBeNull();
    expect(keyAction(press("Slash", "/"), play)).toEqual({ type: "command" });
    // P and Y alone do nothing while walking: they follow E.
    expect(keyAction(press("KeyP", "p"), play)).toBeNull();
    expect(keyAction(press("KeyY", "y"), play)).toBeNull();
    expect(keyAction(press("Escape", "Escape"), { ...play, overlay: true })).toEqual({ type: "close" });
    expect(keyAction(press("Escape", "Escape"), play)).toBeNull();
  });

  it("leaves keys to the page while typing or in an overlay, and Tab to focus when not walking", () => {
    expect(keyAction(press("KeyE", "e"), { ...play, typing: true })).toBeNull();
    expect(keyAction(press("KeyE", "e"), { ...play, overlay: true })).toBeNull();
    expect(keyAction(press("Tab", "Tab"), { ...play, locked: false })).toBeNull();
    expect(keyAction(press("KeyE", "e"), { ...play, locked: false })).toEqual({ type: "interact" });
    const input = document.createElement("input");
    expect(isTyping(input)).toBe(true);
    expect(isTyping(document.createElement("button"))).toBe(false);
    expect(isTyping(null)).toBe(false);
  });

  it("chords with Ctrl, Cmd or Alt are the browser's; a held key's repeats do nothing", () => {
    for (const mod of ["ctrlKey", "metaKey", "altKey"] as const) {
      for (const [code, key] of [["KeyE", "e"], ["KeyH", "h"], ["KeyM", "m"], ["KeyV", "v"], ["KeyT", "t"], ["Digit2", "2"], ["Tab", "Tab"]] as const) {
        expect(keyAction(press(code, key, { [mod]: true }), play), `${mod}+${code}`).toBeNull();
      }
      expect(keyAction(press("Escape", "Escape", { [mod]: true }), { ...play, overlay: true })).toBeNull();
    }
    // Shift is no chord: Shift+Tab still glides back.
    expect(keyAction(press("Tab", "Tab", { shiftKey: true }), play)).toEqual({ type: "desk", step: -1 });
    // Holding H, T or M acts once, not on every repeat.
    expect(keyAction(press("KeyH", "h"), play)).toEqual({ type: "flag" });
    expect(keyAction(press("KeyT", "t", { repeat: true }), play)).toBeNull();
    expect(keyAction(press("KeyH", "h", { repeat: true }), play)).toBeNull();
    expect(keyAction(press("KeyM", "m", { repeat: true }), play)).toBeNull();
    expect(keyAction(press("Escape", "Escape", { repeat: true }), { ...play, overlay: true })).toBeNull();
  });

  it("E then P pauses (or resumes) and E then Y messages the agent whose computer E opened; nothing else acts in a window", () => {
    // E on an agent opens its computer: an agent overlay.
    expect(keyAction(press("KeyE", "e"), play)).toEqual({ type: "interact" });
    const computer = { ...play, overlay: true, agentOverlay: true };
    expect(keyAction(press("KeyP", "p"), computer)).toEqual({ type: "pause" });
    expect(keyAction(press("KeyY", "y"), computer)).toEqual({ type: "message" });
    for (const [code, key] of [["KeyE", "e"], ["KeyT", "t"], ["KeyH", "h"], ["KeyI", "i"], ["KeyM", "m"], ["Digit1", "1"]] as const) expect(keyAction(press(code, key), computer), code).toBeNull();
    // Not in another window (the inbox), not while typing in the computer, not as a repeat or a chord.
    expect(keyAction(press("KeyP", "p"), { ...play, overlay: true })).toBeNull();
    expect(keyAction(press("KeyY", "y"), { ...computer, typing: true })).toBeNull();
    expect(keyAction(press("KeyP", "p", { repeat: true }), computer)).toBeNull();
    expect(keyAction(press("KeyP", "p", { ctrlKey: true }), computer)).toBeNull();
    expect(keyAction(press("Escape", "Escape"), computer)).toEqual({ type: "close" });
  });

  it("T, H and I mean the agent she aims at, else the one she follows, else the nearest within 6 m", () => {
    const desks = [
      { agent: "A", seat: { x: 0, z: 0 } },
      { agent: "B", seat: { x: 4, z: 0 } },
    ];
    expect(focusedAgent("B", "A", { x: 0, z: 0 }, desks)).toBe("B");
    expect(focusedAgent(null, "B", { x: 0, z: 0 }, desks)).toBe("B");
    expect(focusedAgent(null, null, { x: 3, z: 0 }, desks)).toBe("B");
    expect(focusedAgent(null, null, { x: 20, z: 20 }, desks)).toBeNull();
  });

  it("Esc does not close a window while she types in one of its fields", () => {
    expect(keyAction(press("Escape", "Escape"), { ...play, overlay: true, typing: true })).toBeNull();
    expect(keyAction(press("Escape", "Escape"), { ...play, overlay: true, typing: false })).toEqual({ type: "close" });
  });

  it("any key ends the intro, Tab and Esc included, but not a modifier alone, a chord or typing", () => {
    for (const key of ["w", "h", "Tab", "Escape", " ", "ArrowUp", "2"]) expect(skipsIntro({ key, ctrlKey: false, metaKey: false, altKey: false }, false), key).toBe(true);
    for (const key of ["Shift", "Control", "Alt", "Meta", "CapsLock"]) expect(skipsIntro({ key, ctrlKey: key === "Control", metaKey: key === "Meta", altKey: key === "Alt" }, false), key).toBe(false);
    expect(skipsIntro({ key: "r", ctrlKey: true, metaKey: false, altKey: false }, false)).toBe(false);
    expect(skipsIntro({ key: "l", ctrlKey: false, metaKey: true, altKey: false }, false)).toBe(false);
    expect(skipsIntro({ key: "w", ctrlKey: false, metaKey: false, altKey: false }, true)).toBe(false);
  });
});

describe("the scene's marks over a long visit", () => {
  const feedOf = (...runs: (typeof code)[]) => ({ runs: new Set(runs.map((r) => r.run.run_id)), tasks: new Set(runs.flatMap((r) => r.run.tasks.map((t) => t.task_id))) });
  /** Every mark the scene can leave for a run: its walks, deliveries, packets, gestures, stamp, drops and handover. */
  function marksOf(rec: typeof code) {
    const o = deriveOffice({ catalog, runs: [summary(rec.run)], details: { [rec.run.run_id]: rec.run }, events: { [rec.run.run_id]: rec.events }, approvals: [], history: {}, seen: { trips: new Set(), delivered: new Set(), read: new Set() }, handovers: [rec.run.run_id] });
    const trips = Object.values(o.agents).flatMap((a) => (a.trip ? [a.trip.id] : []));
    const delivered = o.documents.map((d) => d.id);
    const played = [...o.packets.map((p) => p.id), ...o.gestures.map((g) => g.id), ...(o.stamp ? [o.stamp.id] : []), ...delivered.map((d) => `drop:${d}`), `handover:${rec.run.run_id}`];
    return { trips, delivered, played };
  }

  it("every kind of mark is matched to its run or task", () => {
    const m = marksOf(code);
    expect(m.trips.some((t) => t.startsWith("deliver:"))).toBe(true);
    expect(m.played.some((p) => p.startsWith("pkt:"))).toBe(true);
    expect(m.played.some((p) => p.startsWith("stamp:"))).toBe(true);
    expect(m.delivered.some((d) => d.startsWith("task:"))).toBe(true);
    for (const id of [...m.trips, ...m.delivered, ...m.played]) {
      expect(markInFeed(id, feedOf(code)), id).toBe(true);
      expect(markInFeed(id, feedOf(plan)), id).toBe(false);
    }
    expect(markInFeed(`handoff:${code.run.run_id}:12`, feedOf(code))).toBe(true);
    expect(markInFeed(`g:${code.run.run_id}:3`, feedOf(plan))).toBe(false);
    // Her paper to the Orchestrator waits for the feed to list the run she just started.
    expect(markInFeed("handover:run_new", feedOf(code), ["run_new"])).toBe(true);
    expect(markInFeed("handover:run_new", feedOf(code))).toBe(false);
    expect(markInFeed("something:else", feedOf(code))).toBe(false);
  });

  it("marks of runs the feed let go of are dropped; the rest stay, and nothing changes when none goes", () => {
    useOffice.getState().resetScene();
    const a = marksOf(code);
    const b = marksOf(plan);
    const s = useOffice.getState();
    for (const m of [a, b]) {
      for (const t of m.trips) s.completeTrip({ id: t, kind: t.startsWith("deliver:") ? "deliver" : "handoff", docIds: [] });
      s.deliver(m.delivered);
      for (const p of m.played) s.markPlayed(p);
    }
    const before = useOffice.getState();
    useOffice.getState().pruneScene(feedOf(code, plan));
    expect(useOffice.getState()).toBe(before);
    // The Orchestrator's run fell out of the feed.
    useOffice.getState().pruneScene(feedOf(code));
    const after = useOffice.getState();
    expect(Object.keys(after.trips).sort()).toEqual([...a.trips].sort());
    expect(Object.keys(after.delivered).sort()).toEqual([...a.delivered].sort());
    expect(Object.keys(after.played).sort()).toEqual([...a.played].sort());
    useOffice.getState().resetScene();
  });
});

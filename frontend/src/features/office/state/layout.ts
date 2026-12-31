// The office floor, generated from the agent catalogue (GET /v1/catalog `rooms`, `teams`, `agents`). A pure,
// deterministic function: the same catalogue always gives the same floor. Units are metres; x runs east, z runs
// south, y is up. A yaw (facing) is a three.js rotation about y: a model facing yaw f looks along (sin f, cos f)
// on the floor, and a camera with yaw f looks along (-sin f, -cos f).
//
// Two wings flank the shared hall. Catalogue order determines number shortcuts.
// The west entrance is beside the founder. Local room coordinates are reflected
// across the centre line for the south wing before building the navigation grid.
//   1 the founder's office: her desk with the inbox tray and the phone dock, the goal wall behind her, the
//     mission board;
//   2.. team rooms: a desk, chair and computer per agent (the lead first) and spare desks for temporary copies,
//     a plan board on the exterior wall; a room with bays (the engineering hall) is split into them in order, each
//     with its own door and sign; the Orchestrator's desk has the route panel over it, the Verifier works at a
//     review table, and the deploy bay has a deploy rack;
//   last the device room (a rack per device) with the lounge and kitchen beside it.
// The floor track every task packet runs on goes down the corridor, with a branch from every desk and rack.
import type { Catalog, CatalogAgent, CatalogRoom } from "../../../lib/api/runtime";
import { astar, buildNavGrid, type NavGrid, type Rect, type Vec2 } from "./navigation";

export type { Rect, Vec2 } from "./navigation";

export const WALL_T = 0.16;
export const WALL_H = 3.0;
export const DESK_W = 1.5;
export const DESK_D = 0.8;
export const TABLE_W = 1.9;
export const TABLE_D = 1.0;
/** Desk centre to the seat of the agent who works there. */
export const SEAT_OFFSET = 0.8;
/** Seat to the spot behind it where a visitor (the player) looks at the monitor. */
export const VIEW_OFFSET = 1.0;
/** Seat to the spot beside it where a colleague stands to hand work over. */
export const VISIT_OFFSET = 0.85;
export const DESK_PITCH = 2.6;
export const ROW_PITCH = 3.2;
/** The first row of desks, from the exterior wall (room for the planner to stand at the board). */
export const ROW0_Z = 1.6;
/** Desks across a team room, and across one bay of a hall with bays. */
export const MAX_COLS = 3;
export const BAY_COLS = 2;
export const CORRIDOR = 10;
export const MIN_ROOM_W = 5;
export const MIN_BAY_W = 5;
export const FOUNDER_W = 8;
export const ROOM_DOOR = 1.6;
export const ENTRANCE_DOOR = 2.0;
/** Spare desks a room or bay keeps for temporary copies, at most. */
export const MAX_SPARES = 4;
/** Radius of a walker; obstacles grow by it on the nav grid. */
export const BODY_RADIUS = 0.28;
export const NAV_CELL = 0.25;

export const DEVICE_ROOM_W = 7.4;
export const LOUNGE_W = 10;
export const RACK_W = 0.9;
export const RACK_D = 0.7;
export const RACK_H = 2.0;
export const RACK_PITCH = 1.6;
/** Where a lease beam runs: under the door lintels (2.2 m), over everyone's head. */
export const BEAM_Y = 2.05;
/** The devices of the device room, west to east. */
export const RACK_IDS = ["desktop", "browser", "terminal", "editor"] as const;
export type RackId = (typeof RACK_IDS)[number];

/** Catalogue room ids with a fixed purpose; every other room is a team room. */
export const FOUNDER_ROOM = "founder";
export const DEVICE_ROOM = "devices";
/** The agent that works at the review table (the stamp's table). */
export const VERIFIER = "Verifier";
/** The bay with the deploy rack. */
export const DEPLOY_BAY = "deploy";

export type DeskKind = "team" | "review" | "spare";
export type FurnitureKind =
  | "desk"
  | "chair"
  | "sofa"
  | "loungeChair"
  | "bookcase"
  | "plant"
  | "table"
  | "coffeeTable"
  | "cabinet"
  | "coffeeMachine"
  | "fridge"
  | "lamp";

export interface Desk {
  /** `desk:{agent}`, or `spare:{room}:{bay}:{n}` for a spare desk. */
  id: string;
  /** The agent who works here; "" at a spare desk. */
  agent: string;
  /** The catalogue team of its room (its colour). */
  teamId: string | null;
  roomId: string;
  /** The bay it is in, in a hall with bays. */
  bay: string | null;
  kind: DeskKind;
  center: Vec2;
  /** Yaw of the agent at work: it faces its desk. */
  facing: number;
  seat: Vec2;
  /** Behind the seat, looking at the monitor: where Tab takes the player. */
  view: Vec2;
  /** Beside the seat: where a colleague stands to hand work over. */
  visit: Vec2;
  bounds: Rect;
  surface: "desk" | "table";
}

export interface Bay {
  id: string;
  name: string;
  roomId: string;
  bounds: Rect;
  /** Its door in the room's south wall. */
  doorX: number;
  /** On the exterior wall over the bay, facing into the room. */
  sign: { x: number; y: number; z: number; yaw: number };
}

export interface Room {
  id: string;
  /** The team whose room it is (null for the founder's office, the device room and the lounge). */
  teamId: string | null;
  /** The catalogue's name (the scene says it in her language by id). */
  name: string;
  kind: "founder" | "team" | "devices" | "lounge";
  /** Its place in factory order (the catalogue's `order`); the lounge has its room's. */
  order: number;
  bounds: Rect;
  /** Number key that takes the player here (1 to 9), or null. */
  key: number | null;
  /** Where a jump to this room puts the player (outside its door, looking in). */
  entry: { x: number; z: number; yaw: number };
  sign: { x: number; y: number; z: number; yaw: number };
  /** The bays, west to east (a hall with bays only). */
  bays: Bay[];
}

export interface Rack {
  id: RackId;
  x: number;
  z: number;
  /** The rack's front faces south, into the room. */
  facing: number;
  bounds: Rect;
  /** On the floor in front of it: where the player stands to press E, and where its track starts. */
  front: Vec2;
  /** The top of its front panel, where a lease beam leaves it. */
  light: { x: number; y: number; z: number };
}

/** A whiteboard on a team room's exterior wall; the room's planner stands at `stand` to write on it. */
export interface Board {
  id: string;
  roomId: string;
  teamId: string | null;
  x: number;
  y: number;
  z: number;
  yaw: number;
  width: number;
  height: number;
  stand: Seat;
}

/** A flat screen in the 3D office (the route panel, the mission board, the goal wall). */
export interface Panel {
  x: number;
  y: number;
  z: number;
  yaw: number;
  width: number;
  height: number;
}

export interface Window {
  x: number;
  z: number;
  /** The yaw the window's inside face looks along. */
  yaw: number;
  width: number;
  bottom: number;
  top: number;
}

export type DecorKind = "rug" | "waterCooler" | "clock" | "counter";
export interface Decor {
  kind: DecorKind;
  x: number;
  y: number;
  z: number;
  yaw: number;
  bounds: Rect | null;
}

/** A spot the floor tracks reach: an agent's desk, a rack or the founder's desk. */
export type Port = `agent:${string}` | `rack:${RackId}` | "founder";

export interface Tracks {
  /** The corridor's line, west to east. */
  spineZ: number;
  spineX1: number;
  spineX2: number;
  /** Each port's way to the corridor line: the port first, the spine last. */
  branches: Record<string, Vec2[]>;
}

export interface Furnishing {
  kind: FurnitureKind;
  x: number;
  z: number;
  /** Height of the base (a coffee machine stands on a cabinet). */
  y: number;
  yaw: number;
  /** Does it block walking? */
  blocks: boolean;
  bounds: Rect;
  /** A chair's team (its colour), when it is at a team desk. */
  teamId?: string | null;
}

export interface Seat {
  x: number;
  z: number;
  facing: number;
}

export interface Door {
  x: number;
  z: number;
  width: number;
  /** "x": the door is in a wall that runs east-west; "z": in one that runs north-south. */
  along: "x" | "z";
  /** A closed glass door (the entrance): seen through, never walked through. */
  closed: boolean;
}

export interface OfficeLayout {
  width: number;
  depth: number;
  wallHeight: number;
  /** In factory order, then the lounge. */
  rooms: Room[];
  /** One per catalogue agent, in Tab order (factory order, the lead first in each room or bay). */
  desks: Desk[];
  deskByAgent: Record<string, Desk>;
  /** Spare desks for temporary copies, by room and bay in order. */
  spares: Desk[];
  founder: {
    center: Vec2;
    facing: number;
    bounds: Rect;
    /** The tray's centre on the desk top. */
    tray: { x: number; y: number; z: number };
    /** Where an agent stands to drop a document in the tray. */
    drop: Seat;
    /** The phone dock on her desk, which lights when the Personal Assistant messages her phone. */
    phone: { x: number; y: number; z: number };
    /** Where an agent she called comes to stand, in front of her desk. */
    visit: Seat;
  };
  /** Every agent's goal, on the wall behind her desk. */
  goalWall: Panel;
  lounge: { bounds: Rect; seats: Seat[] };
  walls: Rect[];
  doors: Door[];
  furniture: Furnishing[];
  /** Everything a body collides with: walls, desks, tables and the bulky furniture. */
  obstacles: Rect[];
  /** Just inside the entrance, looking into the shared hall. */
  spawn: { x: number; z: number; yaw: number };
  /** Where a temporary copy comes in and leaves: inside the entrance. */
  door: Vec2;
  nav: NavGrid;
  racks: Rack[];
  /** The deploy bay's rack (DevOps' deploys), if there is a deploy bay. */
  deployRack: { x: number; z: number; bounds: Rect; light: { x: number; y: number; z: number } } | null;
  boards: Board[];
  /** The route panel, over the Orchestrator's desk; null without an orchestrator. */
  routePanel: Panel | null;
  /** The mission board in her office, and the spot in front of it (E). */
  mission: Panel & { front: Vec2; bounds: Rect };
  tracks: Tracks;
  windows: Window[];
  decor: Decor[];
}

const round = (v: number) => Math.round(v * 1000) / 1000;
const box = (x: number, z: number, w: number, d: number): Rect => ({ x1: round(x - w / 2), z1: round(z - d / 2), x2: round(x + w / 2), z2: round(z + d / 2) });
/** A box of size w (across the facing) by d (along it), turned to a multiple of 90°. */
const turnedBox = (x: number, z: number, w: number, d: number, yaw: number): Rect => {
  const quarter = Math.round(yaw / (Math.PI / 2)) % 2 !== 0;
  return quarter ? box(x, z, d, w) : box(x, z, w, d);
};
const dirOf = (yaw: number): Vec2 => ({ x: round(Math.sin(yaw)), z: round(Math.cos(yaw)) });

const NORTH = Math.PI; // facing north (-z)
const SOUTH = 0; // facing south (+z)
const EAST = Math.PI / 2;
const WEST = -Math.PI / 2;

/** Footprints (w across, d along the facing) of the furniture that blocks. */
const FOOTPRINT: Record<FurnitureKind, [number, number, boolean]> = {
  desk: [DESK_W, DESK_D, true],
  table: [TABLE_W, TABLE_D, true],
  chair: [0.62, 0.6, false],
  sofa: [1.96, 0.82, true],
  loungeChair: [1.0, 0.75, false],
  bookcase: [0.96, 0.6, true],
  plant: [0.42, 0.45, true],
  coffeeTable: [1.32, 0.8, true],
  cabinet: [0.86, 0.9, true],
  coffeeMachine: [0.3, 0.38, false],
  fridge: [1.03, 0.72, true],
  lamp: [0.3, 0.35, true],
};

function makeDesk(id: string, agent: string, teamId: string | null, roomId: string, bay: string | null, kind: DeskKind, cx: number, cz: number, facing: number, surface: "desk" | "table" = "desk"): Desk {
  const d = dirOf(facing);
  const side = { x: round(Math.cos(facing)), z: round(-Math.sin(facing)) };
  // A table is deeper than a desk: its seat (and the spots behind and beside it) sit back by the difference.
  const off = surface === "desk" ? SEAT_OFFSET : SEAT_OFFSET + (TABLE_D - DESK_D) / 2;
  const seat = { x: round(cx - d.x * off), z: round(cz - d.z * off) };
  const [w, dd] = surface === "desk" ? [DESK_W, DESK_D] : [TABLE_W, TABLE_D];
  return {
    id,
    agent,
    teamId,
    roomId,
    bay,
    kind,
    center: { x: round(cx), z: round(cz) },
    facing,
    seat,
    view: { x: round(seat.x - d.x * VIEW_OFFSET), z: round(seat.z - d.z * VIEW_OFFSET) },
    visit: { x: round(seat.x + side.x * VISIT_OFFSET), z: round(seat.z + side.z * VISIT_OFFSET) },
    bounds: turnedBox(cx, cz, w, dd, facing),
    surface,
  };
}

/** One block of desks with its own door: a team room without bays, or one bay of a hall. */
export interface Section {
  room: CatalogRoom;
  teamId: string | null;
  bay: { id: string; name: string } | null;
  agents: string[];
  spares: number;
  cols: number;
  width: number;
}

/** The id of a spare desk: the n-th of its room's section (bay). */
export const spareId = (room: string, bay: string | null, n: number) => `spare:${room}:${bay ?? "-"}:${n}`;

const sparesFor = (agents: readonly CatalogAgent[]) => Math.min(MAX_SPARES, agents.reduce((n, a) => n + Math.max(0, (a.max_copies ?? 1) - 1), 0));

/** The agents of each team room (and bay), the lead first, then in catalogue order; an agent whose room or bay the catalogue does not list sits in its team's room (or the first team room), in the room's first bay. */
export function sections(catalog: Catalog): Map<string, Section[]> {
  const rooms = [...catalog.rooms].sort((a, b) => a.order - b.order);
  const teamRooms = rooms.filter((r) => r.id !== FOUNDER_ROOM && r.id !== DEVICE_ROOM);
  const leads = new Set(catalog.teams.map((t) => t.lead));
  const roomOf = (a: CatalogAgent): CatalogRoom | undefined =>
    teamRooms.find((r) => r.id === a.room) ?? teamRooms.find((r) => r.id === catalog.teams.find((t) => t.id === a.team)?.room) ?? teamRooms[0];
  const byRoom = new Map<string, CatalogAgent[]>();
  for (const a of catalog.agents) {
    const r = roomOf(a);
    if (r) byRoom.set(r.id, [...(byRoom.get(r.id) ?? []), a]);
  }
  const out = new Map<string, Section[]>();
  for (const room of teamRooms) {
    const members = [...(byRoom.get(room.id) ?? [])].sort((a, b) => Number(leads.has(b.name)) - Number(leads.has(a.name)));
    const teamId = catalog.teams.find((t) => t.room === room.id)?.id ?? members[0]?.team ?? null;
    const parts =
      room.bays.length > 0
        ? room.bays.map((bay, i) => ({ bay, agents: members.filter((a) => a.bay === bay.id || (i === 0 && !room.bays.some((b) => b.id === a.bay))) }))
        : [{ bay: null, agents: members }];
    out.set(
      room.id,
      parts.map(({ bay, agents }) => {
        const spares = sparesFor(agents);
        const max = bay ? BAY_COLS : MAX_COLS;
        const cols = Math.max(1, Math.min(max, agents.length + spares));
        const min = bay ? MIN_BAY_W : MIN_ROOM_W;
        return { room, teamId, bay: bay ? { id: bay.id, name: bay.name } : null, agents: agents.map((a) => a.name), spares, cols, width: Math.max(min, cols * DESK_PITCH + 0.8) };
      }),
    );
  }
  return out;
}

/**
 * Build the floor for a catalogue. Every catalogue agent gets exactly one desk, in its room (and bay); each room
 * or bay keeps a spare desk for every temporary copy its agents may run (`max_copies` above one, at most
 * MAX_SPARES). The rooms stand in factory order (the catalogue's `order`), and numbers 1 to 9 go to them in
 * that order.
 */
export function buildOfficeLayout(catalog: Catalog): OfficeLayout {
  const ordered = [...catalog.rooms].sort((a, b) => a.order - b.order);
  const blocks = sections(catalog);
  const orchestrator = catalog.agents.find((a) => a.role === "orchestrator")?.name ?? null;
  const allSections = [...blocks.values()].flat();
  const rows = Math.max(1, ...allSections.map((s) => Math.ceil((s.agents.length + s.spares) / s.cols)));
  const roomDepth = Math.ceil(Math.max(8, ROW0_Z + (rows - 1) * ROW_PITCH + SEAT_OFFSET + VIEW_OFFSET + 1.9) / NAV_CELL) * NAV_CELL;
  const widthOf = (r: CatalogRoom) =>
    r.id === FOUNDER_ROOM ? FOUNDER_W : r.id === DEVICE_ROOM ? DEVICE_ROOM_W + LOUNGE_W : (blocks.get(r.id) ?? []).reduce((n, s) => n + s.width, 0) || MIN_ROOM_W;
  // Balance the two wings while keeping the entrance, founder and device room north.
  const southRooms = new Set<string>();
  const total = ordered.reduce((n,r)=>n+widthOf(r),0);
  let southWidth = 0;
  if (ordered.some(r=>r.id==="engineering") && ordered.length>=4) {
    const candidates=ordered.filter(r=>r.id!==FOUNDER_ROOM && r.id!==DEVICE_ROOM && r.id!==ordered[1]?.id);
    for (const r of candidates.sort((a,b)=>widthOf(b)-widthOf(a))) {
      if (r.id==="engineering" || Math.abs(total/2-southWidth-widthOf(r))<Math.abs(total/2-southWidth)) {
        southRooms.add(r.id);
        southWidth+=widthOf(r);
      }
    }
  }
  const northWidth=total-southWidth;
  const width = Math.max(northWidth,southWidth,MIN_ROOM_W);
  const depth = roomDepth*(southWidth?2:1) + CORRIDOR;
  const spineZ = round(roomDepth + CORRIDOR / 2);
  const laneZ = round(roomDepth - 0.8);

  const rooms: Room[] = [];
  const desks: Desk[] = [];
  const spares: Desk[] = [];
  const boards: Board[] = [];
  const racks: Rack[] = [];
  const decor: Decor[] = [];
  const windows: Window[] = [];
  const branches: Record<string, Vec2[]> = {};
  const walls: Rect[] = [];
  const doors: Door[] = [];
  const furniture: Furnishing[] = [];
  const extraObstacles: Rect[] = [];
  /** A port's way out of a room: south to the room's lane, along it to its door, out to the corridor. */
  const branch = (port: Vec2, doorX: number): Vec2[] => [port, { x: port.x, z: laneZ }, { x: round(doorX), z: laneZ }, { x: round(doorX), z: round(roomDepth) }, { x: round(doorX), z: spineZ }];
  const put = (kind: FurnitureKind, x: number, z: number, yaw: number, y = 0, teamId?: string | null) => {
    const [w, d, blocks] = FOOTPRINT[kind];
    furniture.push({ kind, x: round(x), z: round(z), y, yaw, blocks, bounds: turnedBox(x, z, w, d, yaw), ...(teamId !== undefined ? { teamId } : {}) });
  };
  const hWall = (x1: number, x2: number, z: number) => {
    if (x2 - x1 > 0.01) walls.push({ x1: round(x1), z1: round(z - WALL_T / 2), x2: round(x2), z2: round(z + WALL_T / 2) });
  };
  const vWall = (x: number, z1: number, z2: number) => {
    if (z2 - z1 > 0.01) walls.push({ x1: round(x - WALL_T / 2), z1: round(z1), x2: round(x + WALL_T / 2), z2: round(z2) });
  };
  /** A room's south wall onto the corridor, with a door at each of `doorXs`. */
  const southWall = (x1: number, x2: number, doorXs: readonly number[]) => {
    let from = x1;
    for (const dx of doorXs) {
      hWall(from, dx - ROOM_DOOR / 2, roomDepth);
      doors.push({ x: round(dx), z: round(roomDepth), width: ROOM_DOOR, along: "x", closed: false });
      from = dx + ROOM_DOOR / 2;
    }
    hWall(from, x2, roomDepth);
  };
  const signOver = (x: number) => ({ x: round(x), y: 2.45, z: round(roomDepth + WALL_T / 2 + 0.02), yaw: SOUTH });
  const entryAt = (x: number) => ({ x: round(x), z: round(roomDepth + 1.4), yaw: 0 });
  const roomRect = (x1: number, x2: number): Rect => ({ x1: round(x1), z1: 0, x2: round(x2), z2: round(roomDepth) });

  // ---- outer walls, with the glass entrance in the corridor's west wall
  hWall(0, width, 0);
  hWall(0, width, depth);
  vWall(0, 0, spineZ - ENTRANCE_DOOR / 2);
  vWall(0, spineZ + ENTRANCE_DOOR / 2, depth);
  vWall(width, 0, depth);
  doors.push({ x: 0, z: spineZ, width: ENTRANCE_DOOR, along: "z", closed: true });
  extraObstacles.push({ x1: round(-WALL_T / 2), z1: round(spineZ - ENTRANCE_DOOR / 2), x2: round(WALL_T / 2), z2: round(spineZ + ENTRANCE_DOOR / 2) });

  // Set by the rooms that have them (assigned in the loop below).
  const got: { founder: OfficeLayout["founder"] | null; goalWall: Panel | null; mission: OfficeLayout["mission"] | null; lounge: OfficeLayout["lounge"]; loungeRoom: Room | null; deployRack: OfficeLayout["deployRack"] } = {
    founder: null,
    goalWall: null,
    mission: null,
    lounge: { bounds: { x1: 0, z1: 0, x2: 0, z2: 0 }, seats: [] },
    loungeRoom: null,
    deployRack: null,
  };

  let northX=0, southX=0;
  ordered.forEach((room, i) => {
    const w = widthOf(room);
    const south = southRooms.has(room.id);
    const x1 = south ? southX : northX;
    const wallStart=walls.length, doorStart=doors.length, furnitureStart=furniture.length;
    const deskStart=desks.length, spareStart=spares.length, windowStart=windows.length;
    const x2 = x1 + w;
    const key = i < 9 ? i + 1 : null;
    if (x1 > 0) vWall(x1, 0, roomDepth);
    put("plant", x1 + 0.55, roomDepth - 0.55, 0);
    put("plant", x2 - 0.55, roomDepth - 0.55, 0);

    if (room.id === FOUNDER_ROOM) {
      // Her desk faces the door; she sits north of it, the goal wall behind her, the mission board by the west wall.
      const doorX = x1 + w / 2;
      southWall(x1, x2, [doorX]);
      rooms.push({ id: room.id, teamId: null, name: room.name, kind: "founder", order: room.order, bounds: roomRect(x1, x2), key, entry: entryAt(doorX), sign: signOver(doorX), bays: [] });
      const fc = { x: round(x1 + w / 2 + 0.6), z: round(roomDepth - 4.0) };
      got.founder = {
        center: fc,
        facing: SOUTH,
        bounds: box(fc.x, fc.z, DESK_W, DESK_D),
        tray: { x: round(fc.x - 0.45), y: 0.79, z: round(fc.z + 0.12) },
        drop: { x: round(fc.x - 0.45), z: round(fc.z + DESK_D / 2 + 0.55), facing: NORTH },
        phone: { x: round(fc.x + 0.5), y: 0.79, z: round(fc.z + 0.1) },
        visit: { x: round(fc.x + 0.6), z: round(fc.z + DESK_D / 2 + 0.8), facing: NORTH },
      };
      put("desk", fc.x, fc.z, SOUTH);
      put("chair", fc.x, round(fc.z - SEAT_OFFSET), SOUTH);
      got.goalWall = { x: round(fc.x), y: 1.75, z: round(WALL_T / 2 + 0.03), yaw: SOUTH, width: 3.6, height: 1.5 };
      const mx = round(x1 + 1.0);
      const mz = round(roomDepth / 2 - 0.4);
      got.mission = { x: mx, y: 1.5, z: mz, yaw: EAST, width: 3.0, height: 1.7, front: { x: round(mx + 1.5), z: mz }, bounds: box(mx, mz, 0.4, 3.1) };
      for (let k = 0; k < 2; k++) put("bookcase", x2 - 0.4, 1.4 + k * 1.2, WEST);
      for (let z = 2.2; z < roomDepth - 1.5; z += 3.0) if (Math.abs(z - mz) > 2) windows.push({ x: round(WALL_T / 2 + 0.01), z: round(z), yaw: EAST, width: 1.8, bottom: 0.95, top: 2.45 });
    } else if (room.id === DEVICE_ROOM) {
      // The racks along the device part's exterior wall, facing south; the lounge and the kitchen east of them.
      const dcx = x1 + DEVICE_ROOM_W / 2;
      const lx = x1 + DEVICE_ROOM_W;
      const loungeDoor = lx + 5.2;
      southWall(x1, x2, [dcx, loungeDoor]);
      rooms.push({ id: room.id, teamId: null, name: room.name, kind: "devices", order: room.order, bounds: roomRect(x1, x2), key, entry: entryAt(dcx), sign: signOver(dcx), bays: [] });
      RACK_IDS.forEach((rid, k) => {
        const rx = round(dcx + (k - (RACK_IDS.length - 1) / 2) * RACK_PITCH);
        const rz = round(WALL_T / 2 + 0.08 + RACK_D / 2);
        const front = { x: rx, z: round(rz + RACK_D / 2 + 0.85) };
        racks.push({ id: rid, x: rx, z: rz, facing: SOUTH, bounds: box(rx, rz, RACK_W, RACK_D), front, light: { x: rx, y: round(RACK_H - 0.12), z: round(rz + RACK_D / 2 + 0.01) } });
        branches[`rack:${rid}`] = branch(front, dcx);
      });
      const cz = 3.6;
      put("sofa", lx + 3.4, cz - 1.4, SOUTH);
      put("coffeeTable", lx + 3.4, cz, 0);
      put("sofa", lx + 3.4, cz + 1.4, NORTH);
      put("loungeChair", lx + 5.6, cz, WEST);
      put("loungeChair", lx + 1.2, cz, EAST);
      put("lamp", lx + 5.6, cz - 1.5, 0);
      put("cabinet", x2 - 0.65, 1.4, WEST);
      put("coffeeMachine", x2 - 0.7, 1.4, WEST, 0.9);
      put("fridge", x2 - 0.55, 2.7, WEST);
      decor.push({ kind: "counter", x: round(x2 - 0.42), y: 0, z: 4.2, yaw: WEST, bounds: box(x2 - 0.42, 4.2, 0.62, 1.5) });
      decor.push({ kind: "waterCooler", x: round(x2 - 0.45), y: 0, z: 5.5, yaw: WEST, bounds: box(x2 - 0.45, 5.5, 0.4, 0.4) });
      decor.push({ kind: "rug", x: round(lx + 3.4), y: 0.009, z: cz, yaw: 0, bounds: null });
      got.lounge = {
        bounds: { x1: round(lx + 0.2), z1: 0.6, x2: round(x2 - 1.3), z2: round(cz + 3.0) },
        seats: [
          { x: round(lx + 2.95), z: round(cz - 1.35), facing: SOUTH },
          { x: round(lx + 3.85), z: round(cz - 1.35), facing: SOUTH },
          { x: round(lx + 2.95), z: round(cz + 1.35), facing: NORTH },
          { x: round(lx + 3.85), z: round(cz + 1.35), facing: NORTH },
          { x: round(lx + 5.6), z: round(cz), facing: WEST },
          { x: round(lx + 1.2), z: round(cz), facing: EAST },
        ],
      };
      got.loungeRoom = { id: "lounge", teamId: null, name: "lounge", kind: "lounge", order: room.order, bounds: got.lounge.bounds, key: null, entry: entryAt(loungeDoor), sign: { x: round(lx + 3.4), y: 2.3, z: 0.9, yaw: 0 }, bays: [] };
    } else {
      // A team room: its sections (bays) west to east, each with its door, desks in rows facing the exterior wall.
      const parts = blocks.get(room.id) ?? [];
      const teamId = parts[0]?.teamId ?? null;
      const bays: Bay[] = [];
      const doorXs: number[] = [];
      const ports: { key: string; port: Vec2 }[] = [];
      let sx = x1;
      for (const part of parts) {
        const pcx = sx + part.width / 2;
        doorXs.push(pcx);
        const bayId = part.bay?.id ?? null;
        if (part.bay) bays.push({ id: part.bay.id, name: part.bay.name, roomId: room.id, bounds: roomRect(sx, sx + part.width), doorX: round(pcx), sign: { x: round(pcx), y: 2.62, z: round(WALL_T / 2 + 0.03), yaw: SOUTH } });
        const all = [...part.agents, ...Array.from({ length: part.spares }, () => "")];
        all.forEach((agent, k) => {
          const row = Math.floor(k / part.cols);
          const inRow = Math.min(part.cols, all.length - row * part.cols);
          const col = k % part.cols;
          const dx = pcx + (col - (inRow - 1) / 2) * DESK_PITCH;
          const dz = ROW0_Z + row * ROW_PITCH;
          if (agent) {
            const review = agent === VERIFIER;
            const d = makeDesk(`desk:${agent}`, agent, teamId, room.id, bayId, review ? "review" : "team", dx, dz, NORTH, review ? "table" : "desk");
            desks.push(d);
            ports.push({ key: `agent:${agent}`, port: d.visit });
          } else spares.push(makeDesk(spareId(room.id, bayId, k - part.agents.length), "", teamId, room.id, bayId, "spare", dx, dz, NORTH));
        });
        if (part.bay?.id === DEPLOY_BAY) {
          const rx = round(sx + part.width - 0.75);
          const rz = round(WALL_T / 2 + 0.08 + RACK_D / 2);
          got.deployRack = { x: rx, z: rz, bounds: box(rx, rz, RACK_W, RACK_D), light: { x: rx, y: round(RACK_H - 0.12), z: round(rz + RACK_D / 2 + 0.01) } };
        }
        sx += part.width;
      }
      southWall(x1, x2, doorXs);
      const mid = doorXs[Math.floor((doorXs.length - 1) / 2)] ?? x1 + w / 2;
      // The room's tracks run along its lane to its middle door, so a packet between two bays stays in the hall.
      for (const p of ports) branches[p.key] = branch(p.port, mid);
      rooms.push({ id: room.id, teamId, name: room.name, kind: "team", order: room.order, bounds: roomRect(x1, x2), key, entry: { ...entryAt(mid), z: round(roomDepth - 1.15) }, sign: signOver(mid), bays });
      // The plan board over the room's first section, on the exterior wall the agents face.
      const first = parts[0];
      const bx = round(x1 + (first?.width ?? w) / 2);
      for (const bay of bays.slice(1)) windows.push({x: bay.doorX, z: .105, yaw: SOUTH, width: bay.bounds.x2 - bay.bounds.x1 - .5, bottom: .55, top: 2.34});
      boards.push({ id: `board:${room.id}`, roomId: room.id, teamId, x: bx, y: 1.6, z: round(WALL_T / 2 + 0.03), yaw: SOUTH, width: round(Math.min(2.8, (first?.width ?? w) - 1.6)), height: 1.3, stand: { x: bx, z: round(WALL_T / 2 + 0.6), facing: NORTH } });
    }
    if (!south) {
      northX=x2;
      return;
    }
    southX=x2;
    // Mirror just this room across the shared hall. Branches share a port with
    // their desk, so transform each position once, including shared endpoints.
    const seen = new Set<Vec2>();
    function flip(p:Vec2){
      if(seen.has(p))return;
      seen.add(p);
      p.z=round(depth-p.z);
    }
    function rect(b:Rect){
      [b.z1,b.z2]=[round(depth-b.z2),round(depth-b.z1)];
    }
    function face(p:Vec2 & {yaw:number}){
      flip(p);p.yaw=Math.PI-p.yaw;
    }
    const current=rooms.at(-1)!;
    rect(current.bounds);face(current.sign);face(current.entry);
    current.entry.yaw=Math.PI;
    for(const b of current.bays){rect(b.bounds);face(b.sign);}
    walls.slice(wallStart).forEach(rect);
    doors.slice(doorStart).forEach(flip);
    windows.slice(windowStart).forEach(face);
    for(const f of furniture.slice(furnitureStart)){face(f);rect(f.bounds);}
    for(const d of [...desks.slice(deskStart),...spares.slice(spareStart)]){
      flip(d.center);flip(d.seat);flip(d.visit);flip(d.view);rect(d.bounds);
      // Keep the visitor clear of the deep review tabletop on the reflected grid.
      if(d.surface==="table")d.visit.z=round(d.visit.z-.1);
      d.facing=SOUTH;
      branches['agent:'+d.agent]?.forEach(flip);
    }
    const board=boards.at(-1)!;
    face(board);flip(board.stand);board.stand.facing=SOUTH;
    if(current.bays.some(b=>b.id===DEPLOY_BAY) && got.deployRack){
      flip(got.deployRack);flip(got.deployRack.light);rect(got.deployRack.bounds);
    }
  });
  // Open meeting islands sit between door axes, with the centre lane kept clear.
  for(const side of [-1,1]){
    if(side===1 && !southWidth)continue;
    let last=-5, island=side===1?1:0;
    for(let x=2.2;x<width-1.8;x+=.5){
      if(x-last<7 || doors.some(d=>d.along==="x" && (d.z-spineZ)*side>0 && Math.abs(d.x-x)<2.25))continue;
      const z=spineZ+side*2.5;
      if(island++%2===0){
        put("sofa",x,z+side*.74,side===1?NORTH:SOUTH);
        put("coffeeTable",x,z-side*.53,0);
        put("lamp",x-1.36,z+side*.74,0);
      } else {
        put("table",x,z,0);
        for(const dx of [-.54,.54])for(const dz of [-.97,.97])put("chair",x+dx,z+dz,dz>0?NORTH:SOUTH);
      }
      put("plant",x+1.36,z+side*.74,0);
      last=x;
    }
  }
  if(northWidth>0 && width-northWidth>.1)vWall(northWidth,0,roomDepth);
  if(southWidth>0 && width-southWidth>.1)vWall(southWidth,depth-roomDepth,depth);
  // A library and boardroom fill the open end beside the device studio.
  if(northWidth>0 && width-northWidth>5){
    const centre=(northWidth+width)/2;
    for(let i=-1;i<=1;i++){
      put("bookcase",centre+i*1.12,.48,SOUTH);
      put("table",centre,roomDepth*.49+i*1.94,EAST);
      for(const side of [-1,1]) for(const j of [-.48,.48])put("chair",centre+side*1.04,roomDepth*.49+i*1.94+j,side>0?WEST:EAST);
    }
    for(const side of [-1,1]) put("plant",centre+side*2,1,SOUTH);
    windows.push({x:width-.105,z:roomDepth*.48,yaw:WEST,width:5,bottom:.48,top:2.55});
  }
  if (got.loungeRoom) rooms.push(got.loungeRoom);
  const { goalWall, mission, lounge, deployRack } = got;
  let founder = got.founder;

  // Without a founder's office in the catalogue her desk stands against the corridor's south wall, by the entrance.
  if (!founder) {
    const fc = { x: 3.2, z: round(depth - WALL_T / 2 - DESK_D / 2 - 0.1) };
    const drop = { x: round(fc.x - 0.45), z: round(fc.z - DESK_D / 2 - 0.55), facing: SOUTH };
    founder = { center: fc, facing: NORTH, bounds: box(fc.x, fc.z, DESK_W, DESK_D), tray: { x: drop.x, y: 0.79, z: round(fc.z - 0.12) }, drop, phone: { x: round(fc.x + 0.5), y: 0.79, z: round(fc.z - 0.1) }, visit: { x: round(fc.x + 1.0), z: drop.z, facing: SOUTH } };
    put("desk", fc.x, fc.z, NORTH);
  }
  const f = founder as OfficeLayout["founder"];
  const wall: Panel = goalWall ?? { x: f.center.x, y: 1.75, z: round(WALL_T / 2 + 0.03), yaw: SOUTH, width: 3.6, height: 1.5 };
  const mboard = mission ?? { x: 1, y: 1.5, z: round(roomDepth / 2), yaw: EAST, width: 3.0, height: 1.7, front: { x: 2.5, z: round(roomDepth / 2) }, bounds: box(1, roomDepth / 2, 0.4, 3.1) };

  // ---- desks, chairs, the route panel over the Orchestrator's desk
  for (const d of [...desks, ...spares]) {
    put(d.surface, d.center.x, d.center.z, d.facing);
    put("chair", d.seat.x, d.seat.z, d.facing, 0, d.teamId);
  }
  const od = orchestrator ? desks.find((d) => d.agent === orchestrator) : undefined;
  const routePanel: Panel | null = od ? { x: od.center.x, y: 1.95, z: round(od.center.z - DESK_D / 2 - 0.05), yaw: SOUTH, width: 2.2, height: 1.05 } : null;

  // The east end of the shared hall looks out across the skyline.
  decor.push({ kind:"clock",x:round(width-.105),y:2.15,z:spineZ,yaw:WEST,bounds:null });
  for(const side of [-1,1]) for(const offset of [1.65,3.74]) windows.push({x:round(width-.105),z:round(spineZ+side*offset),yaw:WEST,width:1.92,bottom:.38,top:2.73});
  if(!southWidth)for(let x=2;x<width-2;x+=4) windows.push({x,z:depth-.105,yaw:NORTH,width:3,bottom:.4,top:2.6});

  const obstacles = [...walls, ...extraObstacles, ...furniture.filter((x) => x.blocks).map((x) => x.bounds), ...racks.map((r) => r.bounds), ...(deployRack ? [deployRack.bounds] : []), mboard.bounds, ...decor.flatMap((d) => (d.bounds ? [d.bounds] : []))];
  const nav = buildNavGrid(width, depth, NAV_CELL, obstacles, BODY_RADIUS);

  const deskByAgent: Record<string, Desk> = {};
  for (const d of desks) deskByAgent[d.agent] = d;

  const founderRoom = rooms.find((r) => r.kind === "founder");
  branches.founder = founderRoom ? branch(f.drop, (founderRoom.bounds.x1 + founderRoom.bounds.x2) / 2) : [f.drop, { x: f.drop.x, z: spineZ }];
  const spineXs = Object.values(branches).map((b) => b[b.length - 1]!.x);
  const tracks: Tracks = { spineZ, spineX1: round(Math.min(...spineXs)), spineX2: round(Math.max(...spineXs)), branches };

  return {
    width: round(width),
    depth: round(depth),
    wallHeight: WALL_H,
    rooms,
    desks,
    deskByAgent,
    spares,
    founder: f,
    goalWall: wall,
    lounge,
    walls,
    doors,
    furniture,
    obstacles,
    spawn: { x: 1.4, z: spineZ, yaw: southWidth ? -1.98 : -Math.PI / 2 },
    door: { x: 1.2, z: round(spineZ + 0.6) },
    nav,
    racks,
    deployRack,
    boards,
    routePanel,
    mission: mboard,
    tracks,
    windows,
    decor,
  };
}

const collinear = (a: Vec2, b: Vec2, c: Vec2) => Math.abs((b.x - a.x) * (c.z - a.z) - (b.z - a.z) * (c.x - a.x)) < 1e-6;

/**
 * A polyline without repeated points or points on a straight line between their neighbours. That
 * also drops a step out and back along one line (two desks on the same side of a room's door): the
 * track goes straight from one to the other.
 */
export function simplifyPolyline(points: readonly Vec2[]): Vec2[] {
  const out: Vec2[] = [];
  for (const p of points) {
    const last = out[out.length - 1];
    if (last && Math.abs(last.x - p.x) < 1e-6 && Math.abs(last.z - p.z) < 1e-6) continue;
    while (out.length >= 2 && collinear(out[out.length - 2]!, out[out.length - 1]!, p)) out.pop();
    const again = out[out.length - 1];
    if (again && Math.abs(again.x - p.x) < 1e-6 && Math.abs(again.z - p.z) < 1e-6) continue;
    out.push(p);
  }
  return out;
}

/** The floor track from one port to another: out along the first's branch, along the corridor, in along the second's. Empty if either is unknown. */
export function trackRoute(layout: Pick<OfficeLayout, "tracks">, from: Port, to: Port): Vec2[] {
  const a = layout.tracks.branches[from];
  const b = layout.tracks.branches[to];
  if (!a || !b) return [];
  if (from === to) return [a[0]!];
  // Two ports of the same room share the end of their branches: turn at the first shared point.
  const shared = a.findIndex((p) => b.some((q) => q.x === p.x && q.z === p.z));
  if (shared >= 0) {
    const j = b.findIndex((q) => q.x === a[shared]!.x && q.z === a[shared]!.z);
    return simplifyPolyline([...a.slice(0, shared + 1), ...b.slice(0, j).reverse()]);
  }
  return simplifyPolyline([...a, ...[...b].reverse()]);
}

/** Length of a polyline in metres. */
export function polylineLength(points: readonly Vec2[]): number {
  let n = 0;
  for (let i = 1; i < points.length; i++) n += Math.hypot(points[i]!.x - points[i - 1]!.x, points[i]!.z - points[i - 1]!.z);
  return n;
}

/** The point a share `t` (0 to 1) of the way along a polyline; written into `out`. */
export function pointAlong(points: readonly Vec2[], t: number, out: Vec2 = { x: 0, z: 0 }): Vec2 {
  if (points.length === 0) return out;
  const total = polylineLength(points);
  let left = Math.max(0, Math.min(1, t)) * total;
  for (let i = 1; i < points.length; i++) {
    const a = points[i - 1]!;
    const b = points[i]!;
    const seg = Math.hypot(b.x - a.x, b.z - a.z);
    if (left <= seg && seg > 0) {
      out.x = a.x + ((b.x - a.x) * left) / seg;
      out.z = a.z + ((b.z - a.z) * left) / seg;
      return out;
    }
    left -= seg;
  }
  const last = points[points.length - 1]!;
  out.x = last.x;
  out.z = last.z;
  return out;
}

/** A path for a walker on the floor's grid (see navigation.ts). */
export const findPath = (layout: OfficeLayout, from: Vec2, to: Vec2) => astar(layout.nav, from.x, from.z, to.x, to.z);

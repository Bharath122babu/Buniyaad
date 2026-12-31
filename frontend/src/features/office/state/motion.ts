// Where each agent's body should be for what it is doing, and one step of walking there. Pure: the
// scene calls `stepActor` once per frame for each agent, with the goal `goalFor` gives. An agent
// gets up from its chair before it walks and sits down when it arrives (`sit` eases between 0,
// standing, and 1, seated), and the distance it has walked along its path is kept, so a task
// packet carried on a handoff can keep pace with it.
import type { OfficeLayout } from "./layout";
import { astar, simplifyPath, type Vec2 } from "./navigation";
import type { TempCopy } from "./live";
import type { AgentActivity } from "./reducer";

export type Pose = "sit" | "stand" | "walk";

export interface Goal {
  /** Changes whenever the destination changes; a new key plans a new path. */
  key: string;
  x: number;
  z: number;
  facing: number;
  pose: "sit" | "stand";
  /** Reported once the agent has stood here for `dwell` seconds. */
  tripId: string | null;
  dwell: number;
}

export interface Actor {
  agent: string;
  x: number;
  z: number;
  facing: number;
  pose: Pose;
  path: Vec2[];
  pathIndex: number;
  goalKey: string;
  /** Seconds at the goal. */
  dwell: number;
  reported: string | null;
  /** 0 standing, 1 seated; eases between the two in SIT_TIME. */
  sit: number;
  /** Metres walked along the current path, and its length. */
  walked: number;
  pathLength: number;
}

export const WALK_SPEED = 2.0;
export const TURN_RATE = 9;
export const HANDOFF_DWELL = 1.2;
export const DROP_DWELL = 1.0;
/** How long an agent she called stands with her before it goes back. */
export const CALL_DWELL = 8;
/** How far from her it stops. */
export const CALL_GAP = 1.1;
/** Seconds to sit down or to get up. */
export const SIT_TIME = 0.45;

const angleTo = (from: Vec2, to: Vec2) => Math.atan2(to.x - from.x, to.z - from.z);

export function shortestAngle(a: number): number {
  let d = a % (Math.PI * 2);
  if (d > Math.PI) d -= Math.PI * 2;
  if (d < -Math.PI) d += Math.PI * 2;
  return d;
}

/**
 * The goal of one agent. `slot` spreads agents who go to the same tray at once (0, 1, 2, ...).
 * An agent whose desk is missing from the layout has no goal (null).
 */
export function goalFor(a: AgentActivity, layout: OfficeLayout, slot = 0): Goal | null {
  const desk = layout.deskByAgent[a.agent];
  if (!desk) return null;
  switch (a.kind) {
    case "waiting":
      // Up from the chair, beside the desk, turned to the aisle: "I need you".
      return { key: `${desk.id}:wait`, x: desk.visit.x, z: desk.visit.z, facing: desk.facing + Math.PI, pose: "stand", tripId: null, dwell: 0 };
    case "handoff": {
      const to = a.trip?.to ? layout.deskByAgent[a.trip.to] : undefined;
      if (!to || !a.trip) break;
      return { key: a.trip.id, x: to.visit.x, z: to.visit.z, facing: angleTo(to.visit, to.seat), pose: "stand", tripId: a.trip.id, dwell: HANDOFF_DWELL };
    }
    case "delivering": {
      if (!a.trip) break;
      const d = layout.founder.drop;
      const offset = ((slot % 3) - 1) * 0.65 + Math.floor(slot / 3) * 0.2;
      return { key: `${a.trip.id}#${slot}`, x: d.x + offset, z: d.z - Math.floor(slot / 3) * 0.6, facing: d.facing, pose: "stand", tripId: a.trip.id, dwell: DROP_DWELL };
    }
    case "visiting": {
      // She called it over: it comes to stand a step from where she was, facing her.
      const at = a.trip?.at;
      if (!at || !a.trip) break;
      const dx = desk.seat.x - at.x;
      const dz = desk.seat.z - at.z;
      const len = Math.hypot(dx, dz) || 1;
      const spot = { x: at.x + (dx / len) * CALL_GAP, z: at.z + (dz / len) * CALL_GAP };
      return { key: a.trip.id, x: spot.x, z: spot.z, facing: angleTo(spot, at), pose: "stand", tripId: a.trip.id, dwell: CALL_DWELL };
    }
    case "planning": {
      // The Orchestrator stands at its room's board while it plans.
      const b = layout.boards.find((x) => x.roomId === desk.roomId);
      if (!b) break;
      return { key: `${b.id}:plan`, x: b.stand.x, z: b.stand.z, facing: b.stand.facing, pose: "stand", tripId: null, dwell: 0 };
    }
    case "receiving": {
      // Up beside the desk, turned to her desk, to take the paper she sent.
      const f = layout.founder.center;
      return { key: `${desk.id}:receive`, x: desk.visit.x, z: desk.visit.z, facing: angleTo(desk.visit, f), pose: "stand", tripId: null, dwell: 0 };
    }
    case "lounge": {
      const s = a.loungeSeat !== null ? layout.lounge.seats[a.loungeSeat] : undefined;
      if (!s) break;
      return { key: `lounge:${a.loungeSeat}`, x: s.x, z: s.z, facing: s.facing, pose: "sit", tripId: null, dwell: 0 };
    }
    default:
      break;
  }
  // At the desk; the chair swivels toward the agent it looks at, if any.
  const look = a.lookAt ? layout.deskByAgent[a.lookAt] : undefined;
  const facing = look ? angleTo(desk.seat, look.center) : desk.facing;
  return { key: `${desk.id}:sit`, x: desk.seat.x, z: desk.seat.z, facing, pose: "sit", tripId: null, dwell: 0 };
}

/** A new actor, seated at its desk. */
export function createActor(agent: string, layout: OfficeLayout): Actor {
  const desk = layout.deskByAgent[agent];
  const x = desk?.seat.x ?? layout.spawn.x;
  const z = desk?.seat.z ?? layout.spawn.z;
  return { agent, x, z, facing: desk?.facing ?? 0, pose: "sit", path: [], pathIndex: 0, goalKey: desk ? `${desk.id}:sit` : "", dwell: 0, reported: null, sit: 1, walked: 0, pathLength: 0 };
}

/** The share of its current path an actor has walked (1 once it is there). */
export const walkProgress = (a: Actor) => (a.pathLength <= 1e-6 ? (a.pathIndex >= a.path.length ? 1 : 0) : Math.min(1, a.walked / a.pathLength));

/**
 * Move an actor one frame toward its goal; changes `actor` in place (no allocation unless the goal
 * changed). Returns the goal's trip id the one frame it is done (the agent stood long enough), else
 * null. A goal the grid cannot reach is reached by stepping there directly, so nobody is ever stuck.
 */
export function stepActor(actor: Actor, goal: Goal, layout: OfficeLayout, dt: number, speed = WALK_SPEED): string | null {
  if (actor.goalKey !== goal.key) {
    actor.goalKey = goal.key;
    actor.dwell = 0;
    actor.reported = null;
    const path = simplifyPath(astar(layout.nav, actor.x, actor.z, goal.x, goal.z));
    actor.path = path.length > 0 ? path : [{ x: goal.x, z: goal.z }];
    actor.pathIndex = 0;
    actor.walked = 0;
    let len = 0;
    let px = actor.x;
    let pz = actor.z;
    for (const p of actor.path) {
      len += Math.hypot(p.x - px, p.z - pz);
      px = p.x;
      pz = p.z;
    }
    actor.pathLength = len;
  }
  if (actor.pathIndex < actor.path.length) {
    // Up from the chair first.
    if (actor.sit > 0) {
      const far = actor.pathLength > 0.05;
      if (far) {
        actor.sit = Math.max(0, actor.sit - dt / SIT_TIME);
        actor.pose = "stand";
        return null;
      }
    }
    let budget = speed * dt;
    while (budget > 0 && actor.pathIndex < actor.path.length) {
      const wp = actor.path[actor.pathIndex]!;
      const dx = wp.x - actor.x;
      const dz = wp.z - actor.z;
      const dist = Math.hypot(dx, dz);
      if (dist <= budget) {
        actor.x = wp.x;
        actor.z = wp.z;
        budget -= dist;
        actor.pathIndex += 1;
        actor.walked += dist;
      } else {
        actor.x += (dx / dist) * budget;
        actor.z += (dz / dist) * budget;
        actor.walked += budget;
        budget = 0;
      }
      if (dist > 1e-4) actor.facing += shortestAngle(Math.atan2(dx, dz) - actor.facing) * Math.min(1, dt * TURN_RATE);
    }
    actor.pose = actor.pathIndex < actor.path.length ? "walk" : goal.pose;
    return null;
  }
  actor.x = goal.x;
  actor.z = goal.z;
  actor.pose = goal.pose;
  actor.sit = goal.pose === "sit" ? Math.min(1, actor.sit + dt / SIT_TIME) : Math.max(0, actor.sit - dt / SIT_TIME);
  actor.facing += shortestAngle(goal.facing - actor.facing) * Math.min(1, dt * TURN_RATE);
  actor.dwell += dt;
  if (goal.tripId !== null && actor.reported !== goal.tripId && actor.dwell >= goal.dwell) {
    actor.reported = goal.tripId;
    return goal.tripId;
  }
  return null;
}

/** A temporary copy's goal: its spare desk, or the door when it leaves (reported once it is out); null without a desk. */
export function goalForCopy(c: Pick<TempCopy, "key" | "deskId" | "leaving">, layout: OfficeLayout): Goal | null {
  if (c.leaving) return { key: c.leaving, x: layout.door.x, z: layout.door.z, facing: layout.spawn.yaw, pose: "stand", tripId: c.leaving, dwell: 0.2 };
  const desk = c.deskId ? layout.spares.find((d) => d.id === c.deskId) : undefined;
  if (!desk) return null;
  return { key: `${desk.id}:sit`, x: desk.seat.x, z: desk.seat.z, facing: desk.facing, pose: "sit", tripId: null, dwell: 0 };
}

/** A temporary copy's body: at the door when it walks in, else already at its spare desk. */
export function createCopyActor(c: Pick<TempCopy, "key" | "deskId" | "arriving">, layout: OfficeLayout): Actor {
  const desk = c.deskId ? layout.spares.find((d) => d.id === c.deskId) : undefined;
  if (c.arriving || !desk) return { agent: c.key, x: layout.door.x, z: layout.door.z, facing: Math.PI / 2, pose: "stand", path: [], pathIndex: 0, goalKey: "", dwell: 0, reported: null, sit: 0, walked: 0, pathLength: 0 };
  return { agent: c.key, x: desk.seat.x, z: desk.seat.z, facing: desk.facing, pose: "sit", path: [], pathIndex: 0, goalKey: `${desk.id}:sit`, dwell: 0, reported: null, sit: 1, walked: 0, pathLength: 0 };
}

/** A fresh copy takes over (a recovery handoff): the body goes to the door and walks back in to the desk. */
export function respawnActor(actor: Actor, layout: OfficeLayout): void {
  actor.x = layout.door.x;
  actor.z = layout.door.z;
  actor.facing = Math.PI / 2;
  actor.pose = "stand";
  actor.sit = 0;
  actor.goalKey = "";
  actor.path = [];
  actor.pathIndex = 0;
  actor.dwell = 0;
  actor.walked = 0;
  actor.pathLength = 0;
}

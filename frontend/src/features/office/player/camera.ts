// The office's cameras, as plain math (all 3D; there is no map). The player walks in first person
// (the default) or third person (V). F follows an agent from behind its shoulder, O flies up to an
// overview of the whole floor, picking a run on the mission board frames that run's agents, and
// the first visit opens with a short sweep over the floor. Every shot is a position and a point to
// look at, written into an existing object; the player blends from shot to shot (Player.tsx).
import type { OfficeLayout, Rect, Vec2 } from "../state/layout";
import { EYE_HEIGHT } from "./controller";

export type ViewMode = "first" | "third";
export type CameraMode = ViewMode | "follow" | "overview" | "focus" | "intro";

export interface CamState {
  mode: CameraMode;
  /** The walking view to go back to. */
  base: ViewMode;
}

export interface Shot {
  px: number;
  py: number;
  pz: number;
  tx: number;
  ty: number;
  tz: number;
}

export const newShot = (): Shot => ({ px: 0, py: 0, pz: 0, tx: 0, ty: 0, tz: -1 });

export const THIRD_BACK = 3.0;
export const THIRD_UP = 2.3;
export const FOLLOW_BACK = 2.6;
export const FOLLOW_UP = 2.15;
/** Closest a camera comes to a wall it was pulled in by. */
export const WALL_GAP = 0.25;
export const INTRO_S = 6.5;
/** The walking modes; the others move the camera on their own and give way to any walking key. */
export const isWalking = (m: CameraMode) => m === "first" || m === "third";

export type CameraKey = "V" | "F" | "O" | "move" | "skip";

/**
 * The next camera state for a key. V switches between first and third person (from any mode,
 * back to walking). F follows, and O flies up, and pressing either again comes back. A walking key
 * ends following, the overview and a focus; any key ends the intro (`skip`). `canFollow` says
 * whether there is an agent to follow.
 */
export function cameraKey(s: CamState, key: CameraKey, canFollow = true): CamState {
  switch (key) {
    case "V": {
      const base: ViewMode = s.mode === s.base ? (s.base === "first" ? "third" : "first") : s.base;
      return { mode: base, base };
    }
    case "F":
      if (s.mode === "follow") return { mode: s.base, base: s.base };
      return canFollow && s.mode !== "intro" ? { mode: "follow", base: s.base } : s;
    case "O":
      if (s.mode === "intro") return s;
      return s.mode === "overview" ? { mode: s.base, base: s.base } : { mode: "overview", base: s.base };
    case "move":
      return isWalking(s.mode) ? s : { mode: s.base, base: s.base };
    case "skip":
      return s.mode === "intro" ? { mode: s.base, base: s.base } : s;
  }
}

/**
 * How far along the ray from (x, z) in direction (dx, dz) (unit) the first wall is, up to `max`.
 * The slab test against each box; walls are axis-aligned.
 */
export function rayToWalls(x: number, z: number, dx: number, dz: number, max: number, walls: readonly Rect[]): number {
  let best = max;
  for (const w of walls) {
    let t0 = 0;
    let t1 = best;
    // x slab, then z slab; no arrays, as this runs every frame in third person.
    if (Math.abs(dx) < 1e-9) {
      if (x < w.x1 || x > w.x2) continue;
    } else {
      const a = (w.x1 - x) / dx;
      const b = (w.x2 - x) / dx;
      t0 = Math.max(t0, Math.min(a, b));
      t1 = Math.min(t1, Math.max(a, b));
      if (t0 > t1) continue;
    }
    if (Math.abs(dz) < 1e-9) {
      if (z < w.z1 || z > w.z2) continue;
    } else {
      const a = (w.z1 - z) / dz;
      const b = (w.z2 - z) / dz;
      t0 = Math.max(t0, Math.min(a, b));
      t1 = Math.min(t1, Math.max(a, b));
      if (t0 > t1) continue;
    }
    if (t0 < best) best = t0;
  }
  return best;
}

/** First person: the eye, looking along yaw and pitch. */
export function firstPersonShot(x: number, z: number, yaw: number, pitch: number, out: Shot): Shot {
  out.px = x;
  out.py = EYE_HEIGHT;
  out.pz = z;
  const c = Math.cos(pitch);
  out.tx = x - Math.sin(yaw) * c;
  out.ty = EYE_HEIGHT + Math.sin(pitch);
  out.tz = z - Math.cos(yaw) * c;
  return out;
}

/**
 * Behind and over a body at (x, z) that looks along (-sin yaw, -cos yaw), pulled in short of any
 * wall between it and the camera, looking at a point ahead of its head.
 */
function behind(x: number, z: number, yaw: number, back: number, up: number, lookY: number, walls: readonly Rect[], out: Shot): Shot {
  const bx = Math.sin(yaw);
  const bz = Math.cos(yaw);
  const d = Math.max(0.4, rayToWalls(x, z, bx, bz, back + WALL_GAP, walls) - WALL_GAP);
  out.px = x + bx * Math.min(back, d);
  out.py = up;
  out.pz = z + bz * Math.min(back, d);
  out.tx = x - bx * 1.2;
  out.ty = lookY;
  out.tz = z - bz * 1.2;
  return out;
}

/** Third person: behind the player's own body. */
export const thirdPersonShot = (x: number, z: number, yaw: number, walls: readonly Rect[], out: Shot) => behind(x, z, yaw, THIRD_BACK, THIRD_UP, 1.35, walls, out);

/** Following an agent whose body faces `facing` (it looks along (sin f, cos f)). */
export const followShot = (x: number, z: number, facing: number, walls: readonly Rect[], out: Shot) => behind(x, z, facing + Math.PI, FOLLOW_BACK, FOLLOW_UP, 1.1, walls, out);

/** The whole floor from above the entrance, high enough to see every room. */
export function overviewShot(layout: Pick<OfficeLayout, "width" | "depth">, out: Shot): Shot {
  const { width: w, depth: d } = layout;
  const span = Math.max(w, d);
  out.px = w * .37;
  out.py = span * 0.72;
  out.pz = d + span * 0.13;
  out.tx = w / 2;
  out.ty = 0;
  out.tz = d * 0.45;
  return out;
}

/** A run's agents framed from above and to the south, close enough to tell them apart. */
export function focusShot(points: readonly Vec2[], out: Shot): Shot {
  if (points.length === 0) return out;
  let cx = 0;
  let cz = 0;
  for (const p of points) {
    cx += p.x;
    cz += p.z;
  }
  cx /= points.length;
  cz /= points.length;
  let spread = 0;
  for (const p of points) spread = Math.max(spread, Math.hypot(p.x - cx, p.z - cz));
  const dist = 3.5 + spread * 1.1;
  out.px = cx;
  out.py = 3.2 + dist * 0.8;
  out.pz = cz + dist * 0.75;
  out.tx = cx;
  out.ty = 0.7;
  out.tz = cz;
  return out;
}

const smooth = (k: number) => k * k * (3 - 2 * k);

/** Writes a shot's six numbers. */
function setShot(out: Shot, px: number, py: number, pz: number, tx: number, ty: number, tz: number): Shot {
  out.px = px;
  out.py = py;
  out.pz = pz;
  out.tx = tx;
  out.ty = ty;
  out.tz = tz;
  return out;
}

/** The intro's key shots, filled in place every frame (it runs per frame: no allocation). */
const INTRO_KEYS: readonly Shot[] = [newShot(), newShot(), newShot(), newShot()];

/**
 * The first visit's sweep at a share `t` (0 to 1): from high over the entrance, across the pod
 * rooms from west to east, down to the player's eye at the entrance.
 */
export function introShot(layout: Pick<OfficeLayout, "width" | "depth" | "spawn">, t: number, out: Shot): Shot {
  const { width: w, depth: d, spawn } = layout;
  const span = Math.max(w, d);
  const keys = INTRO_KEYS;
  setShot(keys[0]!, w * 0.1, span * 0.55, d + span * 0.2, w * 0.3, 0, d * 0.4);
  setShot(keys[1]!, w * 0.5, span * 0.4, d * 0.75, w * 0.55, 0, d * 0.15);
  setShot(keys[2]!, w * 0.9, span * 0.3, d * 0.6, w * 0.5, 0.5, d * 0.35);
  setShot(keys[3]!, spawn.x, EYE_HEIGHT, spawn.z, spawn.x - Math.sin(spawn.yaw), EYE_HEIGHT, spawn.z - Math.cos(spawn.yaw));
  const k = Math.max(0, Math.min(1, t)) * (keys.length - 1);
  if (k >= keys.length - 1) return copyShot(out, keys[keys.length - 1]!);
  const i = Math.min(keys.length - 2, Math.floor(k));
  const a = keys[i]!;
  const b = keys[i + 1]!;
  const f = smooth(k - i);
  return setShot(out, a.px + (b.px - a.px) * f, a.py + (b.py - a.py) * f, a.pz + (b.pz - a.pz) * f, a.tx + (b.tx - a.tx) * f, a.ty + (b.ty - a.ty) * f, a.tz + (b.tz - a.tz) * f);
}

/** Move `cur` a share `k` of the way to `to` (position and look point alike). */
export function blendShot(cur: Shot, to: Shot, k: number): Shot {
  cur.px += (to.px - cur.px) * k;
  cur.py += (to.py - cur.py) * k;
  cur.pz += (to.pz - cur.pz) * k;
  cur.tx += (to.tx - cur.tx) * k;
  cur.ty += (to.ty - cur.ty) * k;
  cur.tz += (to.tz - cur.tz) * k;
  return cur;
}

export const copyShot = (to: Shot, from: Shot): Shot => blendShot(to, from, 1);

/** How far apart two shots are (the larger of the two points' distances). */
export const shotGap = (a: Shot, b: Shot) => Math.max(Math.hypot(a.px - b.px, a.py - b.py, a.pz - b.pz), Math.hypot(a.tx - b.tx, a.ty - b.ty, a.tz - b.tz));

/**
 * Where the HUD's edge arrow goes for a point projected to normalised device coordinates (x and y
 * in -1..1 on screen; `behind` when it is behind the camera). False when the point is on screen
 * (no arrow); otherwise it writes `out`: the angle clockwise from straight up, in radians, and left
 * and top as percentages of the viewport.
 */
export function edgeArrow(ndcX: number, ndcY: number, behind: boolean, out: { angle: number; left: number; top: number }, margin = 0.06): boolean {
  let x = ndcX;
  let y = ndcY;
  if (!behind && Math.abs(x) <= 1 && Math.abs(y) <= 1) return false;
  if (behind) {
    // Behind the camera the projection is mirrored: point the other way, and never to the middle.
    x = -x;
    y = -y;
    if (Math.abs(x) < 1e-3 && Math.abs(y) < 1e-3) y = -1;
  }
  const s = (1 - margin) / Math.max(Math.abs(x), Math.abs(y));
  const ex = x * s;
  const ey = y * s;
  out.angle = Math.atan2(ex, ey);
  out.left = ((ex + 1) / 2) * 100;
  out.top = ((1 - ey) / 2) * 100;
  return true;
}

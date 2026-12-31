// The 3D paths of what travels through the office: task packets (desk → floor track → desk), lease
// beams (rack → overhead, under the door lintels → desk) and the papers that fly in an arc (a
// document into the tray, her command to the Router). Pure; the scene samples them every frame with
// `pointAlong3`, which writes into an existing object.
import { BEAM_Y, trackRoute, type OfficeLayout, type Port, type RackId } from "./layout";

export interface Vec3 {
  x: number;
  y: number;
  z: number;
}

/** A packet's height over the floor tracks. */
export const TRACK_Y = 0.16;
/** Height of a desk's packet slot (just over the desk top). */
export const DESK_SLOT_Y = 0.98;

export interface Path3 {
  points: Vec3[];
  /** Cumulative length at each point. */
  at: number[];
  length: number;
}

export function makePath3(points: Vec3[]): Path3 {
  const at = [0];
  for (let i = 1; i < points.length; i++) {
    const a = points[i - 1]!;
    const b = points[i]!;
    at.push(at[i - 1]! + Math.hypot(b.x - a.x, b.y - a.y, b.z - a.z));
  }
  return { points, at, length: at[at.length - 1] ?? 0 };
}

/** The point a share `t` of the way along; written into `out` (no allocation). */
export function pointAlong3(p: Path3, t: number, out: Vec3): Vec3 {
  const n = p.points.length;
  if (n === 0) return out;
  const d = Math.max(0, Math.min(1, t)) * p.length;
  let i = 1;
  while (i < n - 1 && p.at[i]! < d) i++;
  const a = p.points[Math.max(0, i - 1)]!;
  const b = p.points[Math.min(n - 1, i)]!;
  const seg = p.at[Math.min(n - 1, i)]! - p.at[Math.max(0, i - 1)]!;
  const k = seg > 1e-9 ? (d - p.at[Math.max(0, i - 1)]!) / seg : 1;
  out.x = a.x + (b.x - a.x) * k;
  out.y = a.y + (b.y - a.y) * k;
  out.z = a.z + (b.z - a.z) * k;
  return out;
}

const deskTop = (layout: OfficeLayout, agent: string): Vec3 | null => {
  const d = layout.deskByAgent[agent];
  return d ? { x: d.center.x, y: DESK_SLOT_Y, z: d.center.z } : null;
};

/** A task packet's way from one agent's desk to another's, along the floor tracks. Null if either desk is missing. */
export function packetPath(layout: OfficeLayout, from: string, to: string): Path3 | null {
  const a = deskTop(layout, from);
  const b = deskTop(layout, to);
  const route = trackRoute(layout, `agent:${from}` as Port, `agent:${to}` as Port);
  if (!a || !b || route.length === 0) return null;
  return makePath3([a, ...route.map((p) => ({ x: p.x, y: TRACK_Y, z: p.z })), b]);
}

/** A lease beam: up from the rack's light, overhead along the tracks' route, down onto the holder's monitor. */
export function beamPath(layout: OfficeLayout, rack: RackId, agent: string): Path3 | null {
  const r = layout.racks.find((x) => x.id === rack);
  const d = layout.deskByAgent[agent];
  const route = trackRoute(layout, `rack:${rack}`, `agent:${agent}` as Port);
  if (!r || !d || route.length === 0) return null;
  return makePath3([r.light, ...route.map((p) => ({ x: p.x, y: BEAM_Y, z: p.z })), { x: d.center.x, y: 1.3, z: d.center.z }]);
}

/** A paper thrown in an arc from `a` to `b`, peaking `lift` metres over the higher end, at a share `t`. */
export function arcPoint(a: Vec3, b: Vec3, t: number, lift: number, out: Vec3): Vec3 {
  const k = Math.max(0, Math.min(1, t));
  out.x = a.x + (b.x - a.x) * k;
  out.z = a.z + (b.z - a.z) * k;
  out.y = a.y + (b.y - a.y) * k + 4 * lift * k * (1 - k);
  return out;
}

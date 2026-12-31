// What the player can press E on, and the office's keys. Pure, so the scene and the HUD share it
// and the tests can drive it without WebGL.
import type { OfficeLayout, RackId } from "../state/layout";
import type { Rect } from "../state/navigation";

export interface Target {
  /** `desk:{agent}`, `inbox`, `rack:{device}` or `mission`. */
  id: string;
  kind: "agent" | "inbox" | "rack" | "mission";
  agent: string | null;
  rack?: RackId;
  x: number;
  z: number;
}

/** An agent's desk (its centre) for each agent, the founder's inbox tray, each rack's front and the mission board. */
export function officeTargets(layout: OfficeLayout): Target[] {
  const m = layout.mission;
  return [
    ...layout.desks.map((d) => ({ id: d.id, kind: "agent" as const, agent: d.agent, x: d.center.x, z: d.center.z })),
    { id: "inbox", kind: "inbox" as const, agent: null, x: layout.founder.tray.x, z: layout.founder.tray.z },
    ...layout.racks.map((r) => ({ id: `rack:${r.id}`, kind: "rack" as const, agent: null, rack: r.id, x: r.x, z: r.bounds.z2 })),
    // The board's face, a little in front of its stand.
    { id: "mission", kind: "mission" as const, agent: null, x: m.x + Math.sin(m.yaw) * 0.25, z: m.z + Math.cos(m.yaw) * 0.25 },
  ];
}

export const REACH = 2.0;
/** Within this distance a target counts whatever way the player looks. */
export const NEAR = 1.0;
/** Half-angle of the cone the player looks along, in radians. */
export const CONE = 0.55;

/** Clip [t0, t1] by one axis of the slab test; null when the segment misses the slab. */
function clipAxis(p: number, d: number, lo: number, hi: number, t0: number, t1: number): [number, number] | null {
  if (Math.abs(d) < 1e-9) return p < lo || p > hi ? null : [t0, t1];
  let a = (lo - p) / d;
  let b = (hi - p) / d;
  if (a > b) [a, b] = [b, a];
  const n0 = Math.max(t0, a);
  const n1 = Math.min(t1, b);
  return n0 > n1 ? null : [n0, n1];
}

/** Does the segment from a to b pass through the box? (slab test; no allocation when it misses on x) */
export function segmentHits(ax: number, az: number, bx: number, bz: number, r: Rect): boolean {
  // Most walls are far off on one axis: a cheap bounds check first.
  if (Math.max(ax, bx) < r.x1 || Math.min(ax, bx) > r.x2 || Math.max(az, bz) < r.z1 || Math.min(az, bz) > r.z2) return false;
  const x = clipAxis(ax, bx - ax, r.x1, r.x2, 0, 1);
  return x !== null && clipAxis(az, bz - az, r.z1, r.z2, x[0], x[1]) !== null;
}

/**
 * The target the player is at: within REACH and inside the look cone, or within NEAR; never one
 * behind a wall. The best is the one closest to the middle of the view, then the nearest.
 * The camera with this yaw looks along (-sin yaw, -cos yaw).
 */
export function pickTarget(x: number, z: number, yaw: number, targets: readonly Target[], walls: readonly Rect[]): Target | null {
  const fx = -Math.sin(yaw);
  const fz = -Math.cos(yaw);
  let best: Target | null = null;
  let bestScore = Infinity;
  for (const t of targets) {
    const dx = t.x - x;
    const dz = t.z - z;
    const dist = Math.hypot(dx, dz);
    if (dist > REACH) continue;
    const angle = dist < 1e-6 ? 0 : Math.acos(Math.max(-1, Math.min(1, (dx * fx + dz * fz) / dist)));
    if (angle > CONE && dist > NEAR) continue;
    let hidden = false;
    for (const w of walls) {
      if (segmentHits(x, z, t.x, t.z, w)) {
        hidden = true;
        break;
      }
    }
    if (hidden) continue;
    const score = angle * 2 + dist;
    if (score < bestScore) {
      bestScore = score;
      best = t;
    }
  }
  return best;
}

export type KeyAction =
  | { type: "interact" }
  /** I: look at the agent's screen without interrupting it. */
  | { type: "view" }
  /** E then P: pause or resume the agent whose computer is open. */
  | { type: "pause" }
  /** E then Y: type a message to the agent whose computer is open. */
  | { type: "message" }
  /** T held: talk (speech to text) to the agent she is at. */
  | { type: "talk" }
  /** H: "you're doing something wrong". */
  | { type: "flag" }
  | { type: "camera"; key: "V" | "F" | "O" }
  | { type: "mute" }
  | { type: "desk"; step: 1 | -1 }
  | { type: "room"; key: number }
  | { type: "command" }
  | { type: "close" };

export interface KeyContext {
  /** An office overlay (a computer, the inbox, a dialog) is open. */
  overlay: boolean;
  /** The open overlay is an agent's computer (E): P and Y act on that agent. */
  agentOverlay?: boolean;
  /** Focus is in a text field: keys are typing. */
  typing: boolean;
  /** The pointer is locked to the 3D view (walking). */
  locked: boolean;
}

/** The parts of a KeyboardEvent the office reads. */
export type KeyPress = Pick<KeyboardEvent, "code" | "key" | "shiftKey" | "ctrlKey" | "metaKey" | "altKey" | "repeat">;

/** Ctrl, Cmd or Alt is held: the key belongs to the browser or the system (copy, close tab, …), never to the office. */
export const isChord = (e: Pick<KeyboardEvent, "ctrlKey" | "metaKey" | "altKey">) => e.ctrlKey || e.metaKey || e.altKey;

/**
 * The office action of a key press, or null to leave the key to the page. Chords with Ctrl, Cmd
 * or Alt are never the office's, and a held key's repeats do nothing (one press, one toggle).
 * Esc closes an overlay, but not while she types in a field of it (the field gives up the focus
 * first; see Dialog.tsx). E opens the agent's computer; there, P pauses or resumes the agent and
 * Y types a message to it (E then P, E then Y). T is held to talk: `keyUpAction` ends it.
 */
export function keyAction(e: KeyPress, ctx: KeyContext): KeyAction | null {
  if (isChord(e) || e.repeat) return null;
  const { code } = e;
  if (code === "Escape") return ctx.overlay && !ctx.typing ? { type: "close" } : null;
  if (ctx.typing) return null;
  if (ctx.overlay) {
    if (!ctx.agentOverlay) return null;
    if (code === "KeyP") return { type: "pause" };
    if (code === "KeyY") return { type: "message" };
    return null;
  }
  if (code === "KeyE") return { type: "interact" };
  if (code === "KeyI") return { type: "view" };
  if (code === "KeyT") return { type: "talk" };
  if (code === "KeyH") return { type: "flag" };
  // Tab walks between desks only while walking; otherwise it moves focus as on any page.
  if (code === "Tab") return ctx.locked ? { type: "desk", step: e.shiftKey ? -1 : 1 } : null;
  const digit = /^Digit([1-9])$/.exec(code);
  if (digit) return { type: "room", key: Number(digit[1]) };
  if (code === "KeyV" || code === "KeyF" || code === "KeyO") return { type: "camera", key: code.slice(3) as "V" | "F" | "O" };
  if (code === "KeyN") return { type: "mute" };
  if (e.key === "/" || code === "Slash") return { type: "command" };
  return null;
}

/** Letting go of T ends the talk (whatever else is held; a release is never a repeat). */
export const keyUpAction = (e: Pick<KeyboardEvent, "code">): { type: "talkEnd" } | null => (e.code === "KeyT" ? { type: "talkEnd" } : null);

/**
 * The agent she means when she talks (T) or flags (H) without pointing: the one she aims at, else the one she
 * follows, else the nearest within NEAREST_M of her.
 */
export const NEAREST_M = 6;
export function focusedAgent(aimed: string | null, followed: string | null, you: { x: number; z: number }, desks: readonly { agent: string; seat: { x: number; z: number } }[]): string | null {
  if (aimed) return aimed;
  if (followed) return followed;
  let best: string | null = null;
  let bestD = NEAREST_M;
  for (const d of desks) {
    const dist = Math.hypot(d.seat.x - you.x, d.seat.z - you.z);
    if (dist < bestD) {
      bestD = dist;
      best = d.agent;
    }
  }
  return best;
}

/** `KeyboardEvent.key` of the keys that only start a chord or change case. */
const MODIFIER_KEYS = new Set(["Shift", "Control", "Alt", "AltGraph", "Meta", "OS", "Fn", "CapsLock"]);

/**
 * Does this key press end the first visit's intro? Every key does, Tab and Esc included, except a
 * modifier pressed alone (Shift, Ctrl, Alt, Cmd), a chord with Ctrl, Cmd or Alt (the browser's
 * shortcuts keep working) and keys typed into a field. The key that skips does nothing else.
 */
export function skipsIntro(e: Pick<KeyboardEvent, "key" | "ctrlKey" | "metaKey" | "altKey">, typing: boolean): boolean {
  return !typing && !isChord(e) && !MODIFIER_KEYS.has(e.key);
}

/** True when keys typed now go into a field. */
export function isTyping(el: Element | null): boolean {
  if (!el) return false;
  const tag = el.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || (el as HTMLElement).isContentEditable === true;
}


/** Stand to one side of a chair so the person and screen are visible together. */
export function deskView(layout: OfficeLayout, desk: OfficeLayout["desks"][number]) {
  const targets = officeTargets(layout);
  for (const offset of [-0.94, 0.94, -0.65, 0.65]) {
    const x = desk.seat.x - 0.84 * Math.sin(desk.facing) + offset * Math.cos(desk.facing);
    const z = desk.seat.z - 0.84 * Math.cos(desk.facing) - offset * Math.sin(desk.facing);
    if (layout.obstacles.some(r => x > r.x1 - 0.31 && x < r.x2 + 0.31 && z > r.z1 - 0.31 && z < r.z2 + 0.31)) continue;
    const yaw = Math.atan2(x - desk.seat.x, z - desk.seat.z);
    if (pickTarget(x,z,yaw,targets,layout.walls)?.agent === desk.agent) return {x,z,yaw};
  }
  return {...desk.view, yaw: desk.facing + Math.PI};
}

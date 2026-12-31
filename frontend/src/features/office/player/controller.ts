// First-person movement, as plain math: what the keys ask for, mouse look, and collision with the
// floor's boxes (walls, desks, bulky furniture). No physics engine: the body is a circle that slides
// along whatever it touches, one axis at a time.
import type { Rect } from "../state/navigation";

export const EYE_HEIGHT = 1.6;
export const WALK_SPEED = 2.4;
export const RUN_FACTOR = 2;
export const PLAYER_RADIUS = 0.3;
export const LOOK_SENSITIVITY = 0.0022;
export const MAX_PITCH = 1.35;
/** A frame longer than this is cut, so a stall never moves the player through a wall. */
export const MAX_STEP = 0.05;

export interface MoveKeys {
  forward: boolean;
  back: boolean;
  left: boolean;
  right: boolean;
  run: boolean;
}

export const NO_KEYS: MoveKeys = { forward: false, back: false, left: false, right: false, run: false };

/** The movement key a KeyboardEvent.code stands for (WASD, arrows, Shift), or null. */
export function moveKeyOf(code: string): keyof MoveKeys | null {
  switch (code) {
    case "KeyW":
    case "ArrowUp":
      return "forward";
    case "KeyS":
    case "ArrowDown":
      return "back";
    case "KeyA":
    case "ArrowLeft":
      return "left";
    case "KeyD":
    case "ArrowRight":
      return "right";
    case "ShiftLeft":
    case "ShiftRight":
      return "run";
    default:
      return null;
  }
}

/**
 * The step on the floor for `dt` seconds of the keys held, for a camera with this yaw (it looks
 * along (-sin yaw, -cos yaw)). Diagonals are no faster than straight lines; Shift doubles the speed.
 */
export function moveStep(keys: MoveKeys, yaw: number, dt: number, out: { dx: number; dz: number } = { dx: 0, dz: 0 }) {
  const f = (keys.forward ? 1 : 0) - (keys.back ? 1 : 0);
  const s = (keys.right ? 1 : 0) - (keys.left ? 1 : 0);
  const len = Math.hypot(f, s);
  if (len === 0) {
    out.dx = 0;
    out.dz = 0;
    return out;
  }
  const speed = WALK_SPEED * (keys.run ? RUN_FACTOR : 1) * Math.min(dt, MAX_STEP);
  const sin = Math.sin(yaw);
  const cos = Math.cos(yaw);
  // forward = (-sin, -cos), right = (cos, -sin)
  out.dx = ((-sin * f + cos * s) / len) * speed;
  out.dz = ((-cos * f - sin * s) / len) * speed;
  return out;
}

const EPS = 1e-4;

/**
 * Move a circle of radius `r` from (x, z) by (dx, dz) among boxes: x first, then z, each stopped
 * where it would first touch a box (a long step cannot jump over a thin wall), so the body slides
 * along walls. A body already overlapping a box is left where it is on that axis.
 */
export function collide(x: number, z: number, dx: number, dz: number, r: number, boxes: readonly Rect[], out: { x: number; z: number } = { x: 0, z: 0 }) {
  let nx = x + dx;
  if (dx !== 0) {
    for (const b of boxes) {
      if (z <= b.z1 - r || z >= b.z2 + r) continue;
      if (dx > 0 && x <= b.x1 - r + EPS && nx > b.x1 - r) nx = b.x1 - r - EPS;
      else if (dx < 0 && x >= b.x2 + r - EPS && nx < b.x2 + r) nx = b.x2 + r + EPS;
    }
  }
  let nz = z + dz;
  if (dz !== 0) {
    for (const b of boxes) {
      if (nx <= b.x1 - r || nx >= b.x2 + r) continue;
      if (dz > 0 && z <= b.z1 - r + EPS && nz > b.z1 - r) nz = b.z1 - r - EPS;
      else if (dz < 0 && z >= b.z2 + r - EPS && nz < b.z2 + r) nz = b.z2 + r + EPS;
    }
  }
  out.x = nx;
  out.z = nz;
  return out;
}

/** Mouse look: yaw turns freely, pitch stops short of straight up or down. */
export function look(yaw: number, pitch: number, movementX: number, movementY: number, sensitivity = LOOK_SENSITIVITY) {
  const y = yaw - movementX * sensitivity;
  const p = Math.max(-MAX_PITCH, Math.min(MAX_PITCH, pitch - movementY * sensitivity));
  return { yaw: y, pitch: p };
}

/** Ease a value toward a target: the share of the way covered in one frame of `dt` at `rate`. */
export const ease = (dt: number, rate: number) => 1 - Math.exp(-rate * dt);

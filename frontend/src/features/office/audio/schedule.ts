// When the office makes a sound, and how loud: pure, so the tests can drive it without audio.
//   - typing: each typing agent has its own clock of key clicks, bursts with pauses between words;
//   - loudness and stereo place by distance and side from the listener (the camera);
//   - footsteps: one per stride of distance walked;
//   - cues: a chime when a new approval comes in (not the ones already there when the office opened).

/** Seconds between two key clicks within a burst, and the pause between bursts. */
export const CLICK_GAP: [number, number] = [0.055, 0.17];
export const WORD_PAUSE: [number, number] = [0.35, 0.9];
/** One in this many clicks ends a burst. */
export const BURST = 6;
/** Beyond this distance (metres) a sound is not played at all. */
export const HEAR_RADIUS = 14;
/** Within this distance a sound is at full loudness. */
export const NEAR_RADIUS = 1.5;
export const STRIDE = 0.72;

export interface TypingClock {
  /** Time of the next click (seconds, on the caller's clock). */
  next: number;
}

/**
 * True when a click is due at `t`; then schedules the next one. A clock that has fallen far behind
 * (a hidden tab) starts again from `t` instead of playing every missed click at once.
 */
export function typingTick(clock: TypingClock, t: number, rng: () => number): boolean {
  if (t < clock.next) return false;
  const late = t - clock.next > 1;
  const pause = rng() * BURST < 1;
  const [lo, hi] = pause ? WORD_PAUSE : CLICK_GAP;
  clock.next = (late ? t : clock.next) + lo + rng() * (hi - lo);
  return !late;
}

/** Loudness 0..1 at distance `d`: full near, falling off with distance, silent past HEAR_RADIUS. */
export function distanceGain(d: number): number {
  if (d >= HEAR_RADIUS) return 0;
  if (d <= NEAR_RADIUS) return 1;
  const k = (d - NEAR_RADIUS) / (HEAR_RADIUS - NEAR_RADIUS);
  return (1 - k) * (1 - k);
}

/**
 * Stereo place -1 (left) .. 1 (right) of a source at (sx, sz) for a listener at (lx, lz) looking
 * along (-sin yaw, -cos yaw): its right is (cos yaw, -sin yaw).
 */
export function panOf(lx: number, lz: number, yaw: number, sx: number, sz: number): number {
  const dx = sx - lx;
  const dz = sz - lz;
  const d = Math.hypot(dx, dz);
  if (d < 1e-6) return 0;
  return Math.max(-1, Math.min(1, (dx * Math.cos(yaw) - dz * Math.sin(yaw)) / d));
}

export interface Stepper {
  /** Metres since the last step. */
  acc: number;
}

/** How many footsteps `dist` metres of walking makes (0 or 1 per frame at walking speed). */
export function stepsFor(s: Stepper, dist: number): number {
  s.acc += Math.max(0, dist);
  let n = 0;
  while (s.acc >= STRIDE) {
    s.acc -= STRIDE;
    n += 1;
  }
  return n;
}

/**
 * Approvals that came in since the last look: ids in `now` not in `before`. The first look
 * (`before` null) is what was already there: nothing new.
 */
export function newApprovals(before: ReadonlySet<string> | null, now: readonly string[]): string[] {
  if (before === null) return [];
  return now.filter((id) => !before.has(id));
}

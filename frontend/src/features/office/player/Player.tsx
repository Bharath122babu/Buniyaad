// The player and the cameras. She walks in first person (eye height) or third person (V, behind her
// own body); click the view to lock the pointer and look with the mouse; WASD or the arrows walk
// (Shift faster), sliding along walls and desks; Tab and Shift+Tab glide to the next or previous
// desk (while walking); 1 to 9 glide to a room. F follows an agent, O flies up over the whole floor,
// a run picked on the mission board is framed from above, and the first visit opens with a sweep
// (a key or a click skips it). A walking key brings the camera back to her. Every frame it works out what E
// would open and puts it in the store, places her steps and the camera for the sounds, and points
// the HUD's edge arrow at the nearest agent waiting for her when it is off screen.
import { useEffect, useMemo, useRef } from "react";
import { useFrame, useThree } from "@react-three/fiber";
import * as THREE from "three";

import { officeAudio } from "../audio/engine";
import { stepsFor } from "../audio/schedule";
import type { SceneBus } from "../scene/bus";
import type { OfficeLayout, Vec2 } from "../state/layout";
import type { OfficeState } from "../state/reducer";
import { useOffice } from "../state/store";
import { INTRO_S, blendShot, copyShot, edgeArrow, firstPersonShot, focusShot, followShot, introShot, isWalking, newShot, overviewShot, shotGap, thirdPersonShot, type CameraMode } from "./camera";
import { NO_KEYS, PLAYER_RADIUS, collide, ease, look, moveKeyOf, moveStep, type MoveKeys } from "./controller";
import { isChord, isTyping, keyAction, deskView, officeTargets, pickTarget, type Target } from "./interaction";

/** How long a glide to a desk or a room takes, in seconds. */
export const GLIDE_S = 0.6;
/** How fast the camera eases from one mode's shot to the next's (per second). */
export const CAMERA_EASE = 4.5;
/** Looking a little down at a monitor from behind its chair. */
const DESK_PITCH = -0.12;
const BEACON_Y = 2.78;
const MAX_FOCUS = 24;

interface Pose {
  x: number;
  z: number;
  yaw: number;
  pitch: number;
}

interface Glide {
  chat?: string;
  from: Pose;
  to: Pose;
  t: number;
}

const lerpAngle = (a: number, b: number, k: number) => {
  let d = (b - a) % (Math.PI * 2);
  if (d > Math.PI) d -= Math.PI * 2;
  if (d < -Math.PI) d += Math.PI * 2;
  return a + d * k;
};

export function Player({ layout, bus, office }: { layout: OfficeLayout; bus: SceneBus; office: OfficeState }) {
  const { camera, gl } = useThree();
  const pose = useRef<Pose>({ x: layout.spawn.x, z: layout.spawn.z, yaw: layout.spawn.yaw, pitch: 0 });
  const keys = useRef<MoveKeys>({ ...NO_KEYS });
  const glide = useRef<Glide | null>(null);
  const deskIndex = useRef(-1);
  const step = useRef({ dx: 0, dz: 0 });
  const moved = useRef({ x: 0, z: 0 });
  const targets = useMemo(() => officeTargets(layout), [layout]);
  const deskTarget = useMemo(() => new Map(targets.filter((t) => t.agent).map((t) => [t.agent!, t])), [targets]);
  const arrow = useRef({ angle: 0, left: 50, top: 50 });
  const cur = useRef(newShot());
  const want = useRef(newShot());
  const settled = useRef(true);
  const lastMode = useRef<CameraMode | null>(null);
  const intro = useRef(0);
  const steps = useRef({ acc: 0 });
  const ndc = useMemo(() => new THREE.Vector3(), []);
  const focusPoints = useMemo<Vec2[]>(() => Array.from({ length: MAX_FOCUS }, () => ({ x: 0, z: 0 })), []);
  const focusList = useRef<Vec2[]>([]);
  const officeRef = useRef(office);
  useEffect(() => {
    officeRef.current = office;
  });

  // A new floor puts the player back at the entrance.
  useEffect(() => {
    pose.current = { x: layout.spawn.x, z: layout.spawn.z, yaw: layout.spawn.yaw, pitch: 0 };
    glide.current = null;
    deskIndex.current = -1;
    settled.current = false;
  }, [layout]);

  // Pointer lock: click to walk, Esc (the browser's own) to stop.
  useEffect(() => {
    const el = gl.domElement;
    const onClick = () => {
      const s = useOffice.getState();
      if (s.camera.mode === "intro") {
        s.seeIntro();
        return;
      }
      if (s.overlay !== null || document.pointerLockElement === el || !isWalking(s.camera.mode)) return;
      try {
        const p = el.requestPointerLock?.() as unknown;
        if (p instanceof Promise) p.catch(() => undefined);
      } catch {
        // Not allowed here (no user gesture, or an embedded frame): walking with the keys still works.
      }
    };
    const onLock = () => {
      const locked = document.pointerLockElement === el;
      useOffice.getState().setLocked(locked);
      if (!locked) keys.current = { ...NO_KEYS };
    };
    const onMove = (e: MouseEvent) => {
      if (document.pointerLockElement !== el || glide.current || !isWalking(useOffice.getState().camera.mode)) return;
      const n = look(pose.current.yaw, pose.current.pitch, e.movementX, e.movementY);
      pose.current.yaw = n.yaw;
      pose.current.pitch = n.pitch;
    };
    el.addEventListener("click", onClick);
    document.addEventListener("pointerlockchange", onLock);
    document.addEventListener("mousemove", onMove);
    return () => {
      el.removeEventListener("click", onClick);
      document.removeEventListener("pointerlockchange", onLock);
      document.removeEventListener("mousemove", onMove);
      if (document.pointerLockElement === el) document.exitPointerLock?.();
    };
  }, [gl]);

  // Keys: movement is held; Tab and the digits glide; a walking key brings the camera back. The
  // intro's skip is OfficeScreen's (it stops the key that skips); while the intro plays, keys here
  // do nothing. Chords with Ctrl, Cmd or Alt are the browser's: they neither glide nor start a walk
  // (macOS sends no keyup for a key released while Cmd is held, so it would stay held).
  useEffect(() => {
    const goTo = (to: Pose) => {
      useOffice.getState().cameraKey("move");
      glide.current = { from: { ...pose.current }, to, t: 0 };
    };
    const down = (e: KeyboardEvent) => {
      const s = useOffice.getState();
      if (s.camera.mode === "intro" || isChord(e)) return;
      const ctx = { overlay: s.overlay !== null, typing: isTyping(document.activeElement), locked: s.locked };
      const mk = moveKeyOf(e.code);
      if (mk && !ctx.overlay && !ctx.typing) {
        keys.current[mk] = true;
        if (mk !== "run") s.cameraKey("move");
        if (e.code.startsWith("Arrow")) e.preventDefault();
        return;
      }
      const action = keyAction(e, ctx);
      if (action?.type === "desk" && layout.desks.length > 0) {
        e.preventDefault();
        const n = layout.desks.length;
        deskIndex.current = (((deskIndex.current + action.step) % n) + n) % n;
        const d = layout.desks[deskIndex.current]!;
        goTo({ ...deskView(layout,d), pitch: DESK_PITCH });
      } else if (action?.type === "room") {
        const room = layout.rooms.find((r) => r.key === action.key);
        if (room) goTo({ x: room.entry.x, z: room.entry.z, yaw: room.entry.yaw, pitch: 0 });
      }
    };
    const up = (e: KeyboardEvent) => {
      const mk = moveKeyOf(e.code);
      if (mk) keys.current[mk] = false;
    };
    // Keys released while the window or tab is away send no keyup: let go of all of them.
    const release = () => {
      keys.current = { ...NO_KEYS };
    };
    const onVisibility = () => {
      if (document.visibilityState === "hidden") release();
    };
    window.addEventListener("keydown", down);
    window.addEventListener("keyup", up);
    window.addEventListener("blur", release);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.removeEventListener("keydown", down);
      window.removeEventListener("keyup", up);
      window.removeEventListener("blur", release);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [layout]);

  // /go: a glide the HUD asked for, taken once (its id).
  const tookGlide = useRef(0);
  useFrame((_, delta) => {
    const s = useOffice.getState();
    if (s.glide && s.glide.id !== tookGlide.current) {
      tookGlide.current = s.glide.id;
      if (s.camera.mode !== "first" && s.camera.mode !== "third") s.cameraKey("move");
      glide.current = { from: { ...pose.current }, chat: s.glide.chat, to: { x: s.glide.x, z: s.glide.z, yaw: s.glide.yaw, pitch: DESK_PITCH }, t: 0 };
    }
    const mode = s.camera.mode;
    const p = pose.current;
    const g = glide.current;
    const px = p.x;
    const pz = p.z;
    if (g) {
      g.t = Math.min(1, g.t + delta / GLIDE_S);
      const k = g.t * g.t * (3 - 2 * g.t);
      p.x = g.from.x + (g.to.x - g.from.x) * k;
      p.z = g.from.z + (g.to.z - g.from.z) * k;
      p.yaw = lerpAngle(g.from.yaw, g.to.yaw, k);
      p.pitch = g.from.pitch + (g.to.pitch - g.from.pitch) * k;
      if (g.t >= 1) { glide.current = null; if(g.chat && !s.overlay) s.open({kind:"chat",agent:g.chat}); }
    } else if (s.overlay === null && isWalking(mode)) {
      const st = moveStep(keys.current, p.yaw, delta, step.current);
      if (st.dx !== 0 || st.dz !== 0) {
        const m = collide(p.x, p.z, st.dx, st.dz, PLAYER_RADIUS, layout.obstacles, moved.current);
        p.x = m.x;
        p.z = m.z;
        // Looking level again once walking, after a glide left the view tilted at a desk.
        if (document.pointerLockElement !== gl.domElement) p.pitch += (0 - p.pitch) * ease(delta, 4);
      }
    }
    // Her body, for the third-person view, the agents' heads and the sounds.
    const walked = Math.hypot(p.x - px, p.z - pz);
    bus.player.x = p.x;
    bus.player.z = p.z;
    bus.player.yaw = p.yaw;
    bus.player.speed = delta > 0 ? walked / delta : 0;
    bus.you.x = p.x;
    bus.you.z = p.z;
    bus.you.facing = p.yaw + Math.PI;
    bus.you.pose = walked > 1e-4 ? "walk" : "stand";
    // Where she is, for /call (kept to half a metre, so the store changes only when she has moved).
    s.setYou(p.x, p.z);
    if (walked > 1e-4 && stepsFor(steps.current, walked) > 0) {
      const audio = officeAudio();
      if (audio.unlocked) audio.play("step", 0.5, 0);
    }

    // ---- the camera's shot for this mode
    const w = want.current;
    let followed: string | null = null;
    switch (mode) {
      case "first":
        firstPersonShot(p.x, p.z, p.yaw, p.pitch, w);
        break;
      case "third":
        thirdPersonShot(p.x, p.z, p.yaw, layout.walls, w);
        break;
      case "follow": {
        const a = s.follow ? bus.actors.get(s.follow) : undefined;
        if (!a) {
          s.cameraKey("F");
          firstPersonShot(p.x, p.z, p.yaw, p.pitch, w);
          break;
        }
        followed = a.agent;
        followShot(a.x, a.z, a.facing, layout.walls, w);
        break;
      }
      case "overview":
        overviewShot(layout, w);
        break;
      case "focus": {
        const rows = officeRef.current.mission;
        let names: readonly string[] = [];
        for (let i = 0; i < rows.length; i++) if (rows[i]!.runId === s.focusRun) names = rows[i]!.agents;
        const list = focusList.current;
        list.length = 0;
        for (let i = 0; i < names.length && list.length < MAX_FOCUS; i++) {
          const a = bus.actors.get(names[i]!);
          if (!a) continue;
          const pt = focusPoints[list.length]!;
          pt.x = a.x;
          pt.z = a.z;
          list.push(pt);
        }
        if (list.length === 0) overviewShot(layout, w);
        else focusShot(list, w);
        break;
      }
      case "intro":
        intro.current += delta;
        introShot(layout, intro.current / INTRO_S, w);
        if (intro.current >= INTRO_S) s.seeIntro();
        break;
    }
    if (mode !== lastMode.current) {
      // A new mode eases over from where the camera is (the intro starts where it starts).
      settled.current = lastMode.current === null || mode === "intro";
      lastMode.current = mode;
      if (mode !== "intro") intro.current = 0;
    }
    const c = cur.current;
    if (settled.current && (isWalking(mode) || mode === "intro")) copyShot(c, w);
    else {
      blendShot(c, w, ease(delta, CAMERA_EASE));
      if (shotGap(c, w) < 0.03 && isWalking(mode)) settled.current = true;
    }
    camera.position.set(c.px, c.py, c.pz);
    camera.lookAt(c.tx, c.ty, c.tz);
    camera.updateMatrixWorld();
    bus.listener.x = c.px;
    bus.listener.y = c.py;
    bus.listener.z = c.pz;
    bus.listener.yaw = Math.atan2(c.px - c.tx, c.pz - c.tz);

    // ---- what E opens
    let target: Target | null = null;
    if (isWalking(mode)) target = pickTarget(p.x, p.z, p.yaw, targets, layout.walls);
    else if (followed) target = deskTarget.get(followed) ?? null;
    s.setTarget(target);

    // ---- the edge arrow to the nearest agent waiting for her, when it is off screen
    let nearest: string | null = null;
    let best = Infinity;
    const agents = officeRef.current.agents;
    for (const name in agents) {
      if (agents[name]!.kind !== "waiting") continue;
      const a = bus.actors.get(name);
      if (!a) continue;
      const d = Math.hypot(a.x - p.x, a.z - p.z);
      if (d < best) {
        best = d;
        nearest = name;
      }
    }
    if (nearest === null || s.overlay !== null) s.pointAt(null);
    else {
      const a = bus.actors.get(nearest)!;
      ndc.set(a.x, BEACON_Y, a.z).project(camera);
      const o = arrow.current;
      if (edgeArrow(ndc.x, ndc.y, ndc.z > 1, o)) s.pointAt(nearest, o.angle, o.left, o.top);
      else s.pointAt(null);
    }
  });

  return null;
}

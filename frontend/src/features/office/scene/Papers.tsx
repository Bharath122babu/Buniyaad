// Paper in the air, and the review table's stamp.
//   - Her task, handed over: when she starts a run from the command box, a sheet flies from her desk
//     to the Orchestrator, who has stood up to take it.
//   - A document delivered: it arcs from the agent's hands into the inbox tray, with a ding.
//   - The Verifier's stamp: while it checks, a document lies on the review table under the stamp;
//     when its verdict comes in live, the stamp comes down and leaves PASS (green), REJECTED (red),
//     PARTIAL (amber) or UNCHECKED (grey: it ended without a verdict) on it.
// Each of these is played once and reported (`onPlayed`).
import { useEffect, useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";

import { officeAudio } from "../audio/engine";
import { distanceGain, panOf } from "../audio/schedule";
import type { Stamp } from "../state/flow";
import type { OfficeLayout } from "../state/layout";
import { arcPoint, type Vec3 } from "../state/paths";
import type { OfficeState } from "../state/reducer";
import { useActivityText } from "../text";
import type { SceneBus } from "./bus";
import { useLabelTexture } from "./labels";
import { VERDICT_COLOR } from "./palette";

export const HANDOVER_S = 1.6;
export const DROP_S = 0.75;
/** A second sheet of the same delivery follows the first this much later. */
export const DROP_STAGGER_S = 0.15;
export const STAMP_S = 1.3;
const MAX_DROPS = 6;
const HAND_Y = 1.0;

/** The sheet she hands the Orchestrator. */
export function Handover({ layout, handover, bus, onPlayed }: { layout: OfficeLayout; handover: OfficeState["handover"]; bus: SceneBus; onPlayed: (id: string) => void }) {
  const ref = useRef<THREE.Mesh>(null);
  const flight = useRef<{ id: string; agent: string; t: number; done: boolean } | null>(null);
  const from = useMemo<Vec3>(() => ({ x: layout.founder.center.x, y: 0.86, z: layout.founder.center.z }), [layout]);
  const to = useRef<Vec3>({ x: 0, y: HAND_Y, z: 0 });
  const p = useRef<Vec3>({ x: 0, y: 0, z: 0 });
  const onPlayedRef = useRef(onPlayed);
  useEffect(() => {
    onPlayedRef.current = onPlayed;
    if (handover && flight.current?.id !== handover.id) flight.current = { id: handover.id, agent: handover.agent, t: 0, done: false };
    if (!handover) flight.current = null;
  });
  useFrame((_, delta) => {
    const m = ref.current;
    const f = flight.current;
    if (!m) return;
    if (!f || f.done) {
      m.visible = false;
      return;
    }
    const router = bus.actors.get(f.agent);
    if (!router) {
      f.done = true;
      onPlayedRef.current(f.id);
      return;
    }
    f.t += delta;
    const k = Math.min(1, f.t / HANDOVER_S);
    to.current.x = router.x;
    to.current.z = router.z;
    arcPoint(from, to.current, k, 1.2, p.current);
    m.visible = true;
    m.position.set(p.current.x, p.current.y, p.current.z);
    m.rotation.set(-Math.PI / 2 + Math.sin(k * Math.PI) * 0.6, k * Math.PI * 2, 0);
    if (k >= 1) {
      f.done = true;
      m.visible = false;
      onPlayedRef.current(f.id);
    }
  });
  return (
    <mesh ref={ref} name="handover-paper" visible={false} userData={{ id: handover?.id ?? null }}>
      <boxGeometry args={[0.24, 0.32, 0.006]} />
      <meshStandardMaterial color="#fefce8" emissive="#fde68a" emissiveIntensity={0.6} roughness={0.8} />
    </mesh>
  );
}

/** Documents arcing into the tray, a ding as each lands. */
export function Drops({ layout, drops, bus, onPlayed }: { layout: OfficeLayout; drops: OfficeState["drops"]; bus: SceneBus; onPlayed: (id: string) => void }) {
  const refs = useRef<(THREE.Mesh | null)[]>([]);
  const flights = useRef(new Map<string, { t: number; from: Vec3; done: boolean }>());
  const list = useRef(drops);
  const onPlayedRef = useRef(onPlayed);
  useEffect(() => {
    list.current = drops;
    onPlayedRef.current = onPlayed;
    const ids = new Set(drops.map((d) => d.id));
    for (const id of flights.current.keys()) if (!ids.has(id)) flights.current.delete(id);
  });
  const tray = useMemo<Vec3>(() => ({ x: layout.founder.tray.x, y: layout.founder.tray.y + 0.03, z: layout.founder.tray.z }), [layout]);
  const p = useRef<Vec3>({ x: 0, y: 0, z: 0 });
  useFrame((_, delta) => {
    const ds = list.current;
    for (let i = 0; i < MAX_DROPS; i++) {
      const m = refs.current[i];
      if (!m) continue;
      const d = ds[i];
      if (!d) {
        m.visible = false;
        continue;
      }
      let f = flights.current.get(d.id);
      if (!f) {
        const a = bus.actors.get(d.agent);
        f = { t: -i * DROP_STAGGER_S, from: { x: a?.x ?? tray.x, y: HAND_Y, z: a?.z ?? tray.z - 0.6 }, done: false };
        flights.current.set(d.id, f);
      }
      if (f.done) {
        m.visible = false;
        continue;
      }
      f.t += delta;
      if (f.t < 0) {
        m.visible = false;
        continue;
      }
      const k = Math.min(1, f.t / DROP_S);
      arcPoint(f.from, tray, k, 0.45, p.current);
      m.visible = true;
      m.position.set(p.current.x, p.current.y, p.current.z);
      m.rotation.set(-Math.PI / 2 * k, k * 1.4, 0);
      if (k >= 1) {
        f.done = true;
        m.visible = false;
        const L = bus.listener;
        const audio = officeAudio();
        if (audio.unlocked) audio.play("ding", Math.max(0.35, distanceGain(Math.hypot(tray.x - L.x, tray.z - L.z))), panOf(L.x, L.z, L.yaw, tray.x, tray.z));
        onPlayedRef.current(d.id);
      }
    }
  });
  return (
    <group name="drops">
      {Array.from({ length: MAX_DROPS }, (_, i) => (
        <mesh
          key={i}
          ref={(m) => {
            refs.current[i] = m;
          }}
          name={`drop-${i}`}
          visible={false}
        >
          <boxGeometry args={[0.22, 0.3, 0.006]} />
          <meshStandardMaterial color="#f8fafc" roughness={0.85} />
        </mesh>
      ))}
    </group>
  );
}

/** The stamp's motion at a share `k` of STAMP_S: its height over the sheet and how much ink shows, written into `out`. */
function stampMotion(k: number, out: { lift: number; ink: number }): { lift: number; ink: number } {
  let lift = 0.28;
  let ink = 1;
  if (k <= 0) ink = 0;
  else if (k < 0.25) {
    lift = 0.28 + (k / 0.25) * 0.12;
    ink = 0;
  } else if (k < 0.38) {
    lift = 0.4 * (1 - (k - 0.25) / 0.13);
    ink = 0;
  } else if (k < 0.62) {
    lift = 0;
    ink = Math.min(1, (k - 0.38) / 0.08);
  } else if (k < 1) lift = ((k - 0.62) / 0.38) * 0.28;
  out.lift = lift;
  out.ink = ink;
  return out;
}

/** The Verifier's document and stamp on the review table. */
export function ReviewStamp({ layout, stamp, onPlayed }: { layout: OfficeLayout; stamp: Stamp | null; onPlayed: (id: string) => void }) {
  const { t } = useActivityText();
  const desk = layout.desks.find((d) => d.kind === "review");
  const tool = useRef<THREE.Group>(null);
  const ink = useRef<THREE.Mesh>(null);
  const anim = useRef<{ id: string; t: number; done: boolean } | null>(null);
  const onPlayedRef = useRef(onPlayed);
  const stampRef = useRef(stamp);
  useEffect(() => {
    onPlayedRef.current = onPlayed;
    stampRef.current = stamp;
    if (stamp?.animate && anim.current?.id !== stamp.id) anim.current = { id: stamp.id, t: 0, done: false };
  });
  const verdict = stamp?.verdict ?? null;
  const word = verdict ? t(`office.stamp.${verdict}`) : t("office.stamp.checking");
  const color = verdict ? VERDICT_COLOR[verdict] : "#64748b";
  const label = useLabelTexture(word, { font: 64, weight: 900, ppm: 900, color, background: null, border: null, padding: 16 });
  const time = useRef(0);
  const motion = useRef({ lift: 0, ink: 0 });
  useFrame((_, delta) => {
    time.current += delta;
    const s = stampRef.current;
    const a = anim.current;
    let lift = 0.28 + Math.sin(time.current * 2) * 0.01;
    let shown = s?.verdict ? 1 : 0;
    if (a && !a.done && s?.id === a.id) {
      a.t += delta;
      const m = stampMotion(a.t / STAMP_S, motion.current);
      lift = m.lift;
      shown = m.ink;
      if (a.t >= STAMP_S) {
        a.done = true;
        onPlayedRef.current(a.id);
      }
    }
    if (tool.current) tool.current.position.y = lift;
    if (ink.current) {
      ink.current.visible = shown > 0;
      const k = 0.6 + 0.4 * shown;
      ink.current.scale.set(k, k, k);
      (ink.current.material as THREE.MeshBasicMaterial).opacity = shown;
    }
  });
  if (!desk || !stamp) return null;
  const top = 0.76;
  return (
    <group name="review-stamp" position={[desk.center.x + 0.35, top, desk.center.z]} userData={{ id: stamp.id, verdict, animate: stamp.animate, runId: stamp.runId }}>
      <mesh rotation={[-Math.PI / 2, 0, 0.12]} position={[0, 0.004, 0]}>
        <planeGeometry args={[0.34, 0.44]} />
        <meshStandardMaterial color="#f8fafc" roughness={0.9} />
      </mesh>
      {[0, 1, 2, 3, 4].map((i) => (
        <mesh key={i} rotation={[-Math.PI / 2, 0, 0.12]} position={[-0.03 + i * 0.006, 0.005, -0.12 + i * 0.045]}>
          <planeGeometry args={[0.24 - (i % 2) * 0.06, 0.012]} />
          <meshBasicMaterial color="#cbd5e1" />
        </mesh>
      ))}
      <mesh ref={ink} name="stamp-ink" rotation={[-Math.PI / 2, 0, -0.25]} position={[0.02, 0.007, 0.06]} visible={verdict !== null} userData={{ word }}>
        <planeGeometry args={[label.width, label.height]} />
        <meshBasicMaterial map={label.texture} transparent toneMapped={false} depthWrite={false} />
      </mesh>
      <group ref={tool} name="stamp-tool" position={[0.02, 0.28, 0.06]}>
        <mesh position={[0, 0.02, 0]}>
          <boxGeometry args={[0.16, 0.04, 0.1]} />
          <meshStandardMaterial color={color} roughness={0.5} />
        </mesh>
        <mesh position={[0, 0.09, 0]}>
          <cylinderGeometry args={[0.025, 0.03, 0.1, 12]} />
          <meshStandardMaterial color="#7c2d12" roughness={0.6} />
        </mesh>
        <mesh position={[0, 0.16, 0]}>
          <sphereGeometry args={[0.04, 14, 10]} />
          <meshStandardMaterial color="#7c2d12" roughness={0.6} />
        </mesh>
      </group>
    </group>
  );
}

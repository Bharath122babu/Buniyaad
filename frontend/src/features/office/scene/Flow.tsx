// The floor tracks between the zones, and the task packets that travel on them. A packet leaves the
// parent's desk on `delegated` and arrives at the child's desk; while the parent walks the handoff
// over, its packet keeps pace with the walk (the share of the path walked). A packet back to the
// parent, and one whose sender is not walking, travels on its own at PACKET_SPEED. A packet that
// should ride a walk waits for it at the desk for at most PACKET_WAIT_S (the sender may be waiting
// for her, and its walk would never start), and a walk that stops halfway leaves the packet to
// finish on its own: every packet arrives. The tracks glow softly, and pulse while any packet is in
// flight. Each packet is played once: on arrival it is reported (`onPlayed`), and the derived state
// drops it.
import { useEffect, useLayoutEffect, useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";

import { MAX_PACKETS, type Packet } from "../state/flow";
import type { OfficeLayout, Vec2 } from "../state/layout";
import { walkProgress } from "../state/motion";
import { packetPath, pointAlong3, type Path3, type Vec3 } from "../state/paths";
import type { SceneBus } from "./bus";
import { PACKET_COLORS } from "./palette";

/** Metres per second of a packet travelling on its own. */
export const PACKET_SPEED = 6;
export const PACKET_MIN_S = 1.0;
export const PACKET_MAX_S = 5.0;
/** A packet rests this long at its desk before it is gone. */
export const PACKET_LINGER_S = 0.25;
/** The longest a packet waits at the sender's desk for the handoff walk it should ride. */
export const PACKET_WAIT_S = 1.5;
const TRAIL = 4;
const TRACK_W = 0.12;

/** Every straight piece of track, each once: the branches and the corridor's line. */
export function trackSegments(layout: Pick<OfficeLayout, "tracks">): [Vec2, Vec2][] {
  const out: [Vec2, Vec2][] = [];
  const seen = new Set<string>();
  const add = (a: Vec2, b: Vec2) => {
    if (Math.hypot(b.x - a.x, b.z - a.z) < 1e-3) return;
    const k = [a.x, a.z, b.x, b.z].join(",");
    const r = [b.x, b.z, a.x, a.z].join(",");
    if (seen.has(k) || seen.has(r)) return;
    seen.add(k);
    out.push([a, b]);
  };
  const { spineZ, spineX1, spineX2, branches } = layout.tracks;
  add({ x: spineX1, z: spineZ }, { x: spineX2, z: spineZ });
  for (const b of Object.values(branches)) for (let i = 1; i < b.length; i++) add(b[i - 1]!, b[i]!);
  return out;
}

export function Tracks({ layout, busy }: { layout: OfficeLayout; busy: boolean }) {
  const ref = useRef<THREE.InstancedMesh>(null);
  const segments = useMemo(() => trackSegments(layout), [layout]);
  const geometry = useMemo(() => new THREE.BoxGeometry(1, 1, 1), []);
  const material = useMemo(() => new THREE.MeshStandardMaterial({ color: "#0f172a", emissive: "#22d3ee", emissiveIntensity: 0.35, roughness: 0.4, toneMapped: false }), []);
  useEffect(() => () => {
    geometry.dispose();
    material.dispose();
  }, [geometry, material]);
  useLayoutEffect(() => {
    const mesh = ref.current;
    if (!mesh) return;
    const m = new THREE.Matrix4();
    const q = new THREE.Quaternion();
    const up = new THREE.Vector3(0, 1, 0);
    const pos = new THREE.Vector3();
    const scl = new THREE.Vector3();
    segments.forEach(([a, b], i) => {
      const len = Math.hypot(b.x - a.x, b.z - a.z);
      q.setFromAxisAngle(up, Math.atan2(b.x - a.x, b.z - a.z));
      pos.set((a.x + b.x) / 2, 0.006, (a.z + b.z) / 2);
      scl.set(TRACK_W, 0.008, len + TRACK_W);
      mesh.setMatrixAt(i, m.compose(pos, q, scl));
    });
    mesh.instanceMatrix.needsUpdate = true;
    mesh.computeBoundingSphere();
  }, [segments]);
  const busyRef = useRef(busy);
  useEffect(() => {
    busyRef.current = busy;
  }, [busy]);
  const time = useRef(0);
  useFrame((_, delta) => {
    time.current += delta;
    material.emissiveIntensity = busyRef.current ? 1.1 + Math.sin(time.current * 6) * 0.6 : 0.35;
  });
  if (segments.length === 0) return null;
  return <instancedMesh ref={ref} name="tracks" args={[geometry, material, segments.length]} userData={{ busy, segments: segments.length }} />;
}

/** A packet's own timeline: how far along its path it is, and whether it has arrived. */
export interface Flight {
  /** Share of the path covered, 0 to 1; it never goes back. */
  k: number;
  /** Seconds to cover the whole path on its own. */
  duration: number;
  /** Seconds spent waiting at the sender's desk for its walk to start. */
  waited: number;
  /** It has ridden its walk (from then on it no longer waits for it). */
  rode: boolean;
  /** Seconds at the end of the path. */
  arrived: number;
  reported: boolean;
}

export const newFlight = (duration: number): Flight => ({ k: 0, duration, waited: 0, rode: false, arrived: 0, reported: false });

/**
 * Step a packet's flight by `dt` seconds. `walk` is the share of its handoff walk done while that
 * walk is on (null when it is not), and `walkDue` says the packet should ride a walk that has not
 * started. Returns true once, when it has arrived and rested, to be reported as played.
 */
export function stepFlight(f: Flight, walk: number | null, walkDue: boolean, dt: number): boolean {
  if (walk !== null) {
    f.rode = true;
    f.k = Math.max(f.k, Math.min(1, walk));
    return false;
  }
  if (walkDue && !f.rode && f.waited < PACKET_WAIT_S) {
    f.waited += dt;
    return false;
  }
  f.k = Math.min(1, f.k + dt / f.duration);
  if (f.k < 1) return false;
  f.arrived += dt;
  if (f.arrived < PACKET_LINGER_S || f.reported) return false;
  f.reported = true;
  return true;
}

/** The task packets in flight: a pool of MAX_PACKETS glowing cubes with short trails, reused. */
export function Packets({ layout, packets, bus, onPlayed }: { layout: OfficeLayout; packets: readonly Packet[]; bus: SceneBus; onPlayed: (id: string) => void }) {
  const groups = useRef<(THREE.Group | null)[]>([]);
  const cores = useRef<(THREE.MeshBasicMaterial | null)[]>([]);
  const spins = useRef<(THREE.Group | null)[]>([]);
  const trails = useRef<(THREE.Mesh | null)[][]>([]);
  const flights = useRef(new Map<string, Flight & { path: Path3 | null }>());
  const list = useRef(packets);
  const onPlayedRef = useRef(onPlayed);
  useEffect(() => {
    list.current = packets;
    onPlayedRef.current = onPlayed;
    // Forget flights of packets that are gone.
    const ids = new Set(packets.map((p) => p.id));
    for (const id of flights.current.keys()) if (!ids.has(id)) flights.current.delete(id);
  });
  const colors = useMemo(() => ({ out: new THREE.Color(PACKET_COLORS.out), back: new THREE.Color(PACKET_COLORS.back), failed: new THREE.Color(PACKET_COLORS.failed) }), []);
  const p3 = useRef<Vec3>({ x: 0, y: 0, z: 0 });
  const time = useRef(0);

  useFrame((_, delta) => {
    time.current += delta;
    const ps = list.current;
    for (let i = 0; i < MAX_PACKETS; i++) {
      const g = groups.current[i];
      if (!g) continue;
      const p = ps[i];
      if (!p) {
        g.visible = false;
        continue;
      }
      let f = flights.current.get(p.id);
      if (!f) {
        const path = packetPath(layout, p.from, p.to);
        f = { ...newFlight(path ? Math.max(PACKET_MIN_S, Math.min(PACKET_MAX_S, path.length / PACKET_SPEED)) : PACKET_MIN_S), path };
        flights.current.set(p.id, f);
      }
      if (!f.path) {
        // No desk to fly between: nothing to show; it is done.
        g.visible = false;
        if (!f.reported) {
          f.reported = true;
          onPlayedRef.current(p.id);
        }
        continue;
      }
      // Riding with the sender's walk (waiting at its desk a little for the walk to start), or on its own.
      const sender = p.trip ? bus.actors.get(p.from) : undefined;
      const walk = sender && sender.goalKey === p.trip ? walkProgress(sender) : null;
      if (stepFlight(f, walk, sender !== undefined, delta)) onPlayedRef.current(p.id);
      const k = f.k;
      g.visible = true;
      pointAlong3(f.path, k, p3.current);
      g.position.set(p3.current.x, p3.current.y + Math.sin(time.current * 8 + i) * 0.02, p3.current.z);
      const spin = spins.current[i];
      if (spin) spin.rotation.set(time.current * 2, time.current * 3, 0);
      g.userData.packet = p.id;
      g.userData.progress = k;
      const core = cores.current[i];
      if (core) core.color.copy(p.dir === "out" ? colors.out : p.ok ? colors.back : colors.failed);
      const tr = trails.current[i] ?? [];
      for (let j = 0; j < tr.length; j++) {
        const m = tr[j];
        if (!m) continue;
        pointAlong3(f.path, Math.max(0, k - (j + 1) * 0.018), p3.current);
        m.position.set(p3.current.x - g.position.x, p3.current.y - g.position.y, p3.current.z - g.position.z);
        (m.material as THREE.MeshBasicMaterial).color.copy(core?.color ?? colors.out);
      }
    }
  });

  return (
    <group name="packets">
      {Array.from({ length: MAX_PACKETS }, (_, i) => (
        <group
          key={i}
          ref={(el) => {
            groups.current[i] = el;
          }}
          name={`packet-${i}`}
          visible={false}
        >
          <group
            ref={(el) => {
              spins.current[i] = el;
            }}
          >
            <mesh>
              <boxGeometry args={[0.13, 0.13, 0.13]} />
              <meshBasicMaterial
                ref={(m) => {
                  cores.current[i] = m;
                }}
                color={PACKET_COLORS.out}
                toneMapped={false}
              />
            </mesh>
            <mesh>
              <boxGeometry args={[0.2, 0.2, 0.2]} />
              <meshBasicMaterial color="#ffffff" transparent opacity={0.18} depthWrite={false} toneMapped={false} />
            </mesh>
          </group>
          {Array.from({ length: TRAIL }, (_, j) => (
            <mesh
              key={j}
              ref={(m) => {
                (trails.current[i] ??= [])[j] = m;
              }}
            >
              <sphereGeometry args={[0.045 - j * 0.008, 8, 6]} />
              <meshBasicMaterial color={PACKET_COLORS.out} transparent opacity={0.7 - j * 0.15} depthWrite={false} toneMapped={false} />
            </mesh>
          ))}
        </group>
      ))}
    </group>
  );
}

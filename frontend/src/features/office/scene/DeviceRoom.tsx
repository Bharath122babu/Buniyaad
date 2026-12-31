// The device room: a rack for each device (desktop, browser, terminal, editor). Its status strip
// and LEDs say what GET /v1/devices says (green free, blue in use, amber paused, grey off), and its
// label gives the desktop's mode and who holds or waits for it. A lease (GET /v1/leases) is a beam
// of light from the rack, overhead along the track's route, down onto the holder's monitor; an agent
// waiting for one (`lease_wait`) gets an amber dashed beam that crawls toward it; a wait-die abort
// (`die`) flashes the beam red. E on a rack opens its device panel.
import { useEffect, useLayoutEffect, useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import { Line } from "@react-three/drei";
import * as THREE from "three";

import type { RackState } from "../state/devices";
import { RACK_D, RACK_H, RACK_W, type OfficeLayout, type Rack, type RackId } from "../state/layout";
import { beamPath } from "../state/paths";
import { useActivityText } from "../text";
import { Label } from "./labels";
import { BEAM_COLORS, RACK_LIGHT } from "./palette";

const UNITS = 8;
const LEDS = 3;

/** Every beam the racks cast now: held (solid), waited for (dashed), aborted (red, flashing). */
export interface BeamSpec {
  key: string;
  rack: RackId;
  agent: string;
  kind: "held" | "wait" | "die";
}

export function beamsOf(racks: readonly RackState[], hasDesk: (agent: string) => boolean): BeamSpec[] {
  const out: BeamSpec[] = [];
  const seen = new Set<string>();
  for (const r of racks) {
    const push = (agent: string, kind: BeamSpec["kind"], key: string) => {
      if (!hasDesk(agent) || seen.has(key)) return;
      seen.add(key);
      out.push({ key, rack: r.id, agent, kind });
    };
    for (const h of r.holders) push(h.agent, "held", `held:${r.id}:${h.agent}`);
    for (const w of r.waiters) push(w.agent, "wait", `wait:${r.id}:${w.agent}`);
    for (const d of r.dies) push(d.agent, "die", `die:${d.id}`);
  }
  return out;
}

function RackBody({ rack, state }: { rack: Rack; state: RackState | undefined }) {
  const { t } = useActivityText();
  const light = state?.light ?? "off";
  const color = RACK_LIGHT[light];
  const names = (xs: { agent: string }[]) => [...new Set(xs.map((x) => x.agent))].join(", ");
  const lines = [t(`office.racks.${rack.id}`)];
  if (light === "busy" && state) lines.push(t("office.racks.busy", { agents: names(state.holders) }));
  else lines.push(t(`office.racks.${light}`));
  if (state?.mode) lines.push(t("office.racks.mode", { mode: state.mode }));
  if (state && state.waiters.length > 0) lines.push(t("office.racks.waits", { agents: names(state.waiters) }));
  return (
    <group name={`rack-${rack.id}`} position={[rack.x, 0, rack.z]} rotation={[0, rack.facing, 0]} userData={{ light, holders: state?.holders.length ?? 0, waiters: state?.waiters.length ?? 0, mode: state?.mode ?? null }}>
      <mesh position={[0, RACK_H / 2, 0]}>
        <boxGeometry args={[RACK_W, RACK_H, RACK_D]} />
        <meshStandardMaterial color="#1e293b" roughness={0.45} metalness={0.6} />
      </mesh>
      {Array.from({ length: UNITS }, (_, u) => (
        <mesh key={u} position={[0, 0.25 + u * 0.2, RACK_D / 2 + 0.005]}>
          <boxGeometry args={[RACK_W - 0.1, 0.16, 0.01]} />
          <meshStandardMaterial color="#0f172a" roughness={0.6} metalness={0.4} />
        </mesh>
      ))}
      {/* The status strip down the front edge. */}
      <mesh name={`rack-strip-${rack.id}`} position={[RACK_W / 2 - 0.04, RACK_H / 2, RACK_D / 2 + 0.012]} userData={{ color }}>
        <boxGeometry args={[0.03, RACK_H - 0.2, 0.01]} />
        <meshBasicMaterial color={color} toneMapped={false} />
      </mesh>
      <Label name={`rack-label-${rack.id}`} text={lines.join("\n")} position={[0, RACK_H + 0.32, RACK_D / 2]} style={{ font: 30, ppm: 380, maxWidth: 420, background: "rgba(15,23,42,0.88)", color: "#e2e8f0", padding: 12 }} />
    </group>
  );
}

/** The LEDs of every rack: one instanced mesh, blinking while a rack is in use. */
function Leds({ layout, states }: { layout: OfficeLayout; states: readonly RackState[] }) {
  const ref = useRef<THREE.InstancedMesh>(null);
  const count = layout.racks.length * UNITS * LEDS;
  const geometry = useMemo(() => new THREE.BoxGeometry(0.035, 0.035, 0.01), []);
  const material = useMemo(() => new THREE.MeshBasicMaterial({ toneMapped: false }), []);
  useEffect(() => () => {
    geometry.dispose();
    material.dispose();
  }, [geometry, material]);
  const palette = useMemo(() => ({ ready: new THREE.Color(RACK_LIGHT.ready), busy: new THREE.Color(RACK_LIGHT.busy), paused: new THREE.Color(RACK_LIGHT.paused), off: new THREE.Color(RACK_LIGHT.off), dark: new THREE.Color("#0b1220") }), []);
  useLayoutEffect(() => {
    const mesh = ref.current;
    if (!mesh) return;
    const m = new THREE.Matrix4();
    let i = 0;
    for (const r of layout.racks) {
      for (let u = 0; u < UNITS; u++)
        for (let l = 0; l < LEDS; l++) {
          m.makeTranslation(r.x - RACK_W / 2 + 0.12 + l * 0.07, 0.25 + u * 0.2, r.z + RACK_D / 2 + 0.014);
          mesh.setMatrixAt(i, m);
          mesh.setColorAt(i++, palette.off);
        }
    }
    mesh.instanceMatrix.needsUpdate = true;
    if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true;
    mesh.computeBoundingSphere();
  }, [layout, palette]);
  const statesRef = useRef(states);
  useEffect(() => {
    statesRef.current = states;
  }, [states]);
  const clock = useRef({ t: 0, last: -1 });
  useFrame((_, delta) => {
    const mesh = ref.current;
    if (!mesh) return;
    clock.current.t += delta;
    // Ten looks a second are enough for a blink.
    const tick = Math.floor(clock.current.t * 10);
    if (tick === clock.current.last) return;
    clock.current.last = tick;
    let i = 0;
    const states = statesRef.current;
    for (let ri = 0; ri < layout.racks.length; ri++) {
      const id = layout.racks[ri]!.id;
      let light: RackState["light"] = "off";
      for (let k = 0; k < states.length; k++) if (states[k]!.id === id) light = states[k]!.light;
      for (let u = 0; u < UNITS; u++)
        for (let l = 0; l < LEDS; l++) {
          const on = light === "busy" ? ((tick + u * 7 + l * 3 + ri * 5) * 2654435761) % 7 > 2 : light === "ready" ? l !== 2 || u % 2 === 0 : light === "paused" ? Math.floor(tick / 5) % 2 === 0 : false;
          mesh.setColorAt(i++, on ? palette[light] : palette.dark);
        }
    }
    if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true;
  });
  return <instancedMesh ref={ref} name="rack-leds" args={[geometry, material, count]} />;
}

function Beam({ layout, spec }: { layout: OfficeLayout; spec: BeamSpec }) {
  const path = useMemo(() => beamPath(layout, spec.rack, spec.agent), [layout, spec.rack, spec.agent]);
  const points = useMemo(() => (path ? path.points.map((p) => [p.x, p.y, p.z] as [number, number, number]) : []), [path]);
  const ref = useRef<THREE.Object3D & { material?: THREE.Material & { dashOffset?: number; opacity: number } }>(null);
  const time = useRef(0);
  useFrame((_, delta) => {
    time.current += delta;
    const m = ref.current?.material;
    if (!m) return;
    if (spec.kind === "wait" && typeof m.dashOffset === "number") m.dashOffset -= delta * 1.5;
    if (spec.kind === "die") m.opacity = 0.5 + 0.5 * Math.abs(Math.sin(time.current * 14));
  });
  if (points.length < 2) return null;
  return (
    <Line
      ref={ref as never}
      name={`beam-${spec.kind}-${spec.rack}-${spec.agent}`}
      userData={{ rack: spec.rack, agent: spec.agent, kind: spec.kind }}
      points={points}
      color={BEAM_COLORS[spec.kind]}
      lineWidth={spec.kind === "held" ? 3 : spec.kind === "die" ? 5 : 2.5}
      dashed={spec.kind === "wait"}
      dashSize={0.35}
      gapSize={0.22}
      transparent
      toneMapped={false}
    />
  );
}

export function DeviceRoom({ layout, racks }: { layout: OfficeLayout; racks: readonly RackState[] }) {
  const beams = useMemo(() => beamsOf(racks, (a) => layout.deskByAgent[a] !== undefined), [racks, layout]);
  return (
    <group name="device-room">
      {layout.racks.map((r) => (
        <RackBody key={r.id} rack={r} state={racks.find((s) => s.id === r.id)} />
      ))}
      <Leds layout={layout} states={racks} />
      <group name="beams">
        {beams.map((b) => (
          <Beam key={b.key} layout={layout} spec={b} />
        ))}
      </group>
    </group>
  );
}

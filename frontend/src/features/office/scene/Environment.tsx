// Adapted from Hermes3D src/features/retro-office/systems/atmosphere.tsx (MIT, © 2026 Luke The Dev).
// The building: floors per room, walls, door frames, the glass entrance, a ceiling with glowing light
// panels, windows onto a dusk sky, the kitchen corner, the lounge's rug, a clock that keeps real
// time, signs in each pod's colour, and the light: image-based lighting from the bundled HDR plus
// one key light (and a lamp per room on High). No realtime shadows (they cost the most on
// integrated graphics). Seen from above the walls (the overview), the ceiling is not drawn.
import { Suspense, useEffect, useLayoutEffect, useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import { Environment } from "@react-three/drei";
import * as THREE from "three";

import type { Decor, OfficeLayout, Rect, Room, Window } from "../state/layout";
import { useActivityText } from "../text";
import { Label, context2d, makeCanvas } from "./labels";
import { DEVICES_COLOR, podColor } from "./palette";

export const OFFICE_HDR = "/office-assets/env/office_env_1k.hdr";

function Boxes({ rects, height, y = 0, color, name, glow = 0, ref_ }: { rects: readonly Rect[]; height: number; y?: number; color: string; name: string; glow?: number; ref_?: { current: THREE.InstancedMesh | null } }) {
  const ref = useRef<THREE.InstancedMesh>(null);
  const geometry = useMemo(() => new THREE.BoxGeometry(1, 1, 1), []);
  const material = useMemo(() => new THREE.MeshStandardMaterial({ color, roughness: 0.92, emissive: glow > 0 ? color : "#000000", emissiveIntensity: glow, toneMapped: glow === 0 }), [color, glow]);
  useLayoutEffect(() => {
    const mesh = ref.current;
    if (!mesh) return;
    const m = new THREE.Matrix4();
    rects.forEach((r, i) => mesh.setMatrixAt(i, m.makeScale(r.x2 - r.x1, height, r.z2 - r.z1).setPosition((r.x1 + r.x2) / 2, y + height / 2, (r.z1 + r.z2) / 2)));
    mesh.instanceMatrix.needsUpdate = true;
    mesh.computeBoundingSphere();
  }, [rects, height, y]);
  useLayoutEffect(() => () => {
    geometry.dispose();
    material.dispose();
  }, [geometry, material]);
  if (rects.length === 0) return null;
  return (
    <instancedMesh
      ref={(m) => {
        ref.current = m;
        if (ref_) ref_.current = m;
      }}
      name={name}
      args={[geometry, material, rects.length]}
    />
  );
}

function Floor({ rect, color, y = 0, name }: { rect: Rect; color: string; y?: number; name: string }) {
  return (
    <mesh name={name} position={[(rect.x1 + rect.x2) / 2, y, (rect.z1 + rect.z2) / 2]} rotation={[-Math.PI / 2, 0, 0]}>
      <planeGeometry args={[rect.x2 - rect.x1, rect.z2 - rect.z1]} />
      <meshStandardMaterial color={color} roughness={0.85} />
    </mesh>
  );
}

const POD_FLOORS = ["#d9c7a7", "#cbd5e1", "#d6d3d1", "#c7d2b8", "#d4c4d8", "#c9d8e0", "#e0d2c0", "#d1d5db", "#ccd6c1"];

/** A dusk sky over a row of distant buildings, drawn once for every window. */
function skyTexture(): THREE.CanvasTexture {
  const c = makeCanvas(256, 256);
  const ctx = context2d(c);
  if (ctx) {
    const g = ctx.createLinearGradient(0, 0, 0, 256);
    g.addColorStop(0, "#1e3a8a");
    g.addColorStop(0.55, "#f472b6");
    g.addColorStop(0.8, "#fdba74");
    g.addColorStop(1, "#fde68a");
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, 256, 256);
    ctx.fillStyle = "#1e1b4b";
    let x = 0;
    let k = 7;
    while (x < 256) {
      k = (k * 1103515245 + 12345) & 0x7fffffff;
      const w = 18 + (k % 30);
      const h = 50 + ((k >> 8) % 110);
      ctx.fillRect(x, 256 - h, w - 3, h);
      ctx.fillStyle = "#fde68a";
      for (let wy = 256 - h + 8; wy < 248; wy += 14) for (let wx = x + 4; wx < x + w - 8; wx += 9) if (((wx * 7 + wy * 13 + k) & 7) < 3) ctx.fillRect(wx, wy, 4, 6);
      ctx.fillStyle = "#1e1b4b";
      x += w;
    }
  }
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

/** The windows: frames and glass, instanced; the glass glows a little (the evening outside). */
function Windows({ windows }: { windows: readonly Window[] }) {
  const glassRef = useRef<THREE.InstancedMesh>(null);
  const frameRef = useRef<THREE.InstancedMesh>(null);
  const sky = useMemo(skyTexture, []);
  const glass = useMemo(() => new THREE.MeshBasicMaterial({ map: sky, toneMapped: false, color: new THREE.Color(0.95, 0.95, 0.95) }), [sky]);
  const frame = useMemo(() => new THREE.MeshStandardMaterial({ color: "#475569", roughness: 0.5, metalness: 0.4 }), []);
  const plane = useMemo(() => new THREE.PlaneGeometry(1, 1), []);
  const box = useMemo(() => new THREE.BoxGeometry(1, 1, 1), []);
  useEffect(() => () => {
    sky.dispose();
    glass.dispose();
    frame.dispose();
    plane.dispose();
    box.dispose();
  }, [sky, glass, frame, plane, box]);
  useLayoutEffect(() => {
    const g = glassRef.current;
    const f = frameRef.current;
    if (!g || !f) return;
    const m = new THREE.Matrix4();
    const q = new THREE.Quaternion();
    const up = new THREE.Vector3(0, 1, 0);
    const p = new THREE.Vector3();
    const sc = new THREE.Vector3();
    windows.forEach((w, i) => {
      const h = w.top - w.bottom;
      q.setFromAxisAngle(up, w.yaw);
      p.set(w.x + Math.sin(w.yaw) * 0.023, w.bottom + h / 2, w.z + Math.cos(w.yaw) * 0.023);
      g.setMatrixAt(i, m.compose(p, q, sc.set(w.width, h, 1)));
      p.set(w.x, w.bottom + h / 2, w.z);
      f.setMatrixAt(i, m.compose(p, q, sc.set(w.width + 0.14, h + 0.14, 0.04)));
    });
    g.instanceMatrix.needsUpdate = true;
    f.instanceMatrix.needsUpdate = true;
    g.computeBoundingSphere();
    f.computeBoundingSphere();
  }, [windows]);
  if (windows.length === 0) return null;
  return (
    <group name="windows" userData={{ count: windows.length }}>
      <instancedMesh ref={frameRef} args={[box, frame, windows.length]} />
      <instancedMesh ref={glassRef} name="window-glass" args={[plane, glass, windows.length]} />
    </group>
  );
}

/** Hand lengths, from the centre of the face to the tip. */
export const CLOCK_HOUR = 0.14;
export const CLOCK_MINUTE = 0.2;

/** A wall clock with real hands. Each hand turns in a pivot at the face's centre and reaches out from it to its tip. */
function Clock({ d }: { d: Decor }) {
  const hour = useRef<THREE.Group>(null);
  const minute = useRef<THREE.Group>(null);
  const last = useRef(-1);
  const offset = useMemo(() => new Date().getTimezoneOffset() * 60, []);
  useFrame(() => {
    const s = Math.floor(Date.now() / 1000) - offset;
    if (s === last.current) return;
    last.current = s;
    const m = (s / 60) % 60;
    const h = (s / 3600) % 12;
    if (minute.current) minute.current.rotation.z = -(m / 60) * Math.PI * 2;
    if (hour.current) hour.current.rotation.z = -(h / 12) * Math.PI * 2;
  });
  return (
    <group name="clock" position={[d.x, d.y, d.z]} rotation={[0, d.yaw, 0]}>
      <mesh rotation={[Math.PI / 2, 0, 0]}>
        <cylinderGeometry args={[0.28, 0.28, 0.04, 32]} />
        <meshStandardMaterial color="#f8fafc" roughness={0.6} />
      </mesh>
      {Array.from({ length: 12 }, (_, i) => (
        <mesh key={i} position={[Math.sin((i / 12) * Math.PI * 2) * 0.22, Math.cos((i / 12) * Math.PI * 2) * 0.22, 0.022]}>
          <boxGeometry args={[0.02, 0.04, 0.005]} />
          <meshBasicMaterial color="#1f2937" />
        </mesh>
      ))}
      <group ref={hour} name="clock-hour" position={[0, 0, 0.026]}>
        <mesh position={[0, CLOCK_HOUR / 2, 0]}>
          <boxGeometry args={[0.025, CLOCK_HOUR, 0.006]} />
          <meshBasicMaterial color="#111827" />
        </mesh>
      </group>
      <group ref={minute} name="clock-minute" position={[0, 0, 0.03]}>
        <mesh position={[0, CLOCK_MINUTE / 2, 0]}>
          <boxGeometry args={[0.016, CLOCK_MINUTE, 0.006]} />
          <meshBasicMaterial color="#334155" />
        </mesh>
      </group>
    </group>
  );
}

function DecorPiece({ d }: { d: Decor }) {
  switch (d.kind) {
    case "rug":
      return (
        <mesh name="rug" position={[d.x, d.y, d.z]} rotation={[-Math.PI / 2, 0, 0]}>
          <planeGeometry args={[5.2, 3.4]} />
          <meshStandardMaterial color="#7c3aed" roughness={1} />
        </mesh>
      );
    case "counter":
      return (
        <group name="counter" position={[d.x, 0, d.z]} rotation={[0, d.yaw, 0]}>
          <mesh position={[0, 0.45, 0]}>
            <boxGeometry args={[1.5, 0.9, 0.62]} />
            <meshStandardMaterial color="#e2e8f0" roughness={0.6} />
          </mesh>
          <mesh position={[0, 0.92, 0]}>
            <boxGeometry args={[1.56, 0.04, 0.66]} />
            <meshStandardMaterial color="#334155" roughness={0.3} metalness={0.2} />
          </mesh>
          <mesh position={[0.3, 0.935, 0]}>
            <boxGeometry args={[0.45, 0.02, 0.35]} />
            <meshStandardMaterial color="#94a3b8" roughness={0.2} metalness={0.8} />
          </mesh>
          {[-0.45, -0.3].map((x, i) => (
            <mesh key={i} position={[x, 1.0, 0.1]}>
              <cylinderGeometry args={[0.045, 0.04, 0.1, 12]} />
              <meshStandardMaterial color={i ? "#f97316" : "#38bdf8"} roughness={0.5} />
            </mesh>
          ))}
        </group>
      );
    case "waterCooler":
      return (
        <group name="water-cooler" position={[d.x, 0, d.z]}>
          <mesh position={[0, 0.5, 0]}>
            <boxGeometry args={[0.34, 1.0, 0.34]} />
            <meshStandardMaterial color="#f1f5f9" roughness={0.5} />
          </mesh>
          <mesh position={[0, 1.22, 0]}>
            <cylinderGeometry args={[0.14, 0.14, 0.42, 20]} />
            <meshStandardMaterial color="#7dd3fc" transparent opacity={0.6} roughness={0.1} />
          </mesh>
        </group>
      );
    case "clock":
      return <Clock d={d} />;
  }
}

export function OfficeEnvironment({ layout, hdr = true, roomLights = false }: { layout: OfficeLayout; hdr?: boolean; roomLights?: boolean }) {
  const { t } = useActivityText();
  const { width: W, depth: D, wallHeight: H } = layout;
  // Lintels over the open doors, so a wall reads as one piece.
  const lintels = useMemo(
    () => layout.doors.map((d) => ({ x1: d.x - d.width / 2, z1: d.z - 0.08, x2: d.x + d.width / 2, z2: d.z + 0.08 })),
    [layout.doors],
  );
  const panels = useMemo(() => {
    const out: Rect[] = [];
    for (let x = 3; x < W - 1; x += 5) for (let z = 2.5; z < D - 1; z += 5) out.push({ x1: x - 0.6, z1: z - 0.6, x2: x + 0.6, z2: z + 0.6 });
    return out;
  }, [W, D]);
  const partitions = useMemo(()=>layout.walls.filter(w=>layout.doors.some(d=>d.along==="x" && Math.abs(d.z-(w.z1+w.z2)/2)<.01)),[layout]);
  const solid = useMemo(()=>layout.walls.filter(w=>!partitions.includes(w)),[layout,partitions]);
  const teams = layout.rooms.filter((r) => r.kind === "team");
  const devices = layout.rooms.find((r) => r.kind === "devices");
  const office = layout.rooms.find((r) => r.kind === "founder");
  const roomName = (r: Room) => t(`office.rooms.${r.id}`, { defaultValue: r.name });
  // Seen from over the walls the ceiling's lights are hidden (the ceiling itself faces down only).
  const lights = useRef<THREE.InstancedMesh | null>(null);
  useFrame(({ camera }) => {
    if (lights.current) lights.current.visible = camera.position.y < H;
  });
  const review = layout.desks.find((d) => d.kind === "review");
  const lounge = layout.rooms.find((r) => r.kind === "lounge");
  const f = layout.founder;
  return (
    <group name="environment">
      {/* Image-based light from the HDR; until it loads (and in tests) a hemisphere fill stands in. */}
      {hdr ? (
        <Suspense fallback={<hemisphereLight args={["#f1f5f9", "#8a6b4d", 0.9]} />}>
          <Environment files={OFFICE_HDR} environmentIntensity={0.7} />
        </Suspense>
      ) : (
        <hemisphereLight args={["#f1f5f9", "#8a6b4d", 0.9]} />
      )}
      <directionalLight position={[W * 0.3, 12, D * 0.2]} intensity={1.6} color="#fff4e0" />
      <ambientLight intensity={0.12} color="#c7d2fe" />
      {roomLights &&
        layout.rooms
          .filter((r) => r.kind !== "lounge")
          .map((r) => (
          <pointLight key={r.id} name={`lamp-${r.id}`} position={[(r.bounds.x1 + r.bounds.x2) / 2, H - 0.4, (r.bounds.z1 + r.bounds.z2) / 2]} intensity={6} distance={11} decay={1.6} color={r.kind === "devices" ? "#67e8f9" : "#fff1d6"} />
        ))}

      <Floor name="floor" rect={{ x1: 0, z1: 0, x2: W, z2: D }} color="#b9bcc1" />
      {teams.map((r, i) => (
        <Floor key={r.id} name={`floor-${r.id}`} rect={r.bounds} y={0.002} color={POD_FLOORS[i % POD_FLOORS.length]!} />
      ))}
      {/* The bays of a hall: every other one a shade darker, so the bays read on the floor. */}
      {teams.flatMap((r) => r.bays.filter((_, i) => i % 2 === 1).map((b) => <Floor key={`${r.id}:${b.id}`} name={`floor-bay-${b.id}`} rect={b.bounds} y={0.0025} color="#bfb39c" />))}
      {office && <Floor name="floor-founder" rect={office.bounds} y={0.002} color="#c8a97e" />}
      {lounge && <Floor name="floor-lounge" rect={lounge.bounds} y={0.003} color="#9f7aea" />}
      {devices && <Floor name="floor-devices" rect={devices.bounds} y={0.002} color="#1e293b" />}
      <mesh name="ceiling" position={[W / 2, H, D / 2]} rotation={[Math.PI / 2, 0, 0]}>
        <planeGeometry args={[W, D]} />
        <meshStandardMaterial color="#354556" roughness={1} side={THREE.FrontSide} />
      </mesh>
      <Boxes name="ceiling-lights" rects={hdr ? [] : panels} height={0.02} y={H - 0.03} color="#fffbea" glow={1.4} ref_={lights} />

      {hdr && <>
        <Boxes name="sills" rects={partitions} height={.46} color="#344957"/>
        <Boxes name="headers" rects={partitions} y={2.22} height={H-2.22} color="#273949"/>
        {partitions.map((w,i)=><mesh key={i} position={[(w.x1+w.x2)/2,1.34,(w.z1+w.z2)/2]}>
          <planeGeometry args={[w.x2-w.x1,1.76]}/>
          <meshStandardMaterial side={THREE.DoubleSide} transparent opacity={.16} depthWrite={false} color="#98dbee" roughness={.15}/>
        </mesh>)}
      </>}
      <Boxes name="walls" rects={hdr?solid:layout.walls} height={H} color="#d4e0dd" />
      <Boxes name="lintels" rects={lintels} height={H - 2.2} y={2.2} color="#d4e0dd" />
      {layout.doors.map((d) => (
        <group key={`${d.x},${d.z}`} name={d.closed ? "entrance" : "door"} position={[d.x, 0, d.z]} rotation={[0, d.along === "z" ? Math.PI / 2 : 0, 0]}>
          {[-1, 1].map((s) => (
            <mesh key={s} position={[(s * d.width) / 2, 1.1, 0]}>
              <boxGeometry args={[0.08, 2.2, 0.22]} />
              <meshStandardMaterial color="#64748b" roughness={0.5} />
            </mesh>
          ))}
          {d.closed && (
            <mesh position={[0, 1.1, 0]}>
              <boxGeometry args={[d.width, 2.2, 0.03]} />
              <meshStandardMaterial color="#9ec5d8" transparent opacity={0.35} roughness={0.1} metalness={0.1} />
            </mesh>
          )}
        </group>
      ))}

      {teams.map((r) => (
        <Label key={r.id} name={`sign-${r.id}`} text={r.key !== null ? `${r.key}  ${roomName(r)}` : roomName(r)} position={[r.sign.x, r.sign.y, r.sign.z]} rotationY={r.sign.yaw} style={{ font: 64, ppm: 220, background: podColor(r.teamId), color: "#ffffff", padding: 22 }} />
      ))}
      {teams.flatMap((r) =>
        r.bays.map((b) => (
          <Label key={`${r.id}:${b.id}`} name={`sign-bay-${b.id}`} text={t(`office.bays.${b.id}`, { defaultValue: b.name })} position={[b.sign.x, b.sign.y, b.sign.z]} rotationY={b.sign.yaw} style={{ font: 54, ppm: 240, background: podColor(r.teamId), color: "#ffffff", padding: 18 }} />
        )),
      )}
      {office && (
        <Label name="sign-office" text={office.key !== null ? `${office.key}  ${roomName(office)}` : roomName(office)} position={[office.sign.x, office.sign.y, office.sign.z]} rotationY={office.sign.yaw} style={{ font: 64, ppm: 220, background: "#92400e", color: "#ffffff", padding: 22 }} />
      )}
      {devices && (
        <Label name="sign-devices" text={devices.key !== null ? `${devices.key}  ${roomName(devices)}` : roomName(devices)} position={[devices.sign.x, devices.sign.y, devices.sign.z]} rotationY={devices.sign.yaw} style={{ font: 64, ppm: 220, background: DEVICES_COLOR, color: "#ffffff", padding: 22 }} />
      )}
      <Windows windows={layout.windows} />
      {layout.decor.map((d, i) => (
        <DecorPiece key={`${d.kind}${i}`} d={d} />
      ))}
      {review && (
        <Label name="sign-review" text={t("office.signs.review")} position={[review.center.x, 2.1, review.center.z - 0.6]} style={{ font: 54, ppm: 240, background: "#1e3a8a", color: "#ffffff" }} />
      )}
      {lounge && (
        <Label name="sign-lounge" text={t("office.signs.lounge")} position={[lounge.sign.x, lounge.sign.y, lounge.sign.z]} rotationY={lounge.sign.yaw} style={{ font: 54, ppm: 240, background: "#6b21a8", color: "#ffffff" }} />
      )}
      <Label name="sign-founder" text={t("office.signs.founder")} position={[f.center.x, 1.9, f.center.z - 0.5]} rotationY={0} style={{ font: 54, ppm: 260, background: "#92400e", color: "#ffffff" }} />
    </group>
  );
}

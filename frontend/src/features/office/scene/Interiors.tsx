import { memo, useEffect, useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";
import type { OfficeLayout } from "../state/layout";

// One deterministic atlas for the whole floor. Shadows stay attached to the furniture
// even when the catalogue changes the room widths or number of rows.
function parquet(l: OfficeLayout) {
  const c = document.createElement("canvas");
  const scale = Math.min(48, 4096 / Math.max(l.width, l.depth));
  c.width = Math.ceil(l.width * scale);
  c.height = Math.ceil(l.depth * scale);
  const g = c.getContext("2d")!;
  let seed = 731;
  const rand = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  g.scale(c.width / l.width, c.height / l.depth);
  g.fillStyle = "#795948";
  g.fillRect(0, 0, l.width, l.depth);
  for (let z = 0; z < l.depth; z += 0.24) {
    for (let x = -rand() * 2; x < l.width; x += 2) {
      g.fillStyle = "hsl(29 35% " + (55 + rand() * 13) + "%)";
      g.fillRect(x, z, 1.994, 0.234);
      for (let i = 0; i < 15; i++) {
        g.fillStyle = rand() < 0.5 ? "#592e1215" : "#fff1c923";
        g.fillRect(x + rand(), z + rand() * 0.23, rand(), 0.012);
      }
    }
  }
  function shade(x: number, z: number, w: number, d: number, color: string) {
    g.save();
    g.translate(x, z);
    g.scale(w, d);
    const grad = g.createRadialGradient(0, 0, 0.1, 0, 0, 1);
    grad.addColorStop(0, color);
    grad.addColorStop(1, "#16122000");
    g.fillStyle = grad;
    g.fillRect(-1, -1, 2, 2);
    g.restore();
  }
  for (const r of l.rooms) {
    if (r.kind === "lounge") continue;
    const { x1, x2, z1, z2 } = r.bounds;
    const south = z1 > l.tracks.spineZ;
    const length = z2 - z1;
    const local = (z: number) => (south ? z2 - z : z);
    if (r.kind === "devices" || r.kind === "team") {
      g.fillStyle = r.kind === "devices" ? "#263550" : "#526572";
      g.fillRect(x1 + 0.28, z1 + (south ? 1.5 : 0.3), x2 - x1 - 0.56, length - 1.8);
      for (let z = z1 + (south ? 1.5 : 0.3); z < z2 - (south ? 0.83 : 2.03); z += 0.55)
        for (let x = x1 + 0.28; x < x2 - 0.81; x += 0.55) {
          g.fillStyle = rand() < 0.5 ? "#15213816" : "#d3e4ff0c";
          g.fillRect(x, z, 0.544, 0.544);
        }
    }
    const light = g.createLinearGradient(0, local(0), 0, local(5));
    light.addColorStop(0, "#ffe1b76b");
    light.addColorStop(1, "#ffdeb500");
    g.fillStyle = light;
    g.fillRect(x1, Math.min(local(0), local(5)), x2 - x1, 5);
  }
  for (const f of l.furniture) {
    if (Math.abs(f.z - l.tracks.spineZ) > 4) continue;
    if (f.kind === "coffeeTable" || f.kind === "table") {
      const z = f.kind === "table" ? f.z : f.z + Math.sign(f.z - l.tracks.spineZ) * 0.57;
      g.fillStyle = f.kind === "table" ? "#476867" : "#995b45";
      g.fillRect(f.x - 1.63, z - 1.52, 3.26, 3.04);
      g.strokeStyle = "#fbd8a982";
      g.lineWidth = 0.028;
      for (const a of [0.08, 0.15]) g.strokeRect(f.x - 1.63 + a, z - 1.52 + a, 3.26 - 2 * a, 3.04 - 2 * a);
    }
  }
  for (const w of l.walls) shade((w.x1 + w.x2) / 2, (w.z1 + w.z2) / 2, (w.x2 - w.x1) * 0.74 + 0.32, (w.z2 - w.z1) * 0.74 + 0.32, "#1c1118aa");
  for (const d of [...l.desks, ...l.spares]) {
    shade(d.center.x, d.center.z, 1.45, 0.96, "#100e1acc");
    shade(d.seat.x, d.seat.z, 0.73, 0.56, "#0e0b18bb");
  }
  for (const f of l.furniture) shade(f.x, f.z, 0.61, 0.5, "#120c1744");
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  t.anisotropy = 4;
  return t;
}

function details(l: OfficeLayout) {
  const h = l.wallHeight;
  type Part = [number, number, number, number, number, number, string];
  const fixed: Part[] = [],
    roof: Part[] = [],
    lamps: Part[] = [];
  const wood = "#a36846",
    dark = "#203040";
  for (const w of l.walls) {
    const x = (w.x1 + w.x2) / 2,
      z = (w.z1 + w.z2) / 2;
    fixed.push([x, 0.08, z, w.x2 - w.x1 + 0.035, 0.16, w.z2 - w.z1 + 0.035, dark]);
    roof.push([x, h - 0.1, z, w.x2 - w.x1 + 0.14, 0.2, w.z2 - w.z1 + 0.14, wood]);
  }
  for (const door of l.doors)
    if (door.along === "x") {
      for (const s of [-1, 1]) {
        const x = door.x + s * (door.width / 2 + 0.055);
        fixed.push([x, 1.1, door.z, 0.11, 2.2, 0.23, wood]);
        fixed.push([x, 1.1, door.z + 0.12, 0.026, 2.15, 0.016, "#ffe2ad"]);
      }
      fixed.push([door.x, 2.185, door.z, door.width + 0.22, 0.05, 0.24, dark]);
    }
  for (const r of l.rooms) {
    if (r.kind === "lounge") continue;
    const { x1, x2, z1, z2 } = r.bounds;
    const south = z1 > l.tracks.spineZ;
    const length = z2 - z1;
    const local = (z: number) => (south ? z2 - z : z);
    // Fluted timber wraps the corners, leaving the boards and doorways clear.
    for (const s of [-1, 1]) {
      const x = s === 1 ? x1 + 0.104 : x2 - 0.104;
      for (let i = 0; i < 16; i++) fixed.push([x, h / 2, local(0.22 + i * 0.132), 0.048, h, 0.093, i % 3 === 0 ? "#c68a59" : wood]);
    }
    for (let x = x1 + 1.5; x < x2 - 0.8; x += 3.2) {
      roof.push([x, h - 0.055, (z1 + z2) / 2, 0.14, 0.11, length, dark]);
      for (let z = z1 + 1.7; z < z2 - 0.9; z += 3.2) {
        roof.push([x, h - 0.19, z, 0.17, 0.09, 2.45, dark]);
        lamps.push([x, h - 0.24, z, 0.125, 0.017, 2.39, "#ffeac6"]);
        for (const s of [-1, 1]) roof.push([x, h - 0.12, z + s, 0.02, 0.17, 0.02, dark]);
      }
    }
  }
  const lane = l.tracks.spineZ;
  for (const f of l.furniture) {
    if (f.kind === "plant") {
      fixed.push([f.x, 0.71, f.z, 0.067, 0.91, 0.067, wood]);
      for (let i = 0; i < 11; i++) {
        const a = i * 2.4,
          r = 0.28 * (1 - i / 14);
        fixed.push([
          f.x + r * Math.cos(a),
          1.04 + 0.085 * i,
          f.z + r * Math.sin(a),
          0.36 - i * 0.015,
          0.31,
          0.34 - i * 0.012,
          ["#215642", "#328263", "#559962", "#86b765"][i % 4]!,
        ]);
      }
    }
    if (f.kind === "table" && Math.abs(f.z - lane) < 4) {
      for (const side of [-1, 1]) {
        fixed.push([f.x + side * 0.47, 0.777, f.z, 0.45, 0.028, 0.33, dark]);
        fixed.push([f.x + side * 0.47, 0.927, f.z + side * 0.15, 0.45, 0.28, 0.03, dark]);
        fixed.push([f.x + side * 0.47, 0.929, f.z + side * 0.13, 0.41, 0.24, 0.009, "#57a1b6"]);
      }
    }
  }
  for (let x = 0.6; x < l.width; x += 1.1)
    for (const s of [-1, 1]) {
      fixed.push([x, 0.009, lane + s * 1.06, 0.69, 0.006, 0.032, "#e9ba62"]);
    }
  for (const w of l.walls) {
    const z = (w.z1 + w.z2) / 2,
      span = w.x2 - w.x1;
    if (!l.doors.some((d) => d.along === "x" && Math.abs(d.z - z) < 0.01)) continue;
    for (let i = 0; i <= Math.ceil(span / 1.6); i++) {
      fixed.push([w.x1 + (i * span) / Math.ceil(span / 1.6), 1.35, z, 0.055, 2.1, 0.174, dark]);
    }
    for (const y of [0.47, 1.04, 2.22]) fixed.push([(w.x1 + w.x2) / 2, y, z, span, 0.048, 0.18, dark]);
  }
  // Twin gantries carry small parts bins above the collaboration floor.
  for (const side of [-1, 1]) {
    const z = lane + side * 2.6;
    roof.push([l.width / 2, h - 0.18, z, l.width, 0.21, 0.19, "#e89227"]);
    roof.push([l.width / 2, h - 0.29, z, l.width, 0.038, 0.24, dark]);
    for (let x = 1; x < l.width; x += 3.2) {
      roof.push([x, h - 0.09, z, 0.15, 0.18, 3.9, dark]);
      lamps.push([x, h - 0.19, z + side * 0.96, 0.092, 0.034, 1.55, "#ffefdd"]);
    }
  }
  for (let x = 0.4; x < l.width; x += 0.32) roof.push([x, h - 0.04, lane, 0.105, 0.08, 2.85, wood]);
  for (const s of [-1, 1]) {
    roof.push([l.width / 2, h - 0.106, lane + s * 0.87, l.width, 0.065, 0.12, dark]);
    lamps.push([l.width / 2, h - 0.145, lane + s * 0.87, l.width, 0.018, 0.067, "#ffdfaa"]);
  }
  for (const [i, d] of l.desks.entries()) {
    if (d.center.z > l.depth - 2 && d.facing !== 0) continue;
    const x = d.center.x + 0.53,
      z = d.center.z + 0.12;
    if (d.surface === "table") continue;
    fixed.push([x, 0.8, z, 0.23, 0.035, 0.31, ["#e57049", "#21847e", "#536bc2"][i % 3]!]);
    fixed.push([x, 0.82, z, 0.216, 0.01, 0.294, "#fff2cb"]);
    fixed.push([x - 0.04, 0.834, z, 0.016, 0.014, 0.19, dark]);
  }
  function batch(parts: Part[], glow = false) {
    const material = glow
      ? new THREE.MeshBasicMaterial({ color: new THREE.Color().setScalar(2.1) })
      : new THREE.MeshStandardMaterial({ roughness: 0.77 });
    const mesh = new THREE.InstancedMesh(new THREE.BoxGeometry(), material, parts.length);
    parts.forEach(([x, y, z, w, a, b, color], i) => {
      mesh.setMatrixAt(i, new THREE.Matrix4().makeScale(w, a, b).setPosition(x, y, z));
      mesh.setColorAt(i, new THREE.Color(color));
    });
    return mesh;
  }
  return [batch(fixed), batch(roof), batch(lamps, true)] as const;
}

export const Interiors = memo(function Interiors({ layout }: { layout: OfficeLayout }) {
  const floor = useMemo(() => parquet(layout), [layout]);
  const meshes = useMemo(() => details(layout), [layout]);
  const cart = useRef<THREE.Group>(null);
  const roof = useRef<THREE.Group>(null);
  useFrame(({ camera, clock }) => {
    if (cart.current) cart.current.position.x = layout.width / 2 - (layout.width / 2 - 2) * Math.cos(clock.elapsedTime * 0.105);
    if (roof.current) roof.current.visible = camera.position.y < layout.wallHeight;
  });
  useEffect(
    () => () => {
      floor.dispose();
      for (const m of meshes) {
        m.dispose();
        m.geometry.dispose();
        m.material.dispose();
      }
    },
    [floor, meshes],
  );
  return (
    <>
      <mesh position={[layout.width / 2, 0.004, layout.depth / 2]} rotation={[-Math.PI / 2, 0, 0]}>
        <planeGeometry args={[layout.width, layout.depth]} />
        <meshStandardMaterial map={floor} roughness={0.84} />
      </mesh>
      <primitive object={meshes[0]} />
      <group ref={roof}>
        <group ref={cart} position={[2, layout.wallHeight - 0.51, layout.tracks.spineZ + 2.6]}>
          <mesh>
            <boxGeometry args={[1.04, 0.4, 0.62]} />
            <meshStandardMaterial color="#f19728" />
          </mesh>
          {[-0.38, 0.38].map((x) => (
            <mesh key={x} position={[x, 0, 0]}>
              <boxGeometry args={[0.085, 0.43, 0.65]} />
              <meshStandardMaterial color="#263545" />
            </mesh>
          ))}
          <mesh position={[0, 0, -0.317]}>
            <boxGeometry args={[0.45, 0.06, 0.02]} />
            <meshBasicMaterial color="#87f4ec" />
          </mesh>
        </group>
        <primitive object={meshes[1]} />
        <primitive object={meshes[2]} />
      </group>
    </>
  );
});

// Adapted from Hermes3D src/features/retro-office/objects/furniture.tsx (MIT, © 2026 Luke The Dev).
// The office's furniture: GLB models loaded once, normalised (centred on their footprint, standing
// on the floor, scaled to metres), tinted, given lit materials, and drawn as one instanced mesh per
// model part, so seventeen desks cost what one does. While the models load, or if they cannot be
// loaded, plain boxes of the same footprint stand in.
import { Component, Suspense, useEffect, useLayoutEffect, useMemo, useRef, type ReactNode } from "react";
import { useGLTF } from "@react-three/drei";
import * as THREE from "three";

import type { FurnitureKind, Furnishing, OfficeLayout } from "../state/layout";
import { podColor } from "./palette";

const BASE = "/office-assets/models/furniture";

/** The model, its scale to metres and its tint, per kind. The procedural ones (monitors) live elsewhere. */
export const FURNITURE_MODELS: Record<FurnitureKind, { file: string; scale: [number, number, number]; tint: string | null }> = {
  desk: { file: `${BASE}/desk.glb`, scale: [2.04, 2.0, 2.04], tint: "#8b5e32" },
  // Light, so each chair takes its pod's colour (per instance) over it.
  chair: { file: `${BASE}/chairDesk.glb`, scale: [1.85, 1.75, 1.85], tint: "#e5e7eb" },
  table: { file: `${BASE}/table.glb`, scale: [2.26, 2.3, 2.2], tint: "#7a5028" },
  sofa: { file: `${BASE}/loungeSofa.glb`, scale: [2.0, 2.0, 2.0], tint: "#3d5575" },
  loungeChair: { file: `${BASE}/loungeDesignChair.glb`, scale: [1.37, 1.8, 1.8], tint: "#5a4870" },
  bookcase: { file: `${BASE}/bookcaseClosed.glb`, scale: [2.4, 2.4, 2.4], tint: "#5c3520" },
  plant: { file: `${BASE}/pottedPlant.glb`, scale: [1.8, 1.8, 1.8], tint: null },
  coffeeTable: { file: `${BASE}/tableCoffee.glb`, scale: [2.0, 2.0, 2.0], tint: "#7a5028" },
  cabinet: { file: `${BASE}/kitchenCabinet.glb`, scale: [2.0, 2.0, 2.0], tint: "#3c4248" },
  coffeeMachine: { file: `${BASE}/kitchenCoffeeMachine.glb`, scale: [1.6, 1.6, 1.6], tint: "#2d2d38" },
  fridge: { file: `${BASE}/kitchenFridgeSmall.glb`, scale: [2.4, 2.4, 2.4], tint: "#505a60" },
  lamp: { file: `${BASE}/lampRoundFloor.glb`, scale: [2.0, 2.0, 2.0], tint: "#c8a060" },
};

const KINDS = Object.keys(FURNITURE_MODELS) as FurnitureKind[];
const FILES = KINDS.map((k) => FURNITURE_MODELS[k].file);

/** One mesh of a model, ready to instance: its matrix is relative to the model's footprint centre. */
interface ModelPart {
  geometry: THREE.BufferGeometry;
  /** The geometry was made for this part (and is freed with it); otherwise it is the cached model's own. */
  ownsGeometry: boolean;
  /** Always made for this part. */
  material: THREE.Material;
  matrix: THREE.Matrix4;
  /** A main surface (it took the tint), so it can take a colour per instance too; metal and glass do not. */
  tinted: boolean;
}

/**
 * Free what the parts made on the GPU: every material, and the geometries made for them (never a
 * cached model's own, which a later mount reuses). React passes these to the instanced meshes as
 * `args`, and react-three-fiber disposes only the mesh itself on unmount, not its args.
 */
function disposeParts(parts: Iterable<ModelPart>) {
  for (const p of parts) {
    p.material.dispose();
    if (p.ownsGeometry) p.geometry.dispose();
  }
}

/** Free the parts when they are replaced or the component unmounts. */
function useDisposeParts(parts: ReadonlyMap<unknown, ModelPart | readonly ModelPart[]>) {
  useEffect(() => () => disposeParts([...parts.values()].flat()), [parts]);
}

const tintable = (m: THREE.Material) => !/metal|glass|plant|lamp/.test((m.name || "").toLowerCase());

/** A lit copy of a GLB material (these models ship unlit), tinted toward the kind's colour. */
function litMaterial(m: THREE.Material, tint: THREE.Color | null): THREE.MeshStandardMaterial {
  const src = m as THREE.MeshBasicMaterial;
  const name = (m.name || "").toLowerCase();
  const out = new THREE.MeshStandardMaterial({
    color: src.color ? src.color.clone() : new THREE.Color("#cccccc"),
    map: src.map ?? null,
    roughness: name.includes("metal") ? 0.4 : 0.7,
    metalness: name.includes("metal") ? 0.35 : 0.05,
    transparent: src.transparent,
    opacity: src.opacity,
  });
  // Only the main surfaces take the tint; metal, glass and plants keep their own colour.
  if (tint && tintable(m)) out.color.lerp(tint, 0.85);
  out.envMapIntensity = 0.8;
  return out;
}

/**
 * The parts of a model scaled to metres, centred on its footprint and standing at y = 0. A
 * multi-material mesh gives one part per material group.
 */
function modelParts(scene: THREE.Object3D, scale: [number, number, number], tint: string | null): ModelPart[] {
  const root = scene.clone(true);
  root.scale.set(...scale);
  root.updateMatrixWorld(true);
  const bounds = new THREE.Box3().setFromObject(root);
  const centre = bounds.getCenter(new THREE.Vector3());
  const shift = new THREE.Matrix4().makeTranslation(-centre.x, -bounds.min.y, -centre.z);
  const color = tint ? new THREE.Color(tint) : null;
  const parts: ModelPart[] = [];
  root.traverse((o) => {
    const mesh = o as THREE.Mesh;
    if (!mesh.isMesh) return;
    const matrix = shift.clone().multiply(mesh.matrixWorld);
    const mats = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
    if (mats.length === 1 || mesh.geometry.groups.length === 0) {
      parts.push({ geometry: mesh.geometry, ownsGeometry: false, material: litMaterial(mats[0]!, color), matrix, tinted: tintable(mats[0]!) });
      return;
    }
    for (const g of mesh.geometry.groups) {
      const geo = mesh.geometry.clone();
      geo.clearGroups();
      geo.setDrawRange(g.start, g.count);
      const src = mats[g.materialIndex ?? 0] ?? mats[0]!;
      parts.push({ geometry: geo, ownsGeometry: true, material: litMaterial(src, color), matrix, tinted: tintable(src) });
    }
  });
  return parts;
}

const place = (f: Furnishing, out: THREE.Matrix4) => out.makeRotationY(f.yaw).setPosition(f.x, f.y, f.z);

/** Chairs at pod desks take their pod's colour; the rest stay white (no change). */
const instanceColor = (f: Furnishing, out: THREE.Color) => (f.kind === "chair" && f.teamId !== undefined ? out.set(podColor(f.teamId)) : out.set("#ffffff"));

function Instanced({ part, items, name }: { part: ModelPart; items: Furnishing[]; name: string }) {
  const ref = useRef<THREE.InstancedMesh>(null);
  useLayoutEffect(() => {
    const mesh = ref.current;
    if (!mesh) return;
    const m = new THREE.Matrix4();
    const c = new THREE.Color();
    const colored = part.tinted && items.some((f) => f.teamId !== undefined);
    items.forEach((f, i) => {
      mesh.setMatrixAt(i, place(f, m).multiply(part.matrix));
      if (colored) mesh.setColorAt(i, instanceColor(f, c));
    });
    mesh.instanceMatrix.needsUpdate = true;
    if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true;
    mesh.computeBoundingSphere();
  }, [items, part]);
  return <instancedMesh ref={ref} name={name} args={[part.geometry, part.material, items.length]} receiveShadow castShadow={false} />;
}

const byKind = (layout: OfficeLayout) => {
  const out = new Map<FurnitureKind, Furnishing[]>();
  for (const f of layout.furniture) out.set(f.kind, [...(out.get(f.kind) ?? []), f]);
  return out;
};

function GlbFurniture({ layout }: { layout: OfficeLayout }) {
  const gltfs = useGLTF(FILES, false, false) as unknown as { scene: THREE.Object3D }[];
  const parts = useMemo(() => {
    const map = new Map<FurnitureKind, ModelPart[]>();
    KINDS.forEach((k, i) => map.set(k, modelParts(gltfs[i]!.scene, FURNITURE_MODELS[k].scale, FURNITURE_MODELS[k].tint)));
    return map;
  }, [gltfs]);
  useDisposeParts(parts);
  const groups = useMemo(() => byKind(layout), [layout]);
  return (
    <group name="furniture">
      {[...groups].map(([kind, items]) => (parts.get(kind) ?? []).map((p, i) => <Instanced key={`${kind}${i}`} part={p} items={items} name={`furniture-${kind}`} />))}
    </group>
  );
}

const BOX_COLORS: Partial<Record<FurnitureKind, string>> = { desk: "#8b5e32", table: "#7a5028", chair: "#4a5568", sofa: "#3d5575", plant: "#2f7a3b" };
const BOX_HEIGHT: Record<FurnitureKind, number> = { desk: 0.76, table: 0.75, chair: 0.95, sofa: 0.85, loungeChair: 0.7, bookcase: 2.0, plant: 1.1, coffeeTable: 0.45, cabinet: 0.9, coffeeMachine: 0.3, fridge: 1.4, lamp: 1.7 };

/** Plain boxes of each piece's footprint: shown while the models load, or if they cannot load. */
function BoxFurniture({ layout }: { layout: OfficeLayout }) {
  const groups = useMemo(() => byKind(layout), [layout]);
  const parts = useMemo(() => {
    const map = new Map<FurnitureKind, ModelPart>();
    for (const [kind, items] of groups) {
      const b = items[0]!.bounds;
      const quarter = Math.round(items[0]!.yaw / (Math.PI / 2)) % 2 !== 0;
      const w = quarter ? b.z2 - b.z1 : b.x2 - b.x1;
      const d = quarter ? b.x2 - b.x1 : b.z2 - b.z1;
      const h = BOX_HEIGHT[kind];
      const matrix = new THREE.Matrix4().makeScale(w, h, d).setPosition(0, h / 2, 0);
      // A unit box of its own per kind, so each part frees exactly what it made.
      map.set(kind, { geometry: new THREE.BoxGeometry(1, 1, 1), ownsGeometry: true, material: new THREE.MeshStandardMaterial({ color: kind === "chair" ? "#e5e7eb" : (BOX_COLORS[kind] ?? "#9ca3af"), roughness: 0.8 }), matrix, tinted: true });
    }
    return map;
  }, [groups]);
  useDisposeParts(parts);
  return (
    <group name="furniture-boxes">
      {[...groups].map(([kind, items]) => <Instanced key={kind} part={parts.get(kind)!} items={items} name={`box-${kind}`} />)}
    </group>
  );
}

/** If a model cannot be loaded or read, the boxes stay: the office still works. */
class FurnitureBoundary extends Component<{ fallback: ReactNode; children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  componentDidCatch(error: unknown) {
    console.warn("[office] furniture models could not be loaded; showing boxes", error);
  }
  render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}

/** The furniture of the floor: GLB models, with boxes until (or unless) they load. */
export function Furniture({ layout, models = true }: { layout: OfficeLayout; models?: boolean }) {
  const boxes = <BoxFurniture layout={layout} />;
  if (!models) return boxes;
  return (
    <FurnitureBoundary fallback={boxes}>
      <Suspense fallback={boxes}>
        <GlbFurniture layout={layout} />
      </Suspense>
    </FurnitureBoundary>
  );
}

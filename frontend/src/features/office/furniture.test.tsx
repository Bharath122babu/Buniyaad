// The furniture frees what it made on the GPU when it goes: the lit, tinted materials and the
// geometries it split out of multi-material models (the boxes too), never the cached models' own
// geometry, which the next visit reuses. The GLB loader is stood in for by small models in memory.
import { afterEach, describe, expect, it, vi } from "vitest";
import ReactThreeTestRenderer from "@react-three/test-renderer";
import type { ReactThreeTest } from "@react-three/test-renderer";
import * as THREE from "three";

import { catalog } from "./__fixtures__/fixtures";
import { Furniture } from "./scene/Furniture";
import { buildOfficeLayout } from "./state/layout";

/** Each model: one plain mesh, and one mesh with two materials (two groups) that the furniture splits. */
const models = vi.hoisted(() => ({ made: [] as { scene: unknown; shared: unknown[] }[] }));
vi.mock("@react-three/drei", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@react-three/drei")>();
  const T = await import("three");
  const model = () => {
    const scene = new T.Group();
    const plain = new T.Mesh(new T.BoxGeometry(0.5, 0.5, 0.5), new T.MeshBasicMaterial({ name: "wood" }));
    const split = new T.BoxGeometry(0.4, 0.4, 0.4);
    split.clearGroups();
    split.addGroup(0, 18, 0);
    split.addGroup(18, 18, 1);
    const two = new T.Mesh(split, [new T.MeshBasicMaterial({ name: "wood" }), new T.MeshBasicMaterial({ name: "metal" })]);
    scene.add(plain, two);
    models.made.push({ scene, shared: [plain.geometry, split] });
    return { scene };
  };
  return { ...actual, useGLTF: (files: string[]) => files.map(() => model()) };
});

const layout = buildOfficeLayout(catalog);
type Node = ReactThreeTest.ReactThreeTestInstance;
const meshes = (root: Node, prefix: string) =>
  root.findAll((n: Node) => (n.instance as THREE.Object3D | undefined)?.name?.startsWith(prefix) === true).map((n) => n.instance as THREE.InstancedMesh);

afterEach(() => {
  vi.restoreAllMocks();
  models.made.length = 0;
});

describe("the furniture's GPU memory", () => {
  it("the boxes free their geometry and materials when they unmount", async () => {
    const matDispose = vi.spyOn(THREE.Material.prototype, "dispose");
    const geoDispose = vi.spyOn(THREE.BufferGeometry.prototype, "dispose");
    const r = await ReactThreeTestRenderer.create(<Furniture layout={layout} models={false} />);
    const boxes = meshes(r.scene, "box-");
    expect(boxes.length).toBeGreaterThan(5);
    expect(matDispose).not.toHaveBeenCalled();
    await r.unmount();
    const freedMats = new Set(matDispose.mock.contexts);
    const freedGeos = new Set(geoDispose.mock.contexts);
    for (const b of boxes) {
      expect(freedMats.has(b.material as THREE.Material), b.name).toBe(true);
      expect(freedGeos.has(b.geometry), b.name).toBe(true);
    }
  });

  it("the models free the materials and split geometries made for them, not the cached models' geometry", async () => {
    const matDispose = vi.spyOn(THREE.Material.prototype, "dispose");
    const geoDispose = vi.spyOn(THREE.BufferGeometry.prototype, "dispose");
    const r = await ReactThreeTestRenderer.create(<Furniture layout={layout} models />);
    const parts = meshes(r.scene, "furniture-");
    // Three parts per kind in use: the plain mesh and the two halves of the split one.
    expect(parts.length).toBe(new Set(layout.furniture.map((f) => f.kind)).size * 3);
    const shared = new Set(models.made.flatMap((m) => m.shared));
    const split = parts.filter((p) => !shared.has(p.geometry));
    expect(split.length).toBe(parts.length * (2 / 3));
    await r.unmount();
    const freedMats = new Set(matDispose.mock.contexts);
    const freedGeos = new Set(geoDispose.mock.contexts);
    for (const p of parts) expect(freedMats.has(p.material as THREE.Material)).toBe(true);
    for (const p of split) expect(freedGeos.has(p.geometry)).toBe(true);
    for (const g of shared) expect(freedGeos.has(g as THREE.BufferGeometry)).toBe(false);
  });
});

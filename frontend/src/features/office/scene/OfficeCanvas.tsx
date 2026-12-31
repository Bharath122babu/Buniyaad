// The WebGL canvas. Quality comes in three tiers (scene/quality.ts): Auto starts at Medium and
// steps down (or back up) as drei's PerformanceMonitor sees the frame rate; a manual choice in the
// settings card sticks. Nothing is drawn while the tab is hidden, and a lost WebGL context is
// reported so the page can say so and offer to start again.
import { memo, useEffect, useRef, useState } from "react";
import { Canvas } from "@react-three/fiber";
import { PerformanceMonitor } from "@react-three/drei";

import { useOffice } from "../state/store";
import { Effects } from "./Effects";
import { OfficeScene, type OfficeSceneProps } from "./OfficeScene";
import { QUALITY, effectiveTier, stepTier } from "./quality";

/** Does this browser give a WebGL 2 context? (jsdom has no WebGL2RenderingContext at all.) */
export function supportsWebGL2(): boolean {
  if (typeof window === "undefined" || !("WebGL2RenderingContext" in window)) return false;
  try {
    const gl = document.createElement("canvas").getContext("webgl2");
    if (!gl) return false;
    gl.getExtension("WEBGL_lose_context")?.loseContext();
    return true;
  } catch {
    return false;
  }
}

function useDocumentVisible() {
  const [visible, setVisible] = useState(() => document.visibilityState !== "hidden");
  useEffect(() => {
    const on = () => setVisible(document.visibilityState !== "hidden");
    document.addEventListener("visibilitychange", on);
    return () => document.removeEventListener("visibilitychange", on);
  }, []);
  return visible;
}

/** Report a lost WebGL context on this canvas (and keep the browser from giving up on it); returns the way to stop. Exported for the tests. */
export function watchContextLoss(canvas: HTMLCanvasElement, onLost: () => void): () => void {
  const lost = (e: Event) => {
    e.preventDefault();
    onLost();
  };
  canvas.addEventListener("webglcontextlost", lost);
  return () => canvas.removeEventListener("webglcontextlost", lost);
}

type OfficeCanvasProps = Omit<OfficeSceneProps, "tier"> & { label: string; onLost: () => void };

/** Memoised: the screen re-renders on every HUD change, and the canvas only needs its own props to change. */
export const OfficeCanvas = memo(function OfficeCanvas({ label, onLost, ...scene }: OfficeCanvasProps) {
  const visible = useDocumentVisible();
  const setting = useOffice((s) => s.quality);
  const auto = useOffice((s) => s.autoTier);
  const tier = effectiveTier(setting, auto);
  const q = QUALITY[tier];
  const onLostRef = useRef(onLost);
  useEffect(() => {
    onLostRef.current = onLost;
  });
  const unwatch = useRef<(() => void) | null>(null);
  useEffect(
    () => () => {
      unwatch.current?.();
      unwatch.current = null;
    },
    [],
  );
  const step = (dir: 1 | -1) => {
    const s = useOffice.getState();
    if (s.quality === "auto") s.setAutoTier(stepTier(s.autoTier, dir));
  };
  return (
    <Canvas
      aria-label={label}
      dpr={q.dpr}
      frameloop={visible ? "always" : "never"}
      shadows={false}
      gl={{ antialias: true, powerPreference: "high-performance", alpha: false, stencil: false }}
      camera={{ fov: 70, near: 0.05, far: 160, position: [scene.layout.spawn.x, 1.6, scene.layout.spawn.z] }}
      onCreated={({ gl }) => {
        unwatch.current?.();
        unwatch.current = watchContextLoss(gl.domElement, () => onLostRef.current());
      }}
    >
      <PerformanceMonitor onDecline={() => step(-1)} onIncline={() => step(1)} flipflops={4} onFallback={() => useOffice.getState().quality === "auto" && useOffice.getState().setAutoTier("low")} />
      <OfficeScene {...scene} tier={tier} />
      <Effects tier={tier} />
    </Canvas>
  );
});

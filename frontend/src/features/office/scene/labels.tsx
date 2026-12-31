// Text in the 3D office (signs, name plates, speech bubbles, monitor screens), drawn on canvas
// textures with the browser's own fonts. drei's <Text> would fetch glyph data from a CDN when no
// font file is bundled; the office must work offline and show Hindi, so it draws with the system's
// fonts instead. Where a canvas has no 2D context (tests), the texture is simply left blank.
import { useEffect, useMemo, useRef } from "react";
import { Billboard } from "@react-three/drei";
import * as THREE from "three";

export const FONT = '"Noto Sans", "Noto Sans Devanagari", system-ui, sans-serif';

export interface LabelStyle {
  /** Canvas pixels per metre. */
  ppm?: number;
  font?: number;
  weight?: number;
  color?: string;
  background?: string | null;
  border?: string | null;
  padding?: number;
  maxWidth?: number;
  radius?: number;
}

export function makeCanvas(w: number, h: number): HTMLCanvasElement {
  const c = document.createElement("canvas");
  c.width = w;
  c.height = h;
  return c;
}

export function context2d(c: HTMLCanvasElement): CanvasRenderingContext2D | null {
  try {
    return c.getContext("2d");
  } catch {
    return null;
  }
}

/**
 * Split text into lines no wider than `max` pixels (at most `limit` lines; the last is cut with …).
 * A newline in the text starts a new line.
 */
export function wrap(ctx: CanvasRenderingContext2D, text: string, max: number, limit = 3): string[] {
  const lines: string[] = [];
  for (const para of text.split("\n")) {
    const words = para.split(/\s+/).filter(Boolean);
    let line = "";
    for (const w of words) {
      const next = line ? `${line} ${w}` : w;
      if (ctx.measureText(next).width <= max || !line) line = next;
      else {
        lines.push(line);
        line = w;
      }
    }
    if (line) lines.push(line);
  }
  if (lines.length > limit) {
    const kept = lines.slice(0, limit);
    kept[limit - 1] = `${kept[limit - 1]!.replace(/\s+\S*$/, "")}…`;
    return kept;
  }
  return lines;
}

function roundRect(ctx: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

/** A texture with the text drawn on it, and its size in metres. Disposed when it is replaced or unmounted. */
export function useLabelTexture(text: string, style: LabelStyle = {}) {
  const { ppm = 256, font = 40, weight = 600, color = "#111827", background = "#ffffff", border = null, padding = 18, maxWidth = 640, radius = 14 } = style;
  const label = useMemo(() => {
    const probe = context2d(makeCanvas(2, 2));
    let lines = text.split("\n");
    let w = Math.min(maxWidth, Math.max(64, Math.max(...lines.map((l) => l.length)) * font * 0.55)) + padding * 2;
    if (probe) {
      probe.font = `${weight} ${font}px ${FONT}`;
      lines = wrap(probe, text, maxWidth, Math.max(3, lines.length));
      w = Math.ceil(Math.max(...lines.map((l) => probe.measureText(l).width))) + padding * 2;
    }
    const h = Math.ceil(lines.length * font * 1.25 + padding * 2);
    const canvas = makeCanvas(Math.max(8, w), Math.max(8, h));
    const ctx = context2d(canvas);
    if (ctx) {
      if (background) {
        ctx.fillStyle = background;
        roundRect(ctx, 1, 1, canvas.width - 2, canvas.height - 2, radius);
        ctx.fill();
        if (border) {
          ctx.lineWidth = 4;
          ctx.strokeStyle = border;
          ctx.stroke();
        }
      }
      ctx.font = `${weight} ${font}px ${FONT}`;
      ctx.fillStyle = color;
      ctx.textBaseline = "middle";
      ctx.textAlign = "center";
      lines.forEach((l, i) => ctx.fillText(l, canvas.width / 2, padding + font * 1.25 * (i + 0.5)));
    }
    const texture = new THREE.CanvasTexture(canvas);
    texture.colorSpace = THREE.SRGBColorSpace;
    texture.anisotropy = 4;
    return { texture, width: canvas.width / ppm, height: canvas.height / ppm };
  }, [text, ppm, font, weight, color, background, border, padding, maxWidth, radius]);
  useEffect(() => () => label.texture.dispose(), [label]);
  return label;
}

/**
 * A canvas texture of a fixed size, drawn by `draw` whenever `key` changes (not every frame).
 * `draw` returns false when it could not draw (no 2D context, as in tests).
 */
export function useCanvasTexture(width: number, height: number, draw: (ctx: CanvasRenderingContext2D, w: number, h: number) => void, key: string) {
  const texture = useMemo(() => {
    const t = new THREE.CanvasTexture(makeCanvas(width, height));
    t.colorSpace = THREE.SRGBColorSpace;
    t.anisotropy = 4;
    return t;
  }, [width, height]);
  useEffect(() => () => texture.dispose(), [texture]);
  const drawRef = useRef(draw);
  useEffect(() => {
    drawRef.current = draw;
  });
  useEffect(() => {
    const canvas = texture.image as HTMLCanvasElement;
    const ctx = context2d(canvas);
    if (!ctx) return;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    drawRef.current(ctx, canvas.width, canvas.height);
    texture.needsUpdate = true;
  }, [texture, key]);
  return texture;
}

/** A rounded rectangle path on a canvas. */
export function roundedRect(ctx: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number) {
  roundRect(ctx, x, y, w, h, Math.min(r, w / 2, h / 2));
}

export function Label({ text, position, rotationY = 0, style, name }: { text: string; position: [number, number, number]; rotationY?: number; style?: LabelStyle; name?: string }) {
  const { texture, width, height } = useLabelTexture(text, style);
  return (
    <mesh name={name} position={position} rotation={[0, rotationY, 0]} userData={{ text }}>
      <planeGeometry args={[width, height]} />
      <meshBasicMaterial map={texture} transparent toneMapped={false} />
    </mesh>
  );
}

/** A label that always faces the camera (name plates, bubbles). */
export function FacingLabel({ text, position, style, name }: { text: string; position: [number, number, number]; style?: LabelStyle; name?: string }) {
  const { texture, width, height } = useLabelTexture(text, style);
  return (
    <Billboard position={position}>
      <mesh name={name} userData={{ text }} renderOrder={2}>
        <planeGeometry args={[width, height]} />
        <meshBasicMaterial map={texture} transparent depthWrite={false} toneMapped={false} />
      </mesh>
    </Billboard>
  );
}

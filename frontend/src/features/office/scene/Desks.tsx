// What sits on each desk: a monitor turned to the agent's chair, a keyboard, a red marker while a
// failure from that agent is unread, and a red "!" on the screen while its failing call is escalated. The monitor's screen is a small canvas: the agent's name, what
// it is doing and its last tool. While an agent uses the desktop and she is an operator, the screen
// shows the desktop's real screenshot instead. The founder's desk has the inbox tray and its papers.
import { memo, useEffect, useMemo, useRef, useState } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";

import type { Desk, OfficeLayout } from "../state/layout";
import type { AgentActivity } from "../state/reducer";
import { useActivityText } from "../text";
import { FONT, Label, context2d, makeCanvas, wrap } from "./labels";

/** Heights of the desk and table models' tops (see Furniture.tsx scales). */
const TOP: Record<Desk["surface"], number> = { desk: 0.77, table: 0.75 };
const SCREEN_W = 0.58;
const SCREEN_H = 0.34;
const STATE_COLOR: Record<AgentActivity["kind"], string> = {
  idle: "#1f2937",
  lounge: "#1f2937",
  working: "#14532d",
  tool: "#1e3a8a",
  waiting: "#92400e",
  handoff: "#374151",
  delivering: "#374151",
  planning: "#4c1d95",
  receiving: "#374151",
  paused: "#334155",
  visiting: "#374151",
};

export interface ScreenText {
  name: string;
  state: string;
  detail: string;
  kind: AgentActivity["kind"];
}

/** Draw a monitor's screen (256 × 150 px). Exported for the tests. */
export function drawScreen(canvas: HTMLCanvasElement, s: ScreenText): boolean {
  const ctx = context2d(canvas);
  if (!ctx) return false;
  const { width: w, height: h } = canvas;
  ctx.fillStyle = STATE_COLOR[s.kind];
  ctx.fillRect(0, 0, w, h);
  ctx.fillStyle = "rgba(255,255,255,0.08)";
  ctx.fillRect(0, 0, w, 34);
  ctx.textBaseline = "middle";
  ctx.fillStyle = "#f9fafb";
  ctx.font = `700 22px ${FONT}`;
  ctx.fillText(s.name, 12, 18, w - 24);
  ctx.font = `600 20px ${FONT}`;
  ctx.fillStyle = s.kind === "waiting" ? "#fde68a" : "#d1fae5";
  ctx.fillText(s.state, 12, 58, w - 24);
  ctx.font = `400 17px ${FONT}`;
  ctx.fillStyle = "#e5e7eb";
  wrap(ctx, s.detail, w - 24, 3).forEach((line, i) => ctx.fillText(line, 12, 92 + i * 22, w - 24));
  return true;
}

function useScreenTexture(text: ScreenText) {
  const texture = useMemo(() => {
    const t = new THREE.CanvasTexture(makeCanvas(256, 150));
    t.colorSpace = THREE.SRGBColorSpace;
    return t;
  }, []);
  useEffect(() => () => texture.dispose(), [texture]);
  useEffect(() => {
    if (drawScreen(texture.image as HTMLCanvasElement, text)) texture.needsUpdate = true;
  }, [texture, text.name, text.state, text.detail, text.kind]); // eslint-disable-line react-hooks/exhaustive-deps
  return texture;
}

/** The desktop's screenshot (an object URL) as a texture; null until it has loaded. */
function useImageTexture(url: string | null) {
  const [tex, setTex] = useState<THREE.Texture | null>(null);
  useEffect(() => {
    if (!url) {
      setTex(null);
      return;
    }
    let live = true;
    new THREE.TextureLoader().load(url, (t) => {
      if (!live) {
        t.dispose();
        return;
      }
      t.colorSpace = THREE.SRGBColorSpace;
      setTex(t);
    });
    return () => {
      live = false;
    };
  }, [url]);
  // A texture is disposed when the next one replaces it, and on unmount.
  useEffect(() => () => tex?.dispose(), [tex]);
  return tex;
}

/** Kinds whose screen flickers and glows (the agent is at it, typing or planning). */
const GLOWING = new Set<AgentActivity["kind"]>(["working", "tool"]);

type Screens = { agent: string; material: THREE.MeshBasicMaterial }[];

const DeskProps = memo(function DeskProps({ desk, activity, shotUrl, screens }: { desk: Desk; activity: AgentActivity; shotUrl: string | null; screens: Screens }) {
  const { state, t } = useActivityText();
  const d = { x: Math.sin(desk.facing), z: Math.cos(desk.facing) };
  const detail = activity.kind === "tool" && activity.tool ? activity.tool : activity.lastTool ? t("office.screen.last", { tool: activity.lastTool }) : t("office.screen.none");
  const screen = useScreenTexture({ name: desk.agent, state: state(activity.kind), detail, kind: activity.kind });
  const shot = useImageTexture(shotUrl);
  const top = TOP[desk.surface];
  const mx = desk.center.x + d.x * 0.18;
  const mz = desk.center.z + d.z * 0.18;
  return (
    <group name={`desk-${desk.agent}`}>
      <group position={[mx, top, mz]} rotation={[0, desk.facing + Math.PI, 0]}>
        <mesh position={[0, 0.01, 0]}>
          <boxGeometry args={[0.22, 0.02, 0.16]} />
          <meshStandardMaterial color="#1f2937" roughness={0.5} metalness={0.3} />
        </mesh>
        <mesh position={[0, 0.13, -0.02]}>
          <boxGeometry args={[0.05, 0.24, 0.04]} />
          <meshStandardMaterial color="#1f2937" roughness={0.5} metalness={0.3} />
        </mesh>
        <mesh position={[0, 0.25 + SCREEN_H / 2, 0]}>
          <boxGeometry args={[SCREEN_W + 0.05, SCREEN_H + 0.05, 0.035]} />
          <meshStandardMaterial color="#111827" roughness={0.4} metalness={0.2} />
        </mesh>
        <mesh name={`screen-${desk.agent}`} position={[0, 0.25 + SCREEN_H / 2, 0.019]} userData={{ agent: desk.agent, shot: shot !== null }}>
          <planeGeometry args={[SCREEN_W, SCREEN_H]} />
          <meshBasicMaterial
            ref={(m) => {
              const i = screens.findIndex((x) => x.agent === desk.agent);
              if (i >= 0) screens.splice(i, 1);
              if (m) screens.push({ agent: desk.agent, material: m });
            }}
            map={shot ?? screen}
            toneMapped={false}
          />
        </mesh>
        {activity.monitorAlert && (
          <Label name={`monitor-alert-${desk.agent}`} text="!" position={[0.2, 0.25 + SCREEN_H / 2, 0.03]} rotationY={0} style={{ font: 64, weight: 800, ppm: 500, background: "#dc2626", color: "#ffffff", padding: 10, radius: 30 }} />
        )}
        {activity.alert && (
          <mesh name={`marker-${desk.agent}`} position={[0, 0.25 + SCREEN_H + 0.18, 0]}>
            <sphereGeometry args={[0.07, 16, 12]} />
            <meshStandardMaterial color="#dc2626" emissive="#dc2626" emissiveIntensity={1.6} />
          </mesh>
        )}
      </group>
      <mesh position={[desk.center.x - d.x * 0.2, top + 0.012, desk.center.z - d.z * 0.2]} rotation={[0, desk.facing, 0]}>
        <boxGeometry args={[0.46, 0.022, 0.15]} />
        <meshStandardMaterial color="#374151" roughness={0.6} />
      </mesh>
    </group>
  );
});

/** Monitors, keyboards and markers of every agent desk. `shot` is the desktop screenshot for one agent. */
export function Desks({ layout, agents, shot }: { layout: OfficeLayout; agents: Record<string, AgentActivity>; shot: { agent: string; url: string } | null }) {
  // Every screen's material, so one frame callback makes the working ones flicker and glow.
  const screens = useMemo<Screens>(() => [], []);
  const kinds = useRef(agents);
  useEffect(() => {
    kinds.current = agents;
  }, [agents]);
  const time = useRef(0);
  useFrame((_, delta) => {
    time.current += delta;
    const t = time.current;
    for (let i = 0; i < screens.length; i++) {
      const { agent, material } = screens[i]!;
      const k = kinds.current[agent]?.kind;
      // Brighter than white is what the bloom picks up; the flicker is a slow wave and a fast one.
      const v = k && GLOWING.has(k) ? 1.22 + Math.sin(t * 9.1 + i) * 0.05 + Math.sin(t * 23.7 + i * 1.7) * 0.04 : 1;
      material.color.setScalar(v);
    }
  });
  return (
    <group name="desks">
      {layout.desks.map((desk) => {
        const a = agents[desk.agent];
        return a ? <DeskProps key={desk.id} desk={desk} activity={a} shotUrl={shot?.agent === desk.agent ? shot.url : null} screens={screens} /> : null;
      })}
    </group>
  );
}

/** The most sheets drawn in the tray; more documents than this still count on its label. */
export const MAX_SHEETS = 24;

/**
 * The founder's inbox tray, with one sheet per unread document in it. Documents still arcing into it
 * (`landing`) join the stack when they land.
 */
export function InboxTray({ layout, delivered, unread, landing = 0 }: { layout: OfficeLayout; delivered: number; unread: number; landing?: number }) {
  const { t } = useActivityText();
  const { x, y, z } = layout.founder.tray;
  const sheets = Math.min(Math.max(0, unread - landing), MAX_SHEETS);
  return (
    <group name="inbox" position={[x, y, z]} userData={{ delivered, unread }}>
      <mesh position={[0, 0.006, 0]}>
        <boxGeometry args={[0.38, 0.012, 0.3]} />
        <meshStandardMaterial color="#334155" roughness={0.6} />
      </mesh>
      {[-0.19, 0.19].map((sx) => (
        <mesh key={sx} position={[sx, 0.03, 0]}>
          <boxGeometry args={[0.012, 0.05, 0.3]} />
          <meshStandardMaterial color="#334155" roughness={0.6} />
        </mesh>
      ))}
      {sheets > 0 && (
        <mesh name="inbox-stack" position={[0, 0.012 + (sheets * 0.006) / 2, 0]} userData={{ sheets }}>
          <boxGeometry args={[0.3, sheets * 0.006, 0.22]} />
          <meshStandardMaterial color={unread > 0 ? "#fefce8" : "#f8fafc"} roughness={0.9} />
        </mesh>
      )}
      <Label name="inbox-label" text={t("office.signs.inbox", { count: unread })} position={[0, 0.42, -0.1]} rotationY={0} style={{ font: 30, ppm: 600, background: unread > 0 ? "#fde68a" : "#e5e7eb" }} />
    </group>
  );
}

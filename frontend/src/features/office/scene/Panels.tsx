// Two screens of light: the route panel over the Orchestrator's desk (the current run's route, L0 to
// L4 in order, each row lit as the router decides it, with the team, agent and tier it chose and the
// cascade step) and the mission board in her office (the active and recent runs, with the approvals
// waiting in each).
// Both are canvases drawn again only when what they show changes; rows lit since the last look
// glow brighter for a moment.
import { memo, useEffect, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";

import type { MissionRow } from "../state/mission";
import type { Panel } from "../state/layout";
import type { RouteView } from "../state/route";
import { useActivityText } from "../text";
import { FONT, roundedRect, useCanvasTexture, wrap } from "./labels";
import { podColor } from "./palette";

export const ROUTE_PX: [number, number] = [1024, 448];
export const MISSION_PX: [number, number] = [1280, 720];
/** Seconds a newly lit route row glows. */
export const ROW_FLASH_S = 0.8;

export interface RouteWords {
  title: string;
  none: string;
  waiting: string;
  level: (l: string) => string;
  pod: (p: string) => string;
  agent: (a: string) => string;
  tier: (tier: string, step: number) => string;
}

export function drawRoute(ctx: CanvasRenderingContext2D, w: number, h: number, view: RouteView | null, words: RouteWords) {
  ctx.fillStyle = "rgba(8,47,73,0.55)";
  roundedRect(ctx, 2, 2, w - 4, h - 4, 26);
  ctx.fill();
  ctx.strokeStyle = "rgba(56,189,248,0.9)";
  ctx.lineWidth = 4;
  ctx.stroke();
  ctx.textBaseline = "middle";
  ctx.fillStyle = "#e0f2fe";
  ctx.font = `700 34px ${FONT}`;
  ctx.fillText(words.title, 28, 38, 220);
  if (!view) {
    ctx.font = `500 30px ${FONT}`;
    ctx.fillStyle = "#bae6fd";
    ctx.fillText(words.none, 28, h / 2, w - 56);
    return;
  }
  ctx.font = `500 24px ${FONT}`;
  ctx.fillStyle = "#bae6fd";
  ctx.fillText(wrap(ctx, view.text, w - 300, 1)[0] ?? "", 240, 38, w - 270);
  const top = 72;
  const rowH = (h - top - 70) / view.rows.length;
  view.rows.forEach((r, i) => {
    const y = top + i * rowH + rowH / 2;
    const lit = r.decision !== null;
    ctx.fillStyle = lit ? "rgba(56,189,248,0.35)" : "rgba(30,41,59,0.45)";
    roundedRect(ctx, 24, y - rowH / 2 + 4, w - 48, rowH - 8, 12);
    ctx.fill();
    ctx.fillStyle = lit ? "#f0f9ff" : "#64748b";
    ctx.font = `800 26px ${FONT}`;
    ctx.fillText(r.level, 40, y, 60);
    ctx.font = `600 24px ${FONT}`;
    ctx.fillText(words.level(r.level), 110, y, 190);
    ctx.font = `700 26px ${FONT}`;
    ctx.fillText(lit ? `${r.decision}${r.count > 1 ? ` (×${r.count})` : ""}` : view.live ? words.waiting : "—", 320, y, w - 360);
  });
  const by = h - 36;
  ctx.font = `700 26px ${FONT}`;
  if (view.pod) {
    ctx.fillStyle = podColor(view.pod);
    roundedRect(ctx, 24, by - 22, 360, 44, 22);
    ctx.fill();
    ctx.fillStyle = "#ffffff";
    ctx.fillText(words.pod(view.pod), 44, by, 320);
  }
  if (view.agent) {
    ctx.fillStyle = "#0ea5e9";
    roundedRect(ctx, 400, by - 22, w - 424, 44, 22);
    ctx.fill();
    ctx.fillStyle = "#ffffff";
    ctx.fillText(view.tier ? `${words.agent(view.agent)} · ${words.tier(view.tier, view.cascade ?? 0)}` : words.agent(view.agent), 420, by, w - 460);
  }
}

/** The route panel over the Orchestrator's desk. */
export const RoutePanel = memo(function RoutePanel({ panel, view }: { panel: Panel; view: RouteView | null }) {
  const { t } = useActivityText();
  const key = view ? `${view.runId}|${view.live}|${view.pod}|${view.agent}|${view.tier}|${view.cascade}|${view.rows.map((r) => `${r.decision}:${r.count}`).join(",")}` : "none";
  const texture = useCanvasTexture(
    ROUTE_PX[0],
    ROUTE_PX[1],
    (ctx, w, h) =>
      drawRoute(ctx, w, h, view, {
        title: t("office.route.title"),
        none: t("office.route.none"),
        waiting: t("office.route.waiting"),
        level: (l) => t(`office.route.levels.${l}`),
        pod: (pod) => t("office.route.pod", { pod: t(`office.teams.${pod}`, { defaultValue: pod }) }),
        agent: (agent) => t("office.route.agent", { agent }),
        tier: (tier, step) => t("office.route.tier", { tier, step }),
      }),
    `${key}|${t("office.route.title")}`,
  );
  // Each row lit since the last look glows for a moment: one strip per level over the panel.
  const strips = useRef<(THREE.Mesh | null)[]>([]);
  const flash = useRef<number[]>([0, 0, 0, 0, 0]);
  const before = useRef<{ run: string | null; lit: boolean[] }>({ run: null, lit: [false, false, false, false, false] });
  useEffect(() => {
    const lit = (view?.rows ?? []).map((r) => r.decision !== null);
    const sameRun = before.current.run === (view?.runId ?? null);
    lit.forEach((on, i) => {
      if (on && (!sameRun || !before.current.lit[i]) && view?.live) flash.current[i] = ROW_FLASH_S;
    });
    before.current = { run: view?.runId ?? null, lit };
  }, [view]);
  useFrame((_, delta) => {
    for (let i = 0; i < 5; i++) {
      flash.current[i] = Math.max(0, flash.current[i]! - delta);
      const m = strips.current[i];
      if (!m) continue;
      m.visible = flash.current[i]! > 0;
      (m.material as THREE.MeshBasicMaterial).opacity = (flash.current[i]! / ROW_FLASH_S) * 0.6;
    }
  });
  const rowH = ((ROUTE_PX[1] - 72 - 70) / 5 / ROUTE_PX[1]) * panel.height;
  const topY = panel.height / 2 - (72 / ROUTE_PX[1]) * panel.height;
  return (
    <group name="route-panel" position={[panel.x, panel.y, panel.z]} rotation={[0, panel.yaw, 0]} userData={{ runId: view?.runId ?? null, lit: view?.lit ?? 0, pod: view?.pod ?? null, agent: view?.agent ?? null, levels: view?.rows.map((r) => r.decision) ?? [] }}>
      <mesh name="route-face">
        <planeGeometry args={[panel.width, panel.height]} />
        <meshBasicMaterial map={texture} transparent opacity={0.92} side={THREE.DoubleSide} depthWrite={false} toneMapped={false} />
      </mesh>
      {[0, 1, 2, 3, 4].map((i) => (
        <mesh
          key={i}
          ref={(m) => {
            strips.current[i] = m;
          }}
          name={`route-flash-${i}`}
          position={[0, topY - (i + 0.5) * rowH, 0.01]}
          visible={false}
        >
          <planeGeometry args={[panel.width * 0.94, rowH * 0.86]} />
          <meshBasicMaterial color="#7dd3fc" transparent opacity={0} depthWrite={false} toneMapped={false} />
        </mesh>
      ))}
      {/* The projector the hologram comes from, on the desk. */}
      <mesh position={[0, -panel.height / 2 - 0.12, -0.05]}>
        <cylinderGeometry args={[0.08, 0.12, 0.06, 20]} />
        <meshStandardMaterial color="#0f172a" emissive="#0ea5e9" emissiveIntensity={1.2} toneMapped={false} />
      </mesh>
    </group>
  );
});

export interface MissionWords {
  title: string;
  none: string;
  active: string;
  recent: string;
  status: (s: string) => string;
  waiting: (n: number) => string;
}

const STATUS_TONE: Record<string, string> = { working: "#22c55e", input_required: "#f59e0b", completed: "#38bdf8", failed: "#ef4444", canceled: "#94a3b8" };

export function drawMission(ctx: CanvasRenderingContext2D, w: number, h: number, rows: readonly MissionRow[], focus: string | null, words: MissionWords) {
  ctx.fillStyle = "#020617";
  ctx.fillRect(0, 0, w, h);
  ctx.fillStyle = "#0f172a";
  ctx.fillRect(0, 0, w, 84);
  ctx.textBaseline = "middle";
  ctx.fillStyle = "#f8fafc";
  ctx.font = `800 44px ${FONT}`;
  ctx.fillText(words.title, 36, 44, w - 72);
  if (rows.length === 0) {
    ctx.fillStyle = "#94a3b8";
    ctx.font = `500 34px ${FONT}`;
    ctx.fillText(words.none, 36, h / 2, w - 72);
    return;
  }
  const rowH = Math.min(88, (h - 110) / rows.length);
  rows.forEach((r, i) => {
    const y = 100 + i * rowH + rowH / 2;
    if (r.runId === focus) {
      ctx.fillStyle = "rgba(251,191,36,0.25)";
      ctx.fillRect(16, y - rowH / 2 + 3, w - 32, rowH - 6);
    }
    ctx.fillStyle = STATUS_TONE[r.status] ?? "#94a3b8";
    ctx.beginPath();
    ctx.arc(46, y, 12, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = "#e2e8f0";
    ctx.font = `600 30px ${FONT}`;
    ctx.fillText(wrap(ctx, r.text, w - 640, 1)[0] ?? "", 76, y, w - 640);
    ctx.font = `600 24px ${FONT}`;
    ctx.fillStyle = STATUS_TONE[r.status] ?? "#94a3b8";
    ctx.fillText(words.status(r.status), w - 540, y, 200);
    if (r.pod) {
      ctx.fillStyle = podColor(r.pod);
      roundedRect(ctx, w - 330, y - 18, 140, 36, 18);
      ctx.fill();
      ctx.fillStyle = "#ffffff";
      ctx.fillText(r.pod, w - 315, y, 115);
    }
    if (r.waiting > 0) {
      ctx.fillStyle = "#f59e0b";
      roundedRect(ctx, w - 175, y - 18, 155, 36, 18);
      ctx.fill();
      ctx.fillStyle = "#111827";
      ctx.fillText(words.waiting(r.waiting), w - 165, y, 140);
    }
  });
}

/** The mission board: a big screen on a stand. */
export const MissionBoard = memo(function MissionBoard({ panel, rows, focus }: { panel: Panel; rows: readonly MissionRow[]; focus: string | null }) {
  const { t } = useActivityText();
  const key = `${focus}|${rows.map((r) => `${r.runId}:${r.status}:${r.waiting}:${r.pod}:${r.text}`).join("|")}|${t("office.mission.title")}`;
  const texture = useCanvasTexture(
    MISSION_PX[0],
    MISSION_PX[1],
    (ctx, w, h) =>
      drawMission(ctx, w, h, rows, focus, {
        title: t("office.mission.title"),
        none: t("office.mission.none"),
        active: t("office.mission.active"),
        recent: t("office.mission.recent"),
        status: (s) => t(`workbench.status.${s}`, { defaultValue: s }),
        waiting: (count) => t("office.mission.waiting", { count }),
      }),
    key,
  );
  return (
    <group name="mission-board" position={[panel.x, panel.y, panel.z]} rotation={[0, panel.yaw, 0]} userData={{ rows: rows.map((r) => r.runId), waiting: rows.reduce((n, r) => n + r.waiting, 0), focus }}>
      <mesh position={[0, 0, -0.04]}>
        <boxGeometry args={[panel.width + 0.12, panel.height + 0.12, 0.06]} />
        <meshStandardMaterial color="#0f172a" roughness={0.35} metalness={0.6} />
      </mesh>
      <mesh name="mission-face">
        <planeGeometry args={[panel.width, panel.height]} />
        <meshBasicMaterial map={texture} toneMapped={false} />
      </mesh>
      <mesh position={[0, -panel.y / 2 - panel.height / 4 + 0.02, -0.06]}>
        <boxGeometry args={[0.12, panel.y - panel.height / 2, 0.12]} />
        <meshStandardMaterial color="#334155" roughness={0.4} metalness={0.6} />
      </mesh>
      <mesh position={[0, -panel.y + 0.03, -0.06]}>
        <boxGeometry args={[1.2, 0.06, 0.4]} />
        <meshStandardMaterial color="#334155" roughness={0.4} metalness={0.6} />
      </mesh>
    </group>
  );
});

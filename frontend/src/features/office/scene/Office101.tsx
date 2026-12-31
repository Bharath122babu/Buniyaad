// The v1.01 parts of the floor (docs/V1_01_PLAN.md sections 6, 7 and 12), all drawn from derived state:
//   - a goal board over every desk (its goal, current step and drift colour, a canvas texture), which flashes
//     when a drift check fails;
//   - the goal wall behind her desk (every agent with a goal now);
//   - the phone dock on her desk, lit while the Personal Assistant's message to her phone is fresh;
//   - a red "not allowed" sign over an agent whose message the comms graph refused;
//   - the deploy rack in the deploy bay (red, then green, on a rollback), and the device racks' restart light
//     (amber, then green, when a lost device restarts);
//   - a "waiting for network" sign in a room whose agent waits out a provider outage.
// Each one-shot light plays once and is reported (`onPlayed`), like the packets and gestures.
import { memo, useEffect, useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";

import type { Flash } from "../state/flow";
import type { Desk, OfficeLayout, Panel } from "../state/layout";
import type { AgentActivity } from "../state/reducer";
import { useActivityText } from "../text";
import type { SceneBus } from "./bus";
import { FONT, FacingLabel, Label, roundedRect, useCanvasTexture, wrap } from "./labels";

export const DRIFT_COLORS = { ok: "#16a34a", warn: "#d97706", off: "#dc2626" } as const;
/** Seconds each one-shot light shows. */
export const FLASH_S: Record<Flash["kind"], number> = { refusal: 2.2, phone: 4, restart: 2.4, rollback: 2.4, drift: 1.6 };
const BOARD_PX: [number, number] = [320, 150];
const GOAL_Y = 2.2;

/** The flash of one kind now playing, and how far into it (0 to 1); each one plays once, then is reported. */
function useFlashes(flashes: readonly Flash[], kinds: readonly Flash["kind"][], onPlayed: (id: string) => void) {
  const mine = useMemo(() => flashes.filter((f) => kinds.includes(f.kind)), [flashes, kinds]);
  const playing = useRef<Map<string, { flash: Flash; t: number }>>(new Map());
  const done = useRef(new Set<string>());
  const report = useRef(onPlayed);
  useEffect(() => {
    report.current = onPlayed;
  });
  useEffect(() => {
    for (const f of mine) if (!done.current.has(f.id) && !playing.current.has(f.id)) playing.current.set(f.id, { flash: f, t: 0 });
  }, [mine]);
  /** Step every flash; returns nothing (read `playing`). */
  const step = (dt: number) => {
    for (const [id, p] of playing.current) {
      p.t += dt / FLASH_S[p.flash.kind];
      if (p.t >= 1) {
        playing.current.delete(id);
        done.current.add(id);
        report.current(id);
      }
    }
  };
  return { playing, step };
}

function drawGoal(ctx: CanvasRenderingContext2D, w: number, h: number, a: AgentActivity, words: { none: string; step: string }) {
  const g = a.goal;
  ctx.fillStyle = "#0f172a";
  roundedRect(ctx, 0, 0, w, h, 14);
  ctx.fill();
  ctx.fillStyle = g ? DRIFT_COLORS[g.drift] : "#475569";
  ctx.fillRect(0, 0, 12, h);
  ctx.fillStyle = "#f8fafc";
  ctx.font = `700 22px ${FONT}`;
  ctx.textBaseline = "top";
  ctx.fillText(a.agent, 24, 10, w - 36);
  ctx.font = `500 19px ${FONT}`;
  const lines = wrap(ctx, g?.text ?? words.none, w - 36, 3);
  lines.forEach((l, i) => ctx.fillText(l, 24, 42 + i * 24, w - 36));
  if (g?.step) {
    ctx.fillStyle = "#94a3b8";
    ctx.font = `500 17px ${FONT}`;
    ctx.fillText(`${words.step}: ${g.step}`, 24, h - 28, w - 36);
  }
}

/** One desk's goal board, over the desk, facing the seat side. */
const GoalBoard = memo(function GoalBoard({ desk, activity, flashing }: { desk: Desk; activity: AgentActivity; flashing: { current: boolean } }) {
  const { t } = useActivityText();
  const g = activity.goal;
  const key = `${activity.agent}|${g?.text ?? ""}|${g?.step ?? ""}|${g?.drift ?? ""}|${t("office.goal.none")}`;
  const texture = useCanvasTexture(BOARD_PX[0], BOARD_PX[1], (ctx, w, h) => drawGoal(ctx, w, h, activity, { none: t("office.goal.none"), step: t("office.goal.step") }), key);
  const frame = useRef<THREE.MeshBasicMaterial>(null);
  const time = useRef(0);
  useFrame((_, dt) => {
    time.current += dt;
    if (frame.current) frame.current.color.set(flashing.current && Math.sin(time.current * 20) > 0 ? "#ef4444" : "#334155");
  });
  const yaw = desk.facing + Math.PI;
  return (
    <group name={`goal-${desk.agent}`} position={[desk.center.x, GOAL_Y, desk.center.z]} rotation={[0, yaw, 0]} userData={{ goal: g?.text ?? null, step: g?.step ?? null, drift: g?.drift ?? null }}>
      <mesh position={[0, 0, -0.01]}>
        <planeGeometry args={[0.98, 0.48]} />
        <meshBasicMaterial ref={frame} color="#334155" />
      </mesh>
      <mesh name={`goal-face-${desk.agent}`}>
        <planeGeometry args={[0.92, 0.43]} />
        <meshBasicMaterial map={texture} toneMapped={false} />
      </mesh>
    </group>
  );
});

/** A goal board over every agent's desk; a board flashes red while a drift check of its agent plays. */
export function GoalBoards({ layout, agents, flashes, onPlayed }: { layout: OfficeLayout; agents: Record<string, AgentActivity>; flashes: readonly Flash[]; onPlayed: (id: string) => void }) {
  const { playing, step } = useFlashes(flashes, DRIFT, onPlayed);
  const flags = useMemo(() => new Map(layout.desks.map((d) => [d.agent, { current: false }])), [layout]);
  useFrame((_, dt) => {
    step(dt);
    for (const f of flags.values()) f.current = false;
    for (const p of playing.current.values()) if (p.flash.agent) {
      const f = flags.get(p.flash.agent);
      if (f) f.current = true;
    }
  });
  return (
    <group name="goal-boards">
      {layout.desks.map((d) => {
        const a = agents[d.agent];
        return a ? <GoalBoard key={d.id} desk={d} activity={a} flashing={flags.get(d.agent)!} /> : null;
      })}
    </group>
  );
}
const DRIFT: Flash["kind"][] = ["drift"];

function drawWall(ctx: CanvasRenderingContext2D, w: number, h: number, rows: AgentActivity[], words: { title: string; none: string }) {
  ctx.fillStyle = "#f8fafc";
  ctx.fillRect(0, 0, w, h);
  ctx.fillStyle = "#0f172a";
  ctx.font = `700 34px ${FONT}`;
  ctx.textBaseline = "top";
  ctx.fillText(words.title, 24, 18, w - 48);
  if (rows.length === 0) {
    ctx.font = `500 26px ${FONT}`;
    ctx.fillStyle = "#475569";
    ctx.fillText(words.none, 24, 76, w - 48);
    return;
  }
  ctx.font = `500 22px ${FONT}`;
  rows.slice(0, 12).forEach((a, i) => {
    const y = 70 + i * 34;
    ctx.fillStyle = DRIFT_COLORS[a.goal!.drift];
    ctx.fillRect(24, y + 4, 14, 20);
    ctx.fillStyle = "#0f172a";
    ctx.fillText(`${a.agent}: ${a.goal!.text}`, 48, y, w - 72);
  });
}

/** The goal wall behind her desk: every agent with a goal now, in desk order, coloured by drift. */
export const GoalWall = memo(function GoalWall({ panel, agents, order }: { panel: Panel; agents: Record<string, AgentActivity>; order: readonly string[] }) {
  const { t } = useActivityText();
  const rows = order.map((n) => agents[n]).filter((a): a is AgentActivity => a !== undefined && a.goal !== null);
  const key = rows.map((a) => `${a.agent}:${a.goal!.drift}:${a.goal!.text}`).join("|") + t("office.goal.wall");
  const texture = useCanvasTexture(900, 480, (ctx, w, h) => drawWall(ctx, w, h, rows, { title: t("office.goal.wall"), none: t("office.goal.wallNone") }), key);
  return (
    <group name="goal-wall" position={[panel.x, panel.y, panel.z]} rotation={[0, panel.yaw, 0]} userData={{ rows: rows.map((a) => a.agent) }}>
      <mesh>
        <planeGeometry args={[panel.width, panel.height]} />
        <meshBasicMaterial map={texture} toneMapped={false} />
      </mesh>
    </group>
  );
});

/** The phone dock on her desk: lit while a phone message plays. */
export function PhoneDock({ layout, flashes, onPlayed }: { layout: OfficeLayout; flashes: readonly Flash[]; onPlayed: (id: string) => void }) {
  const { playing, step } = useFlashes(flashes, PHONE, onPlayed);
  const screen = useRef<THREE.MeshStandardMaterial>(null);
  const group = useRef<THREE.Group>(null);
  const time = useRef(0);
  useFrame((_, dt) => {
    step(dt);
    time.current += dt;
    const lit = playing.current.size > 0;
    if (screen.current) {
      screen.current.emissiveIntensity = lit ? 1.6 + Math.sin(time.current * 8) * 0.4 : 0.05;
    }
    if (group.current) group.current.userData.lit = lit;
  });
  const { x, y, z } = layout.founder.phone;
  return (
    <group ref={group} name="phone-dock" position={[x, y, z]} userData={{ lit: false }}>
      <mesh position={[0, 0.015, 0]}>
        <boxGeometry args={[0.16, 0.03, 0.12]} />
        <meshStandardMaterial color="#1f2937" roughness={0.5} />
      </mesh>
      <mesh position={[0, 0.09, -0.02]} rotation={[-0.35, 0, 0]}>
        <boxGeometry args={[0.08, 0.15, 0.01]} />
        <meshStandardMaterial ref={screen} color="#0f172a" emissive="#22c55e" emissiveIntensity={0.05} toneMapped={false} />
      </mesh>
    </group>
  );
}
const PHONE: Flash["kind"][] = ["phone"];

/** A red "not allowed" sign over the agent whose message was refused, while it plays. */
export function RefusalSigns({ bus, flashes, onPlayed }: { bus: SceneBus; flashes: readonly Flash[]; onPlayed: (id: string) => void }) {
  const { t } = useActivityText();
  const { playing, step } = useFlashes(flashes, REFUSAL, onPlayed);
  const refs = useRef(new Map<string, THREE.Group>());
  useFrame((_, dt) => {
    step(dt);
    for (const [id, g] of refs.current) {
      const p = playing.current.get(id);
      const a = p?.flash.agent ? bus.actors.get(p.flash.agent) : undefined;
      g.visible = a !== undefined;
      if (a) g.position.set(a.x, 2.55, a.z);
    }
  });
  const shown = flashes.filter((f) => f.kind === "refusal");
  return (
    <group name="refusals">
      {shown.map((f) => (
        <group
          key={f.id}
          name={`refusal-${f.agent}`}
          visible={false}
          userData={{ from: f.agent, to: f.target }}
          ref={(g) => {
            if (g) refs.current.set(f.id, g);
            else refs.current.delete(f.id);
          }}
        >
          <FacingLabel text={t("office.sign.notAllowed", { agent: f.target ?? "" })} position={[0, 0, 0]} style={{ font: 30, weight: 700, ppm: 420, background: "#dc2626", color: "#ffffff", padding: 12 }} />
        </group>
      ))}
    </group>
  );
}
const REFUSAL: Flash["kind"][] = ["refusal"];

/** The deploy rack, and the restart (amber, then green) and rollback (red, then green) lights over the racks. */
export function RackLights({ layout, flashes, onPlayed }: { layout: OfficeLayout; flashes: readonly Flash[]; onPlayed: (id: string) => void }) {
  const { t } = useActivityText();
  const { playing, step } = useFlashes(flashes, RACKS, onPlayed);
  const lights = useRef(new Map<string, THREE.Mesh>());
  const dr = layout.deployRack;
  useFrame((_, dt) => {
    step(dt);
    for (const [rack, mesh] of lights.current) {
      let color: string | null = null;
      for (const p of playing.current.values()) {
        if (p.flash.target !== rack) continue;
        color = p.t < 0.6 ? (p.flash.kind === "rollback" ? "#ef4444" : "#f59e0b") : "#22c55e";
      }
      const m = mesh.material as THREE.MeshBasicMaterial;
      // A device rack's own lights show its status (DeviceRoom); this strip shows only while it restarts. The deploy rack's is always on.
      mesh.visible = color !== null || rack === "deploy";
      m.color.set(color ?? "#22c55e");
      m.userData.color = color;
    }
  });
  const spots = [...layout.racks.map((r) => ({ id: r.id as string, light: r.light })), ...(dr ? [{ id: "deploy", light: dr.light }] : [])];
  return (
    <group name="rack-lights">
      {dr && (
        <group name="deploy-rack" rotation={[0, dr.z > layout.tracks.spineZ ? Math.PI : 0, 0]} position={[dr.x, 0, dr.z]}>
          <mesh position={[0, 1.0, 0]}>
            <boxGeometry args={[0.9, 2.0, 0.7]} />
            <meshStandardMaterial color="#1e293b" roughness={0.45} metalness={0.5} />
          </mesh>
          <Label text={t("office.racks.deploy")} position={[0, 2.18, 0.36]} style={{ font: 30, ppm: 400, background: "#0f172a", color: "#e2e8f0", padding: 10 }} />
        </group>
      )}
      {spots.map((s) => (
        <mesh
          key={s.id}
          name={`rack-light-${s.id}`}
          position={[s.light.x, s.light.y - 0.2, s.light.z + 0.015]}
          visible={s.id === "deploy"}
          ref={(m) => {
            if (m) lights.current.set(s.id, m);
            else lights.current.delete(s.id);
          }}
        >
          <planeGeometry args={[0.7, 0.12]} />
          <meshBasicMaterial color="#22c55e" toneMapped={false} />
        </mesh>
      ))}
    </group>
  );
}
const RACKS: Flash["kind"][] = ["restart", "rollback"];

/** A "waiting for network" sign over the door of each room with an agent waiting out a provider outage. */
export function OutageSigns({ layout, agents }: { layout: OfficeLayout; agents: Record<string, AgentActivity> }) {
  const { t } = useActivityText();
  const rooms = layout.rooms.filter((r) => layout.desks.some((d) => d.roomId === r.id && agents[d.agent]?.outage));
  return (
    <group name="outage-signs">
      {rooms.map((r) => (
        <Label key={r.id} name={`outage-${r.id}`} text={t("office.sign.network")} position={[r.sign.x, 2.0, r.bounds.z2 - 0.15]} rotationY={Math.PI} style={{ font: 40, weight: 700, ppm: 300, background: "#1e293b", color: "#fbbf24", padding: 16 }} />
      ))}
    </group>
  );
}

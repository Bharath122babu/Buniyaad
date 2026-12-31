// Adapted from Hermes3D src/features/retro-office/objects/agents.tsx (MIT, © 2026 Luke The Dev).
// The code-built office worker: box body, head with a drawn face, arms and legs on pivots. It gets
// up from its chair and sits down smoothly, walks with a bob (arms and legs swing), types (hands move
// over the keyboard), writes on the plan board, stands up with a "!" and a beacon seen across the
// office when it waits for her, holds a sheet of paper while it brings a document, turns its head
// toward her when she comes close, and acts out what the events say: a thought bubble in its model
// tier's colour while it waits for the model, a red "?" and a scratch of the head when it is stuck,
// a tapping foot while it waits for a lease, a shake of the head when a tool call is refused, a
// paper shuffle when its context is compacted, and a flinch when wait-die aborts its call; and from v1.01: it
// leans back with its hands behind its head while paused, shakes its head over "fixing my call" when a
// malformed call is repaired, tears up a page when a bad change is reverted, holds up a "budget" card while
// paused on its budget, and wears a pin badge while pinned to one task.
import { memo, useEffect, useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";

import { shortestAngle, type Actor } from "../state/motion";
import type { GestureKind } from "../state/flow";
import type { ActivityKind } from "../state/reducer";
import type { SceneBus } from "./bus";
import { FacingLabel, context2d, makeCanvas } from "./labels";
import { tierColor } from "./palette";

/** Model units to metres: the character stands about 1.65 m tall. */
export const AGENT_SCALE = 2.75;
/** How much the body rises when it sits on a chair, in metres. */
export const SIT_LIFT = 0.21;
const NAME_Y = 1.92;
/** How long each gesture plays, in seconds. */
export const GESTURE_S: Record<GestureKind, number> = { shake: 1.0, shuffle: 1.4, die: 1.2, fix: 1.6, tear: 1.4, respawn: 0.4 };
/** Within this distance an agent turns its head toward her. */
export const NOTICE_RADIUS = 3.0;
const MAX_HEAD_TURN = 0.75;

const SKIN = ["#f7d7c2", "#f4c58a", "#d8a06e", "#b7794e", "#8a5a3b", "#5d3a24"];
const HAIR = ["#151515", "#3e2723", "#6b4f3a", "#7b341e", "#d6b56c", "#2d3748"];
const TOPS = ["#2d3748", "#7090ff", "#34d399", "#f59e0b", "#f43f5e", "#8b5cf6", "#0e7490", "#64748b", "#166534"];
const BOTTOMS = ["#1a1a1a", "#1e3a8a", "#7c4a2d", "#374151"];

function hash(s: string): number {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619);
  return h >>> 0;
}

export interface Appearance {
  skin: string;
  hair: string;
  top: string;
  bottom: string;
  hairStyle: "short" | "parted" | "bun";
  glasses: boolean;
}

/** A look of its own for every agent, the same every visit. */
function appearanceOf(name: string): Appearance {
  const h = hash(name);
  return {
    skin: SKIN[h % SKIN.length]!,
    hair: HAIR[(h >>> 3) % HAIR.length]!,
    top: TOPS[(h >>> 6) % TOPS.length]!,
    bottom: BOTTOMS[(h >>> 10) % BOTTOMS.length]!,
    hairStyle: (["short", "parted", "bun"] as const)[(h >>> 13) % 3]!,
    glasses: ((h >>> 16) & 3) === 0,
  };
}

function faceTexture(skin: string): THREE.CanvasTexture {
  const canvas = makeCanvas(64, 64);
  const ctx = context2d(canvas);
  if (ctx) {
    ctx.fillStyle = skin;
    ctx.fillRect(0, 0, 64, 64);
    ctx.fillStyle = "rgba(196,122,84,0.2)";
    ctx.beginPath();
    ctx.arc(16, 40, 6, 0, Math.PI * 2);
    ctx.arc(48, 40, 6, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = "#1f2937";
    ctx.fillRect(17, 24, 7, 9);
    ctx.fillRect(40, 24, 7, 9);
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(19, 25, 2, 2);
    ctx.fillRect(42, 25, 2, 2);
    ctx.fillStyle = "#7f1d1d";
    ctx.fillRect(25, 45, 14, 3);
  }
  const t = new THREE.CanvasTexture(canvas);
  t.colorSpace = THREE.SRGBColorSpace;
  t.magFilter = THREE.NearestFilter;
  return t;
}

export interface AgentModelProps {
  name: string;
  bus: SceneBus;
  /** Read her own body (the third-person view) instead of an agent's. */
  self?: boolean;
  kind: ActivityKind;
  /** The name plate's text. */
  plate: string;
  /** A speech bubble's text, or null. */
  bubble: string | null;
  /** The model tier it waits for, or null. */
  thinking?: string | null;
  stuck?: boolean;
  tapping?: boolean;
  gesture?: { id: string; kind: GestureKind } | null;
  onGestureDone?: (id: string) => void;
  /** Lit up: one of the agents of the run picked on the mission board. */
  highlight?: string | null;
  visible?: boolean;
  /** Pinned to one task (/pin): a pin badge by its name. */
  pinned?: boolean;
  /** Paused on its budget: it holds up a "budget" card (the card's text). */
  budget?: string | null;
  /** The words over its head while it fixes a malformed call (the "fix" gesture). */
  fixing?: string | null;
}

const TYPING = new Set<ActivityKind>(["working", "tool"]);
const smooth = (k: number) => k * k * (3 - 2 * k);

/**
 * One agent. Position, facing and pose come from its actor every frame (no React render); what it
 * is doing comes from its props. All per-frame work writes into existing objects.
 */
export const AgentModel = memo(function AgentModel({ name, bus, self = false, kind, plate, bubble, thinking = null, stuck = false, tapping = false, gesture = null, onGestureDone, highlight = null, visible = true, pinned = false, budget = null, fixing = null }: AgentModelProps) {
  const look = useMemo(() => appearanceOf(name), [name]);
  const face = useMemo(() => faceTexture(look.skin), [look.skin]);
  useEffect(() => () => face.dispose(), [face]);
  const root = useRef<THREE.Group>(null);
  const body = useRef<THREE.Group>(null);
  const head = useRef<THREE.Group>(null);
  const armL = useRef<THREE.Group>(null);
  const armR = useRef<THREE.Group>(null);
  const legL = useRef<THREE.Group>(null);
  const knees=useRef<(THREE.Group|null)[]>([]);
  const elbows=useRef<(THREE.Group|null)[]>([]);
  const stride=useRef(0),lastWalk=useRef(0),blend=useRef(0);
  const legR = useRef<THREE.Group>(null);
  const paper = useRef<THREE.Mesh>(null);
  const papers = useRef<THREE.Group>(null);
  const cloud = useRef<THREE.Group>(null);
  const beacon = useRef<THREE.Group>(null);
  const ring = useRef<THREE.Mesh>(null);
  const flash = useRef<THREE.Mesh>(null);
  const fixLabel = useRef<THREE.Group>(null);
  const torn = useRef<THREE.Group>(null);
  const time = useRef(hash(name) % 1000);
  const headYaw = useRef(0);
  const props = useRef({ kind, stuck, tapping, thinking });
  useEffect(() => {
    props.current = { kind, stuck, tapping, thinking };
  }, [kind, stuck, tapping, thinking]);
  // The gesture now playing: its id and how long it has played.
  const playing = useRef<{ id: string; kind: GestureKind; t: number } | null>(null);
  const doneRef = useRef(onGestureDone);
  useEffect(() => {
    doneRef.current = onGestureDone;
  });
  // Gestures already played here: a re-render before the store has dropped one never plays it again.
  const played = useRef(new Set<string>());
  useEffect(() => {
    if (gesture && playing.current?.id !== gesture.id && !played.current.has(gesture.id)) playing.current = { id: gesture.id, kind: gesture.kind, t: 0 };
  }, [gesture]);
  const cloudColor = useMemo(() => new THREE.Color(tierColor(thinking)), [thinking]);

  useFrame((_, delta) => {
    const a: Actor | undefined = self ? bus.you : bus.actors.get(name);
    const g = root.current;
    if (!a || !g || !body.current || !armL.current || !armR.current || !legL.current || !legR.current || !head.current) return;
    time.current += delta;
    const t = time.current;
    const { kind: k, stuck: isStuck, tapping: isTapping } = props.current;
    const s = smooth(a.sit);
    const walking = a.pose === "walk";
    const distance = Math.max(0,a.walked-lastWalk.current)
    lastWalk.current=a.walked
    if(walking)stride.current+=Math.min(distance,.48)*Math.PI/.55
    blend.current+=((walking?1:0)-blend.current)*(1-Math.exp(-14*delta))
    const phase = Math.sin(stride.current)*blend.current;
    const bob = Math.abs(phase) * .027 * (1 - s);
    for(const i of [0,1]){
      const knee=knees.current[i], elbow=elbows.current[i];
      if(knee)knee.rotation.x=s*1.49+(walking?.68*blend.current*Math.max(0,(i?1:-1)*Math.cos(stride.current)):0);
      if(elbow)elbow.rotation.x=-.12-.45*s-(walking?.23:0);
    }
    g.position.set(a.x, SIT_LIFT * s + bob, a.z);
    g.rotation.y = a.facing;
    body.current.rotation.z = walking ? phase * 0.035 : 0;
    const carrying = k === "delivering" || k === "receiving";
    if (paper.current) paper.current.visible = carrying;

    // The gesture playing now, and how far into it (0..1); done once, then reported.
    const gp = playing.current;
    let gk: GestureKind | null = null;
    let gt = 0;
    if (gp) {
      gp.t += delta;
      gt = gp.t / GESTURE_S[gp.kind];
      gk = gp.kind;
      if (gt >= 1) {
        playing.current = null;
        gk = null;
        played.current.add(gp.id);
        doneRef.current?.(gp.id);
      }
    }
    const env = gk ? Math.sin(Math.PI * Math.min(1, gt)) : 0;

    // Legs: forward on a chair (as far as it has sat down), swinging when walking, a foot tapping while it waits for a lease.
    const swing = phase;
    const tap = isTapping ? Math.max(0, Math.sin(t * 12)) * 0.16 : 0;
    legL.current.rotation.x = -Math.PI / 2 * s + swing * 0.5 * (1 - s);
    legR.current.rotation.x = -Math.PI / 2 * s - swing * 0.5 * (1 - s) - tap;
    // Arms: typing, writing on the board, resting, carrying, waving, swinging, scratching the head.
    let l = 0;
    let r = 0;
    let rz = 0;
    if (isStuck) {
      l = s > 0.5 ? -0.7 : 0;
      r = -2.75 + Math.sin(t * 10) * 0.12;
      rz = -0.35;
    } else if (s > 0.6 && TYPING.has(k)) {
      l = -0.95 + Math.sin(t * 17) * 0.14;
      r = -0.95 + Math.sin(t * 17 + Math.PI) * 0.14;
    } else if (s > 0.6 && k === "paused") {
      l = r = -2.9; // leaning back, hands behind the head
    } else if (s > 0.6) {
      l = r = k === "lounge" ? -0.25 : -0.7;
    } else if (k === "planning" && !walking) {
      l = -0.15;
      r = -2.1 + Math.sin(t * 6) * 0.18;
      rz = Math.sin(t * 3) * 0.15;
    } else if (carrying) {
      l = r = k === "receiving" ? -1.35 : -1.05;
    } else if (walking) {
      l = -swing * 0.43;
      r = swing * 0.43;
    } else if (k === "waiting") {
      l = 0;
      r = -2.7 + Math.sin(t * 4) * 0.25; // a raised hand
    }
    if (gk === "shuffle") {
      l = r = -1.15 + Math.sin(t * 22) * 0.12 * env;
    }
    if (gk === "tear") {
      // Both hands up holding the page, then pulled apart.
      l = r = -1.3;
      rz = -0.5 * Math.min(1, gt * 2);
    }
    if (torn.current) {
      torn.current.visible = gk === "tear";
      if (gk === "tear") {
        const apart = Math.min(1, gt * 2) * 0.06;
        torn.current.children[0]?.position.set(-0.04 - apart, 0, 0);
        torn.current.children[1]?.position.set(0.04 + apart, 0, 0);
      }
    }
    if (fixLabel.current) fixLabel.current.visible = gk === "fix";
    armL.current.rotation.x = l;
    armR.current.rotation.x = r;
    armR.current.rotation.z = rz;
    if (papers.current) {
      papers.current.visible = gk === "shuffle";
      if (gk === "shuffle") papers.current.position.y = 0.26 + Math.abs(Math.sin(t * 22)) * 0.02 * env;
    }

    // Head: down at the screen while typing; toward her when she is close; shaking for a refusal; tilted when stuck.
    const px = bus.player.x - a.x;
    const pz = bus.player.z - a.z;
    const near = !self && !walking && Math.hypot(px, pz) < NOTICE_RADIUS;
    const want = near ? Math.max(-MAX_HEAD_TURN, Math.min(MAX_HEAD_TURN, shortestAngle(Math.atan2(px, pz) - a.facing))) : 0;
    headYaw.current += (want - headYaw.current) * Math.min(1, delta * 5);
    const typing = s > 0.6 && TYPING.has(k);
    head.current.rotation.x = typing && !near ? 0.12 + Math.sin(t * 2) * 0.02 : 0;
    head.current.rotation.y = headYaw.current + (gk === "shake" || gk === "fix" ? Math.sin(t * 18) * 0.4 * env : 0);
    head.current.rotation.z = isStuck ? 0.18 : 0;
    if (k === "paused" && s > 0.6 && !near) head.current.rotation.x = -0.25;
    body.current.rotation.x = -0.08 * s + (1 - blend.current) * Math.sin(t * 2.6) * .004 + (gk === "die" ? -0.25 * env : 0);

    if (cloud.current?.visible) {
      const p = 1 + Math.sin(t * 3) * 0.08;
      cloud.current.scale.set(p, p, p);
      cloud.current.position.y = NAME_Y + 0.05 + Math.sin(t * 1.5) * 0.03;
    }
    if (beacon.current?.visible) beacon.current.rotation.y = t * 1.6;
    if (ring.current?.visible) {
      const p = 1 + Math.sin(t * 4) * 0.07;
      ring.current.scale.set(p, p, p);
    }
    if (flash.current) {
      flash.current.visible = gk === "die";
      if (gk === "die") (flash.current.material as THREE.MeshBasicMaterial).opacity = 0.65 * env;
    }
  });

  const S = AGENT_SCALE;
  const mat = (color: string) => <meshStandardMaterial color={color} roughness={0.75} />;
  return (
    <group ref={root} name={self ? "you" : `agent-${name}`} visible={visible} userData={{ agent: name, kind, thinking, stuck, tapping, highlight: highlight !== null, pinned, budget: budget !== null }}>
      <group ref={body} scale={[S, S, S]}>
        <mesh position={[0, 0.001, 0]} rotation={[-Math.PI / 2, 0, 0]}>
          <circleGeometry args={[0.12, 12]} />
          <meshBasicMaterial color="#000000" transparent opacity={0.18} />
        </mesh>
        {([[legR, -0.045], [legL, 0.045]] as const).map(([ref, x], i) => (
          <group key={i} ref={ref} position={[x, 0.16, 0]} name={`${i ? "legL" : "legR"}-${name}`}>
            <mesh position={[0, -0.036, 0]}>
              <boxGeometry args={[0.07, 0.077, 0.08]} />
              {mat(look.bottom)}
            </mesh>
            <group ref={node=>{knees.current[i]=node}} position={[0,-.072,0]}>
            <mesh position={[0,-.03,0]}><boxGeometry args={[.065,.069,.07]}/>{mat(look.bottom)}</mesh>
            <mesh position={[0, -0.068, 0.02]}>
              <boxGeometry args={[0.07, 0.04, 0.12]} />
              {mat("#1f2937")}
            </mesh></group>
          </group>
        ))}
        <mesh position={[0, 0.27, 0]}>
          <boxGeometry args={[0.18, 0.22, 0.1]} />
          {mat(look.top)}
        </mesh>
        {([[armR, -0.12], [armL, 0.12]] as const).map(([ref, x], i) => (
          <group key={i} ref={ref} position={[x, 0.36, 0]} name={`${i ? "armL" : "armR"}-${name}`}>
            <mesh position={[0, -0.04, 0]}>
              <boxGeometry args={[0.06, 0.085, 0.06]} />
              {mat(look.top)}
            </mesh>
            <group ref={node=>{elbows.current[i]=node}} position={[0,-.08,0]}>
            <mesh position={[0,-.037,0]}><boxGeometry args={[.052,.078,.052]}/>{mat(look.top)}</mesh>
            <mesh position={[0, -0.09, 0]}>
              <boxGeometry args={[0.05, 0.05, 0.05]} />
              {mat(look.skin)}
            </mesh></group>
          </group>
        ))}
        <mesh ref={paper} position={[0, 0.25, 0.13]} rotation={[-0.3, 0, 0]} visible={false} name={`paper-${name}`}>
          <boxGeometry args={[0.15, 0.2, 0.006]} />
          <meshStandardMaterial color="#f8fafc" roughness={0.9} />
        </mesh>
        <group ref={papers} position={[0, 0.26, 0.12]} visible={false} name={`papers-${name}`}>
          {[0, 1, 2].map((i) => (
            <mesh key={i} position={[(i - 1) * 0.012, i * 0.008, 0]} rotation={[-1.1, (i - 1) * 0.15, 0]}>
              <boxGeometry args={[0.14, 0.18, 0.004]} />
              <meshStandardMaterial color={i === 1 ? "#fef9c3" : "#f8fafc"} roughness={0.9} />
            </mesh>
          ))}
        </group>
        <group ref={torn} position={[0, 0.3, 0.13]} visible={false} name={`torn-${name}`}>
          {[0, 1].map((i) => (
            <mesh key={i} rotation={[-0.3, (i - 0.5) * 0.4, (i - 0.5) * 0.3]}>
              <boxGeometry args={[0.075, 0.2, 0.005]} />
              <meshStandardMaterial color="#f8fafc" roughness={0.9} />
            </mesh>
          ))}
        </group>
        <group ref={head} position={[0, 0.4, 0]} name={`head-${name}`}>
          <mesh position={[0, 0.02, 0]}>
            <boxGeometry args={[0.07, 0.05, 0.07]} />
            {mat(look.skin)}
          </mesh>
          <mesh position={[0, 0.1, 0]}>
            <boxGeometry args={[0.16, 0.16, 0.14]} />
            <meshStandardMaterial attach="material-0" color={look.skin} roughness={0.55} />
            <meshStandardMaterial attach="material-1" color={look.skin} roughness={0.55} />
            <meshStandardMaterial attach="material-2" color={look.skin} roughness={0.55} />
            <meshStandardMaterial attach="material-3" color={look.skin} roughness={0.55} />
            <meshStandardMaterial attach="material-4" map={face} roughness={0.55} />
            <meshStandardMaterial attach="material-5" color={look.skin} roughness={0.55} />
          </mesh>
          <mesh position={[0, 0.19, -0.005]}>
            <boxGeometry args={[0.17, look.hairStyle === "parted" ? 0.04 : 0.05, 0.15]} />
            <meshStandardMaterial color={look.hair} roughness={0.4} />
          </mesh>
          {look.hairStyle === "bun" && (
            <mesh position={[0, 0.22, -0.06]}>
              <boxGeometry args={[0.07, 0.06, 0.06]} />
              <meshStandardMaterial color={look.hair} roughness={0.4} />
            </mesh>
          )}
          {look.glasses && (
            <mesh position={[0, 0.11, 0.072]}>
              <boxGeometry args={[0.13, 0.025, 0.006]} />
              <meshStandardMaterial color="#111827" roughness={0.3} />
            </mesh>
          )}
        </group>
      </group>
      {highlight && (
        <mesh ref={ring} name={`ring-${name}`} position={[0, 0.02, 0]} rotation={[-Math.PI / 2, 0, 0]}>
          <ringGeometry args={[0.42, 0.52, 40]} />
          <meshBasicMaterial color={highlight} toneMapped={false} transparent opacity={0.9} />
        </mesh>
      )}
      <mesh ref={flash} name={`flash-${name}`} position={[0, 0.9, 0]} visible={false}>
        <sphereGeometry args={[0.55, 16, 12]} />
        <meshBasicMaterial color="#ef4444" toneMapped={false} transparent opacity={0} depthWrite={false} />
      </mesh>
      {!self && <FacingLabel name={`plate-${name}`} text={plate} position={[0, NAME_Y, 0]} style={{ font: 34, ppm: 400, background: "rgba(17,24,39,0.78)", color: "#f9fafb", padding: 12 }} />}
      {self && <FacingLabel name="plate-you" text={plate} position={[0, NAME_Y, 0]} style={{ font: 34, ppm: 400, background: "rgba(146,64,14,0.85)", color: "#fff7ed", padding: 12 }} />}
      <group ref={cloud} name={`thought-${name}`} position={[0.32, NAME_Y + 0.05, 0]} visible={thinking !== null}>
        {[
          [-0.16, -0.12, 0.035],
          [-0.08, -0.04, 0.05],
          [0.05, 0.08, 0.11],
          [0.15, 0.1, 0.085],
          [-0.02, 0.12, 0.08],
        ].map(([x, y, r], i) => (
          <mesh key={i} position={[x!, y!, 0]}>
            <sphereGeometry args={[r!, 14, 10]} />
            <meshStandardMaterial color={cloudColor} emissive={cloudColor} emissiveIntensity={0.9} toneMapped={false} roughness={0.6} />
          </mesh>
        ))}
      </group>
      {pinned && !self && (
        <FacingLabel name={`pin-${name}`} text="📌" position={[0.55, NAME_Y, 0]} style={{ font: 34, ppm: 400, background: "#fef3c7", color: "#92400e", padding: 8, radius: 20 }} />
      )}
      {budget && (
        <FacingLabel name={`budget-${name}`} text={budget} position={[0, 1.25, 0.25]} style={{ font: 40, weight: 800, ppm: 420, background: "#fde68a", border: "#b45309", color: "#78350f", padding: 14 }} />
      )}
      {fixing && (
        <group ref={fixLabel} visible={false} name={`fixing-${name}`}>
          <FacingLabel text={fixing} position={[0, NAME_Y + 0.62, 0]} style={{ font: 30, ppm: 420, background: "#e0f2fe", border: "#0284c7", color: "#0c4a6e", padding: 12 }} />
        </group>
      )}
      {stuck && (
        <FacingLabel name={`stuck-${name}`} text="?" position={[-0.3, NAME_Y + 0.62, 0]} style={{ font: 72, weight: 800, ppm: 300, background: "#dc2626", color: "#ffffff", padding: 14, radius: 40 }} />
      )}
      {kind === "waiting" && (
        <>
          <FacingLabel name={`wait-${name}`} text="!" position={[0, NAME_Y + 0.62, 0]} style={{ font: 72, weight: 800, ppm: 300, background: "#f59e0b", color: "#111827", padding: 14, radius: 40 }} />
          {/* A beacon seen from anywhere in the office: drawn over walls (no depth test), up to the ceiling. */}
          <group ref={beacon} name={`beacon-${name}`} position={[0, 2.78, 0]}>
            <mesh renderOrder={10}>
              <octahedronGeometry args={[0.16, 0]} />
              <meshBasicMaterial color="#fbbf24" toneMapped={false} depthTest={false} transparent opacity={0.95} />
            </mesh>
            <mesh position={[0, -0.45, 0]} renderOrder={9}>
              <cylinderGeometry args={[0.035, 0.035, 0.7, 8, 1, true]} />
              <meshBasicMaterial color="#fbbf24" toneMapped={false} transparent opacity={0.45} depthWrite={false} />
            </mesh>
          </group>
        </>
      )}
      {bubble && (
        <FacingLabel
          name={`bubble-${name}`}
          text={bubble}
          position={[0, NAME_Y + 0.3, 0]}
          style={{ font: 30, ppm: 420, maxWidth: 520, background: kind === "waiting" ? "#fffbeb" : "#ffffff", border: kind === "waiting" ? "#f59e0b" : "#d1d5db", color: "#111827", padding: 12 }}
        />
      )}
    </group>
  );
});

// Every agent of the catalogue as a character, walking where its derived activity sends it. One
// frame callback steps all the actors (state/motion.ts) and makes their sounds: key clicks while
// they type and footsteps while they walk, as loud as they are near the camera. Each character
// reads its own actor. Her own body (seen in third person) is drawn here too, and so are the temporary copies
// (docs/V1_01_PLAN.md section 13): each walks in from the door to its spare desk, works there, and walks out
// when it is retired. A fresh copy taking over a stuck task (a recovery handoff) walks in from the door too.
import { useEffect, useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";

import { distanceGain, panOf, stepsFor, typingTick, type Stepper, type TypingClock } from "../audio/schedule";
import { officeAudio } from "../audio/engine";
import type { Gesture } from "../state/flow";
import type { OfficeLayout } from "../state/layout";
import type { TempCopy } from "../state/live";
import { createCopyActor, goalFor, goalForCopy, respawnActor, stepActor, type Actor, type Goal } from "../state/motion";
import type { AgentActivity } from "../state/reducer";
import { useActivityText } from "../text";
import { AgentModel } from "./AgentModel";
import { YOU, type SceneBus } from "./bus";

/** The longest frame stepped at once: a stall (a hidden tab) does not teleport anyone. */
const MAX_DT = 0.1;

export interface AgentsProps {
  layout: OfficeLayout;
  agents: Record<string, AgentActivity>;
  bus: SceneBus;
  gestures: readonly Gesture[];
  onTrip: (tripId: string) => void;
  onPlayed: (id: string) => void;
  /** Agents lit up (the run picked on the mission board), and their colour. */
  highlight: { agents: ReadonlySet<string>; color: string } | null;
  /** Draw her own body (third person). */
  showYou: boolean;
  /** Temporary copies at spare desks, and those leaving. */
  copies?: readonly TempCopy[];
}

const NO_COPIES: readonly TempCopy[] = [];

export function Agents({ layout, agents, bus, gestures, onTrip, onPlayed, highlight, showYou, copies = NO_COPIES }: AgentsProps) {
  const { bubble, t } = useActivityText();
  const onTripRef = useRef(onTrip);
  useEffect(() => {
    onTripRef.current = onTrip;
  });
  const list = useMemo(() => layout.desks.map((d) => bus.actors.get(d.agent)).filter((a): a is Actor => a !== undefined), [bus, layout]);
  // The copies' bodies live in the bus too (keyed `{agent}#{copy}`), made when a copy first shows and dropped once it is gone.
  const copyActors = useMemo(() => {
    const keep = new Set(copies.map((c) => c.key));
    for (const key of [...bus.actors.keys()]) if (key.includes("#") && !keep.has(key)) bus.actors.delete(key);
    const out: Actor[] = [];
    for (const c of copies) {
      let a = bus.actors.get(c.key);
      if (!a) {
        a = createCopyActor(c, layout);
        bus.actors.set(c.key, a);
      }
      out.push(a);
    }
    return out;
  }, [bus, copies, layout]);
  const copyGoals = useMemo(() => new Map(copies.map((c) => [c.key, goalForCopy(c, layout)])), [copies, layout]);
  // Each agent's typing clock and footstep counter, made once.
  const sound = useMemo(() => new Map(list.map((a) => [a.agent, { clock: { next: 0 } as TypingClock, steps: { acc: 0 } as Stepper, walked: 0 }])), [list]);
  const clock = useRef(0);

  // Goals change only when activities do; agents walking to the tray at once get their own spot.
  const goals = useMemo(() => {
    const map = new Map<string, Goal>();
    const deliverers = Object.values(agents)
      .filter((a) => a.kind === "delivering")
      .map((a) => a.agent)
      .sort();
    for (const d of layout.desks) {
      const a = agents[d.agent];
      if (!a) continue;
      const g = goalFor(a, layout, Math.max(0, deliverers.indexOf(d.agent)));
      if (g) map.set(d.agent, g);
    }
    return map;
  }, [agents, layout]);
  const kinds = useRef(agents);
  useEffect(() => {
    kinds.current = agents;
  }, [agents]);
  const gestureOf = useMemo(() => new Map(gestures.filter((g) => g.kind !== "respawn").map((g) => [g.agent, { id: g.id, kind: g.kind }])), [gestures]);
  // A fresh copy takes over: the body goes to the door and walks back in (played once).
  useEffect(() => {
    for (const g of gestures) {
      if (g.kind !== "respawn") continue;
      const a = bus.actors.get(g.agent);
      if (a) respawnActor(a, layout);
      onPlayed(g.id);
    }
  }, [gestures, bus, layout, onPlayed]);

  useFrame((_, delta) => {
    const dt = Math.min(delta, MAX_DT);
    clock.current += dt;
    const audio = officeAudio();
    const L = bus.listener;
    for (let i = 0; i < list.length; i++) {
      const actor = list[i]!;
      const goal = goals.get(actor.agent);
      if (!goal) continue;
      const before = actor.walked;
      const done = stepActor(actor, goal, layout, dt);
      if (done) onTripRef.current(done);
      if (!audio.unlocked) continue;
      const snd = sound.get(actor.agent);
      if (!snd) continue;
      const d = Math.hypot(actor.x - L.x, actor.z - L.z);
      const gain = distanceGain(d);
      const k = kinds.current[actor.agent]?.kind;
      if (actor.sit > 0.9 && (k === "working" || k === "tool")) {
        if (typingTick(snd.clock, clock.current, Math.random) && gain > 0) audio.play("click", gain * 0.55, panOf(L.x, L.z, L.yaw, actor.x, actor.z));
      }
      const walked = actor.walked >= before ? actor.walked - before : actor.walked;
      if (actor.pose === "walk" && stepsFor(snd.steps, walked) > 0 && gain > 0) audio.play("step", gain * 0.4, panOf(L.x, L.z, L.yaw, actor.x, actor.z));
    }
    for (let i = 0; i < copyActors.length; i++) {
      const actor = copyActors[i]!;
      const goal = copyGoals.get(actor.agent);
      if (!goal) continue;
      const done = stepActor(actor, goal, layout, dt);
      if (done) onTripRef.current(done);
    }
  });

  return (
    <group name="agents">
      {layout.desks.map((d) => {
        const a = agents[d.agent];
        if (!a) return null;
        return (
          <AgentModel
            key={d.agent}
            name={d.agent}
            bus={bus}
            kind={a.kind}
            plate={d.agent}
            bubble={a.reply ?? (a.stuck ? t("office.bubble.stuck") : bubble(a.bubble))}
            thinking={a.thinking}
            stuck={a.stuck}
            tapping={a.tapping}
            gesture={gestureOf.get(d.agent) ?? null}
            onGestureDone={onPlayed}
            highlight={highlight?.agents.has(d.agent) ? highlight.color : null}
            pinned={a.pinned}
            budget={a.budget ? t("office.card.budget") : null}
            fixing={t("office.bubble.fixing")}
          />
        );
      })}
      {copies.map((c) => (
        <AgentModel
          key={c.key}
          name={c.key}
          bus={bus}
          kind={c.leaving ? "handoff" : c.status === "paused" ? "paused" : c.status === "waiting" ? "waiting" : c.status === "idle" || c.status === "offline" ? "idle" : "working"}
          plate={t("office.copy.plate", { agent: c.agent, copy: c.copy })}
          bubble={c.leaving ? t("office.copy.leaving") : c.lastLine || null}
        />
      ))}
      <AgentModel name={YOU} bus={bus} self kind="idle" plate={t("office.signs.you")} bubble={null} visible={showYou} />
    </group>
  );
}

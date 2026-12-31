// The office's own state on this device: what it has seen happen in the scene (walks that ended,
// documents that reached the tray, packets, gestures and stamps played), what she has read, what
// she is looking at, the camera, which overlay is open, and her settings (quality, sound, whether
// she has seen the intro), which are kept across visits with her read marks. Server state lives in
// the feed, not here.
import { create } from "zustand";
import { persist } from "zustand/middleware";

import type { CamState, CameraKey } from "../player/camera";
import { cameraKey } from "../player/camera";
import type { Target } from "../player/interaction";
import { AUTO_START, isQualitySetting, type QualitySetting, type QualityTier } from "../scene/quality";
import type { RackId } from "./layout";
import type { Trip } from "./reducer";

export type AgentTab = "run" | "goal" | "messages" | "screen" | "browser" | "terminal" | "prompt" | "approvals";

export type Overlay =
  | {kind:"floor";tab?:string; initial?:string}
  | { kind: "agent"; agent: string; tab?: AgentTab }
  | { kind: "inbox"; doc?: string }
  | { kind: "mission" }
  | { kind: "device"; rack: RackId }
  /** E then Y: type a message to the agent (its chat). */
  | { kind: "chat"; agent: string }
  /** H: "something is wrong", with an optional note. */
  | { kind: "flag"; agent: string }
  /** Her phone: what the Personal Assistant may send it (GET /v1/notify). */
  | { kind: "phone" }
  | null;

/** A glide of the camera to a spot (/go), taken by the player once. */
export interface GlideRequest {
  chat?: string;
  id: number;
  x: number;
  z: number;
  yaw: number;
}

/** A reply over an agent's head (its chat), until a newer one or REPLY_MS. */
export interface Reply {
  text: string;
  at: number;
}
export const REPLY_MS = 12_000;

/** Where the HUD's edge arrow points: to the nearest agent waiting for her, when it is off screen. */
export interface Attention {
  agent: string;
  /** Clockwise from straight up, radians. */
  angle: number;
  left: number;
  top: number;
}

/** Kept read marks; the oldest are dropped past this many. */
export const MAX_READ = 1000;

type Marks = Record<string, true>;

interface OfficeStore {
  trips: Marks;
  delivered: Marks;
  read: Marks;
  overlay: Overlay;
  target: Target | null;
  help: boolean;
  /** The pointer is locked to the 3D view. */
  locked: boolean;
  /** Packets, gestures, stamps, drops and handovers the scene has played (this visit). */
  played: Marks;
  /** Runs she started from the command box this visit, oldest first. */
  handovers: string[];
  camera: CamState;
  /** The agent F follows. */
  follow: string | null;
  /** The run picked on the mission board: its agents are lit and framed. */
  focusRun: string | null;
  quality: QualitySetting;
  /** Where auto quality has stepped to (this visit). */
  autoTier: QualityTier;
  muted: boolean;
  /** Agents' replies are also spoken (speechSynthesis), in her language. */
  voiceReplies: boolean;
  introSeen: boolean;
  /** I: the agent whose screen she looks at without interrupting it (a card that follows her). */
  peek: string | null;
  /** Agents she called over (/call) this visit, with where she stood. */
  calls: { id: string; agent: string; x: number; z: number }[];
  /** The latest chat reply of each agent. */
  replies: Record<string, Reply>;
  /** Where her body is, kept to half a metre (for /call). */
  you: { x: number; z: number };
  glide: GlideRequest | null;
  /** A line for her over the view: a command's answer, a talk or voice message. */
  notice: { text: string; tone: "info" | "error" } | null;
  /** T is held: she is talking. */
  talking: boolean;
  /** The graphics and sound card is open. */
  settings: boolean;
  attention: Attention | null;
  /** The trip ended in the scene: a handoff is over, or the documents are in the tray. */
  completeTrip: (trip: Pick<Trip, "id" | "kind" | "docIds">) => void;
  /** Put documents in the tray without the walk (it took too long, or the scene is not running). */
  deliver: (docIds: string[]) => void;
  markRead: (docId: string) => void;
  open: (o: NonNullable<Overlay>) => void;
  close: () => void;
  setTarget: (t: Target | null) => void;
  toggleHelp: (v?: boolean) => void;
  setLocked: (v: boolean) => void;
  markPlayed: (id: string) => void;
  handover: (runId: string) => void;
  cameraKey: (key: CameraKey, follow?: string | null) => void;
  setCamera: (c: CamState) => void;
  /** Light up a run's agents and frame them (null: stop). */
  focusOn: (runId: string | null) => void;
  setQuality: (q: QualitySetting) => void;
  setAutoTier: (t: QualityTier) => void;
  setMuted: (m: boolean) => void;
  seeIntro: () => void;
  toggleSettings: (v?: boolean) => void;
  /** Point the edge arrow at an agent (null: no arrow); a new value is stored only when it moved. */
  pointAt: (agent: string | null, angle?: number, left?: number, top?: number) => void;
  setPeek: (agent: string | null) => void;
  call: (agent: string) => void;
  reply: (agent: string, text: string) => void;
  /** Drop replies older than REPLY_MS. */
  expireReplies: (now: number) => void;
  setYou: (x: number, z: number) => void;
  glideTo: (x: number, z: number, yaw: number, chat?: string) => void;
  setNotice: (text: string | null, tone?: "info" | "error") => void;
  setTalking: (v: boolean) => void;
  setVoiceReplies: (v: boolean) => void;
  /** Forget the scene's marks (a new office visit); read marks stay. */
  resetScene: () => void;
  /** Drop the scene's marks of runs the feed no longer holds (see `markInFeed`). */
  pruneScene: (inFeed: FeedIds) => void;
}

/** The runs and tasks the feed holds now: a scene mark of anything else can never be asked about again. */
export interface FeedIds {
  runs: ReadonlySet<string>;
  tasks: ReadonlySet<string>;
}

/** Does a document id (`run:{run id}` or `task:{task id}`) belong to the feed? */
const docInFeed = (doc: string, f: FeedIds) => (doc.startsWith("run:") ? f.runs.has(doc.slice(4)) : doc.startsWith("task:") ? f.tasks.has(doc.slice(5)) : false);

/**
 * Whether a scene mark is about a run or task the feed still holds. The marks are trips
 * (`handoff:{run}:{seq}`, `msg:{run}:{seq}`, `leave:{run}:{seq}`, `call:{agent}:{n}`, `deliver:{agent}:{doc ids}`),
 * documents (`run:…`, `task:…`, `report:…`) and what was played (`pkt:{run}:{seq}`, `g:{run}:{seq}`, the one-shot
 * lights `{refusal|phone|restart|rollback|drift}:{run}:{seq}`, `stamp:{task}`, `drop:{doc}`, `handover:{run}`). A
 * handover is kept while its run is one she started this visit, as the feed may not list it yet.
 */
export function markInFeed(id: string, f: FeedIds, handovers: readonly string[] = []): boolean {
  const colon = id.indexOf(":");
  const kind = id.slice(0, colon);
  const rest = id.slice(colon + 1);
  switch (kind) {
    case "handoff":
    case "msg":
    case "leave":
    case "pkt":
    case "g":
    case "refusal":
    case "phone":
    case "restart":
    case "rollback":
    case "drift":
      return f.runs.has(rest.slice(0, rest.lastIndexOf(":")));
    // Her calls and the dropped files' marks are of this visit only (a call has no run).
    case "call":
    case "report":
      return true;
    case "deliver": {
      const docs = /:((?:run|task):.*)$/.exec(rest)?.[1];
      return docs !== undefined && docs.split(",").some((d) => docInFeed(d, f));
    }
    case "stamp":
      return f.tasks.has(rest);
    case "drop":
      return docInFeed(rest, f);
    case "handover":
      return f.runs.has(rest) || handovers.includes(rest);
    case "run":
    case "task":
      return docInFeed(id, f);
    default:
      return false;
  }
}

/** The marks that are still in the feed: the same object when none is dropped. */
const pruned = (m: Marks, f: FeedIds, handovers: readonly string[]): Marks => {
  const keys = Object.keys(m);
  const kept = keys.filter((k) => markInFeed(k, f, handovers));
  if (kept.length === keys.length) return m;
  const next: Marks = {};
  for (const k of kept) next[k] = true;
  return next;
};

const add = (m: Marks, ids: string[]): Marks => {
  if (ids.every((i) => m[i])) return m;
  const next = { ...m };
  for (const i of ids) next[i] = true;
  return next;
};

export const useOffice = create<OfficeStore>()(
  persist(
    (set) => ({
      trips: {},
      delivered: {},
      read: {},
      overlay: null,
      target: null,
      help: false,
      locked: false,
      played: {},
      handovers: [],
      camera: { mode: "first", base: "first" },
      follow: null,
      focusRun: null,
      quality: "auto",
      autoTier: AUTO_START,
      muted: false,
      voiceReplies: false,
      introSeen: false,
      peek: null,
      calls: [],
      replies: {},
      you: { x: 0, z: 0 },
      glide: null,
      notice: null,
      talking: false,
      settings: false,
      attention: null,
      completeTrip: (trip) =>
        set((s) => ({ trips: add(s.trips, [trip.id]), delivered: trip.kind === "deliver" ? add(s.delivered, trip.docIds) : s.delivered })),
      deliver: (docIds) => set((s) => ({ delivered: add(s.delivered, docIds) })),
      markRead: (docId) =>
        set((s) => {
          if (s.read[docId]) return s;
          const keys = Object.keys(s.read);
          const kept = keys.length >= MAX_READ ? keys.slice(keys.length - MAX_READ + 1) : keys;
          const read: Marks = {};
          for (const k of kept) read[k] = true;
          read[docId] = true;
          return { read };
        }),
      open: (overlay) => set({ overlay, help: false, settings: false }),
      close: () => set({ overlay: null }),
      setTarget: (target) => set((s) => (s.target?.id === target?.id ? s : { target })),
      // The keys card and the graphics card sit in the same corner: opening one closes the other.
      toggleHelp: (v) =>
        set((s) => {
          const help = v ?? !s.help;
          return help ? { help, settings: false } : { help };
        }),
      setLocked: (locked) => set({ locked }),
      markPlayed: (id) => set((s) => (s.played[id] ? s : { played: { ...s.played, [id]: true } })),
      handover: (runId) => set((s) => (s.handovers.includes(runId) ? s : { handovers: [...s.handovers, runId] })),
      cameraKey: (key, follow) =>
        set((s) => {
          const camera = cameraKey(s.camera, key, follow !== null && follow !== undefined);
          if (camera.mode === s.camera.mode && camera.base === s.camera.base) return s;
          return { camera, follow: camera.mode === "follow" ? (follow ?? s.follow) : s.follow };
        }),
      setCamera: (camera) => set({ camera }),
      focusOn: (focusRun) => set((s) => ({ focusRun, camera: focusRun ? { mode: "focus", base: s.camera.base } : s.camera.mode === "focus" ? { mode: s.camera.base, base: s.camera.base } : s.camera })),
      setQuality: (quality) => set({ quality }),
      setAutoTier: (autoTier) => set((s) => (s.autoTier === autoTier ? s : { autoTier })),
      setMuted: (muted) => set({ muted }),
      seeIntro: () => set((s) => (s.introSeen && s.camera.mode !== "intro" ? s : { introSeen: true, camera: s.camera.mode === "intro" ? { mode: s.camera.base, base: s.camera.base } : s.camera })),
      toggleSettings: (v) =>
        set((s) => {
          const settings = v ?? !s.settings;
          return settings ? { settings, help: false } : { settings };
        }),
      pointAt: (agent, angle = 0, left = 50, top = 50) => {
        const a = useOffice.getState().attention;
        if (agent === null) {
          if (a !== null) set({ attention: null });
          return;
        }
        if (a && a.agent === agent && Math.abs(a.angle - angle) < 0.03 && Math.abs(a.left - left) < 0.5 && Math.abs(a.top - top) < 0.5) return;
        set({ attention: { agent, angle, left, top } });
      },
      setPeek: (peek) => set({ peek }),
      call: (agent) => set((s) => ({ calls: [...s.calls, { id: `call:${agent}:${s.calls.length + 1}`, agent, x: s.you.x, z: s.you.z }] })),
      reply: (agent, text) => set((s) => ({ replies: { ...s.replies, [agent]: { text, at: Date.now() } } })),
      expireReplies: (now) =>
        set((s) => {
          const keep = Object.entries(s.replies).filter(([, r]) => now - r.at < REPLY_MS);
          return keep.length === Object.keys(s.replies).length ? s : { replies: Object.fromEntries(keep) };
        }),
      setYou: (x, z) => set((s) => (Math.hypot(s.you.x - x, s.you.z - z) < 0.5 ? s : { you: { x, z } })),
      glideTo: (x, z, yaw, chat) => set((s) => ({ glide: { chat, id: (s.glide?.id ?? 0) + 1, x, z, yaw } })),
      setNotice: (text, tone = "info") => set({ notice: text === null ? null : { text, tone } }),
      setTalking: (talking) => set((s) => (s.talking === talking ? s : { talking })),
      setVoiceReplies: (voiceReplies) => set({ voiceReplies }),
      resetScene: () =>
        set((s) => ({
          trips: {},
          delivered: {},
          played: {},
          handovers: [],
          overlay: null,
          target: null,
          help: false,
          locked: false,
          settings: false,
          attention: null,
          follow: null,
          focusRun: null,
          peek: null,
          calls: [],
          replies: {},
          glide: null,
          notice: null,
          talking: false,
          autoTier: AUTO_START,
          // The first visit opens with the sweep over the floor; later ones at the entrance.
          camera: { mode: s.introSeen ? s.camera.base : "intro", base: s.camera.base },
        })),
      pruneScene: (inFeed) =>
        set((s) => {
          const trips = pruned(s.trips, inFeed, s.handovers);
          const delivered = pruned(s.delivered, inFeed, s.handovers);
          const played = pruned(s.played, inFeed, s.handovers);
          return trips === s.trips && delivered === s.delivered && played === s.played ? s : { trips, delivered, played };
        }),
    }),
    {
      name: "ff-office",
      partialize: (s) => ({ read: s.read, quality: s.quality, muted: s.muted, voiceReplies: s.voiceReplies, introSeen: s.introSeen, base: s.camera.base }),
      // Older saves held only the read marks; anything unreadable falls back to the defaults.
      merge: (saved, current) => {
        const p = (saved ?? {}) as Partial<{ read: Marks; quality: unknown; muted: unknown; voiceReplies: unknown; introSeen: unknown; base: unknown }>;
        const base = p.base === "third" ? "third" : "first";
        return {
          ...current,
          read: p.read && typeof p.read === "object" ? p.read : current.read,
          quality: isQualitySetting(p.quality) ? p.quality : current.quality,
          muted: p.muted === true,
          voiceReplies: p.voiceReplies === true,
          introSeen: p.introSeen === true,
          camera: { mode: base, base },
        };
      },
    },
  ),
);

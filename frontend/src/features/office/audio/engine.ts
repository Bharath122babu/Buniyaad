// The office's sounds, made with WebAudio as they play: no audio files. Key clicks (a short burst
// of filtered noise), footsteps (a low thump), a ding when a document lands in the tray and a soft
// chime when an approval comes in. Browsers allow audio only after the user has interacted with the
// page, so the context is made on the first click or key press (`unlock`), never before. Muted, it
// makes nothing at all.

export type SoundKind = "click" | "step" | "ding" | "chime";

export interface OfficeAudio {
  /** Call from a click or key handler: makes (or resumes) the audio context. */
  unlock(): void;
  readonly unlocked: boolean;
  setMuted(muted: boolean): void;
  readonly muted: boolean;
  /** Play a sound at a loudness (0..1) and a stereo place (-1 left .. 1 right). */
  play(kind: SoundKind, gain?: number, pan?: number): boolean;
  dispose(): void;
}

/** Most clicks and steps started per second, whatever the number of agents typing. */
export const MAX_TICKS_PER_S = 30;

type Ctx = AudioContext;

const defaultContext = (): Ctx | null => {
  const C = (globalThis as { AudioContext?: typeof AudioContext; webkitAudioContext?: typeof AudioContext }).AudioContext ?? (globalThis as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  try {
    return C ? new C() : null;
  } catch {
    return null;
  }
};

export function createOfficeAudio(makeContext: () => Ctx | null = defaultContext, now: () => number = () => performance.now() / 1000): OfficeAudio {
  let ctx: Ctx | null = null;
  let master: GainNode | null = null;
  let noise: AudioBuffer | null = null;
  let muted = false;
  let windowStart = 0;
  let ticks = 0;

  const out = (c: Ctx, gain: number, pan: number): AudioNode => {
    const g = c.createGain();
    g.gain.value = gain;
    if (typeof c.createStereoPanner === "function") {
      const p = c.createStereoPanner();
      p.pan.value = Math.max(-1, Math.min(1, pan));
      g.connect(p);
      p.connect(master!);
    } else g.connect(master!);
    return g;
  };

  const burst = (c: Ctx, dest: AudioNode, at: number, len: number, filter: BiquadFilterType, freq: number, q: number, level: number) => {
    const src = c.createBufferSource();
    src.buffer = noise;
    const f = c.createBiquadFilter();
    f.type = filter;
    f.frequency.value = freq;
    f.Q.value = q;
    const env = c.createGain();
    env.gain.setValueAtTime(level, at);
    env.gain.exponentialRampToValueAtTime(0.0001, at + len);
    src.connect(f);
    f.connect(env);
    env.connect(dest);
    src.start(at, Math.random() * 0.5, len + 0.02);
  };

  const tone = (c: Ctx, dest: AudioNode, at: number, freq: number, len: number, level: number, type: OscillatorType = "sine") => {
    const o = c.createOscillator();
    o.type = type;
    o.frequency.value = freq;
    const env = c.createGain();
    env.gain.setValueAtTime(0.0001, at);
    env.gain.exponentialRampToValueAtTime(level, at + 0.012);
    env.gain.exponentialRampToValueAtTime(0.0001, at + len);
    o.connect(env);
    env.connect(dest);
    o.start(at);
    o.stop(at + len + 0.05);
  };

  return {
    unlock() {
      if (!ctx) {
        ctx = makeContext();
        if (!ctx) return;
        master = ctx.createGain();
        master.gain.value = muted ? 0 : 0.6;
        master.connect(ctx.destination);
        // One second of white noise, made once and reused by every click and step.
        noise = ctx.createBuffer(1, ctx.sampleRate, ctx.sampleRate);
        const data = noise.getChannelData(0);
        for (let i = 0; i < data.length; i++) data[i] = Math.random() * 2 - 1;
      }
      if (ctx.state === "suspended") void ctx.resume().catch(() => undefined);
    },
    get unlocked() {
      return ctx !== null;
    },
    setMuted(m) {
      muted = m;
      if (master) master.gain.value = m ? 0 : 0.6;
    },
    get muted() {
      return muted;
    },
    play(kind, gain = 1, pan = 0) {
      if (!ctx || !master || !noise || muted || gain <= 0.001 || ctx.state !== "running") return false;
      if (kind === "click" || kind === "step") {
        const t = now();
        if (t - windowStart >= 1) {
          windowStart = t;
          ticks = 0;
        }
        if (ticks >= MAX_TICKS_PER_S) return false;
        ticks += 1;
      }
      const c = ctx;
      const at = c.currentTime + 0.005;
      const dest = out(c, gain, pan);
      switch (kind) {
        case "click":
          burst(c, dest, at, 0.028, "bandpass", 3200 + Math.random() * 1800, 4, 0.35);
          break;
        case "step":
          burst(c, dest, at, 0.09, "lowpass", 320, 1, 0.5);
          break;
        case "ding":
          tone(c, dest, at, 1318.5, 0.9, 0.28);
          tone(c, dest, at, 2637, 0.5, 0.08);
          break;
        case "chime":
          tone(c, dest, at, 659.25, 0.7, 0.18, "triangle");
          tone(c, dest, at + 0.14, 830.6, 0.7, 0.16, "triangle");
          tone(c, dest, at + 0.28, 987.8, 1.0, 0.15, "triangle");
          break;
      }
      return true;
    },
    dispose() {
      if (ctx) void ctx.close().catch(() => undefined);
      ctx = null;
      master = null;
      noise = null;
    },
  };
}

let shared: OfficeAudio | null = null;

/** The one audio engine of the office (made on first use; it makes no context until unlocked). */
export function officeAudio(): OfficeAudio {
  shared ??= createOfficeAudio();
  return shared;
}

/** Tests replace the shared engine with one on a mock context. */
export function setOfficeAudio(a: OfficeAudio | null) {
  shared?.dispose();
  shared = a;
}

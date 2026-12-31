// One voice at a time (design v3, F5: a single playback queue for the whole app).
// Server audio is used when a real speech client is plugged in. With the offline FakeSpeech
// client the server returns silence, so the browser's own speech synthesis reads the text.
import { create } from "zustand";

import type { Lang } from "../i18n/format";

interface PlayerState {
  playingId: string | null;
  serverVoice: boolean;
  setServerVoice: (on: boolean) => void;
  /** Read text aloud. With a url and a real speech client, the server's audio is played. */
  say: (id: string, text: string, lang: Lang, rate?: number, url?: string | null) => void;
  stop: () => void;
}

let current: HTMLAudioElement | null = null;

function stopAll() {
  if (typeof window === "undefined") return;
  window.speechSynthesis?.cancel();
  if (current) {
    current.pause();
    current = null;
  }
}

export const usePlayer = create<PlayerState>((set, get) => ({
  playingId: null,
  serverVoice: false,
  setServerVoice: (serverVoice) => set({ serverVoice }),
  say: (id, text, lang, rate = 1, url) => {
    if (typeof window === "undefined") return;
    stopAll();
    if (get().playingId === id) {
      set({ playingId: null }); // pressing Listen again on the same item stops it
      return;
    }
    const done = () => {
      if (get().playingId === id) set({ playingId: null });
    };
    if (url && get().serverVoice && typeof Audio !== "undefined") {
      const audio = new Audio(url);
      audio.playbackRate = rate;
      audio.onended = audio.onerror = done;
      current = audio;
      set({ playingId: id });
      void audio.play().catch(done);
      return;
    }
    const synth = window.speechSynthesis;
    if (!synth || typeof SpeechSynthesisUtterance === "undefined") return;
    const u = new SpeechSynthesisUtterance(text);
    u.lang = lang === "hi" ? "hi-IN" : "en-IN";
    u.rate = rate;
    u.onend = u.onerror = done;
    set({ playingId: id });
    synth.speak(u);
  },
  stop: () => {
    stopAll();
    set({ playingId: null });
  },
}));

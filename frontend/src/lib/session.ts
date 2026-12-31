// Device-local settings and session (design v3, F6: UI state lives in one small store).
import { create } from "zustand";
import { persist } from "zustand/middleware";

import type { Lang } from "./i18n/format";

export type VoiceSpeed = 0.8 | 1 | 1.2;
export type TextSize = "normal" | "large" | "xlarge";

interface SessionState {
  language: Lang;
  token: string | null;
  founderId: string | null;
  businessId: string | null;
  voiceSpeed: VoiceSpeed;
  textSize: TextSize;
  setLanguage: (lang: Lang) => void;
  signIn: (founderId: string, token: string, businessId: string) => void;
  signOut: () => void;
  setVoiceSpeed: (s: VoiceSpeed) => void;
  setTextSize: (s: TextSize) => void;
}

export const useSession = create<SessionState>()(
  persist(
    (set) => ({
      language: "hi",
      token: null,
      founderId: null,
      businessId: null,
      voiceSpeed: 1,
      textSize: "normal",
      setLanguage: (language) => set({ language }),
      signIn: (founderId, token, businessId) => set({ founderId, token, businessId }),
      signOut: () => set({ founderId: null, token: null, businessId: null }),
      setVoiceSpeed: (voiceSpeed) => set({ voiceSpeed }),
      setTextSize: (textSize) => set({ textSize }),
    }),
    { name: "ff-session" },
  ),
);

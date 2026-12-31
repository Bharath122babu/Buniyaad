// Prefer on-device Whisper when installed. Otherwise use browser recognition if supported.
import type { VoiceInfo } from "../../../lib/api/runtime";

export type SttMode = "browser" | "whisper" | "none";

export function sttMode(hasRecognition: boolean, info: VoiceInfo | undefined, hasRecorder: boolean): SttMode {
  if (info?.whisper_available && hasRecorder) return "whisper";
  if (hasRecognition) return "browser";
  return "none";
}

/** The recognition language for her app language. */
export const speechLang = (lang: string) => (lang === "hi" ? "hi-IN" : "en-IN");

/** The best of the browser's voices for her language: an exact match, then the language alone; null for the default. */
export function pickVoice<V extends { lang: string }>(voices: readonly V[], lang: string): V | null {
  const want = speechLang(lang).toLowerCase();
  const base = want.slice(0, 2);
  return voices.find((v) => v.lang.toLowerCase() === want) ?? voices.find((v) => v.lang.toLowerCase().startsWith(base)) ?? null;
}

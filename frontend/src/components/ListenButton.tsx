import { useTranslation } from "react-i18next";

import { usePlayer } from "../lib/audio/player";
import { useSession } from "../lib/session";

// Every card and screen can be read aloud (design v3, F1). Pressing again stops it.
// `url` is the server's audio for the same text, played when a real speech client is plugged in.
export function ListenButton({ id, text, url }: { id: string; text: string; url?: string | null }) {
  const { t } = useTranslation();
  const language = useSession((s) => s.language);
  const rate = useSession((s) => s.voiceSpeed);
  const playing = usePlayer((s) => s.playingId === id);
  const say = usePlayer((s) => s.say);
  return (
    <button
      type="button"
      onClick={() => say(id, text, language, rate, url)}
      aria-pressed={playing}
      className="inline-flex min-h-12 min-w-12 shrink-0 items-center justify-center gap-1 rounded-full px-3 text-base font-medium
        text-green-800 hover:bg-green-50 focus-visible:outline-4 focus-visible:outline-green-600"
    >
      <span aria-hidden="true">{playing ? "■" : "🔊"}</span>
      <span>{playing ? t("app.stop") : t("app.listen")}</span>
    </button>
  );
}

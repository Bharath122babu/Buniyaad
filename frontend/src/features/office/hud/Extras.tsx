// More of the DOM over the 3D view: which camera is on, the arrow at the screen's edge that points
// to the nearest agent waiting for her, the intro's "press any key", and the card of graphics and
// sound settings (quality tier, sound on or off).
import { useTranslation } from "react-i18next";

import type { CamState } from "../player/camera";
import { QUALITY_SETTINGS, type QualitySetting, type QualityTier } from "../scene/quality";
import { useOffice } from "../state/store";
import { hudBtn } from "./Hud";

export function CameraChip({ camera, follow }: { camera: CamState; follow: string | null }) {
  const { t } = useTranslation();
  if (camera.mode === "first" || camera.mode === "intro") return null;
  return (
    <p role="status" className="pointer-events-none absolute left-3 top-3 rounded-lg bg-slate-900/85 px-3 py-1.5 text-sm font-semibold text-white">
      {camera.mode === "follow" ? t("office.camera.follow", { agent: follow ?? "" }) : t(`office.camera.${camera.mode}`)}
    </p>
  );
}

/** An arrow at the edge of the screen, toward the nearest agent waiting for her (when it is off screen); the player points it every frame. */
export function AttentionArrow() {
  const { t } = useTranslation();
  const attention = useOffice((s) => s.attention);
  if (!attention) return null;
  const label = t("office.attention", { agent: attention.agent });
  return (
    <div
      role="img"
      aria-label={label}
      title={label}
      data-angle={attention.angle.toFixed(2)}
      className="pointer-events-none absolute z-10 flex h-12 w-12 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full bg-amber-400/95 text-2xl font-black text-slate-900 shadow-lg ring-2 ring-white"
      style={{ left: `${attention.left}%`, top: `${attention.top}%` }}
    >
      <span aria-hidden="true" style={{ transform: `rotate(${attention.angle}rad)`, display: "inline-block" }}>
        ▲
      </span>
      <span aria-hidden="true" className="absolute -bottom-6 whitespace-nowrap rounded bg-slate-900/85 px-2 text-xs font-semibold text-white">
        {attention.agent}
      </span>
    </div>
  );
}

export function IntroHint() {
  const { t } = useTranslation();
  return (
    <div className="pointer-events-none absolute bottom-24 left-1/2 flex -translate-x-1/2 flex-col items-center gap-1 rounded-xl bg-slate-900/80 px-5 py-3 text-center text-white">
      <p className="text-xl font-bold">{t("office.camera.intro")}</p>
      <p className="text-sm text-slate-300">{t("office.intro.skip")}</p>
    </div>
  );
}

export interface SettingsCardProps {
  quality: QualitySetting;
  autoTier: QualityTier;
  muted: boolean;
  /** Agents' replies are spoken too (off by default). */
  voiceReplies?: boolean;
  onQuality: (q: QualitySetting) => void;
  onMuted: (m: boolean) => void;
  onVoiceReplies?: (v: boolean) => void;
  onClose: () => void;
}

export function SettingsCard({ quality, autoTier, muted, voiceReplies = false, onQuality, onMuted, onVoiceReplies, onClose }: SettingsCardProps) {
  const { t } = useTranslation();
  const name = (q: QualitySetting) => (q === "auto" ? t("office.settings.auto", { tier: t(`office.settings.${autoTier}`) }) : t(`office.settings.${q}`));
  return (
    <section aria-labelledby="office-settings" className="absolute right-3 top-14 w-[24rem] max-w-[90vw] rounded-2xl bg-slate-900/95 p-5 text-white shadow-xl ring-1 ring-white/20">
      <div className="mb-3 flex items-center justify-between">
        <h2 id="office-settings" className="text-lg font-bold">
          {t("office.settings.title")}
        </h2>
        <button type="button" className={hudBtn} onClick={onClose}>
          {t("office.settings.close")}
        </button>
      </div>
      <fieldset className="flex flex-col gap-1.5">
        <legend className="mb-1 text-sm font-semibold text-slate-300">{t("office.settings.quality")}</legend>
        {QUALITY_SETTINGS.map((q) => (
          <label key={q} className="flex items-center gap-2 text-sm">
            <input type="radio" name="office-quality" value={q} checked={quality === q} onChange={() => onQuality(q)} className="h-4 w-4 accent-amber-400" />
            {name(q)}
          </label>
        ))}
        <p className="mt-1 text-xs text-slate-400">{t("office.settings.hint")}</p>
      </fieldset>
      <fieldset className="mt-4 flex flex-col gap-1.5">
        <legend className="mb-1 text-sm font-semibold text-slate-300">{t("office.settings.sound")}</legend>
        <div className="flex gap-2">
          <button type="button" className={`${hudBtn} ${!muted ? "bg-amber-500 text-slate-900" : ""}`} aria-pressed={!muted} onClick={() => onMuted(false)}>
            {t("office.settings.on")}
          </button>
          <button type="button" className={`${hudBtn} ${muted ? "bg-amber-500 text-slate-900" : ""}`} aria-pressed={muted} onClick={() => onMuted(true)}>
            {t("office.settings.off")}
          </button>
        </div>
        <p className="text-xs text-slate-400">{t("office.settings.soundHint")}</p>
      </fieldset>
      {onVoiceReplies && (
        <fieldset className="mt-4 flex flex-col gap-1.5">
          <legend className="mb-1 text-sm font-semibold text-slate-300">{t("office.settings.voice")}</legend>
          <div className="flex gap-2">
            <button type="button" className={`${hudBtn} ${voiceReplies ? "bg-amber-500 text-slate-900" : ""}`} aria-pressed={voiceReplies} onClick={() => onVoiceReplies(true)}>
              {t("office.settings.on")}
            </button>
            <button type="button" className={`${hudBtn} ${!voiceReplies ? "bg-amber-500 text-slate-900" : ""}`} aria-pressed={!voiceReplies} onClick={() => onVoiceReplies(false)}>
              {t("office.settings.off")}
            </button>
          </div>
          <p className="text-xs text-slate-400">{t("office.settings.voiceHint")}</p>
        </fieldset>
      )}
    </section>
  );
}

import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";

import { Button } from "../../components/Button";
import { ErrorBanner } from "../../components/States";
import { api, ApiError } from "../../lib/api";
import { initI18n } from "../../lib/i18n";
import { useQueue } from "../../lib/offline/queue";
import { useSession, type TextSize, type VoiceSpeed } from "../../lib/session";

function Choice<T extends string | number>({ label, value, options, onChange }: { label: string; value: T; options: [T, string][]; onChange: (v: T) => void }) {
  return (
    <fieldset className="flex flex-col gap-2">
      <legend className="text-lg font-semibold">{label}</legend>
      <div className="grid grid-cols-3 gap-2">
        {options.map(([v, text]) => (
          <button
            key={String(v)}
            type="button"
            aria-pressed={v === value}
            onClick={() => onChange(v)}
            className={`min-h-12 rounded-2xl border-2 px-2 text-lg ${v === value ? "border-green-700 bg-green-700 text-white" : "border-gray-300 bg-white"}`}
          >
            {text}
          </button>
        ))}
      </div>
    </fieldset>
  );
}

// /settings — design v3, F4 "Settings": language, voice, text size, PIN, export, delete, sign out.
export function Settings() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const s = useSession();
  const queued = useQueue((q) => q.items.length);
  const [pin, setPin] = useState("");
  const [pinSaved, setPinSaved] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const savePin = useMutation({ mutationFn: () => api.setPin(pin), onSuccess: () => { setPin(""); setPinSaved(true); } });
  const exportAll = useMutation({
    mutationFn: async () => {
      const blob = await api.exportZip(s.businessId as string);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "founders-factory-export.zip";
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    },
  });
  const deleteAll = useMutation({
    mutationFn: () => api.deleteMe(),
    onSuccess: () => {
      s.signOut();
      navigate("/welcome", { replace: true });
    },
  });
  const error = savePin.error ?? exportAll.error ?? deleteAll.error;

  return (
    <section className="flex flex-col gap-5">
      <h1 className="text-2xl font-bold">{t("settings.title")}</h1>
      <Choice
        label={t("settings.language")}
        value={s.language}
        options={[["hi", "हिंदी"], ["en", "English"]]}
        onChange={(l) => {
          s.setLanguage(l);
          initI18n(l);
        }}
      />
      <Choice<VoiceSpeed> label={t("settings.speed")} value={s.voiceSpeed} options={[[0.8, t("settings.slow")], [1, t("settings.normal")], [1.2, t("settings.fast")]]} onChange={s.setVoiceSpeed} />
      <Choice<TextSize> label={t("settings.textSize")} value={s.textSize} options={[["normal", t("settings.normal")], ["large", t("settings.large")], ["xlarge", t("settings.xlarge")]]} onChange={s.setTextSize} />

      <form
        className="flex flex-col gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          if (/^\d{4,6}$/.test(pin)) savePin.mutate();
        }}
      >
        <label className="flex flex-col gap-1 text-lg">
          <span className="font-semibold">{t("settings.pin")}</span>
          <span className="text-base text-gray-600">{t("settings.pinHint")}</span>
          <input
            type="password"
            inputMode="numeric"
            autoComplete="new-password"
            maxLength={6}
            value={pin}
            onChange={(e) => setPin(e.target.value.replace(/\D/g, ""))}
            className="h-14 rounded-2xl border-2 border-gray-300 px-4 text-2xl tracking-widest"
          />
        </label>
        <Button type="submit" disabled={!/^\d{4,6}$/.test(pin) || savePin.isPending}>
          {t("common.save")}
        </Button>
        {pinSaved && <p role="status">{t("settings.pinSaved")}</p>}
      </form>

      <Link to="/offline" className="rounded-2xl bg-green-50 p-4 text-lg">
        📤 {t("settings.offline")} ({queued})
      </Link>
      <Button variant="secondary" icon="⬇" disabled={exportAll.isPending} onClick={() => exportAll.mutate()}>
        {t("settings.export")}
      </Button>
      {confirmDelete ? (
        <div className="flex flex-col gap-2 rounded-2xl bg-red-50 p-4">
          <p className="text-lg font-semibold">{t("settings.deleteConfirm")}</p>
          <Button variant="danger" disabled={deleteAll.isPending} onClick={() => deleteAll.mutate()}>
            {t("settings.deleteYes")}
          </Button>
          <Button variant="ghost" onClick={() => setConfirmDelete(false)}>
            {t("common.cancel")}
          </Button>
        </div>
      ) : (
        <Button variant="danger" icon="🗑" onClick={() => setConfirmDelete(true)}>
          {t("settings.delete")}
        </Button>
      )}
      <Button
        variant="ghost"
        onClick={() => {
          s.signOut();
          navigate("/welcome", { replace: true });
        }}
      >
        {t("settings.logout")}
      </Button>
      <Link to="/studio" className="text-center text-base text-gray-600 underline">
        {t("settings.studio")}
      </Link>
      {error && <ErrorBanner message={error instanceof ApiError ? error.message : t("errors.generic")} />}
    </section>
  );
}

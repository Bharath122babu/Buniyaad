import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";

import { Button } from "../../components/Button";
import { ListenButton } from "../../components/ListenButton";
import { initI18n } from "../../lib/i18n";
import type { Lang } from "../../lib/i18n/format";
import { usePlayer } from "../../lib/audio/player";
import { useSession } from "../../lib/session";

const LANGS: { code: Lang; label: string }[] = [
  { code: "hi", label: "हिन्दी" },
  { code: "en", label: "English" },
];

// /welcome — design v3, F4 "Welcome and consent".
export function Welcome() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const language = useSession((s) => s.language);
  const setLanguage = useSession((s) => s.setLanguage);
  const say = usePlayer((s) => s.say);

  function pick(code: Lang, label: string) {
    setLanguage(code);
    initI18n(code);
    say(`lang-${code}`, label, code);
  }

  return (
    <section className="flex flex-1 flex-col gap-6">
      <h1 className="text-2xl font-bold">{t("welcome.title")}</h1>
      <div role="radiogroup" aria-label={t("welcome.title")} className="grid grid-cols-2 gap-4">
        {LANGS.map(({ code, label }) => (
          <button
            key={code}
            type="button"
            role="radio"
            aria-checked={language === code}
            onClick={() => pick(code, label)}
            className={`min-h-24 rounded-2xl border-4 text-2xl font-bold focus-visible:outline-4 focus-visible:outline-green-600
              ${language === code ? "border-green-700 bg-green-50" : "border-gray-200 bg-white"}`}
          >
            {label}
          </button>
        ))}
      </div>
      <div className="flex items-start gap-2 rounded-2xl bg-green-50 p-4">
        <p className="flex-1 text-lg">{t("welcome.intro")}</p>
        <ListenButton id="welcome-intro" text={t("welcome.intro")} />
      </div>
      <Button wide className="mt-auto" onClick={() => navigate("/consent")}>
        {t("welcome.continue")}
      </Button>
    </section>
  );
}

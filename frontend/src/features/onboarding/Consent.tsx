import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";

import { Button } from "../../components/Button";
import { ErrorBanner } from "../../components/States";
import { api, ApiError } from "../../lib/api";
import { usePlayer } from "../../lib/audio/player";
import { useSession } from "../../lib/session";

// /consent — Agree records consent and creates her session and business:
// POST /v1/sessions, then POST /v1/businesses (design v3, F3 flow 1).
export function Consent() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const language = useSession((s) => s.language);
  const signIn = useSession((s) => s.signIn);
  const say = usePlayer((s) => s.say);
  const [expanded, setExpanded] = useState(false);

  const start = useMutation({
    mutationFn: async () => {
      const session = await api.createSession({ language });
      signIn(session.founder_id, session.token, ""); // token first, so the next call is authorised
      const biz = await api.createBusiness({ language });
      signIn(session.founder_id, session.token, biz.business_id);
    },
    onSuccess: () => navigate(sessionStorage.getItem("startProjects") ? "/projects" : "astra" in window ? "/launch" : "/talk", { replace: true }),
  });

  return (
    <section className="flex flex-1 flex-col gap-5">
      <h1 className="text-2xl font-bold">{t("consent.title")}</h1>
      <p className={`text-lg leading-relaxed ${expanded ? "" : "line-clamp-4"}`}>{t("consent.body")}</p>
      <div className="flex flex-wrap gap-3">
        <Button variant="secondary" icon="🔊" onClick={() => say("consent", t("consent.body"), language)}>
          {t("consent.play")}
        </Button>
        {!expanded && (
          <Button variant="ghost" onClick={() => setExpanded(true)}>
            {t("consent.readMore")}
          </Button>
        )}
      </div>
      {start.isError && (
        <ErrorBanner
          message={start.error instanceof ApiError ? start.error.message : t("errors.generic")}
          onRetry={() => start.mutate()}
        />
      )}
      <div className="mt-auto flex flex-col gap-3">
        <Button wide icon="✔" disabled={start.isPending} onClick={() => start.mutate()}>
          {start.isPending ? t("consent.working") : t("consent.agree")}
        </Button>
        <Button wide variant="ghost" onClick={() => navigate("/welcome", { replace: true })}>
          {t("consent.decline")}
        </Button>
      </div>
    </section>
  );
}

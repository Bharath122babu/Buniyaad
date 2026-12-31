// The Workbench's desktop frame: one header with its screens, like the Studio. Every screen needs
// the session header, so without a session the frame offers to start one (POST /v1/sessions).
import { Suspense } from "react";
import { useMutation } from "@tanstack/react-query";
import { NavLink, Outlet } from "react-router-dom";
import { useTranslation } from "react-i18next";

import { ErrorBanner } from "../../components/States";
import { api } from "../../lib/api";
import { useSession } from "../../lib/session";
import { registerAgentStrings } from "../agents/strings";
import { registerWorkbenchStrings } from "./strings";
import { Loading, errText, primaryBtn } from "./ui";

// The Workbench shows the agents' approval cards, whose words live with the agent screens.
import "./workbench.css";

registerAgentStrings();
registerWorkbenchStrings();

const TABS = [
  { to: "/workbench", key: "runs", end: true },
  { to: "/workbench/screen", key: "screen", end: false },
  { to: "/workbench/browser", key: "browser", end: false },
  { to: "/workbench/terminal", key: "terminal", end: false },
  { to: "/workbench/agents", key: "agents", end: false },
] as const;

const tab = ({ isActive }: { isActive: boolean }) =>
  `rounded-lg px-3 py-2 text-sm font-medium ${isActive ? "bg-green-50 text-green-800" : "text-gray-700 hover:bg-gray-50"}`;

function StartSession() {
  const { t } = useTranslation();
  const language = useSession((s) => s.language);
  const start = useMutation({
    mutationFn: () => api.createSession({ language }),
    onSuccess: (out) => {
      const s = useSession.getState();
      s.signIn(out.founder_id, out.token, s.businessId ?? "");
    },
  });
  return (
    <div className="flex max-w-xl flex-col items-start gap-3 rounded-xl border border-gray-200 bg-green-50 p-6">
      <p>{t("workbench.noSession")}</p>
      <button type="button" className={primaryBtn} disabled={start.isPending} onClick={() => start.mutate()}>
        {t("workbench.startSession")}
      </button>
      {start.isError && <ErrorBanner message={errText(start.error, t("errors.generic"))} />}
    </div>
  );
}

export function WorkbenchLayout() {
  const { t } = useTranslation();
  const token = useSession((s) => s.token);
  return (
    <div className="min-h-dvh bg-white text-gray-900">
      <header className="flex flex-wrap items-center gap-2 border-b border-gray-200 px-6 py-3">
        <span className="mr-2 font-bold text-green-800">{t("workbench.title")}</span>
        <nav aria-label={t("workbench.title")} className="flex flex-wrap gap-1">
          {TABS.map((x) => (
            <NavLink key={x.to} to={x.to} end={x.end} className={tab}>
              {t(`workbench.nav.${x.key}`)}
            </NavLink>
          ))}
        </nav>
        <span className="ml-auto flex gap-1">
          <NavLink to="/office" className={tab}>
            {t("workbench.nav.office")}
          </NavLink>
          <NavLink to="/studio" className={tab}>
            {t("workbench.nav.studio")}
          </NavLink>
          <NavLink to="/home" className={tab}>
            {t("workbench.nav.app")}
          </NavLink>
        </span>
      </header>
      <main className="mx-auto flex max-w-7xl flex-col gap-4 p-6">
        {token === null ? (
          <StartSession />
        ) : (
          <Suspense fallback={<Loading />}>
            <Outlet />
          </Suspense>
        )}
      </main>
    </div>
  );
}

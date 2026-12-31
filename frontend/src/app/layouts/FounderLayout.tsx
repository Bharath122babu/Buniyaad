import { Suspense } from "react";
import { NavLink, Outlet } from "react-router-dom";
import { useTranslation } from "react-i18next";

import { Skeleton } from "../../components/States";

// Desktop layout (v6): a left sidebar with the screens, the 3D office first, and wide content up
// to 1200 px. The app is for PCs and laptops, 1280 px wide and up.
const LINKS = [
  { to: "/office", key: "nav.office", icon: "🏢" },
  { to: "/home", key: "nav.home", icon: "🏠" },
  { to: "/talk", key: "nav.talk", icon: "💬" },
  { to: "/hisaab", key: "nav.hisaab", icon: "📒" },
  { to: "/checks", key: "nav.checks", icon: "✔" },
  { to: "/agents", key: "nav.agents", icon: "✦" },
  { to: "/settings", key: "nav.settings", icon: "⚙" },
] as const;

export function FounderLayout() {
  const { t } = useTranslation();
  return (
    <div className="flex min-h-dvh bg-white">
      <aside className="sticky top-0 flex h-dvh w-60 shrink-0 flex-col gap-4 border-r border-gray-200 bg-gray-50 px-3 py-5">
        <span className="px-3 text-xl font-bold text-green-800">{t("app.name")}</span>
        <nav aria-label="main" className="flex flex-col gap-1">
          {LINKS.map((l) => (
            <NavLink
              key={l.to}
              to={l.to}
              aria-label={t(l.key)}
              className={({ isActive }) =>
                `flex min-h-12 items-center gap-3 rounded-xl px-3 text-base font-medium ${isActive ? "bg-green-100 text-green-900" : "text-gray-700 hover:bg-gray-100"}`
              }
            >
              <span aria-hidden="true" className="w-6 text-center text-xl">
                {l.icon}
              </span>
              {t(l.key)}
            </NavLink>
          ))}
        </nav>
      </aside>
      <main className="min-w-0 flex-1 px-10 py-8">
        <div className="mx-auto w-full max-w-[1200px]">
          {/* Lazy screens (the agents) load inside the layout, so the sidebar stays put. */}
          <Suspense fallback={<Skeleton />}>
            <Outlet />
          </Suspense>
        </div>
      </main>
    </div>
  );
}

/** Screens without the sidebar: welcome and consent, centred and wide enough for a desktop. */
export function BareLayout() {
  return (
    <div className="mx-auto flex min-h-dvh w-full max-w-3xl flex-col bg-white px-8 py-10">
      <Outlet />
    </div>
  );
}

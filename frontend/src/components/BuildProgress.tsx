import { useTranslation } from "react-i18next";

import type { RebuildPlan } from "../lib/api/types";
import type { BuildRun } from "../lib/build/useBuildRun";

const ASSET_NODES = ["A1", "A2", "A3", "A4", "A5"] as const;
const KIND_OF: Record<string, string> = { A1: "price_board", A2: "catalog", A3: "plan_30_day", A4: "loan_report", A5: "voice_summary" };

/** The five things she gets, each ticking over as the build reaches it (design v3, F3 flow 3). */
export function BuildProgress({ run }: { run: BuildRun }) {
  const { t } = useTranslation();
  return (
    <section aria-live="polite" className="flex flex-col gap-2 rounded-2xl bg-green-50 p-4">
      <h2 className="text-xl font-bold">{run.status === "done" ? t("build.done") : t("build.title")}</h2>
      <ul className="flex flex-col gap-2">
        {ASSET_NODES.map((n) => {
          const s = run.nodes[n];
          const label =
            s === undefined || s === "running"
              ? t("build.running")
              : s === "waiting"
                ? t("build.waiting")
                : s === "blocked" || s === "failed"
                  ? t("build.blocked")
                  : t("build.ready");
          const icon = s === undefined || s === "running" ? "⏳" : s === "blocked" || s === "failed" || s === "waiting" ? "⚠" : "✔";
          return (
            <li key={n} className="flex items-center justify-between rounded-xl bg-white px-3 py-2 text-lg">
              <span>{t(`kit.${KIND_OF[n]}`)}</span>
              <span>
                <span aria-hidden="true">{icon}</span> {run.status === "idle" ? "" : label}
              </span>
            </li>
          );
        })}
      </ul>
      {run.status === "done" && run.stats && (
        <p className="text-base text-gray-700">{t("build.rebuiltCount", { rebuilt: run.stats.rebuilt, reused: run.stats.reused })}</p>
      )}
      {run.status === "failed" && <p role="alert" className="text-red-800">{t("build.failed")}</p>}
    </section>
  );
}

/** What a change will remake and what it keeps, before she says go (design v3, F4 "Change"). */
export function RebuildPlanView({ plan }: { plan: RebuildPlan }) {
  const { t } = useTranslation();
  const name = (n: string) => (KIND_OF[n] ? t(`kit.${KIND_OF[n]}`) : (plan.names[n] ?? n));
  const remade = plan.assets_up_to;
  const kept = plan.assets_reused;
  return (
    <div className="grid grid-cols-1 gap-3">
      <div className="rounded-2xl bg-gray-100 p-3">
        <p className="font-semibold">{t("build.willRebuild")}</p>
        <ul className="list-disc pl-5 text-lg">
          {remade.length === 0 ? <li>—</li> : remade.map((n) => <li key={n}>{name(n)}</li>)}
        </ul>
      </div>
      <div className="rounded-2xl bg-gray-100 p-3">
        <p className="font-semibold">{t("build.willReuse")}</p>
        <ul className="list-disc pl-5 text-lg">
          {kept.length === 0 ? <li>—</li> : kept.map((n) => <li key={n}>{name(n)}</li>)}
        </ul>
      </div>
    </div>
  );
}

import { useMutation } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";

import { Button } from "../../components/Button";
import { ListenButton } from "../../components/ListenButton";
import { EmptyState, ErrorBanner, Skeleton } from "../../components/States";
import { api, ApiError } from "../../lib/api";
import { useRefreshBusiness, useTests } from "../../lib/api/queries";
import type { TestResult } from "../../lib/api/types";
import { formatPaise } from "../../lib/i18n/format";
import { useSession } from "../../lib/session";

// /checks — design v3, F4 "Checks": each plan number tested against her real sales.
// A red check offers to use the real number or keep hers; nothing changes without her yes.
export function Checks() {
  const { t } = useTranslation();
  const businessId = useSession((s) => s.businessId) as string;
  const lang = useSession((s) => s.language);
  const q = useTests(businessId);
  const refresh = useRefreshBusiness();

  const decide = useMutation({
    mutationFn: ({ patchId, approve }: { patchId: string; approve: boolean }) =>
      api.decide(patchId, { decision: approve ? "approve" : "reject", confirm_warnings: true, reason: approve ? null : "keep_my_number" }),
    onSuccess: async (out) => {
      if (out.patch.status === "approved") await api.startBuild(businessId);
      void refresh(businessId);
    },
  });

  if (q.isPending) return <Skeleton />;
  if (q.isError) return <ErrorBanner message={t("errors.generic")} onRetry={() => q.refetch()} />;

  const { tests, proposals, scale } = q.data;
  const fmt = (x: TestResult, v: number | null) => (v === null ? "—" : x.metric === "avg_daily_sales" ? formatPaise(Math.round(v), lang) : String(Math.round(v * 10) / 10));
  const anyData = tests.some((x) => x.days_of_data > 0);

  return (
    <section className="flex flex-col gap-4">
      <h1 className="text-2xl font-bold">{t("checks.title")}</h1>
      {!anyData && <EmptyState id="checks-empty" text={t("checks.empty")} />}

      <ul className="flex flex-col gap-3">
        {tests.map((x) => {
          const proposal = proposals.find((p) => p.assumption_id === x.assumption_id);
          const tone = x.status === "green" ? "border-2 border-green-700 bg-green-50" : x.status === "red" ? "border-2 border-red-700 bg-red-50" : "border border-gray-200 bg-white";
          const word = x.status === "green" ? t("checks.green") : x.status === "red" ? t("checks.red") : t("checks.insufficient");
          const max = Math.max(x.planned, ...x.series.map((s) => s.value), 1);
          return (
            <li key={x.assumption_id} className={`flex flex-col gap-2 rounded-2xl p-4 ${tone}`}>
              <div className="flex items-start justify-between gap-2">
                <p className="text-lg font-semibold">{x.label}</p>
                <ListenButton id={`check-${x.assumption_id}`} text={`${x.label}. ${t("checks.planned")} ${fmt(x, x.planned)}. ${t("checks.observed")} ${fmt(x, x.observed)}. ${word}.`} />
              </div>
              <p className="text-lg">
                {t("checks.planned")}: <strong>{fmt(x, x.planned)}</strong> · {t("checks.observed")}: <strong>{fmt(x, x.observed)}</strong>
              </p>
              <p className="text-base">
                {x.status === "green" ? "✔" : x.status === "red" ? "⚠" : "…"} {word} · {t("checks.daysOfData", { days: x.days_of_data, min: x.min_days })}
              </p>
              {x.series.length > 0 && (
                <div className="flex h-16 items-end gap-1" aria-hidden="true">
                  {x.series.map((s) => (
                    <div key={s.date} title={s.date} className={`flex-1 rounded-t ${s.value >= x.planned ? "bg-green-700" : "bg-red-700"}`} style={{ height: `${(s.value / max) * 100}%` }} />
                  ))}
                </div>
              )}
              {x.snoozed_until && <p className="text-base text-gray-600">{t("checks.snoozed", { date: x.snoozed_until.slice(0, 10) })}</p>}
              {proposal && !x.snoozed_until && (
                <div className="flex flex-col gap-2 rounded-xl bg-white p-3">
                  <p className="font-semibold">{t("checks.proposal")}</p>
                  <Button wide disabled={decide.isPending} onClick={() => decide.mutate({ patchId: proposal.patch_id, approve: true })}>
                    {t("checks.useObserved")}
                  </Button>
                  <Button wide variant="secondary" disabled={decide.isPending} onClick={() => decide.mutate({ patchId: proposal.patch_id, approve: false })}>
                    {t("checks.keepMine")}
                  </Button>
                </div>
              )}
            </li>
          );
        })}
      </ul>

      <div className="rounded-2xl bg-green-50 p-4">
        <p className="text-lg font-semibold">{t("checks.scale")}</p>
        <p className="text-lg">{scale.unlocked ? t("checks.scaleOpen") : t("checks.scaleLocked", { needed: scale.needs_green_days })}</p>
      </div>
      {decide.error && <ErrorBanner message={decide.error instanceof ApiError ? decide.error.message : t("errors.generic")} />}
    </section>
  );
}

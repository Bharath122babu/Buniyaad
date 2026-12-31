import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";

import { ListenButton } from "../../components/ListenButton";
import { NumberWithSource } from "../../components/Provenance";
import { EmptyState, ErrorBanner, Skeleton } from "../../components/States";
import { useAssets, useBusiness, useLedger, useTests } from "../../lib/api/queries";
import type { AssetSummary } from "../../lib/api/types";
import { formatPaise } from "../../lib/i18n/format";
import { useQueue } from "../../lib/offline/queue";
import { useSession } from "../../lib/session";

const ICON: Record<AssetSummary["kind"], string> = {
  price_board: "🪧",
  catalog: "📱",
  plan_30_day: "🗓",
  loan_report: "🏦",
  voice_summary: "🔊",
};

const linkBtn = "flex min-h-12 items-center justify-center gap-2 rounded-2xl px-4 text-lg font-semibold";

// /home — design v3, F4 "Home": health strip, today card, the five kit tiles,
// and the doors to change, what-if and schemes.
export function Home() {
  const { t } = useTranslation();
  const businessId = useSession((s) => s.businessId);
  const lang = useSession((s) => s.language);
  const q = useBusiness(businessId);
  const assets = useAssets(businessId);
  const ledger = useLedger(businessId);
  const tests = useTests(businessId);
  const queued = useQueue((s) => s.items.filter((i) => i.businessId === businessId).length);

  if (q.isPending) return <Skeleton />;
  if (q.isError) return <ErrorBanner message={t("errors.generic")} onRetry={() => q.refetch()} />;

  const { missing_fields, latest_build, building } = q.data;
  if (!latest_build) {
    return (
      <EmptyState
        id="home-empty"
        text={missing_fields.length > 0 ? t("home.empty") : t("talk.ready")}
        action={
          <Link to="/talk" className={`${linkBtn} bg-green-700 text-white`}>
            {missing_fields.length > 0 ? t("home.toTalk") : t("build.start")}
          </Link>
        }
      />
    );
  }

  const d = latest_build.derived;
  const today = ledger.data?.today;
  const todayDone = (ledger.data?.entries ?? []).some((e) => e.date === today && e.status === "confirmed");
  const red = (tests.data?.tests ?? []).filter((x) => x.status === "red").length;
  const summary = d.voice_summary;
  const runway =
    d.runway?.self_sustaining ? t("home.selfSustaining") : d.runway?.months != null ? `${d.runway.months} ${t("common.months")}` : t("common.notEnough");

  return (
    <section className="flex flex-col gap-4">
      <div className="flex items-center justify-between gap-2">
        <h1 className="text-2xl font-bold">{t("home.title")}</h1>
        {summary?.speech_text && <ListenButton id="home-summary" text={summary.speech_text} url={summary.audio_blob ? `/v1/audio/${summary.audio_blob}` : null} />}
      </div>

      {building && (
        <p role="status" className="rounded-2xl bg-gray-100 p-3 text-lg">
          ⏳ {t("home.building")}
        </p>
      )}
      {queued > 0 && (
        <Link to="/offline" className="rounded-2xl bg-gray-100 p-3 text-lg font-medium">
          📤 {t("home.pending", { count: queued })}
        </Link>
      )}

      <h2 className="text-lg font-semibold text-gray-700">{t("home.health")}</h2>
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        {d.monthly_pnl && <NumberWithSource label={t("home.profit")} value={formatPaise(d.monthly_pnl.profit, lang)} target={{ path: "/derived/monthly_pnl/profit" }} />}
        {d.startup_budget && <NumberWithSource label={t("home.startCost")} value={formatPaise(d.startup_budget.total, lang)} target={{ path: "/derived/startup_budget/total" }} />}
        {d.breakeven?.units_per_day != null && (
          <NumberWithSource label={t("home.breakeven")} value={`${d.breakeven.units_per_day} ${t("common.perDay")}`} target={{ path: "/derived/breakeven/units_per_day" }} />
        )}
        {d.runway && <NumberWithSource label={t("home.runway")} value={runway} target={{ path: "/derived/runway/months" }} />}
      </div>

      <Link to="/hisaab" className={`rounded-2xl p-4 text-lg ${todayDone ? "border-2 border-green-700 bg-green-50" : "bg-green-50"}`}>
        <span className="block text-base text-gray-600">{t("home.today")}</span>
        <span className="font-semibold">{todayDone ? `✔ ${t("home.todayDone")}` : `📒 ${t("home.todayPending")}`}</span>
      </Link>
      {red > 0 && (
        <Link to="/checks" className="rounded-2xl bg-red-50 p-4 text-lg font-semibold text-red-900">
          ⚠ {t("home.checksRed", { count: red })}
        </Link>
      )}

      <h2 className="text-lg font-semibold text-gray-700">{t("home.assets")}</h2>
      {assets.isPending ? (
        <Skeleton lines={2} />
      ) : (
        <ul className="grid grid-cols-2 gap-3 lg:grid-cols-3">
          {(assets.data?.assets ?? []).map((a) => (
            <li key={a.kind}>
              <Link to={`/kit/${a.kind}`} className="flex h-full flex-col gap-1 rounded-2xl bg-green-50 p-3">
                <span aria-hidden="true" className="text-3xl">{ICON[a.kind]}</span>
                <span className="text-lg font-semibold">{t(`kit.${a.kind}`)}</span>
                <span className={`text-sm ${a.status === "ready" ? "text-green-800" : "text-gray-700"}`}>{statusLabel(a.status, t)}</span>
              </Link>
            </li>
          ))}
        </ul>
      )}

      <div className="grid grid-cols-1 gap-2 lg:grid-cols-3">
        <Link to="/change" className={`${linkBtn} border-2 border-green-700 bg-white text-green-800`}>✏ {t("home.somethingChanged")}</Link>
        <Link to="/whatif" className={`${linkBtn} border-2 border-green-700 bg-white text-green-800`}>🔀 {t("home.whatIf")}</Link>
        <Link to="/schemes" className={`${linkBtn} border-2 border-green-700 bg-white text-green-800`}>🏛 {t("home.schemes")}</Link>
      </div>
    </section>
  );
}

export function statusLabel(status: AssetSummary["status"], t: (k: string) => string): string {
  return { ready: t("kit.ready"), needs_review: t("kit.needsReview"), blocked: t("kit.blocked"), not_built: t("kit.notBuilt") }[status];
}

// The v4 agent screens (docs/BUILD_CONTRACT.md, "Frontend"): Ask, Goal, Approvals and System.
// One lazy chunk: none of this, its strings or its client is in the founder app's first load.
import { memo, useCallback, useState, type ReactNode } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useTranslation } from "react-i18next";

import { Button } from "../../components/Button";
import { EmptyState, ErrorBanner, Skeleton } from "../../components/States";
import { ApiError } from "../../lib/api/client";
import {
  agentsApi,
  isFinished,
  sendLink,
  type AgentProfile,
  type AgentTool,
  type GoalEvent,
  type GoalStatus,
  type PlanStep,
  type StepStatus,
  type ToolTier,
} from "../../lib/api/agents";
import type { Lang } from "../../lib/i18n/format";
import { useSession } from "../../lib/session";
import { ApprovalCard } from "./ApprovalCard";
import { agentKeys, useAgentStatus, useApprovedApprovals, useGoal, useGoals, usePendingApprovals, useProfiles, useTools } from "./queries";
import { registerAgentStrings } from "./strings";
import { MAX_EVENTS, useGoalEvents } from "./useGoalEvents";

registerAgentStrings();

/** Goals the offline (scripted) agents can carry out end to end; sent exactly as written. */
export const EXAMPLE_GOALS = [
  "Should I rent a stall at the weekly market?",
  "Aaj 25 thali biki, 300 ka gas bhara",
  "Which schemes can I apply for?",
  "Draft a reorder message to my supplier",
  "How did this week go?",
] as const;

const LOCALE: Record<Lang, string> = { hi: "hi-IN", en: "en-IN" };
const errMessage = (e: unknown, fallback: string) => (e instanceof ApiError ? e.message : fallback);
const backLink = "flex min-h-12 items-center self-start text-lg font-medium text-green-800 underline";

function useNumber() {
  const lang = useSession((s) => s.language);
  return (n: number) => new Intl.NumberFormat(LOCALE[lang], { numberingSystem: "latn" }).format(n);
}

function StatusChip({ status }: { status: GoalStatus }) {
  const { t } = useTranslation();
  const tone =
    status === "done"
      ? "bg-green-700 text-white"
      : status === "failed"
        ? "border border-red-700 bg-red-50 text-red-800"
        : status === "waiting"
          ? "border-2 border-green-700 bg-white text-green-800"
          : "bg-gray-100 text-gray-800";
  return <span className={`inline-block shrink-0 rounded-full px-3 py-1 text-sm font-semibold ${tone}`}>{t(`agents.status.${status}`)}</span>;
}

function StepChip({ status }: { status: StepStatus }) {
  const { t } = useTranslation();
  const tone =
    status === "done" ? "bg-green-700 text-white" : status === "failed" ? "border border-red-700 bg-red-50 text-red-800" : "bg-gray-100 text-gray-800";
  return <span className={`inline-block shrink-0 rounded-full px-3 py-1 text-sm font-semibold ${tone}`}>{t(`agents.stepStatus.${status}`)}</span>;
}

// ---- /agents ----------------------------------------------------------------------------------

/** /agents — one box for a goal, one-tap examples, and the recent goals of this business. */
export function AgentAsk() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const businessId = useSession((s) => s.businessId) ?? "";
  const goals = useGoals(businessId);
  const approvals = usePendingApprovals();
  const [text, setText] = useState("");

  const ask = useMutation({
    mutationFn: (goal: string) => agentsApi.createGoal(businessId, goal),
    onSuccess: (g) => {
      void qc.invalidateQueries({ queryKey: agentKeys.goals(businessId) });
      navigate(`/agents/goals/${encodeURIComponent(g.goal_id)}`);
    },
  });
  const pending = approvals.data?.length ?? 0;

  return (
    <section className="flex flex-col gap-4">
      <h1 className="text-2xl font-bold">{t("agents.title")}</h1>
      <p className="text-lg">{t("agents.intro")}</p>

      <form
        className="flex flex-col gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          const v = text.trim();
          if (v) ask.mutate(v);
        }}
      >
        <label className="flex flex-col gap-1 text-lg">
          <span className="font-semibold">{t("agents.label")}</span>
          <textarea
            value={text}
            onChange={(e) => setText(e.target.value)}
            rows={3}
            maxLength={2000}
            className="rounded-2xl border-2 border-gray-300 bg-white p-3 text-lg"
          />
        </label>
        <Button type="submit" wide icon="✦" disabled={ask.isPending || !text.trim()}>
          {ask.isPending ? t("agents.sending") : t("agents.submit")}
        </Button>
      </form>
      {ask.isError && <ErrorBanner message={errMessage(ask.error, t("errors.generic"))} />}

      <div className="flex flex-col gap-2">
        <h2 className="text-lg font-semibold text-gray-700">{t("agents.examples")}</h2>
        <ul className="flex flex-col gap-2">
          {EXAMPLE_GOALS.map((ex) => (
            <li key={ex}>
              <Button wide variant="secondary" className="py-2" disabled={ask.isPending} onClick={() => ask.mutate(ex)}>
                {ex}
              </Button>
            </li>
          ))}
        </ul>
      </div>

      <div className="grid grid-cols-2 gap-2">
        <Link to="/agents/approvals" className="flex min-h-12 items-center justify-center rounded-2xl border-2 border-green-700 px-3 text-lg font-semibold text-green-800 hover:bg-green-50">
          {t("agents.approvalsLink")}
          {pending > 0 ? ` (${pending})` : ""}
        </Link>
        <Link to="/agents/system" className="flex min-h-12 items-center justify-center rounded-2xl border-2 border-green-700 px-3 text-lg font-semibold text-green-800 hover:bg-green-50">
          {t("agents.systemLink")}
        </Link>
      </div>

      <h2 className="text-lg font-semibold text-gray-700">{t("agents.recent")}</h2>
      {goals.isPending ? (
        <Skeleton lines={2} />
      ) : goals.isError ? (
        <ErrorBanner message={errMessage(goals.error, t("errors.generic"))} onRetry={() => void goals.refetch()} />
      ) : goals.data.length === 0 ? (
        <p className="text-lg text-gray-700">{t("agents.noGoals")}</p>
      ) : (
        <ul className="flex flex-col gap-2">
          {goals.data.map((g) => (
            <li key={g.goal_id}>
              <Link to={`/agents/goals/${encodeURIComponent(g.goal_id)}`} className="flex flex-col gap-1 rounded-2xl bg-green-50 p-3 hover:bg-green-100">
                <span className="flex items-start justify-between gap-2">
                  <span className="text-lg font-semibold">{g.text}</span>
                  <StatusChip status={g.status} />
                </span>
                {g.answer_preview && <span className="line-clamp-2 text-base text-gray-700">{g.answer_preview}</span>}
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

// ---- /agents/goals/:goalId -------------------------------------------------------------------

/** /agents/goals/:goalId — keyed by id, so moving to another goal starts a fresh timeline. */
export function AgentGoal() {
  const { goalId = "" } = useParams();
  return <GoalView key={goalId} goalId={goalId} />;
}

function GoalView({ goalId }: { goalId: string }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const num = useNumber();
  const goal = useGoal(goalId);
  const approvals = usePendingApprovals();
  // Approved items of this goal carry the link that sends an approved message; read only when the goal has any.
  const approved = useApprovedApprovals((goal.data?.approvals.length ?? 0) > 0);
  const status = goal.data?.status;
  const finished = status ? isFinished(status) : false;
  const waiting = status === "waiting";

  // New events mean the goal moved on: read it again (joining a read already in flight).
  const onBatch = useCallback(
    (batch: GoalEvent[]) => {
      void qc.invalidateQueries({ queryKey: agentKeys.goal(goalId) }, { cancelRefetch: false });
      if (batch.some((e) => e.kind === "approval_requested" || e.kind === "approval_decided")) {
        void qc.invalidateQueries({ queryKey: agentKeys.approvals }, { cancelRefetch: false });
      }
      if (batch.some((e) => e.kind === "goal_finished")) void qc.invalidateQueries({ queryKey: ["agents", "goals"] });
    },
    [qc, goalId],
  );
  const events = useGoalEvents(goalId, { goalFinished: finished, slow: waiting, onBatch });

  const cancel = useMutation({
    mutationFn: () => agentsApi.cancel(goalId),
    onSuccess: () => void qc.invalidateQueries({ queryKey: agentKeys.goal(goalId) }),
  });

  if (goal.isPending) return <Skeleton />;
  if (goal.isError) {
    return (
      <section className="flex flex-col gap-4">
        <Link to="/agents" className={backLink}>← {t("agents.back")}</Link>
        <ErrorBanner message={errMessage(goal.error, t("errors.generic"))} onRetry={() => void goal.refetch()} />
      </section>
    );
  }

  const g = goal.data;
  const mine = (approvals.data ?? []).filter((a) => a.goal_id === goalId);
  const ready = (approved.data ?? []).filter((a) => a.goal_id === goalId && sendLink(a) !== null);
  const steps = g.plan?.steps ?? [];
  // A goal she cancelled is not an error, whatever the server put in `error`.
  // The detail never says "cancelling" itself, so a requested cancel reads as stopping too.
  const shown: GoalStatus = g.cancel_requested && !finished ? "cancelling" : g.status;
  const stopped = shown === "cancelled" || shown === "cancelling";

  return (
    <section className="flex flex-col gap-4">
      <Link to="/agents" className={backLink}>← {t("agents.back")}</Link>
      <div className="flex items-start justify-between gap-2">
        <h1 className="text-2xl font-bold">{t("agents.goal")}</h1>
        <StatusChip status={shown} />
      </div>
      <p className="rounded-2xl bg-green-50 p-4 text-lg">{g.text}</p>

      {!finished && shown !== "cancelling" && (
        <Button wide variant="secondary" icon="✕" disabled={cancel.isPending} onClick={() => cancel.mutate()}>
          {t("agents.cancel")}
        </Button>
      )}
      {cancel.isError && <ErrorBanner message={errMessage(cancel.error, t("errors.generic"))} />}
      {g.status === "cancelled" && <p className="rounded-2xl bg-gray-100 p-4 text-lg text-gray-800">{t("agents.cancelledNote")}</p>}
      {g.error && !stopped && (
        <p role="alert" className="rounded-2xl bg-red-50 p-4 text-lg text-red-900">
          {t("agents.error")}: {g.error}
        </p>
      )}

      {mine.length > 0 && (
        <div className="flex flex-col gap-2">
          <h2 className="text-lg font-semibold text-gray-700">{t("agents.approvals.forGoal")}</h2>
          {mine.map((a) => (
            <ApprovalCard key={a.approval_id} approval={a} />
          ))}
        </div>
      )}

      {ready.length > 0 && (
        <div className="flex flex-col gap-2">
          <h2 className="text-lg font-semibold text-gray-700">{t("agents.approvals.readyToSend")}</h2>
          {ready.map((a) => (
            <ApprovalCard key={a.approval_id} approval={a} />
          ))}
        </div>
      )}

      {g.answer && (
        <div className="flex flex-col gap-1 rounded-2xl border-2 border-green-700 bg-green-50 p-4">
          <h2 className="text-lg font-semibold text-green-800">{t("agents.answer")}</h2>
          <p className="whitespace-pre-wrap break-words text-lg">{g.answer.text}</p>
        </div>
      )}

      <h2 className="text-lg font-semibold text-gray-700">{t("agents.plan")}</h2>
      {steps.length === 0 ? <p className="text-lg text-gray-700">{t("agents.noPlan")}</p> : <Steps steps={steps} />}

      <h2 className="text-lg font-semibold text-gray-700">{t("agents.usage")}</h2>
      <dl className="grid grid-cols-2 gap-2 rounded-2xl bg-green-50 p-4 text-base">
        <dt className="text-gray-700">{t("agents.tokensIn")}</dt>
        <dd className="text-right font-semibold">{num(g.usage.tokens_in)}</dd>
        <dt className="text-gray-700">{t("agents.tokensOut")}</dt>
        <dd className="text-right font-semibold">{num(g.usage.tokens_out)}</dd>
        <dt className="text-gray-700">{t("agents.toolCalls")}</dt>
        <dd className="text-right font-semibold">{num(g.usage.tool_calls)}</dd>
        <dt className="text-gray-700">{t("agents.modelCalls")}</dt>
        <dd className="text-right font-semibold">{num(g.usage.model_calls)}</dd>
      </dl>

      <Timeline events={events.events} total={events.total} finished={events.finished} error={events.error} slow={waiting} />
    </section>
  );
}

function Steps({ steps }: { steps: PlanStep[] }) {
  const { t } = useTranslation();
  return (
    <ol className="flex flex-col gap-2">
      {steps.map((s, i) => (
        <li key={s.step_id} className="flex flex-col gap-2 rounded-2xl border border-gray-200 bg-white p-3">
          <div className="flex items-start justify-between gap-2">
            <p className="text-base font-semibold text-green-800">
              {i + 1}. {s.agent}
            </p>
            <StepChip status={s.status} />
          </div>
          <p className="text-lg">{s.instruction}</p>
          <p className="text-sm text-gray-600">{t("agents.attempts", { count: s.attempts })}</p>
          {s.verification && s.verification.checks.length > 0 && (
            <div>
              <p className="text-base font-semibold">{t("agents.checks")}</p>
              <ul className="flex flex-col gap-1">
                {s.verification.checks.map((c) => (
                  <li key={c.name} className={`rounded-lg px-3 py-2 text-base ${c.passed ? "bg-green-50" : "bg-red-50 text-red-900"}`}>
                    <span aria-hidden="true">{c.passed ? "✔ " : "✕ "}</span>
                    <span className="sr-only">{c.passed ? t("agents.passed") : t("agents.failed")}: </span>
                    <span className="font-medium">{c.name}</span>
                    {c.detail ? <span className="text-gray-700"> — {c.detail}</span> : null}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </li>
      ))}
    </ol>
  );
}

// Keys of an event's data worth a word in the timeline, in the order they are shown.
const SUMMARY_KEYS = ["tool", "name", "status", "passed", "reason", "message", "detail", "error", "text"] as const;

export function summarizeEvent(data: Record<string, unknown> | null | undefined): string {
  if (!data) return "";
  const parts = SUMMARY_KEYS.flatMap((k) => {
    const v = data[k];
    if (v === undefined || v === null || typeof v === "object") return [];
    return [k === "passed" ? (v ? "✔" : "✕") : String(v)];
  });
  const s = parts.length > 0 ? parts.join(" · ") : Object.keys(data).length > 0 ? JSON.stringify(data) : "";
  return s.length > 200 ? `${s.slice(0, 199)}…` : s;
}

// The server writes UTC times without a zone ("2026-12-29T09:00:00.123456"); read those as UTC.
function clock(at: string, lang: Lang): string {
  const d = new Date(/(Z|[+-]\d\d:?\d\d)$/i.test(at) ? at : `${at}Z`);
  return Number.isNaN(d.getTime()) ? at : d.toLocaleTimeString(LOCALE[lang], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

// Rows are memoised on the event object, which never changes once appended, so a new poll
// renders only the new rows.
const EventRow = memo(function EventRow({ e, lang }: { e: GoalEvent; lang: Lang }) {
  const { t } = useTranslation();
  const summary = summarizeEvent(e.data);
  return (
    <li className="flex flex-col rounded-lg border border-gray-200 bg-white px-3 py-2 text-base">
      <span className="flex flex-wrap items-baseline gap-x-2">
        <span className="font-semibold">{t(`agents.events.${e.kind}`, { defaultValue: e.kind })}</span>
        {e.agent && <span className="text-sm text-green-800">{e.agent}</span>}
        <span className="ml-auto text-sm text-gray-600">{clock(e.at, lang)}</span>
      </span>
      {summary && <span className="break-words text-gray-700">{summary}</span>}
    </li>
  );
});

const Timeline = memo(function Timeline({
  events,
  total,
  finished,
  error,
  slow,
}: {
  events: GoalEvent[];
  total: number;
  finished: boolean;
  error: boolean;
  slow: boolean;
}) {
  const { t } = useTranslation();
  const lang = useSession((s) => s.language);
  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-baseline justify-between gap-2">
        <h2 className="text-lg font-semibold text-gray-700">{t("agents.timeline")}</h2>
        <span role="status" className="text-sm text-gray-600">
          {finished ? t("agents.finished") : slow ? t("agents.followingSlow") : t("agents.following")}
        </span>
      </div>
      {error && <p className="text-base text-red-800">{t("agents.eventsError")}</p>}
      {total > events.length && <p className="text-sm text-gray-600">{t("agents.lastOnly", { count: MAX_EVENTS })}</p>}
      {events.length === 0 ? (
        <p className="text-lg text-gray-700">{t("agents.noEvents")}</p>
      ) : (
        <ol aria-label={t("agents.timeline")} className="flex flex-col gap-1">
          {events.map((e) => (
            <EventRow key={e.seq} e={e} lang={lang} />
          ))}
        </ol>
      )}
    </div>
  );
});

// ---- /agents/approvals -----------------------------------------------------------------------

/** /agents/approvals — every pending item, shown exactly, with its decision buttons. */
/** How many approved messages the Approvals screen keeps offering to send. */
export const READY_SHOWN = 5;

export function AgentApprovals() {
  const { t } = useTranslation();
  const q = usePendingApprovals();
  const approved = useApprovedApprovals();
  // The newest approved messages, each with the link that sends it from her own app.
  const ready = (approved.data ?? []).filter((a) => sendLink(a) !== null).slice(0, READY_SHOWN);
  return (
    <section className="flex flex-col gap-4">
      <Link to="/agents" className={backLink}>← {t("agents.back")}</Link>
      <h1 className="text-2xl font-bold">{t("agents.approvals.title")}</h1>
      <p className="text-lg">{t("agents.approvals.intro")}</p>
      {q.isPending ? (
        <Skeleton />
      ) : q.isError ? (
        <ErrorBanner message={errMessage(q.error, t("errors.generic"))} onRetry={() => void q.refetch()} />
      ) : q.data.length === 0 ? (
        <EmptyState id="approvals-none" text={t("agents.approvals.none")} />
      ) : (
        <ul className="flex flex-col gap-3">
          {q.data.map((a) => (
            <li key={a.approval_id}>
              <ApprovalCard approval={a} showGoalLink />
            </li>
          ))}
        </ul>
      )}
      {ready.length > 0 && (
        <>
          <h2 className="text-lg font-semibold text-gray-700">{t("agents.approvals.readyToSend")}</h2>
          <ul className="flex flex-col gap-3">
            {ready.map((a) => (
              <li key={a.approval_id}>
                <ApprovalCard approval={a} showGoalLink />
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

// ---- /agents/system --------------------------------------------------------------------------

/**
 * A tool or agent is listed only when the server reports it on. Each one's own `enabled` decides:
 * the server turns off what a switched-off feature needs (web.search without a search adapter, the
 * Coder without a workspace) and keeps on what needs no feature (web.fetch).
 */
export const isShown = (x: Pick<AgentTool | AgentProfile, "enabled">) => x.enabled;

const TIERS: ToolTier[] = ["T0", "T1", "T2"];

function Card({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-2 rounded-2xl bg-green-50 p-4">
      <h2 className="text-lg font-semibold text-green-800">{title}</h2>
      {children}
    </div>
  );
}

/** /agents/system — the provider, features, budget, agents, tools and MCP server. Read-only. */
export function AgentSystem() {
  const { t } = useTranslation();
  const num = useNumber();
  const status = useAgentStatus();
  const profiles = useProfiles();
  const tools = useTools();

  if (status.isPending) return <Skeleton />;
  if (status.isError) return <ErrorBanner message={errMessage(status.error, t("errors.generic"))} onRetry={() => void status.refetch()} />;

  const s = status.data;
  const shownTools = (tools.data ?? []).filter(isShown);
  const shownProfiles = (profiles.data ?? []).filter(isShown);
  const { daily_limit: limit, used_today: used } = s.budget;
  const pct = limit > 0 ? Math.min(100, Math.round((used / limit) * 100)) : 0;
  const onOff = (on: boolean) => (on ? t("agents.system.on") : t("agents.system.off"));

  return (
    <section className="flex flex-col gap-4">
      <Link to="/agents" className={backLink}>← {t("agents.back")}</Link>
      <h1 className="text-2xl font-bold">{t("agents.system.title")}</h1>
      <p className="text-lg">{t("agents.system.intro")}</p>

      <Card title={t("agents.system.provider")}>
        <dl className="grid grid-cols-2 gap-x-2 gap-y-1 text-base">
          <dt className="text-gray-700">{t("agents.system.kind")}</dt>
          <dd className="break-words font-semibold">{s.provider.kind}</dd>
          {(["small", "cheap", "strong"] as const).map((tier) => (
            <div key={tier} className="contents">
              <dt className="text-gray-700">{t(`agents.system.${tier}`)}</dt>
              <dd className="break-words font-mono text-sm">{s.provider.models[tier] ?? t("agents.system.serverDefault")}</dd>
            </div>
          ))}
          <dt className="text-gray-700">{t("agents.system.toolMode")}</dt>
          <dd className="font-semibold">{s.provider.tool_mode}</dd>
          <dt className="text-gray-700">{t("agents.system.hosts")}</dt>
          <dd className="break-words font-mono text-sm">{s.provider.allowed_hosts.join(", ") || t("agents.system.none")}</dd>
        </dl>
      </Card>

      <Card title={t("agents.system.features")}>
        <ul className="flex flex-col gap-1 text-base">
          {(["web_search", "workspace"] as const).map((f) => (
            <li key={f} className="flex justify-between gap-2">
              <span>{t(`agents.system.${f}`)}</span>
              <span className={`font-semibold ${s.features[f] ? "text-green-800" : "text-gray-600"}`}>{onOff(s.features[f])}</span>
            </li>
          ))}
        </ul>
      </Card>

      <Card title={t("agents.system.budget")}>
        <div
          role="progressbar"
          aria-label={t("agents.system.budget")}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={pct}
          className="h-4 w-full overflow-hidden rounded-full bg-white ring-1 ring-gray-300"
        >
          <div className={`h-full ${pct >= 100 ? "bg-red-700" : "bg-green-700"}`} style={{ width: `${pct}%` }} />
        </div>
        <p className="text-base">{t("agents.system.budgetUsed", { used: num(used), limit: num(limit) })}</p>
      </Card>

      <Card title={t("agents.system.agents")}>
        {profiles.isPending ? (
          <Skeleton lines={2} />
        ) : profiles.isError ? (
          <ErrorBanner message={errMessage(profiles.error, t("errors.generic"))} onRetry={() => void profiles.refetch()} />
        ) : (
          <ul className="flex flex-col gap-2">
            {shownProfiles.map((p) => (
              <li key={p.name} className="flex flex-col gap-1 rounded-xl border border-gray-200 bg-white p-3 text-base">
                <span className="font-semibold">{p.name}</span>
                <span>{p.purpose}</span>
                <span className="text-sm text-gray-700">
                  {t("agents.system.tier")}: {t(`agents.system.${p.tier}`)} · {t("agents.system.maxCalls", { count: p.max_tool_calls })}
                </span>
                <span className="break-words font-mono text-sm text-gray-700">{p.tools.join(", ") || t("agents.system.none")}</span>
              </li>
            ))}
          </ul>
        )}
      </Card>

      <Card title={t("agents.system.tools")}>
        {tools.isPending ? (
          <Skeleton lines={2} />
        ) : tools.isError ? (
          <ErrorBanner message={errMessage(tools.error, t("errors.generic"))} onRetry={() => void tools.refetch()} />
        ) : (
          TIERS.map((tier) => {
            const list = shownTools.filter((tool) => tool.tier === tier);
            return (
              <div key={tier} className="flex flex-col gap-1">
                <h3 className="text-base font-semibold">{t(`agents.system.tiers.${tier}`)}</h3>
                {list.length === 0 ? (
                  <p className="text-base text-gray-600">{t("agents.system.none")}</p>
                ) : (
                  <ul className="flex flex-col gap-1">
                    {list.map((tool) => (
                      <li key={tool.name} className="rounded-xl border border-gray-200 bg-white p-2 text-base">
                        <span className="block break-all font-mono text-sm font-semibold">{tool.name}</span>
                        <span className="block text-gray-700">{tool.description}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            );
          })
        )}
      </Card>

      <Card title={t("agents.system.mcp")}>
        <dl className="flex flex-col gap-1 text-base">
          <dt className="text-gray-700">{t("agents.system.mcpHttp")}</dt>
          <dd>
            <code className="break-all rounded bg-white px-2 py-1 text-sm">POST {s.mcp.http_path}</code>
          </dd>
          <dt className="text-gray-700">{t("agents.system.mcpStdio")}</dt>
          <dd>
            <code className="break-all rounded bg-white px-2 py-1 text-sm">{s.mcp.stdio_command}</code>
          </dd>
        </dl>
      </Card>

      <Link to="/workbench" className="flex min-h-12 items-center justify-center rounded-2xl border-2 border-green-700 px-3 text-lg font-semibold text-green-800 hover:bg-green-50">
        {t("agents.system.workbenchLink")}
      </Link>
    </section>
  );
}

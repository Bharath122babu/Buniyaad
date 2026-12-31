// Runs (/workbench) and one run (/workbench/runs/:runId): start a run, follow its routing, task
// tree and event log, decide its approvals, read its answer, cancel it.
import { memo, useCallback, useMemo, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useTranslation } from "react-i18next";

import { ErrorBanner } from "../../components/States";
import { isRunFinished, runtimeApi, TEAMS, type Pod, type RouteDecision, type Run, type RunEvent, type RunTask } from "../../lib/api/runtime";
import type { Lang } from "../../lib/i18n/format";
import { useSession } from "../../lib/session";
import { ApprovalCard } from "../agents/ApprovalCard";
import { agentKeys, usePendingApprovals } from "../agents/queries";
import { MAX_RUN_EVENTS, useRunEvents } from "./polling";
import { useRun, useRuns, wbKeys } from "./queries";
import { Chip, LoadError, Loading, Panel, ScreenTitle, backLink, btn, dangerBtn, errText, formatTime, primaryBtn, showValue, stateTone, useLang, useNumber } from "./ui";

/** Runs the offline runtime can carry out; sent exactly as written, with the pod left to the router. */
export const EXAMPLE_RUNS = [
  "/code fix the bug in calc.py",
  "/computer open a terminal and type hello",
  "/browse fill the contact form on the demo site",
  "/research tiffin prices in Gwalior",
  "Find two suppliers and draft a message to the cheaper one",
] as const;

const runPath = (runId: string) => `/workbench/runs/${encodeURIComponent(runId)}`;

// ---- /workbench ------------------------------------------------------------------------------

export function WorkbenchRuns() {
  const { t } = useTranslation();
  const lang = useLang();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const businessId = useSession((s) => s.businessId) ?? "";
  const runs = useRuns();
  const [text, setText] = useState("");
  const [pod, setPod] = useState<Pod | "auto">("auto");

  const start = useMutation({
    mutationFn: (v: { text: string; pod?: Pod }) => runtimeApi.createRun(v.text, { pod: v.pod, businessId: businessId || undefined }),
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: wbKeys.runs });
      navigate(runPath(r.run_id));
    },
  });

  return (
    <>
      <ScreenTitle title={t("workbench.runs.title")} intro={t("workbench.runs.intro")} />
      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title={t("workbench.runs.start")}>
          <form
            className="flex flex-col gap-3"
            onSubmit={(e) => {
              e.preventDefault();
              const v = text.trim();
              if (v) start.mutate({ text: v, pod: pod === "auto" ? undefined : pod });
            }}
          >
            <label className="flex flex-col gap-1">
              <span className="text-sm font-semibold">{t("workbench.runs.label")}</span>
              <textarea
                value={text}
                onChange={(e) => setText(e.target.value)}
                rows={3}
                maxLength={4000}
                className="rounded-lg border border-gray-300 p-2"
              />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-sm font-semibold">{t("workbench.runs.pod")}</span>
              <select value={pod} onChange={(e) => setPod(e.target.value as Pod | "auto")} className="rounded-lg border border-gray-300 bg-white p-2">
                {(["auto", ...TEAMS] as const).map((p) => (
                  <option key={p} value={p}>
                    {t(`workbench.pods.${p}`)}
                  </option>
                ))}
              </select>
            </label>
            <button type="submit" className={`${primaryBtn} self-start`} disabled={start.isPending || !text.trim()}>
              {start.isPending ? t("workbench.runs.starting") : t("workbench.runs.start")}
            </button>
          </form>
          {start.isError && <ErrorBanner message={errText(start.error, t("errors.generic"))} />}
          <h3 className="text-sm font-semibold text-gray-700">{t("workbench.runs.examples")}</h3>
          <ul className="flex flex-col gap-1">
            {EXAMPLE_RUNS.map((ex) => (
              <li key={ex}>
                <button type="button" className={`${btn} w-full justify-start text-left font-mono`} disabled={start.isPending} onClick={() => start.mutate({ text: ex })}>
                  {ex}
                </button>
              </li>
            ))}
          </ul>
        </Panel>

        <Panel title={t("workbench.runs.recent")}>
          {runs.isPending ? (
            <Loading />
          ) : runs.isError ? (
            <LoadError error={runs.error} onRetry={() => void runs.refetch()} />
          ) : runs.data.length === 0 ? (
            <p className="text-gray-700">{t("workbench.runs.none")}</p>
          ) : (
            <ul className="flex flex-col gap-2">
              {runs.data.map((r) => (
                <li key={r.run_id}>
                  <Link to={runPath(r.run_id)} className="flex flex-col gap-1 rounded-lg border border-gray-200 p-3 hover:bg-green-50">
                    <span className="flex items-start justify-between gap-2">
                      <span className="break-words font-semibold">{r.text}</span>
                      <Chip tone={stateTone(r.status)}>{t(`workbench.status.${r.status}`, { defaultValue: r.status })}</Chip>
                    </span>
                    <span className="text-xs text-gray-600">
                      {r.pod ? `${t(`workbench.pods.${r.pod}`, { defaultValue: r.pod })} · ` : ""}
                      {formatTime(r.created_at, lang, true)}
                    </span>
                    {r.answer_preview && <span className="line-clamp-2 text-sm text-gray-700">{r.answer_preview}</span>}
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </Panel>
      </div>
    </>
  );
}

// ---- /workbench/runs/:runId ------------------------------------------------------------------

/** Tasks in tree order (each task after its parent, siblings in the server's order), with depth. */
export function treeOrder(tasks: RunTask[]): { task: RunTask; depth: number }[] {
  const ids = new Set(tasks.map((x) => x.task_id));
  const children = new Map<string | null, RunTask[]>();
  for (const x of tasks) {
    const parent = x.parent_id !== null && ids.has(x.parent_id) ? x.parent_id : null;
    children.set(parent, [...(children.get(parent) ?? []), x]);
  }
  const out: { task: RunTask; depth: number }[] = [];
  const seen = new Set<string>();
  const walk = (parent: string | null, depth: number) => {
    for (const x of children.get(parent) ?? []) {
      if (seen.has(x.task_id)) continue;
      seen.add(x.task_id);
      out.push({ task: x, depth });
      walk(x.task_id, depth + 1);
    }
  };
  walk(null, 0);
  // A parent loop the server should never send: still show every task, at the top.
  for (const x of tasks) if (!seen.has(x.task_id)) out.push({ task: x, depth: 0 });
  return out;
}

const answerText = (a: Run["answer"]) => (a === null ? null : typeof a === "string" ? a : a.text);

// Keys of an event's data worth a word in the timeline, in the order they are shown.
const SUMMARY_KEYS = ["tool", "name", "decision", "level", "pod", "resource", "tier", "status", "reason", "message", "error", "text"] as const;

export function summarizeRunEvent(data: Record<string, unknown> | null | undefined): string {
  if (!data) return "";
  const parts = SUMMARY_KEYS.flatMap((k) => {
    const v = data[k];
    return v === undefined || v === null || typeof v === "object" ? [] : [String(v)];
  });
  const s = parts.length > 0 ? parts.join(" · ") : Object.keys(data).length > 0 ? JSON.stringify(data) : "";
  return s.length > 240 ? `${s.slice(0, 239)}…` : s;
}

// Rows are memoised on the event object, which never changes once appended, so a poll renders only
// its new rows.
const EventRow = memo(function EventRow({ e, lang }: { e: RunEvent; lang: Lang }) {
  const { t } = useTranslation();
  const summary = summarizeRunEvent(e.data);
  return (
    <li className="flex flex-col border-b border-gray-100 px-2 py-1.5 text-sm last:border-b-0">
      <span className="flex flex-wrap items-baseline gap-x-2">
        <span className="font-mono text-xs text-gray-500">#{e.seq}</span>
        <span className="font-semibold">{t(`workbench.events.${e.kind}`, { defaultValue: e.kind })}</span>
        {e.agent && <span className="text-green-800">{e.agent}</span>}
        {e.cause_seq !== null && e.cause_seq !== undefined && <span className="font-mono text-xs text-gray-500">← #{e.cause_seq}</span>}
        <span className="ml-auto text-xs text-gray-600">{formatTime(e.at, lang)}</span>
      </span>
      {summary && <span className="break-words text-gray-700">{summary}</span>}
    </li>
  );
});

const Timeline = memo(function Timeline({ events, total, finished, error, slow }: { events: RunEvent[]; total: number; finished: boolean; error: boolean; slow: boolean }) {
  const { t } = useTranslation();
  const lang = useLang();
  return (
    <Panel title={t("workbench.run.timeline")}>
      <span role="status" className="text-xs text-gray-600">
        {finished ? t("workbench.run.done") : slow ? t("workbench.run.followingSlow") : t("workbench.run.following")}
      </span>
      {error && <p className="text-sm text-red-800">{t("workbench.run.eventsError")}</p>}
      {total > events.length && <p className="text-xs text-gray-600">{t("workbench.run.lastOnly", { count: MAX_RUN_EVENTS })}</p>}
      {events.length === 0 ? (
        <p className="text-gray-700">{t("workbench.run.noEvents")}</p>
      ) : (
        <ol aria-label={t("workbench.run.timeline")} className="max-h-[36rem] overflow-y-auto rounded-lg border border-gray-200">
          {events.map((e) => (
            <EventRow key={e.seq} e={e} lang={lang} />
          ))}
        </ol>
      )}
    </Panel>
  );
});

function RouteList({ route }: { route: RouteDecision[] }) {
  const { t } = useTranslation();
  if (route.length === 0) return <p className="text-gray-700">{t("workbench.run.noRoute")}</p>;
  return (
    <ol aria-label={t("workbench.run.route")} className="flex flex-col gap-2">
      {route.map((r, i) => (
        <li key={i} className="rounded-lg border border-gray-200 p-2 text-sm">
          <span className="flex flex-wrap items-baseline gap-2">
            <Chip tone="wait">{t(`workbench.run.levels.${r.level}`, { defaultValue: r.level })}</Chip>
            <span className="font-semibold">{r.decision}</span>
          </span>
          {Object.keys(r.detail ?? {}).length > 0 && (
            <dl className="mt-1 grid grid-cols-[max-content_1fr] gap-x-3 gap-y-0.5 text-xs">
              {Object.entries(r.detail).map(([k, v]) => (
                <div key={k} className="contents">
                  <dt className="text-gray-600">{k}</dt>
                  <dd className="break-words font-mono">{showValue(v)}</dd>
                </div>
              ))}
            </dl>
          )}
        </li>
      ))}
    </ol>
  );
}

function TaskTree({ tasks }: { tasks: RunTask[] }) {
  const { t } = useTranslation();
  const num = useNumber();
  const rows = useMemo(() => treeOrder(tasks), [tasks]);
  if (rows.length === 0) return <p className="text-gray-700">{t("workbench.run.noTasks")}</p>;
  return (
    <ul aria-label={t("workbench.run.tasks")} className="flex flex-col gap-1">
      {rows.map(({ task: x, depth }) => (
        <li key={x.task_id} style={{ marginLeft: `${depth * 1.5}rem` }} className="flex flex-col gap-0.5 rounded-lg border border-gray-200 p-2 text-sm" data-depth={depth}>
          <span className="flex flex-wrap items-baseline gap-2">
            <span className="font-semibold">{x.agent}</span>
            {x.pod && <span className="text-gray-600">{t(`workbench.pods.${x.pod}`, { defaultValue: x.pod })}</span>}
            <Chip tone={stateTone(x.state)}>{t(`workbench.taskState.${x.state}`, { defaultValue: x.state })}</Chip>
            <span className="text-xs text-gray-600">
              {t("workbench.run.tier")}: {x.model_tier}
            </span>
          </span>
          {x.brief && <span className="break-words text-gray-800">{x.brief}</span>}
          <span className="flex flex-wrap gap-x-3 text-xs text-gray-600">
            <span>{t("workbench.run.tokens", { spent: num(x.spent.tokens), budget: num(x.budget.tokens) })}</span>
            <span>{t("workbench.run.toolCalls", { spent: num(x.spent.tool_calls), budget: num(x.budget.tool_calls) })}</span>
          </span>
          {x.result !== null && x.result !== undefined && <span className="break-words text-xs text-gray-700">{showValue(x.result)}</span>}
        </li>
      ))}
    </ul>
  );
}

export function WorkbenchRun() {
  const { runId = "" } = useParams();
  const { t } = useTranslation();
  const lang = useLang();
  const qc = useQueryClient();
  const run = useRun(runId);
  const approvals = usePendingApprovals();
  const status = run.data?.status;

  const onBatch = useCallback(
    (batch: RunEvent[]) => {
      void qc.invalidateQueries({ queryKey: wbKeys.run(runId) });
      if (batch.some((e) => e.kind === "approval_requested" || e.kind === "approval_decided")) void qc.invalidateQueries({ queryKey: agentKeys.approvals });
    },
    [qc, runId],
  );
  const events = useRunEvents(runId, { status, onBatch });

  const cancel = useMutation({
    mutationFn: () => runtimeApi.cancelRun(runId),
    onSettled: () => void qc.invalidateQueries({ queryKey: wbKeys.run(runId) }),
  });

  if (run.isPending) return <Loading />;
  if (run.isError)
    return (
      <>
        <Link to="/workbench" className={backLink}>← {t("workbench.run.back")}</Link>
        <LoadError error={run.error} onRetry={() => void run.refetch()} />
      </>
    );

  const r = run.data;
  const finished = isRunFinished(r.status);
  const mine = (approvals.data ?? []).filter((a) => a.status === "pending" && (a.run_id === runId || r.approvals.includes(a.approval_id)));
  const answer = answerText(r.answer);

  return (
    <>
      <Link to="/workbench" className={backLink}>← {t("workbench.run.back")}</Link>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 flex-col gap-1">
          <h1 className="break-words text-2xl font-bold">{r.text}</h1>
          <p className="flex flex-wrap items-center gap-2 text-sm text-gray-700">
            <Chip tone={stateTone(r.status)}>{t(`workbench.status.${r.status}`, { defaultValue: r.status })}</Chip>
            {r.pod && (
              <span>
                {t("workbench.run.pod")}: {t(`workbench.pods.${r.pod}`, { defaultValue: r.pod })}
              </span>
            )}
            <span>
              {t("workbench.run.started")}: {formatTime(r.created_at, lang, true)}
            </span>
            {r.finished_at && (
              <span>
                {t("workbench.run.finished")}: {formatTime(r.finished_at, lang, true)}
              </span>
            )}
          </p>
        </div>
        {!finished && (
          <button type="button" className={dangerBtn} disabled={cancel.isPending} onClick={() => cancel.mutate()}>
            {cancel.isPending ? t("workbench.run.canceling") : t("workbench.run.cancel")}
          </button>
        )}
      </div>
      {cancel.isError && <ErrorBanner message={errText(cancel.error, t("errors.generic"))} />}

      {mine.length > 0 && (
        <Panel title={t("workbench.run.approvals")}>
          <div className="grid gap-3 lg:grid-cols-2">
            {mine.map((a) => (
              <ApprovalCard key={a.approval_id} approval={a} />
            ))}
          </div>
        </Panel>
      )}

      {answer && (
        <Panel title={t("workbench.run.answer")}>
          <p className="whitespace-pre-wrap break-words">{answer}</p>
        </Panel>
      )}
      {r.error && (
        <p className="rounded-lg border border-red-700 bg-red-50 p-3 text-red-900">
          {t("workbench.run.error")}: {r.error}
        </p>
      )}

      <div className="grid gap-4 lg:grid-cols-2">
        <div className="flex flex-col gap-4">
          <Panel title={t("workbench.run.route")}>
            <RouteList route={r.route} />
          </Panel>
          <Panel title={t("workbench.run.tasks")}>
            <TaskTree tasks={r.tasks} />
          </Panel>
        </div>
        <Timeline events={events.events} total={events.total} finished={events.finished} error={events.error} slow={r.status === "input_required"} />
      </div>
    </>
  );
}

// What E on an agent's desk opens: its computer. Tabs: Run (its task now, or its last one: the
// request, its brief, its steps from the event log, its spend), Approvals (its pending approvals,
// decided here with the real decision endpoint: the approval's own detail is shown, typed text never
// is), Screen / Browser / Terminal (the Workbench's device screens, with the same operator rules;
// only for agents whose tools use that device, and Browser only for operators, as only they may
// read the browser's page) and Prompt (its system prompt and tools). v1.01 adds Goal (its goal board: goal,
// done-criteria, step and drift, whether it is pinned, the queue for its role and its temporary copies) and
// Messages (what it sent and received along the comms graph, and what was refused), and the buttons of the
// keys E then P (pause or resume), E then Y (message) and H (flag). A recovery approval is a yes or no; the
// flag's question is answered with text.
import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";

import type { Approval } from "../../../lib/api/agents";
import type { CatalogAgent, Run, RunEvent } from "../../../lib/api/runtime";
import type { Message } from "../state/flow";
import type { TempCopy } from "../state/live";
import { ApprovalCard } from "../../agents/ApprovalCard";
import { WorkbenchBrowser, WorkbenchScreen, WorkbenchTerminal } from "../../workbench/DeviceScreens";
import { summarizeRunEvent } from "../../workbench/RunScreens";
import { Chip, formatTime, stateTone, useLang, useNumber } from "../../workbench/ui";
import type { AgentTab } from "../state/store";
import type { AgentActivity } from "../state/reducer";
import { useActivityText } from "../text";
import { Dialog } from "./Dialog";

/** Event kinds worth a line among a task's steps. */
const STEP_KINDS = new Set(["tool_started", "tool_finished", "tool_refused", "approval_requested", "approval_decided", "delegated", "stuck", "die", "lease_wait", "task_finished"]);
export const MAX_STEPS_SHOWN = 200;

/** The tabs of an agent's computer: a device tab for each device its tools use (Browser for operators only). */
export function agentTabs(agent: CatalogAgent | undefined, operator: boolean): AgentTab[] {
  // Tools granted per task (the QA Tester's computer) count too: its screen is worth a tab.
  const tools = [...(agent?.tools ?? []), ...(agent?.task_tools ?? [])];
  const uses = (g: string) => tools.some((t) => t.startsWith(`${g}.`));
  return ["run", "goal", "messages", "approvals", ...(uses("computer") ? (["screen"] as const) : []), ...(uses("browser") && operator ? (["browser"] as const) : []), ...(uses("terminal") ? (["terminal"] as const) : []), "prompt"];
}

function RunTab({ name, run, events, taskId }: { name: string; run: Run | undefined; events: readonly RunEvent[]; taskId: string | null }) {
  const { t } = useTranslation();
  const lang = useLang();
  const num = useNumber();
  const task = run?.tasks.find((x) => x.task_id === taskId);
  const steps = useMemo(() => events.filter((e) => e.task_id === taskId && STEP_KINDS.has(e.kind)).slice(-MAX_STEPS_SHOWN), [events, taskId]);
  if (!run || !task) return <p className="text-gray-700">{t("office.computer.noTask", { agent: name })}</p>;
  return (
    <div className="flex flex-col gap-4">
      <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-2">
        <dt className="font-semibold text-gray-600">{t("office.computer.request")}</dt>
        <dd className="flex flex-wrap items-center gap-2 break-words">
          <span>{run.text}</span>
          <Chip tone={stateTone(run.status)}>{t(`workbench.status.${run.status}`, { defaultValue: run.status })}</Chip>
        </dd>
        <dt className="font-semibold text-gray-600">{t("office.computer.task")}</dt>
        <dd className="flex flex-col gap-1">
          <span className="flex items-center gap-2">
            <Chip tone={stateTone(task.state)}>{t(`workbench.taskState.${task.state}`, { defaultValue: task.state })}</Chip>
            <span className="text-sm text-gray-600">{t("office.computer.spend", { spent: num(task.spent.tokens), budget: num(task.budget.tokens), calls: num(task.spent.tool_calls), callBudget: num(task.budget.tool_calls) })}</span>
          </span>
          {task.brief && <span className="whitespace-pre-wrap break-words">{task.brief}</span>}
        </dd>
      </dl>
      <section aria-label={t("office.computer.steps")} className="flex flex-col gap-1">
        <h3 className="font-semibold text-green-800">{t("office.computer.steps")}</h3>
        {steps.length === 0 ? (
          <p className="text-gray-700">{t("office.computer.noSteps")}</p>
        ) : (
          <ol className="max-h-80 overflow-y-auto rounded-lg border border-gray-200">
            {steps.map((e) => (
              <li key={e.seq} className="flex flex-col border-b border-gray-100 px-3 py-1.5 text-sm last:border-b-0">
                <span className="flex items-baseline gap-2">
                  <span className="font-mono text-xs text-gray-500">#{e.seq}</span>
                  <span className="font-semibold">{t(`workbench.events.${e.kind}`, { defaultValue: e.kind })}</span>
                  <span className="ml-auto text-xs text-gray-600">{formatTime(e.at, lang)}</span>
                </span>
                <span className="break-words text-gray-700">{summarizeRunEvent(e.data)}</span>
              </li>
            ))}
          </ol>
        )}
      </section>
      <Link to={`/workbench/runs/${encodeURIComponent(run.run_id)}`} className="self-start font-semibold text-green-800 underline">
        {t("office.computer.openRun")}
      </Link>
    </div>
  );
}

function GoalTab({ name, activity, copies }: { name: string; activity: AgentActivity | undefined; copies: readonly TempCopy[] }) {
  const { t } = useTranslation();
  const lang = useLang();
  const g = activity?.goal ?? null;
  const tone = (d: string) => (d === "ok" ? "done" : d === "warn" ? "wait" : "bad") as "done" | "wait" | "bad";
  return (
    <div className="flex flex-col gap-3">
      {g ? (
        <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-2">
          <dt className="font-semibold text-gray-600">{t("office.computer.goal.text")}</dt>
          <dd className="whitespace-pre-wrap break-words">{g.text}</dd>
          <dt className="font-semibold text-gray-600">{t("office.computer.goal.criteria")}</dt>
          <dd>
            <ul className="list-disc pl-5">
              {g.done_criteria.map((c) => (
                <li key={c}>{c}</li>
              ))}
            </ul>
          </dd>
          <dt className="font-semibold text-gray-600">{t("office.computer.goal.step")}</dt>
          <dd>{g.step ?? t("office.computer.goal.stepNone")}</dd>
          <dt className="font-semibold text-gray-600">{t("office.computer.goal.drift")}</dt>
          <dd className="flex flex-wrap items-center gap-2">
            <Chip tone={tone(g.drift)}>{t(`office.computer.goal.${g.drift}`)}</Chip>
            <span className="text-sm text-gray-600">{g.checked_at ? t("office.computer.goal.checked", { time: formatTime(g.checked_at, lang) }) : t("office.computer.goal.notChecked")}</span>
          </dd>
        </dl>
      ) : (
        <p className="text-gray-700">{t("office.computer.goal.none", { agent: name })}</p>
      )}
      {activity?.pinned && <p className="font-semibold text-amber-800">{t("office.computer.goal.pinned")}</p>}
      {activity && activity.queued > 0 && <p>{t("office.computer.goal.queued", { count: activity.queued })}</p>}
      {activity?.lastLine && (
        <p>
          <span className="font-semibold text-gray-600">{t("office.computer.goal.line")}:</span> {activity.lastLine}
        </p>
      )}
      {copies.length > 0 && (
        <section aria-label={t("office.computer.goal.copies")}>
          <h3 className="font-semibold text-green-800">{t("office.computer.goal.copies")}</h3>
          <ul className="flex flex-col gap-1">
            {copies.map((c) => (
              <li key={c.key} className="text-sm">
                {t("office.copy.plate", { agent: c.agent, copy: c.copy })}: {c.goal?.text ?? t("office.goal.none")}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

export interface Refusal {
  seq: number;
  runId: string;
  from: string;
  to: string;
  at: string;
}

function MessagesTab({ name, messages, refusals }: { name: string; messages: readonly Message[]; refusals: readonly Refusal[] }) {
  const { t } = useTranslation();
  const lang = useLang();
  const rows = [
    ...messages.filter((m) => m.from === name || m.to === name).map((m) => ({ key: m.id, at: m.at, refused: false, from: m.from, to: m.to, kind: m.kind, summary: m.summary })),
    ...refusals.map((r) => ({ key: `refusal:${r.runId}:${r.seq}`, at: r.at, refused: true, from: r.from, to: r.to, kind: "", summary: "" })),
  ].sort((a, b) => (a.at < b.at ? 1 : a.at > b.at ? -1 : 0));
  if (rows.length === 0) return <p className="text-gray-700">{t("office.computer.messages.none", { agent: name })}</p>;
  return (
    <ol className="flex max-h-96 flex-col overflow-y-auto rounded-lg border border-gray-200">
      {rows.map((r) => (
        <li key={r.key} className={`flex flex-col border-b border-gray-100 px-3 py-2 text-sm last:border-b-0 ${r.refused ? "bg-red-50" : ""}`}>
          <span className="flex flex-wrap items-baseline gap-2">
            <span className="font-semibold">{r.refused ? t("office.computer.messages.refused", { from: r.from, to: r.to }) : t("office.computer.messages.sent", { from: r.from, to: r.to })}</span>
            {r.kind && <Chip tone="plain">{t(`office.computer.messages.kinds.${r.kind}`, { defaultValue: r.kind })}</Chip>}
            <span className="ml-auto text-xs text-gray-600">{formatTime(r.at, lang)}</span>
          </span>
          {r.summary && <span className="break-words text-gray-800">{r.summary}</span>}
        </li>
      ))}
    </ol>
  );
}

function PromptTab({ agent }: { agent: CatalogAgent | undefined }) {
  const { t } = useTranslation();
  const num = useNumber();
  if (!agent) return null;
  return (
    <div className="flex flex-col gap-3">
      <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
        <dt className="font-semibold text-gray-600">{t("office.computer.prompt.pod")}</dt>
        <dd>{agent.pod ?? "—"}</dd>
        <dt className="font-semibold text-gray-600">{t("office.computer.prompt.role")}</dt>
        <dd>{agent.role}</dd>
        <dt className="font-semibold text-gray-600">{t("office.computer.prompt.tier")}</dt>
        <dd>{agent.tier}</dd>
        <dt className="font-semibold text-gray-600">{t("office.computer.prompt.steps")}</dt>
        <dd>{num(agent.max_steps)}</dd>
        <dt className="font-semibold text-gray-600">{t("office.computer.prompt.budget")}</dt>
        <dd>{num(agent.token_budget)}</dd>
        <dt className="font-semibold text-gray-600">{t("office.computer.prompt.tools")}</dt>
        <dd className="font-mono text-xs">{agent.tools.length > 0 ? agent.tools.join(", ") : t("office.computer.prompt.noTools")}</dd>
      </dl>
      <h3 className="font-semibold text-green-800">{t("office.computer.prompt.system")}</h3>
      <pre aria-label={t("office.computer.prompt.system")} className="max-h-[28rem] overflow-auto whitespace-pre-wrap break-words rounded-lg bg-gray-50 p-3 text-sm">
        {agent.prompt}
      </pre>
    </div>
  );
}

export interface AgentComputerProps {
  name: string;
  activity: AgentActivity | undefined;
  agent: CatalogAgent | undefined;
  run: Run | undefined;
  events: readonly RunEvent[];
  approvals: readonly Approval[];
  tab?: AgentTab;
  /** She is an operator (GET /v1/devices): she may read the browser's page. */
  operator: boolean;
  /** Messages along the comms graph (the office's live ones), and the refused ones of its runs. */
  messages?: readonly Message[];
  refusals?: readonly Refusal[];
  /** Its temporary copies at work now. */
  copies?: readonly TempCopy[];
  /** E then P, E then Y, H. */
  onPause?: () => void;
  onMessage?: () => void;
  onFlag?: () => void;
  onClose: () => void;
}

const NONE: readonly never[] = [];

export function AgentComputer({ name, activity, agent, run, events, approvals, tab, operator, messages = NONE, refusals = NONE, copies = NONE, onPause, onMessage, onFlag, onClose }: AgentComputerProps) {
  const { t } = useTranslation();
  const { state } = useActivityText();
  const tabs = agentTabs(agent, operator);
  const [current, setCurrent] = useState<AgentTab>(() => (tab && tabs.includes(tab) ? tab : approvals.length > 0 ? "approvals" : "run"));
  const tabRefs = useRef<Partial<Record<AgentTab, HTMLButtonElement | null>>>({});
  const focusTab = useRef(false);
  useEffect(() => {
    if (focusTab.current) tabRefs.current[current]?.focus();
    focusTab.current = false;
  }, [current]);
  const move = (step: number) => {
    const i = tabs.indexOf(current);
    focusTab.current = true;
    setCurrent(tabs[(i + step + tabs.length) % tabs.length]!);
  };
  const id = (k: AgentTab) => `office-tab-${k}`;
  return (
    <Dialog title={t("office.computer.title", { agent: name })} onClose={onClose} subtitle={activity ? state(activity.kind) : undefined}>
      {(onPause || onMessage || onFlag) && (
        <div role="group" aria-label={t("office.computer.actions.label", { agent: name })} className="flex flex-wrap gap-2">
          {onPause && (
            <button type="button" onClick={onPause} className="rounded-lg border border-gray-300 px-3 py-1.5 text-sm font-semibold hover:bg-gray-100">
              {activity?.kind === "paused" ? t("office.computer.actions.resume") : t("office.computer.actions.pause")}
            </button>
          )}
          {onMessage && (
            <button type="button" onClick={onMessage} className="rounded-lg border border-gray-300 px-3 py-1.5 text-sm font-semibold hover:bg-gray-100">
              {t("office.computer.actions.message")}
            </button>
          )}
          {onFlag && (
            <button type="button" onClick={onFlag} className="rounded-lg border border-red-300 px-3 py-1.5 text-sm font-semibold text-red-800 hover:bg-red-50">
              {t("office.computer.actions.flag")}
            </button>
          )}
        </div>
      )}
      <div role="tablist" aria-label={t("office.computer.tabsLabel", { agent: name })} className="flex flex-wrap gap-1 border-b border-gray-200 pb-2">
        {tabs.map((k) => (
          <button
            key={k}
            ref={(el) => {
              tabRefs.current[k] = el;
            }}
            id={id(k)}
            type="button"
            role="tab"
            aria-selected={current === k}
            aria-controls={`${id(k)}-panel`}
            tabIndex={current === k ? 0 : -1}
            onClick={() => setCurrent(k)}
            onKeyDown={(e) => {
              if (e.key === "ArrowRight") move(1);
              else if (e.key === "ArrowLeft") move(-1);
            }}
            className={`rounded-lg px-3 py-2 text-sm font-semibold ${current === k ? "bg-green-700 text-white" : "text-gray-700 hover:bg-gray-100"}`}
          >
            {t(`office.computer.tabs.${k}`)}
            {k === "approvals" && approvals.length > 0 && <span className="ml-1 rounded-full bg-amber-400 px-1.5 text-xs text-slate-900">{approvals.length}</span>}
          </button>
        ))}
      </div>
      <div role="tabpanel" id={`${id(current)}-panel`} aria-labelledby={id(current)} className="flex flex-col gap-4 pt-3">
        {current === "run" && <RunTab name={name} run={run} events={events} taskId={activity?.taskId ?? null} />}
        {current === "goal" && <GoalTab name={name} activity={activity} copies={copies} />}
        {current === "messages" && <MessagesTab name={name} messages={messages} refusals={refusals} />}
        {current === "approvals" &&
          (approvals.length === 0 ? (
            <p className="text-gray-700">{t("office.computer.approvalsNone", { agent: name })}</p>
          ) : (
            <div className="grid gap-3 lg:grid-cols-2">
              {approvals.map((a) => (
                <ApprovalCard key={a.approval_id} approval={a} rejectLabel={a.kind === "recovery" ? t("office.computer.recovery.no") : t("office.computer.decline")} />
              ))}
            </div>
          ))}
        {current === "screen" && <WorkbenchScreen />}
        {current === "browser" && <WorkbenchBrowser />}
        {current === "terminal" && <WorkbenchTerminal />}
        {current === "prompt" && <PromptTab agent={agent} />}
      </div>
    </Dialog>
  );
}

// /workbench/agents — the server's catalogue (pods, agents with their full prompts, tools by tier)
// and the leases held now. Read-only.
import { useState } from "react";
import { useTranslation } from "react-i18next";

import type { CatalogAgent, CatalogTool, ToolTier } from "../../lib/api/runtime";
import { useCatalog, useDevices, useLeases } from "./queries";
import { Chip, LoadError, Loading, Panel, ScreenTitle, btn, formatTime, useLang, useNumber } from "./ui";

const TIERS: ToolTier[] = ["T0", "T1", "T2"];
const HINTS = ["read_only", "destructive", "idempotent", "open_world"] as const;

function AgentRow({ agent }: { agent: CatalogAgent }) {
  const { t } = useTranslation();
  const num = useNumber();
  const [open, setOpen] = useState(false);
  const id = `agent-${agent.name.replace(/[^A-Za-z0-9_-]/g, "_")}`;
  return (
    <li className="flex flex-col gap-1 rounded-lg border border-gray-200 p-2 text-sm">
      <span className="flex flex-wrap items-baseline gap-2">
        <span className="font-semibold">{agent.name}</span>
        <Chip tone={agent.role === "lead" ? "wait" : "plain"}>{t(`workbench.agents.role.${agent.role}`, { defaultValue: agent.role })}</Chip>
        <span className="text-xs text-gray-600">
          {t("workbench.agents.tier")}: {agent.tier}
        </span>
      </span>
      <span className="text-gray-800">{agent.description}</span>
      <button
        type="button"
        className={`${btn} self-start`}
        aria-expanded={open}
        aria-controls={id}
        aria-label={`${open ? t("workbench.agents.hideDetails") : t("workbench.agents.showDetails")} · ${agent.name}`}
        onClick={() => setOpen((o) => !o)}
      >
        {open ? t("workbench.agents.hideDetails") : t("workbench.agents.showDetails")}
      </button>
      {open && (
        <div id={id} className="flex flex-col gap-2">
          <p className="text-xs text-gray-700">{t("workbench.agents.budget", { steps: num(agent.max_steps), tokens: num(agent.token_budget) })}</p>
          <div>
            <h4 className="text-xs font-semibold text-gray-700">{t("workbench.agents.tools")}</h4>
            <p className="break-words font-mono text-xs">{agent.tools.length > 0 ? agent.tools.join(", ") : t("workbench.agents.noTools")}</p>
          </div>
          <div>
            <h4 className="text-xs font-semibold text-gray-700">{t("workbench.agents.prompt")}</h4>
            <pre aria-label={`${t("workbench.agents.prompt")} · ${agent.name}`} className="max-h-96 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-gray-50 p-2 text-xs">
              {agent.prompt}
            </pre>
          </div>
        </div>
      )}
    </li>
  );
}

function ToolRow({ tool }: { tool: CatalogTool }) {
  const { t } = useTranslation();
  const hints = HINTS.filter((h) => tool.hints?.[h] === true);
  return (
    <li className="flex flex-col gap-0.5 rounded-lg border border-gray-200 p-2 text-sm">
      <span className="flex flex-wrap items-baseline gap-2">
        <span className="break-all font-mono font-semibold">{tool.name}</span>
        <span className="text-xs text-gray-600">{tool.group}</span>
        <Chip tone={tool.available ? "done" : "plain"}>{tool.available ? t("workbench.agents.available") : t("workbench.agents.notAvailable")}</Chip>
      </span>
      <span className="text-gray-800">{tool.description}</span>
      {hints.length > 0 && (
        <span className="flex flex-wrap gap-1">
          {hints.map((h) => (
            <Chip key={h}>{t(`workbench.agents.hints.${h}`)}</Chip>
          ))}
        </span>
      )}
    </li>
  );
}

function Leases() {
  const { t } = useTranslation();
  const lang = useLang();
  const devices = useDevices();
  const operator = devices.data?.operator === true;
  const leases = useLeases(operator);
  return (
    <Panel title={t("workbench.agents.leases")}>
      {devices.isPending ? (
        <Loading />
      ) : devices.isError ? (
        <LoadError error={devices.error} onRetry={() => void devices.refetch()} />
      ) : !operator ? (
        <p className="text-sm text-gray-600">{t("workbench.agents.leasesRestricted")}</p>
      ) : leases.isPending ? (
        <Loading />
      ) : leases.isError ? (
        <LoadError error={leases.error} onRetry={() => void leases.refetch()} />
      ) : leases.data.length === 0 ? (
        <p className="text-gray-700">{t("workbench.agents.noLeases")}</p>
      ) : (
        <ul aria-label={t("workbench.agents.leases")} className="flex flex-col gap-1">
          {leases.data.map((l) => (
            <li key={`${l.resource}:${l.fence}`} className="flex flex-wrap items-baseline gap-x-3 rounded-lg border border-gray-200 p-2 text-sm">
              <span className="break-all font-mono font-semibold">{l.resource}</span>
              <span className="text-green-800">{l.agent}</span>
              <span className="break-all font-mono text-xs text-gray-600">{l.holder_task}</span>
              <span className="text-xs text-gray-600">{t("workbench.agents.fence", { fence: l.fence })}</span>
              <span className="text-xs text-gray-600">{t("workbench.agents.expires", { time: formatTime(l.expires_at, lang) })}</span>
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}

export function WorkbenchAgents() {
  const { t } = useTranslation();
  const catalog = useCatalog();

  if (catalog.isPending)
    return (
      <>
        <ScreenTitle title={t("workbench.agents.title")} intro={t("workbench.agents.intro")} />
        <Loading />
      </>
    );
  if (catalog.isError)
    return (
      <>
        <ScreenTitle title={t("workbench.agents.title")} intro={t("workbench.agents.intro")} />
        <LoadError error={catalog.error} onRetry={() => void catalog.refetch()} />
      </>
    );

  const { pods, agents, tools } = catalog.data;
  const byName = new Map(agents.map((a) => [a.name, a]));
  const inPods = new Set(pods.flatMap((p) => [p.lead, ...p.agents]));
  const others = agents.filter((a) => !inPods.has(a.name));

  return (
    <>
      <ScreenTitle title={t("workbench.agents.title")} intro={t("workbench.agents.intro")} />
      <div className="grid gap-4 lg:grid-cols-2">
        <div className="flex flex-col gap-4">
          <h2 className="text-lg font-semibold">{t("workbench.agents.pods")}</h2>
          {pods.map((p) => {
            // The lead first, then its workers, each once.
            const names = [p.lead, ...p.agents.filter((n) => n !== p.lead)];
            return (
              <Panel key={p.id} title={p.name}>
                <p className="text-sm text-gray-700">
                  {t("workbench.agents.lead")}: <span className="font-semibold">{p.lead}</span>
                </p>
                <ul className="flex flex-col gap-2">
                  {names.map((n) => {
                    const a = byName.get(n);
                    return a ? (
                      <AgentRow key={n} agent={a} />
                    ) : (
                      <li key={n} className="rounded-lg border border-gray-200 p-2 text-sm font-semibold">
                        {n}
                      </li>
                    );
                  })}
                </ul>
              </Panel>
            );
          })}
          {others.length > 0 && (
            <Panel title={t("workbench.agents.others")}>
              <ul className="flex flex-col gap-2">
                {others.map((a) => (
                  <AgentRow key={a.name} agent={a} />
                ))}
              </ul>
            </Panel>
          )}
        </div>
        <div className="flex flex-col gap-4">
          <Leases />
          <h2 className="text-lg font-semibold">{t("workbench.agents.toolsByTier")}</h2>
          {TIERS.map((tier) => {
            const list = tools.filter((x) => x.tier === tier);
            return (
              <Panel key={tier} title={t(`workbench.agents.tiers.${tier}`)}>
                {list.length === 0 ? (
                  <p className="text-gray-700">{t("workbench.agents.none")}</p>
                ) : (
                  <ul className="flex flex-col gap-1">
                    {list.map((x) => (
                      <ToolRow key={x.name} tool={x} />
                    ))}
                  </ul>
                )}
              </Panel>
            );
          })}
        </div>
      </div>
    </>
  );
}

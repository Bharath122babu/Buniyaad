// The windows E opens on the office's own furniture:
//   - the mission board: the active and recent runs; picking one flies the camera to its agents and
//     lights them up (and Stop takes the light off);
//   - a rack in the device room: that device's own Workbench panel (Screen, Browser, Terminal, with
//     the same operator rules: the browser's page is for operators only, so others are told so and
//     it is never asked for), or for the editor its status and the files leased now; above it, who
//     holds the device and who waits for it.
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";

import type { Devices, Lease } from "../../../lib/api/runtime";
import { WorkbenchBrowser, WorkbenchScreen, WorkbenchTerminal } from "../../workbench/DeviceScreens";
import { Chip, formatTime, stateTone, useLang } from "../../workbench/ui";
import type { RackState } from "../state/devices";
import { rackOf } from "../state/devices";
import type { RackId } from "../state/layout";
import type { MissionRow } from "../state/mission";
import { Dialog } from "./Dialog";

export function MissionDialog({ rows, focus, onPick, onClear, onClose }: { rows: readonly MissionRow[]; focus: string | null; onPick: (runId: string) => void; onClear: () => void; onClose: () => void }) {
  const { t } = useTranslation();
  const lang = useLang();
  const active = rows.filter((r) => r.active);
  const recent = rows.filter((r) => !r.active);
  const list = (title: string, items: readonly MissionRow[]) =>
    items.length > 0 && (
      <section aria-label={title} className="flex flex-col gap-2">
        <h3 className="font-semibold text-gray-700">{title}</h3>
        <ul className="flex flex-col gap-2">
          {items.map((r) => (
            <li key={r.runId} className={`flex flex-wrap items-center gap-3 rounded-xl border p-3 ${r.runId === focus ? "border-amber-400 bg-amber-50" : "border-gray-200"}`}>
              <div className="flex min-w-0 flex-1 flex-col gap-1">
                <span className="flex flex-wrap items-center gap-2">
                  <Chip tone={stateTone(r.status)}>{t(`workbench.status.${r.status}`, { defaultValue: r.status })}</Chip>
                  {r.waiting > 0 && <Chip tone="wait">{t("office.mission.waiting", { count: r.waiting })}</Chip>}
                  <span className="break-words font-semibold">{r.text}</span>
                </span>
                <span className="text-sm text-gray-600">
                  {r.pod ? t("office.mission.pod", { pod: r.pod }) : t("office.mission.podNone")} · {r.agents.length > 0 ? t("office.mission.agents", { agents: r.agents.join(", ") }) : t("office.mission.noAgents")} · {formatTime(r.createdAt, lang, true)}
                </span>
              </div>
              <Link to={`/workbench/runs/${encodeURIComponent(r.runId)}`} className="text-sm font-semibold text-green-800 underline">
                {t("office.computer.openRun")}
              </Link>
              <button
                type="button"
                disabled={r.agents.length === 0}
                aria-pressed={r.runId === focus}
                onClick={() => onPick(r.runId)}
                className="rounded-lg bg-green-700 px-3 py-2 text-sm font-semibold text-white hover:bg-green-800 disabled:opacity-50"
              >
                {r.runId === focus ? t("office.mission.showing") : t("office.mission.show")}
              </button>
            </li>
          ))}
        </ul>
      </section>
    );
  return (
    <Dialog title={t("office.mission.dialog")} subtitle={t("office.mission.intro")} onClose={onClose}>
      {rows.length === 0 ? (
        <p className="text-gray-700">{t("office.mission.none")}</p>
      ) : (
        <>
          {list(t("office.mission.active"), active)}
          {list(t("office.mission.recent"), recent)}
        </>
      )}
      {focus && (
        <button type="button" onClick={onClear} className="self-start rounded-lg border border-gray-300 px-4 py-2 font-semibold hover:bg-gray-50">
          {t("office.mission.clear")}
        </button>
      )}
    </Dialog>
  );
}

function EditorPanel({ devices, leases }: { devices: Devices | undefined; leases: readonly Lease[] | undefined }) {
  const { t } = useTranslation();
  const ed = devices?.editor;
  const files = (leases ?? []).filter((l) => rackOf(l.resource) === "editor");
  return (
    <div className="flex flex-col gap-3">
      <p className="rounded-xl border border-gray-200 bg-gray-50 p-4">{ed?.available ? t("office.devicePanel.editor.available", { command: ed.command ?? "code" }) : t("office.devicePanel.editor.unavailable", { reason: ed?.reason ?? "—" })}</p>
      <p>{devices?.workspace.enabled ? t("office.devicePanel.editor.workspace", { name: devices.workspace.root_name ?? "" }) : t("office.devicePanel.editor.noWorkspace")}</p>
      {leases !== undefined && (
        <section aria-label={t("office.devicePanel.editor.files")} className="flex flex-col gap-1">
          <h3 className="font-semibold text-green-800">{t("office.devicePanel.editor.files")}</h3>
          {files.length === 0 ? (
            <p className="text-gray-700">{t("office.devicePanel.editor.noFiles")}</p>
          ) : (
            <ul className="flex flex-col gap-1 font-mono text-sm">
              {files.map((l) => (
                <li key={l.resource}>
                  {l.resource.replace(/^file:/, "")} · {l.agent}
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
    </div>
  );
}

export function DevicePanel({ rack, state, devices, leases, onClose }: { rack: RackId; state: RackState | undefined; devices: Devices | undefined; leases: readonly Lease[] | undefined; onClose: () => void }) {
  const { t } = useTranslation();
  const device = t(`office.racks.${rack}`);
  const light = state?.light ?? "off";
  const holders = [...new Set((state?.holders ?? []).map((h) => h.agent))];
  const waiters = [...new Set((state?.waiters ?? []).map((w) => w.agent))];
  return (
    <Dialog title={t("office.devicePanel.title", { device })} subtitle={light === "busy" ? t("office.racks.busy", { agents: holders.join(", ") }) : t(`office.racks.${light}`)} onClose={onClose}>
      <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1">
        <dt className="font-semibold text-gray-600">{t("office.devicePanel.holders")}</dt>
        <dd>{leases === undefined ? t("office.devicePanel.leasesHidden") : holders.length > 0 ? holders.join(", ") : t("office.devicePanel.none")}</dd>
        {waiters.length > 0 && (
          <>
            <dt className="font-semibold text-gray-600">{t("office.devicePanel.waiters")}</dt>
            <dd>{waiters.join(", ")}</dd>
          </>
        )}
      </dl>
      {rack === "desktop" && <WorkbenchScreen />}
      {rack === "browser" && (devices?.operator === true ? <WorkbenchBrowser /> : devices && <p className="text-gray-700">{t("workbench.browser.operatorsOnly")}</p>)}
      {rack === "terminal" && <WorkbenchTerminal />}
      {rack === "editor" && <EditorPanel devices={devices} leases={leases} />}
    </Dialog>
  );
}

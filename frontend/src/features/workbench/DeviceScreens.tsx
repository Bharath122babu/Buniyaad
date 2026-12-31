// The devices the agents work on: Screen (the desktop agent), Browser and Terminal. Each shows the
// backend's own reason when the device is not available, and then no control that could not work.
import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";

import { ErrorBanner } from "../../components/States";
import { ApiError } from "../../lib/api/client";
import { DESKTOP_MODES, runtimeApi, type DesktopControl, type DesktopMode, type Devices } from "../../lib/api/runtime";
import { useScreenshot, useTerminalOutput } from "./polling";
import { useBrowserState, useDevices, wbKeys } from "./queries";
import { Chip, LoadError, Loading, Panel, ScreenTitle, btn, dangerBtn, errText, primaryBtn } from "./ui";

function Unavailable({ what, reason }: { what: string; reason: string | null | undefined }) {
  return (
    <div className="flex flex-col gap-1 rounded-xl border border-gray-200 bg-gray-50 p-4">
      <p className="font-semibold">{what}</p>
      {reason && <p className="text-gray-700">{reason}</p>}
    </div>
  );
}

// ---- /workbench/screen -----------------------------------------------------------------------

type Control = "pause" | "resume" | "stop";
const CONTROL: Record<Control, () => Promise<DesktopControl>> = {
  pause: () => runtimeApi.pauseDesktop(),
  resume: () => runtimeApi.resumeDesktop(),
  stop: () => runtimeApi.stopDesktop(),
};

export function WorkbenchScreen() {
  const { t } = useTranslation();
  const devices = useDevices();
  const desktop = devices.data?.desktop;
  // Non-operators may still Pause and Stop (stopping an agent never needs a permission); the screen
  // itself, Resume and the mode are for operators, so they are not shown to anyone else.
  const operator = devices.data?.operator === true;
  const available = desktop?.available === true;
  const shot = useScreenshot(available && operator);
  const qc = useQueryClient();

  const patchDesktop = (part: Partial<Devices["desktop"]>) =>
    qc.setQueryData<Devices>(wbKeys.devices, (d) => (d ? { ...d, desktop: { ...d.desktop, ...part } } : d));
  const control = useMutation({
    mutationFn: (c: Control) => CONTROL[c](),
    onSuccess: (out) => patchDesktop({ paused: out.paused, mode: out.mode }),
    onSettled: () => void qc.invalidateQueries({ queryKey: wbKeys.devices }),
  });
  const mode = useMutation({
    mutationFn: (m: DesktopMode) => runtimeApi.setDesktopMode(m),
    onSuccess: (out) => patchDesktop({ mode: out.mode }),
    onSettled: () => void qc.invalidateQueries({ queryKey: wbKeys.devices }),
  });
  const busy = control.isPending || mode.isPending;

  return (
    <>
      <ScreenTitle title={t("workbench.screen.title")} intro={t("workbench.screen.intro")} />
      {devices.isPending ? (
        <Loading />
      ) : devices.isError ? (
        <LoadError error={devices.error} onRetry={() => void devices.refetch()} />
      ) : !available || !desktop ? (
        <Unavailable what={t("workbench.screen.unavailable")} reason={desktop?.reason} />
      ) : (
        <div className="grid gap-4 lg:grid-cols-[1fr_18rem]">
          <Panel title={t("workbench.screen.shot")}>
            {!operator ? (
              <p className="text-gray-700">{t("workbench.screen.operatorsOnly")}</p>
            ) : shot.url ? (
              <img src={shot.url} alt={t("workbench.screen.shot")} className="w-full rounded-lg border border-gray-200" />
            ) : shot.state === "none" ? (
              <p className="text-gray-700">{t("workbench.screen.noShot")}</p>
            ) : shot.state === "error" ? (
              <p className="text-red-800">{t("workbench.screen.shotError")}</p>
            ) : (
              <Loading />
            )}
          </Panel>
          <Panel title={t("workbench.screen.controls")}>
            <p className="flex flex-wrap items-center gap-2 text-sm">
              <Chip tone={desktop.paused ? "wait" : "plain"}>{desktop.paused ? t("workbench.screen.paused") : t("workbench.screen.running")}</Chip>
              {desktop.screen && <span className="text-gray-600">{t("workbench.screen.size", { width: desktop.screen.width, height: desktop.screen.height })}</span>}
            </p>
            <div className="flex flex-wrap gap-2">
              {desktop.paused ? (
                operator && <button type="button" className={primaryBtn} disabled={busy} onClick={() => control.mutate("resume")}>
                  {t("workbench.screen.resume")}
                </button>
              ) : (
                <button type="button" className={btn} disabled={busy} onClick={() => control.mutate("pause")}>
                  {t("workbench.screen.pause")}
                </button>
              )}
              <button type="button" className={dangerBtn} disabled={busy} onClick={() => control.mutate("stop")}>
                {t("workbench.screen.stop")}
              </button>
            </div>
            {operator && <label className="flex flex-col gap-1 text-sm">
              <span className="font-semibold">{t("workbench.screen.mode")}</span>
              <select
                value={desktop.mode}
                disabled={busy}
                onChange={(e) => mode.mutate(e.target.value as DesktopMode)}
                className="rounded-lg border border-gray-300 bg-white p-2"
              >
                {DESKTOP_MODES.map((m) => (
                  <option key={m} value={m} disabled={m === "drive" && !desktop.drive_allowed}>
                    {t(`workbench.screen.modes.${m}`)}
                  </option>
                ))}
              </select>
            </label>}
            {operator && !desktop.drive_allowed && <p className="text-xs text-gray-600">{t("workbench.screen.driveOff")}</p>}
            {(control.isError || mode.isError) && <ErrorBanner message={errText(control.error ?? mode.error, t("errors.generic"))} />}
          </Panel>
        </div>
      )}
    </>
  );
}

// ---- /workbench/browser ----------------------------------------------------------------------

export function WorkbenchBrowser() {
  const { t } = useTranslation();
  const devices = useDevices();
  const browser = devices.data?.browser;
  const available = browser?.available === true;
  // The page the browser shows is for operators only (the server answers 403 to anyone else): not asked for.
  const operator = devices.data?.operator === true;
  const state = useBrowserState(available && operator);
  // 409: the browser went away between the two reads; the server says why.
  const gone = state.isError && state.error instanceof ApiError && state.error.status === 409;

  return (
    <>
      <ScreenTitle title={t("workbench.browser.title")} intro={t("workbench.browser.intro")} />
      {devices.isPending ? (
        <Loading />
      ) : devices.isError ? (
        <LoadError error={devices.error} onRetry={() => void devices.refetch()} />
      ) : !available || !browser ? (
        <Unavailable what={t("workbench.browser.unavailable")} reason={browser?.reason} />
      ) : !operator ? (
        <p className="text-gray-700">{t("workbench.browser.operatorsOnly")}</p>
      ) : gone ? (
        <Unavailable what={t("workbench.browser.unavailable")} reason={(state.error as ApiError).message} />
      ) : state.isPending ? (
        <Loading />
      ) : state.isError ? (
        <LoadError error={state.error} onRetry={() => void state.refetch()} />
      ) : (
        <div className="grid gap-4 lg:grid-cols-[1fr_22rem]">
          <Panel title={t("workbench.browser.state")}>
            <dl className="grid grid-cols-[max-content_1fr] gap-x-3 gap-y-1 text-sm">
              <dt className="text-gray-600">{t("workbench.browser.url")}</dt>
              <dd className="break-all font-mono">{state.data.url ?? t("workbench.browser.none")}</dd>
              <dt className="text-gray-600">{t("workbench.browser.pageTitle")}</dt>
              <dd className="break-words">{state.data.title ?? t("workbench.browser.none")}</dd>
              <dt className="text-gray-600">{t("workbench.browser.profile")}</dt>
              <dd>{browser.profile ?? t("workbench.browser.none")}</dd>
            </dl>
            <pre aria-label={t("workbench.browser.state")} className="max-h-[36rem] overflow-auto whitespace-pre-wrap break-words rounded-lg bg-gray-50 p-3 text-xs">
              {state.data.state_text}
            </pre>
          </Panel>
          <Panel title={t("workbench.browser.tabs")}>
            {state.data.tabs.length === 0 ? (
              <p className="text-gray-700">{t("workbench.browser.noTabs")}</p>
            ) : (
              <ul className="flex flex-col gap-1">
                {state.data.tabs.map((tab) => (
                  <li key={tab.id} aria-current={tab.current ? "true" : undefined} className={`rounded-lg border p-2 text-sm ${tab.current ? "border-green-700 bg-green-50" : "border-gray-200"}`}>
                    <span className="flex items-baseline gap-2">
                      <span className="break-words font-semibold">{tab.title || tab.url}</span>
                      {tab.current && <Chip tone="done">{t("workbench.browser.current")}</Chip>}
                    </span>
                    <span className="block break-all font-mono text-xs text-gray-600">{tab.url}</span>
                  </li>
                ))}
              </ul>
            )}
          </Panel>
        </div>
      )}
    </>
  );
}

// ---- /workbench/terminal ---------------------------------------------------------------------

export function WorkbenchTerminal() {
  const { t } = useTranslation();
  const devices = useDevices();
  const terminal = devices.data?.terminal;
  const sessions = terminal?.sessions ?? [];
  const [picked, setPicked] = useState<string | null>(null);
  const current = sessions.find((s) => s.id === picked) ?? sessions[0] ?? null;
  const output = useTerminalOutput(terminal?.available ? (current?.id ?? null) : null, current?.alive ?? false);

  return (
    <>
      <ScreenTitle title={t("workbench.terminal.title")} intro={t("workbench.terminal.intro")} />
      {devices.isPending ? (
        <Loading />
      ) : devices.isError ? (
        <LoadError error={devices.error} onRetry={() => void devices.refetch()} />
      ) : !terminal?.available ? (
        <Unavailable what={t("workbench.terminal.unavailable")} reason={terminal?.reason} />
      ) : sessions.length === 0 || current === null ? (
        <p className="text-gray-700">{t("workbench.terminal.none")}</p>
      ) : (
        <div className="grid gap-4 lg:grid-cols-[16rem_1fr]">
          <Panel title={t("workbench.terminal.sessions")}>
            <ul className="flex flex-col gap-1">
              {sessions.map((s) => (
                <li key={s.id}>
                  <button
                    type="button"
                    aria-pressed={s.id === current.id}
                    onClick={() => setPicked(s.id)}
                    className={`flex w-full flex-col items-start rounded-lg border p-2 text-left text-sm ${s.id === current.id ? "border-green-700 bg-green-50" : "border-gray-200 hover:bg-gray-50"}`}
                  >
                    <span className="flex w-full items-baseline justify-between gap-2">
                      <span className="font-semibold">{s.name}</span>
                      <Chip tone={s.alive ? "done" : "plain"}>{s.alive ? t("workbench.terminal.alive") : t("workbench.terminal.ended")}</Chip>
                    </span>
                    <span className="break-all font-mono text-xs text-gray-600">{s.cwd}</span>
                  </button>
                </li>
              ))}
            </ul>
          </Panel>
          <Panel title={t("workbench.terminal.output", { name: current.name })}>
            {output.error && <p className="text-sm text-red-800">{t("workbench.terminal.outputError")}</p>}
            {output.trimmed && <p className="text-xs text-gray-600">{t("workbench.terminal.trimmed")}</p>}
            {output.text === "" ? (
              <p className="text-gray-700">{t("workbench.terminal.empty")}</p>
            ) : (
              <pre
                aria-label={t("workbench.terminal.output", { name: current.name })}
                className="max-h-[40rem] overflow-auto whitespace-pre-wrap break-words rounded-lg border border-gray-200 bg-gray-50 p-3 font-mono text-xs text-gray-900"
              >
                {output.text}
              </pre>
            )}
          </Panel>
        </div>
      )}
    </>
  );
}

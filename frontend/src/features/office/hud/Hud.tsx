// The DOM over the 3D view: the status bar, the crosshair and its "Press E" prompt, the command box
// (POST /v1/commands), the dock of the founder screens and the Workbench, and the card of keys.
import { useState, type RefObject } from "react";
import { useMutation } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";

import { ApiError } from "../../../lib/api/client";
import { runtimeApi, type CommandResult } from "../../../lib/api/runtime";
import { useSession } from "../../../lib/session";
import { COMMANDS, commandEffect, completions, type CommandEffect } from "../state/commands";
import type { Room } from "../state/layout";
import type { OfficeState } from "../state/reducer";
import { useOffice } from "../state/store";

const chip = "rounded-full px-3 py-1 text-sm font-semibold";
export const hudBtn =
  "inline-flex min-h-10 items-center justify-center gap-1 rounded-lg bg-slate-900/80 px-3 py-2 text-sm font-semibold text-white ring-1 ring-white/20 hover:bg-slate-700 focus-visible:outline-4 focus-visible:outline-amber-400";

export function TopBar({ counts, error }: { counts: OfficeState["counts"]; error: boolean }) {
  const { t } = useTranslation();
  return (
    <div role="status" aria-label={t("office.top.label")} className="pointer-events-none absolute left-1/2 top-3 flex -translate-x-1/2 flex-wrap items-center gap-1 rounded-full bg-slate-950/80 p-1 ring-1 ring-white/20 shadow-lg">
      <span className={`${chip} bg-teal-300 text-slate-950`}>{t("office.top.working", { count: counts.working })}</span>
      <span className={`${chip} ${counts.waiting > 0 ? "bg-amber-400 text-slate-900" : "bg-slate-800/80 text-white"}`}>{t("office.top.waiting", { count: counts.waiting })}</span>
      <span className={`${chip} ${counts.unread > 0 ? "bg-sky-300 text-slate-900" : "bg-slate-800/80 text-white"}`}>{t("office.top.unread", { count: counts.unread })}</span>
      {counts.incoming > 0 && <span className={`${chip} bg-slate-800/80 text-white`}>{t("office.top.incoming", { count: counts.incoming })}</span>}
      {error && <span className={`${chip} bg-red-700 text-white`}>{t("office.top.offline")}</span>}
    </div>
  );
}

/** The crosshair, and what E would open (the store's target, which the player sets as she turns). */
export function Aim() {
  const { t } = useTranslation();
  const target = useOffice((s) => s.target);
  return (
    <>
      <div aria-hidden="true" className="pointer-events-none absolute left-1/2 top-1/2 h-4 w-4 -translate-x-1/2 -translate-y-1/2">
        <div className="absolute left-1/2 top-0 h-4 w-0.5 -translate-x-1/2 bg-white/90 shadow" />
        <div className="absolute left-0 top-1/2 h-0.5 w-4 -translate-y-1/2 bg-white/90 shadow" />
      </div>
      {target && (
        <p role="status" className="pointer-events-none absolute left-1/2 top-[58%] -translate-x-1/2 rounded-lg bg-slate-900/85 px-4 py-2 text-lg font-semibold text-white">
          {target.kind === "inbox"
            ? t("office.prompt.inbox")
            : target.kind === "mission"
              ? t("office.prompt.mission")
              : target.kind === "rack"
                ? t("office.prompt.rack", { device: t(`office.racks.${target.rack}`) })
                : t("office.prompt.agent", { agent: target.agent })}
        </p>
      )}
    </>
  );
}

export function StartHint() {
  const { t } = useTranslation();
  return (
    <div className="pointer-events-none absolute bottom-24 left-1/2 flex -translate-x-1/2 flex-col items-center gap-1 rounded-xl bg-slate-950/80 ring-1 ring-white/20 px-5 py-2 text-center text-white">
      <p className="text-lg font-semibold">{t("office.start")}</p>
      <p className="text-sm text-slate-300">{t("office.startHint")}</p>
    </div>
  );
}

const SCREENS = [
  { to: "/home", key: "home" },
  { to: "/talk", key: "talk" },
  { to: "/hisaab", key: "hisaab" },
  { to: "/checks", key: "checks" },
  { to: "/agents", key: "agents" },
  { to: "/settings", key: "settings" },
  { to: "/workbench", key: "workbench" },
] as const;

export function Dock({ onInbox, onHelp, unread, onSettings, muted, onMute, onPhone }: { onInbox: () => void; onHelp: () => void; unread: number; onSettings?: () => void; muted?: boolean; onMute?: () => void; onPhone?: () => void }) {
  const { t } = useTranslation();
  const planId = useSession(s=>s.businessId);
  return (
    <details className="astra-menu" onClick={(e)=>{if((e.target as HTMLElement).closest("button,a")) e.currentTarget.open=false}}>
      <summary>Menu {unread>0?"· "+unread:""} ☰</summary>
      <nav aria-label={t("office.dock.label")} className="grid grid-cols-2 gap-2">
      <Link className={hudBtn} to="/launch">My businesses</Link>
      {planId && <Link className={hudBtn} to={`/studio/${planId}/summary`}>Summary</Link>}
      {planId && <Link className={hudBtn} to={`/studio/${planId}/orders`}>Orders & cash</Link>}
      <Link className={hudBtn} to={planId ? `/studio/${planId}` : "/studio"}>Business plan</Link>
      <Link className={hudBtn} to="/library">Library</Link>
      <Link className={hudBtn} to="/planboard">Plan Board</Link>
      <button type="button" className={hudBtn} onClick={onInbox}>
        {t("office.dock.inbox")}
        {unread > 0 && <span className="rounded-full bg-sky-300 px-2 text-xs text-slate-900">{unread}</span>}
      </button>
      <button type="button" className={hudBtn} onClick={onHelp}>
        {t("office.dock.help")}
      </button>
      {onPhone && (
        <button type="button" className={hudBtn} onClick={onPhone}>
          {t("office.dock.phone")}
        </button>
      )}
      {onSettings && (
        <button type="button" className={hudBtn} onClick={onSettings}>
          {t("office.dock.graphics")}
        </button>
      )}
      {onMute && (
        <button type="button" className={hudBtn} aria-pressed={!muted} onClick={onMute}>
          {muted ? t("office.dock.soundOff") : t("office.dock.soundOn")}
        </button>
      )}
      {SCREENS.map((s) => (
        <Link key={s.to} to={s.to} className={hudBtn}>
          {t(`office.dock.${s.key}`)}
        </Link>
      ))}
    </nav></details>
  );
}

/** The keys card: every key of the office (docs/V1_01_PLAN.md section 6), the rooms' numbers and the commands. */
export const HELP_KEYS = ["start", "move", "run", "release", "interact", "peek", "pause", "message", "talk", "flag", "desk", "room", "command", "view", "follow", "overview", "mute"] as const;

export function HelpCard({ rooms, onClose }: { rooms: Room[]; onClose: () => void }) {
  const { t } = useTranslation();
  const keys = HELP_KEYS;
  return (
    <section aria-labelledby="office-help" className="absolute z-30 max-h-[80vh] overflow-auto right-3 top-14 w-[26rem] max-w-[90vw] rounded-2xl bg-slate-900/95 p-5 text-white shadow-xl ring-1 ring-white/20">
      <div className="mb-3 flex items-center justify-between">
        <h2 id="office-help" className="text-lg font-bold">
          {t("office.help.title")}
        </h2>
        <button type="button" className={hudBtn} onClick={onClose}>
          {t("office.help.close")}
        </button>
      </div>
      <p className="text-sm text-teal-200">/floor opens department orders. /terminal shows execution. /memory opens team goals. /relay Engineering Lead → Backend Builder | Review API (type -&gt; for the arrow). /assemble starts a staged engineering build. /talk Scribe goes to a desk and opens chat. /engineering /codex opens a draft in Projects. /project stock Lotus delivers a ZIP. Hold T to speak to one selected or targeted agent. Browser speech may use online processing. Keep private details out of chat. H flags a mistake. R resets the avatar only.</p>
      <ul className="flex flex-col gap-1.5 text-sm">
        {keys.map((k) => (
          <li key={k}>{t(`office.help.${k}`)}</li>
        ))}
      </ul>
      {rooms.length > 0 && (
        <>
          <h3 className="mb-1 mt-4 text-sm font-semibold text-slate-300">{t("office.help.rooms")}</h3>
          <ul className="grid grid-cols-2 gap-1 text-sm">
            {rooms.map((r) => (
              <li key={r.id}>
                {r.key} · {t(`office.rooms.${r.id}`, { defaultValue: r.name })}
              </li>
            ))}
          </ul>
        </>
      )}
      <h3 className="mb-1 mt-4 text-sm font-semibold text-slate-300">{t("office.help.commands")}</h3>
      <p className="font-mono text-xs leading-relaxed text-slate-200">{COMMANDS.map((c) => c.name).join("  ")}</p>
    </section>
  );
}

/**
 * The command box (/): a line that starts with "/" goes to POST /v1/commands and its answer's `message` is shown;
 * `/go` takes her to the agent when it is available, `/call` brings the agent to her, `/inbox` opens the inbox. A
 * plain task starts a run with her business, as before (POST /v1/runs); her paper goes to the Orchestrator. Suggestions complete commands and the catalogue's agent names
 * (Tab or a click takes one, the arrows pick).
 */
export function CommandBox({ inputRef, agents, onEffect }: { inputRef: RefObject<HTMLInputElement | null>; agents: readonly string[]; onEffect: (effect: CommandEffect, text: string) => void }) {
  const { t } = useTranslation();
  const [text, setText] = useState("");
  const [pick, setPick] = useState(0);
  const [answer, setAnswer] = useState<{ ok: boolean; message: string } | null>(null);
  const businessId = useSession((s) => s.businessId) ?? "";
  const send = useMutation({
    mutationFn: async (v: string): Promise<CommandResult> => {
      if (/^\/talk /i.test(v)) return runtimeApi.command(v.replace(/^\/talk /i,"/go "), businessId || undefined);
      if (v.startsWith("/")) return runtimeApi.command(v, businessId || undefined);
      const r = await runtimeApi.createRun(v, { businessId: businessId || undefined });
      return { ok: true, kind: "run", result: { run_id: r.run_id }, message: "" };
    },
    onSuccess: (r, v) => {
      setText("");
      setAnswer({ ok: r.ok, message: r.kind === "run" && r.ok ? t("office.command.started", { text: v }) : r.message });
      if (r.ok) inputRef.current?.blur();
      onEffect(commandEffect(r), v);
      if(r.ok&&/^\/(launch|post|email|money|build)\b/i.test(v))useOffice.getState().open({kind:"floor",tab:"Terminal"});
    },
  });
  const options = completions(text, agents);
  if (/^\/[a-z]+$/i.test(text)) {
    for(const cmd of ["/planboard","/library","/floor","/memory","/terminal","/launch","/build","/money","/post","/email","/share","/note","/read","/assemble","/talk","/relay","/projects","/agent","/tool","/engineering","/codex","/claude","/opencode","/gemini"]){
      if(cmd.startsWith(text.toLowerCase()) && cmd!==text.toLowerCase() && options.length<8) options.push(cmd+" ");
    }
  } else if (/^\/(talk|agent|relay) /i.test(text)){
    const [cmd,...rest]=text.split(" ");
    options.push(...agents.filter(a=>a.toLowerCase().startsWith(rest.join(" ").toLowerCase())).slice(0,6).map(a=>cmd+" "+a+(cmd==="/relay"?" -> ":" ")));
  }
  const listId = "office-command-suggestions";
  const take = (v: string) => {
    setText(v);
    setPick(0);
    inputRef.current?.focus();
  };
  return (
    <form
      className="absolute bottom-5 left-1/2 -translate-x-1/2 flex w-[38rem] max-w-[94vw] flex-col gap-1"
      onSubmit={(e) => {
        e.preventDefault();
        const v = text.trim();
        if (/^\/(planboard|library)$/i.test(v)) {
          location.assign(v.toLowerCase()); return;
        }
        const tab=({"/floor":"Orders","/memory":"Memory","/terminal":"Terminal","/delivery":"Delivery"} as Record<string,string>)[v.toLowerCase()]
        if(tab){
          inputRef.current?.blur();setText("");useOffice.getState().open({kind:"floor",tab});return;
        }
        if (/^\/(?:agent |engineering\b|opencode\b|codex\b|claude\b|gemini\b|tool |projects$)/i.test(v)) {
          sessionStorage.setItem("astraDraft",v==="/projects"?"":v);
          location.assign("/projects"); return;
        }
        if (v && !send.isPending) send.mutate(v);
      }}
    >
      {options.length > 0 && (
        <ul id={listId} role="listbox" aria-label={t("office.command.suggestions")} className="flex flex-col overflow-hidden rounded-lg bg-slate-900/95 text-white ring-1 ring-white/25">
          {options.map((o, i) => (
            <li key={o} role="option" aria-selected={i === pick}>
              <button type="button" tabIndex={-1} className={`w-full px-3 py-1.5 text-left text-sm ${i === pick ? "bg-slate-700" : "hover:bg-slate-800"}`} onMouseDown={(e) => e.preventDefault()} onClick={() => take(o)}>
                {o.trim()}
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className="flex gap-2">
        <input
          ref={inputRef}
          aria-label={t("office.command.label")}
          aria-autocomplete="list"
          aria-controls={options.length > 0 ? listId : undefined}
          value={text}
          onChange={(e) => {
            setText(e.target.value);
            setPick(0);
          }}
          onKeyDown={(e) => {
            if (e.key === "Escape") e.currentTarget.blur();
            else if (options.length > 0 && (e.key === "Tab" || e.key === "ArrowDown" || e.key === "ArrowUp")) {
              e.preventDefault();
              if (e.key === "Tab") take(options[pick] ?? options[0]!);
              else setPick((p) => (p + (e.key === "ArrowDown" ? 1 : options.length - 1)) % options.length);
            }
          }}
          maxLength={4000}
          placeholder={t("office.command.placeholder")}
          className="min-h-10 min-w-0 flex-1 rounded-lg bg-slate-900/85 px-3 text-white ring-1 ring-white/25 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-amber-400"
        />
        <button type="submit" className={hudBtn} disabled={send.isPending || !text.trim()}>
          {send.isPending ? t("office.command.sending") : t("office.command.send")}
        </button>
      </div>
      {send.isError ? (
        <p role="alert" className="rounded-lg bg-red-800/90 px-3 py-1 text-sm text-white">
          {send.error instanceof ApiError ? send.error.message : t("errors.generic")}
        </p>
      ) : (
        answer && (
          <p role={answer.ok ? "status" : "alert"} className={`whitespace-pre-wrap rounded-lg px-3 py-1 text-sm ${answer.ok ? "bg-slate-900/80 text-slate-200" : "bg-red-800/90 text-white"}`}>
            {answer.message}
          </p>
        )
      )}
    </form>
  );
}

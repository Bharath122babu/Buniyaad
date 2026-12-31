// The v1.01 windows and lines over the office (docs/V1_01_PLAN.md sections 6, 7 and 12):
//   - the chat (E then Y): a message to the agent while it works, its reply here and over its head;
//   - the flag (H): "something is wrong", with an optional note; the agent stops and asks her what to change;
//   - the look (I): a card with what the agent does now, which follows her and interrupts nothing;
//   - the phone panel: what the Personal Assistant may send her phone (GET /v1/notify, never a destination), with
//     a test message for operators;
//   - the "reconnecting" banner while the feed is offline, and the notice line (a command's answer, talk).
import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";

import { ApiError } from "../../../lib/api/client";
import { runtimeApi } from "../../../lib/api/runtime";
import type { AgentActivity } from "../state/reducer";
import { useOffice } from "../state/store";
import { useActivityText } from "../text";
import { Dialog } from "./Dialog";
import { hudBtn } from "./Hud";
import { sendChat } from "./Voice";

const field = "w-full rounded-lg border border-gray-300 p-3 text-base focus:outline-none focus:ring-2 focus:ring-green-700";
const primary = "inline-flex min-h-11 items-center justify-center rounded-lg bg-green-700 px-4 py-2 font-semibold text-white hover:bg-green-800 disabled:opacity-50";

export function ChatDialog({ agent, onClose }: { agent: string; onClose: () => void }) {
  const { t, i18n } = useTranslation();
  const [text, setText] = useState("");
  const send = useMutation({
    mutationFn: async (v: string) => {
      const out = await sendChat(agent, v, i18n.language === "hi" ? "hi" : "en", t);
      if ("error" in out) throw new Error(out.error);
      return out;
    },
    onSuccess: () => setText(""),
  });
  return (
    <Dialog title={t("office.chat.title", { agent })} onClose={onClose}>
      <form
        className="flex flex-col gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          const v = text.trim();
          if (v && !send.isPending) send.mutate(v);
        }}
      >
        <label className="flex flex-col gap-1">
          <span className="font-semibold">{t("office.chat.label")}</span>
          <textarea autoFocus rows={3} maxLength={4000} value={text} onChange={(e) => setText(e.target.value)} placeholder={t("office.chat.placeholder", { agent })} className={field} />
        </label>
        <button type="submit" className={`${primary} self-start`} disabled={send.isPending || !text.trim()}>
          {send.isPending ? t("office.chat.sending") : t("office.chat.send")}
        </button>
      </form>
      {send.isError && (
        <p role="alert" className="rounded-lg bg-red-50 p-3 text-red-800">
          {send.error.message}
        </p>
      )}
      {send.data && (
        <section aria-label={t("office.chat.reply", { agent })} className="rounded-lg bg-green-50 p-3">
          <h3 className="font-semibold text-green-900">{t("office.chat.reply", { agent })}</h3>
          <p className="whitespace-pre-wrap break-words">{send.data.reply}</p>
          {send.data.noted && <p className="mt-1 text-sm text-gray-700">{t("office.chat.noted")}</p>}
        </section>
      )}
    </Dialog>
  );
}

export function FlagDialog({ agent, onClose, onFlagged }: { agent: string; onClose: () => void; onFlagged?: () => void }) {
  const { t } = useTranslation();
  const [note, setNote] = useState("");
  const flag = useMutation({ mutationFn: (v: string) => runtimeApi.flagAgent(agent, v || undefined), onSuccess: () => onFlagged?.() });
  return (
    <Dialog title={t("office.flag.title", { agent })} onClose={onClose}>
      <p>{t("office.flag.intro", { agent })}</p>
      {flag.isSuccess ? (
        <p role="status" className="rounded-lg bg-green-50 p-3 text-green-900">
          {t("office.flag.done", { agent })}
        </p>
      ) : (
        <form
          className="flex flex-col gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            if (!flag.isPending) flag.mutate(note.trim());
          }}
        >
          <label className="flex flex-col gap-1">
            <span className="font-semibold">{t("office.flag.note")}</span>
            <textarea autoFocus rows={3} maxLength={2000} value={note} onChange={(e) => setNote(e.target.value)} className={field} />
          </label>
          <button type="submit" className={`${primary} self-start bg-red-700 hover:bg-red-800`} disabled={flag.isPending}>
            {flag.isPending ? t("office.flag.sending") : t("office.flag.send")}
          </button>
        </form>
      )}
      {flag.isError && (
        <p role="alert" className="rounded-lg bg-red-50 p-3 text-red-800">
          {flag.error instanceof ApiError ? flag.error.message : t("office.flag.error", { agent })}
        </p>
      )}
    </Dialog>
  );
}

/** I: what the agent does now, in a card that leaves the view and the keys to her. */
export function PeekCard({ activity }: { activity: AgentActivity }) {
  const { t, bubble, state } = useActivityText();
  const g = activity.goal;
  const line = activity.reply ?? activity.lastLine ?? "";
  return (
    <section aria-label={t("office.peek.title", { agent: activity.agent })} className="pointer-events-auto absolute left-3 top-14 w-[24rem] max-w-[40vw] rounded-2xl bg-slate-900/90 p-4 text-white shadow-xl ring-1 ring-white/20">
      <div className="mb-2 flex items-center justify-between gap-2">
        <h2 className="text-lg font-bold">{t("office.peek.title", { agent: activity.agent })}</h2>
        <button type="button" className={hudBtn} onClick={() => useOffice.getState().setPeek(null)}>
          {t("office.peek.close")}
        </button>
      </div>
      <p className="font-semibold text-amber-300">{state(activity.kind)}</p>
      <dl className="mt-2 grid grid-cols-[max-content_1fr] gap-x-3 gap-y-1 text-sm">
        <dt className="text-slate-400">{t("office.peek.goal")}</dt>
        <dd className="break-words">{g?.text ?? t("office.peek.none")}</dd>
        <dt className="text-slate-400">{t("office.peek.step")}</dt>
        <dd className="break-words">{g?.step ?? bubble(activity.bubble) ?? t("office.peek.none")}</dd>
        <dt className="text-slate-400">{t("office.peek.tool")}</dt>
        <dd className="break-words font-mono text-xs">{activity.tool ?? activity.lastTool ?? t("office.peek.none")}</dd>
        <dt className="text-slate-400">{t("office.peek.line")}</dt>
        <dd className="break-words">{line || t("office.peek.none")}</dd>
      </dl>
    </section>
  );
}

export function PhonePanel({ operator, onClose }: { operator: boolean; onClose: () => void }) {
  const { t } = useTranslation();
  const info = useQuery({ queryKey: ["office", "notify"], queryFn: () => runtimeApi.notify(), retry: false });
  const test = useMutation({ mutationFn: () => runtimeApi.notifyTest() });
  return (
    <Dialog title={t("office.phone.title")} onClose={onClose}>
      <p>{t("office.phone.intro")}</p>
      {info.isError && (
        <p role="alert" className="rounded-lg bg-red-50 p-3 text-red-800">
          {t("office.phone.error")}
        </p>
      )}
      {info.data && (
        <dl className="flex flex-col gap-1" aria-label={t("office.phone.title")}>
          <dt className="sr-only">{t("office.phone.title")}</dt>
          <dd>{t("office.phone.channel", { channel: t(`office.phone.channels.${info.data.channel}`, { defaultValue: info.data.channel }) })}</dd>
          <dd>{info.data.configured ? t("office.phone.configured") : t("office.phone.notConfigured")}</dd>
          <dd>{t("office.phone.quiet", { hours: info.data.quiet_hours })}</dd>
        </dl>
      )}
      {operator ? (
        <div className="flex flex-col gap-2">
          <button type="button" className={`${primary} self-start`} disabled={test.isPending || !info.data?.configured} onClick={() => test.mutate()}>
            {test.isPending ? t("office.phone.testing") : t("office.phone.test")}
          </button>
          {test.data && <p role="status">{test.data.sent ? t("office.phone.sent") : t("office.phone.notSent")}</p>}
          {test.isError && (
            <p role="alert" className="rounded-lg bg-red-50 p-3 text-red-800">
              {test.error instanceof ApiError ? test.error.message : t("office.phone.notSent")}
            </p>
          )}
        </div>
      ) : (
        <p className="text-sm text-gray-700">{t("office.phone.operatorOnly")}</p>
      )}
    </Dialog>
  );
}

/** While the feed cannot reach the server: it reconnects by itself (with a growing wait). */
export function ReconnectBanner({ attempt }: { attempt: number }) {
  const { t } = useTranslation();
  return (
    <p role="status" className="pointer-events-none absolute left-1/2 top-14 -translate-x-1/2 rounded-full bg-red-700 px-4 py-2 font-semibold text-white shadow">
      {t("office.top.reconnecting", { attempt })}
    </p>
  );
}

/** The notice line: the answer to her command, what she said, why the office could not listen. */
export function NoticeLine() {
  const notice = useOffice((s) => s.notice);
  if (!notice) return null;
  return (
    <p role={notice.tone === "error" ? "alert" : "status"} className={`pointer-events-none absolute bottom-28 left-1/2 z-10 w-max max-w-[76vw] whitespace-pre-line -translate-x-1/2 rounded-xl px-4 py-2 text-center font-semibold text-white shadow ${notice.tone === "error" ? "bg-red-800/95" : "bg-slate-900/90"}`}>
      {notice.text}
    </p>
  );
}

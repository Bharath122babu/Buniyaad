// Small pieces shared by the Workbench screens: panels, chips, times and numbers.
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { ErrorBanner } from "../../components/States";
import { ApiError } from "../../lib/api/client";
import type { Lang } from "../../lib/i18n/format";
import { useSession } from "../../lib/session";

const LOCALE: Record<Lang, string> = { hi: "hi-IN", en: "en-IN" };

export const errText = (e: unknown, fallback: string) => (e instanceof ApiError ? e.message : fallback);

export const btn =
  "inline-flex min-h-10 items-center justify-center gap-2 rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm font-medium text-gray-800 hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-50";
export const primaryBtn =
  "inline-flex min-h-10 items-center justify-center gap-2 rounded-lg bg-green-700 px-4 py-2 text-sm font-semibold text-white hover:bg-green-800 disabled:cursor-not-allowed disabled:opacity-50";
export const dangerBtn =
  "inline-flex min-h-10 items-center justify-center gap-2 rounded-lg bg-red-700 px-4 py-2 text-sm font-semibold text-white hover:bg-red-800 disabled:cursor-not-allowed disabled:opacity-50";
export const backLink = "self-start text-sm font-medium text-green-800 underline";

export function Panel({ title, children, className = "" }: { title: string; children: ReactNode; className?: string }) {
  return (
    <section aria-label={title} className={`flex flex-col gap-3 rounded-xl border border-gray-200 bg-white p-4 ${className}`}>
      <h2 className="text-base font-semibold text-green-800">{title}</h2>
      {children}
    </section>
  );
}

export function ScreenTitle({ title, intro }: { title: string; intro?: string }) {
  return (
    <div className="flex flex-col gap-1">
      <h1 className="text-2xl font-bold">{title}</h1>
      {intro && <p className="text-gray-700">{intro}</p>}
    </div>
  );
}

type Tone = "done" | "bad" | "wait" | "plain";
const TONES: Record<Tone, string> = {
  done: "bg-green-700 text-white",
  bad: "border border-red-700 bg-red-50 text-red-800",
  wait: "border-2 border-green-700 bg-white text-green-800",
  plain: "bg-gray-100 text-gray-800",
};

export function Chip({ tone = "plain", children }: { tone?: Tone; children: ReactNode }) {
  return <span className={`inline-block shrink-0 rounded-full px-2.5 py-0.5 text-xs font-semibold ${TONES[tone]}`}>{children}</span>;
}

/** The chip tone of a run status or task state. */
export function stateTone(state: string): Tone {
  if (state === "completed") return "done";
  if (state === "failed" || state === "rejected") return "bad";
  if (state === "input_required") return "wait";
  return "plain";
}

/** A load error with its retry, as the server words it. */
export function LoadError({ error, onRetry }: { error: unknown; onRetry: () => void }) {
  const { t } = useTranslation();
  return <ErrorBanner message={errText(error, t("workbench.loadError"))} onRetry={onRetry} />;
}

export function Loading() {
  return <p aria-busy="true" className="text-gray-600">…</p>;
}

export function useLang(): Lang {
  return useSession((s) => s.language);
}

export function useNumber() {
  const lang = useLang();
  return (n: number) => new Intl.NumberFormat(LOCALE[lang], { numberingSystem: "latn" }).format(n);
}

/** A time from the server (UTC, with or without "Z") in the reader's own clock. */
export function formatTime(at: string | null | undefined, lang: Lang, withDate = false): string {
  if (!at) return "";
  const d = new Date(/(Z|[+-]\d\d:?\d\d)$/i.test(at) ? at : `${at}Z`);
  if (Number.isNaN(d.getTime())) return at;
  const opts: Intl.DateTimeFormatOptions = withDate
    ? { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }
    : { hour: "2-digit", minute: "2-digit", second: "2-digit" };
  return d.toLocaleString(LOCALE[lang], { ...opts, numberingSystem: "latn" });
}

/** A short readable form of any value from the server: text as is, the rest as compact JSON. */
export function showValue(v: unknown, max = 300): string {
  const s = typeof v === "string" ? v : v === undefined ? "" : JSON.stringify(v);
  return s.length > max ? `${s.slice(0, max - 1)}…` : s;
}

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";

import { api } from "../lib/api";
import { formatPaise } from "../lib/i18n/format";
import { useSession } from "../lib/session";
import { Sheet } from "./Sheet";
import { Skeleton, ErrorBanner } from "./States";

type Target = { path: string } | { placeholder: string };

/** A number she can tap to see where it came from (design v3, F5 NumberWithSource). */
export function NumberWithSource({ label, value, target }: { label: string; value: string; target: Target }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="flex w-full flex-col items-start rounded-2xl bg-green-50 p-4 text-left focus-visible:outline-4 focus-visible:outline-green-600"
      >
        <span className="text-base text-gray-600">{label}</span>
        <span className="text-2xl font-bold">
          {value} <span aria-hidden="true" className="text-base text-green-700">ⓘ</span>
        </span>
      </button>
      <ProvenanceSheet open={open} target={open ? target : null} onClose={() => setOpen(false)} />
    </>
  );
}

function show(v: unknown, path: string, lang: "hi" | "en"): string {
  if (typeof v === "number" && /(price|amount|savings|total|profit|revenue|cost|gap|cash|paise|max_loss)/.test(path)) return formatPaise(v, lang);
  if (v === null || v === undefined) return "—";
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}

export function ProvenanceSheet({ open, target, onClose }: { open: boolean; target: Target | null; onClose: () => void }) {
  const { t } = useTranslation();
  const businessId = useSession((s) => s.businessId);
  const lang = useSession((s) => s.language);
  const q = useQuery({
    queryKey: ["provenance", businessId, target],
    queryFn: () => api.provenance(businessId as string, target as Record<string, string>),
    enabled: open && target !== null && !!businessId,
  });
  return (
    <Sheet open={open} title={t("source.title")} onClose={onClose}>
      {q.isPending && <Skeleton lines={2} />}
      {q.isError && <ErrorBanner message={t("errors.generic")} onRetry={() => q.refetch()} />}
      {q.data && (
        <div className="flex flex-col gap-3 text-lg">
          <p className="text-2xl font-bold">{show(q.data.value, q.data.path, lang)}</p>
          {q.data.kind === "input" ? (
            <>
              <p>{t(`source.${q.data.source ?? "default"}`)}</p>
              {q.data.said && (
                <blockquote className="rounded-xl bg-gray-100 p-3">
                  {t("source.youSaid")}: “{q.data.said.text}”
                </blockquote>
              )}
            </>
          ) : (
            <>
              <p>
                {t("source.computed")}
                {q.data.node_name ? ` · ${q.data.node_name}` : ""}
              </p>
              {q.data.inputs && q.data.inputs.length > 0 && (
                <div>
                  <p className="font-semibold">{t("source.madeFrom")}</p>
                  <ul className="flex flex-col gap-1">
                    {q.data.inputs.map((i) => (
                      <li key={i.path} className="flex justify-between gap-2 rounded-lg bg-white px-3 py-2 text-base">
                        <span className="break-all text-gray-700">{i.path}</span>
                        <span className="font-medium">
                          {i.value !== undefined ? show(i.value, i.path, lang) : ""} {i.source ? `· ${t(`source.${i.source}`)}` : ""}
                        </span>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </>
          )}
        </div>
      )}
    </Sheet>
  );
}

import { useMutation } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { create } from "zustand";
import { persist } from "zustand/middleware";

import { Button } from "../../components/Button";
import { ListenButton } from "../../components/ListenButton";
import { EmptyState, ErrorBanner, Skeleton } from "../../components/States";
import { api } from "../../lib/api";
import { useRefreshBusiness, useSchemes } from "../../lib/api/queries";
import { useSession } from "../../lib/session";

// Ticked documents stay on her phone only.
const useChecklist = create<{ ticked: Record<string, boolean>; toggle: (k: string) => void }>()(
  persist((set) => ({ ticked: {}, toggle: (k) => set((s) => ({ ticked: { ...s.ticked, [k]: !s.ticked[k] } })) }), { name: "ff-scheme-checklist" }),
);

// /schemes — design v3, F4 "Schemes": what she may qualify for, why, and the papers needed.
// The data is a draft until someone checks it against the official source, and the screen says so.
export function Schemes() {
  const { t } = useTranslation();
  const businessId = useSession((s) => s.businessId) as string;
  const lang = useSession((s) => s.language);
  const q = useSchemes(businessId);
  const refresh = useRefreshBusiness();
  const { ticked, toggle } = useChecklist();
  const dismiss = useMutation({ mutationFn: (id: string) => api.dismissScheme(businessId, id), onSuccess: () => void refresh(businessId) });

  if (q.isPending) return <Skeleton />;
  if (q.isError) return <ErrorBanner message={t("errors.generic")} onRetry={() => q.refetch()} />;
  const matches = q.data.matches.filter((m) => !q.data.hidden.includes(m.id));

  return (
    <section className="flex flex-col gap-4">
      <h1 className="text-2xl font-bold">{t("schemes.title")}</h1>
      {q.data.verified !== true && (
        <p role="note" className="rounded-2xl bg-gray-100 p-4 text-lg text-gray-900">
          ⚠ {t("schemes.unverified")}
        </p>
      )}
      {matches.length === 0 && <EmptyState id="schemes-empty" text={t("schemes.none")} />}
      <ul className="flex flex-col gap-3">
        {matches.map((m) => (
          <li key={m.id} className="flex flex-col gap-2 rounded-2xl bg-green-50 p-4">
            <div className="flex items-start justify-between gap-2">
              <h2 className="text-lg font-bold">{m.name[lang]}</h2>
              <ListenButton id={`scheme-${m.id}`} text={`${m.name[lang]}. ${m.benefit[lang]}`} />
            </div>
            <p className={`text-base font-medium ${m.level === "likely" ? "text-green-800" : "text-gray-700"}`}>
              {m.level === "likely" ? t("schemes.likely") : t("schemes.check")}
            </p>
            <p className="text-lg">{m.benefit[lang]}</p>
            <fieldset>
              <legend className="font-semibold">{t("schemes.documents")}</legend>
              {m.documents[lang].map((doc) => {
                const key = `${m.id}:${doc}`;
                return (
                  <label key={key} className="flex min-h-12 items-center gap-3 text-lg">
                    <input type="checkbox" className="h-6 w-6" checked={!!ticked[key]} onChange={() => toggle(key)} />
                    {doc}
                  </label>
                );
              })}
            </fieldset>
            <p className="text-sm text-gray-600">
              {t("schemes.source")}: {m.source_name}
              {m.source_url ? (
                <>
                  {" · "}
                  <a href={m.source_url} target="_blank" rel="noreferrer" className="underline">
                    {m.source_url}
                  </a>
                </>
              ) : null}
            </p>
            <Button variant="ghost" disabled={dismiss.isPending} onClick={() => dismiss.mutate(m.id)}>
              {t("schemes.dismiss")}
            </Button>
          </li>
        ))}
      </ul>
    </section>
  );
}

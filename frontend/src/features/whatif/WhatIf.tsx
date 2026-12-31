import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";

import { Button } from "../../components/Button";
import { ListenButton } from "../../components/ListenButton";
import { ErrorBanner, Skeleton } from "../../components/States";
import { api, ApiError } from "../../lib/api";
import { useForks, useRefreshBusiness } from "../../lib/api/queries";
import type { CompareSide, PatchView } from "../../lib/api/types";
import { ReadbackCard } from "../../components/ReadbackCard";
import { formatPaise } from "../../lib/i18n/format";
import { useSession } from "../../lib/session";

const TEMPLATES = ["rent_stall", "raise_price", "add_product", "small_loan"] as const;
type Template = (typeof TEMPLATES)[number];

// /whatif — design v3, F4 "What if": try a change on a copy, compare it side by side,
// then use it or leave it. The real plan changes only on "Use this plan".
export function WhatIf() {
  const { t } = useTranslation();
  const businessId = useSession((s) => s.businessId) as string;
  const lang = useSession((s) => s.language);
  const refresh = useRefreshBusiness();
  const forks = useForks(businessId);
  const [forkId, setForkId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [warned, setWarned] = useState<PatchView | null>(null);

  const create = useMutation({
    mutationFn: (template: Template) => api.createFork(businessId, template),
    onSuccess: (f) => {
      setNotice(null);
      setForkId(f.fork_id);
      void refresh(businessId);
    },
  });
  const compare = useQuery({ queryKey: ["compare", businessId, forkId], queryFn: () => api.compare(businessId, forkId as string), enabled: forkId !== null });
  // Her press of "Use this plan" is the yes. Warnings, if any, are shown and need a second yes.
  const adopt = useMutation({
    mutationFn: async ({ id, patch }: { id: string; patch?: PatchView }) => {
      const p = patch ?? (await api.adopt(id));
      if (!patch && p.warnings.length > 0) return { pending: p };
      await api.decide(p.patch_id, { decision: "approve", confirm_warnings: p.warnings.length > 0 });
      await api.startBuild(businessId);
      await api.deleteFork(id);
      return { pending: null };
    },
    onSuccess: ({ pending }) => {
      setWarned(pending);
      if (pending) return;
      setForkId(null);
      setNotice(t("whatif.adopted"));
      void refresh(businessId);
    },
  });
  const discard = useMutation({
    mutationFn: (id: string) => api.deleteFork(id),
    onSuccess: () => {
      setForkId(null);
      void refresh(businessId);
    },
  });

  const rows: [string, (s: CompareSide) => string][] = [
    [t("whatif.profit"), (s) => (s.monthly_profit === null ? "—" : formatPaise(s.monthly_profit, lang))],
    [t("whatif.startTotal"), (s) => (s.startup_total === null ? "—" : formatPaise(s.startup_total, lang))],
    [t("whatif.breakeven"), (s) => (s.breakeven_units === null ? "—" : `${s.breakeven_units} ${t("common.perDay")}`)],
    [t("whatif.runway"), (s) => (s.self_sustaining ? t("home.selfSustaining") : s.runway_months === null ? "—" : `${s.runway_months} ${t("common.months")}`)],
  ];
  const error = create.error ?? compare.error ?? adopt.error ?? discard.error;

  return (
    <section className="flex flex-col gap-4">
      <h1 className="text-2xl font-bold">{t("whatif.title")}</h1>
      <p className="text-lg">{t("whatif.intro")}</p>

      {forkId === null ? (
        <>
          <div className="grid grid-cols-1 gap-2">
            {TEMPLATES.map((tp) => (
              <Button key={tp} variant="secondary" disabled={create.isPending} onClick={() => create.mutate(tp)}>
                {t(`whatif.${tp}`)}
              </Button>
            ))}
          </div>
          {(forks.data?.forks.length ?? 0) > 0 && (
            <ul className="flex flex-col gap-2">
              {forks.data!.forks.map((f) => (
                <li key={f.fork_id}>
                  <Button wide variant="ghost" onClick={() => setForkId(f.fork_id)}>
                    🔀 {f.label[lang]}
                  </Button>
                </li>
              ))}
            </ul>
          )}
        </>
      ) : compare.isPending ? (
        <Skeleton />
      ) : compare.data ? (
        <div className="flex flex-col gap-3">
          <div className="flex items-start justify-between gap-2">
            <h2 className="text-xl font-semibold">{compare.data.label[lang]}</h2>
            <ListenButton
              id={`cmp-${forkId}`}
              text={rows.map(([label, f]) => `${label}: ${t("whatif.now")} ${f(compare.data.current)}, ${t("whatif.then")} ${f(compare.data.what_if)}`).join(". ")}
            />
          </div>
          <table className="w-full table-fixed overflow-hidden rounded-2xl border border-gray-200 bg-white text-lg">
            <thead>
              <tr className="bg-green-50 text-left">
                <th className="p-2" />
                <th className="p-2">{t("whatif.now")}</th>
                <th className="p-2">{t("whatif.then")}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map(([label, f]) => (
                <tr key={label} className="border-t">
                  <th scope="row" className="p-2 text-left text-base font-medium">{label}</th>
                  <td className="p-2">{f(compare.data.current)}</td>
                  <td className="p-2 font-semibold">{f(compare.data.what_if)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {warned ? (
            <ReadbackCard
              id={warned.patch_id}
              text={compare.data.label[lang]}
              warnings={warned.warnings}
              busy={adopt.isPending}
              okLabel={t("whatif.adopt")}
              wrongLabel={t("whatif.discard")}
              onConfirm={() => adopt.mutate({ id: forkId, patch: warned })}
              onWrong={() => {
                void api.decide(warned.patch_id, { decision: "reject", confirm_warnings: false });
                setWarned(null);
              }}
            />
          ) : (
            <Button wide icon="✔" disabled={adopt.isPending} onClick={() => adopt.mutate({ id: forkId })}>
              {t("whatif.adopt")}
            </Button>
          )}
          <Button wide variant="secondary" disabled={discard.isPending} onClick={() => discard.mutate(forkId)}>
            {t("whatif.discard")}
          </Button>
        </div>
      ) : null}

      {notice && <p role="status" className="text-center text-lg">{notice}</p>}
      {error && <ErrorBanner message={error instanceof ApiError ? error.message : t("errors.generic")} />}
    </section>
  );
}

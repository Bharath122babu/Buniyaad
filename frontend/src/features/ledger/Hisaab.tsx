import { Link } from "react-router-dom";
import { useRef, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";

import { Button } from "../../components/Button";
import { Counter, RupeeField } from "../../components/Keypad";
import { MicButton } from "../../components/MicButton";
import { ReadbackCard } from "../../components/ReadbackCard";
import { Sheet } from "../../components/Sheet";
import { EmptyState, ErrorBanner, Skeleton } from "../../components/States";
import { TextEntry } from "../../components/TextEntry";
import { api, ApiError, NetworkError } from "../../lib/api";
import { useBusiness, useLedger, useRefreshBusiness } from "../../lib/api/queries";
import type { LedgerEntry } from "../../lib/api/types";
import { formatPaise } from "../../lib/i18n/format";
import { useQueue } from "../../lib/offline/queue";
import { useSession } from "../../lib/session";

// /hisaab — design v3, F4 "Hisaab": say it, photograph a slip, or count it on the keypad.
// Every draft is read back and saved only on her yes. Typed counts wait offline if needed.
export function Hisaab() {
  const { t } = useTranslation();
  const businessId = useSession((s) => s.businessId) as string;
  const lang = useSession((s) => s.language);
  const refresh = useRefreshBusiness();
  const business = useBusiness(businessId);
  const ledger = useLedger(businessId);
  const queue = useQueue((s) => s.add);
  const [draft, setDraft] = useState<LedgerEntry | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [editing, setEditing] = useState<LedgerEntry | null>(null);
  const photo = useRef<HTMLInputElement>(null);
  const products = business.data?.state.products ?? [];
  const [counts, setCounts] = useState<Record<string, number>>({});
  const [sales, setSales] = useState<number | null>(null);
  const [expenses, setExpenses] = useState<number | null>(null);

  const make = useMutation({
    mutationFn: (f: { text?: string; audio?: Blob; photo?: Blob; fields?: object }) => api.ledgerDraft(businessId, f),
    onSuccess: (e) => {
      setNotice(null);
      setDraft(e);
    },
    onError: (err, f) => {
      // Without internet a keypad entry still counts: it waits and is sent later.
      if (err instanceof NetworkError && f.fields && ledger.data?.today) {
        queue({ businessId, date: ledger.data.today, fields: f.fields as never });
        setNotice(t("hisaab.queued"));
      }
    },
  });

  const confirm = useMutation({
    mutationFn: ({ id, edits }: { id: string; edits?: object }) => api.ledgerConfirm(id, edits),
    onSuccess: () => {
      setEditing(null);
      setDraft(null);
      setCounts({});
      setSales(null);
      setExpenses(null);
      setNotice(t("hisaab.confirmed"));
      void refresh(businessId);
    },
  });

  const discard = useMutation({
    mutationFn: (id: string) => api.ledgerDiscard(id),
    onSuccess: () => {
      setDraft(null);
      setNotice(t("hisaab.discarded"));
      void refresh(businessId);
    },
  });

  const update = useMutation({
    mutationFn: ({ id, fields }: { id: string; fields: object }) => api.ledgerUpdate(id, fields),
    onSuccess: () => {
      setEditing(null);
      void refresh(businessId);
    },
  });

  const name = (pid: string) => {
    const p = products.find((x) => x.id === pid);
    return p?.name[lang] ?? p?.name.hi ?? p?.name.en ?? pid;
  };

  const fields = () => {
    const units = Object.fromEntries(Object.entries(counts).filter(([, v]) => v > 0));
    return {
      ...(Object.keys(units).length ? { units } : {}),
      ...(sales !== null ? { sales_paise: sales } : {}),
      ...(expenses !== null ? { expenses_paise: expenses } : {}),
    };
  };

  const error = make.error ?? confirm.error ?? discard.error ?? update.error;
  const history = (ledger.data?.entries ?? []).filter((e) => e.status === "confirmed");

  return (
    <section className="flex flex-col gap-4">
      <h1 className="text-2xl font-bold">{t("hisaab.title")}</h1>

      {draft ? (
        <div className="flex flex-col gap-2">
          <ReadbackCard
            id={draft.entry_id}
            text={draft.readback?.text ?? ""}
            audioUrl={draft.readback?.audio_url}
            busy={confirm.isPending || discard.isPending}
            onConfirm={() => confirm.mutate({ id: draft.entry_id })}
            onWrong={() => discard.mutate(draft.entry_id)}
            wrongLabel={t("common.remove")}
          />
          {(draft.low_confidence?.length ?? 0) > 0 && <p className="text-base text-gray-700">⚠ {t("hisaab.checkThis")}</p>}
          <Button variant="ghost" onClick={() => setEditing(draft)}>
            ✏ {t("common.edit")}
          </Button>
        </div>
      ) : (
        <>
          <div className="flex flex-col items-center gap-2 rounded-2xl bg-green-50 p-4">
            <p className="text-lg font-semibold">{t("hisaab.speak")}</p>
            <MicButton onClip={(clip) => make.mutateAsync({ audio: clip }).then(() => undefined)} />
            <TextEntry disabled={make.isPending} onSend={(text) => make.mutate({ text })} />
          </div>

          <Button variant="secondary" icon="📷" onClick={() => photo.current?.click()}>
            {t("hisaab.photo")}
          </Button>
          <input
            ref={photo}
            type="file"
            accept="image/*"
            capture="environment"
            hidden
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) make.mutate({ photo: f });
              e.target.value = "";
            }}
          />

          <div className="flex flex-col gap-2">
            <p className="text-lg font-semibold">{t("hisaab.counters")}</p>
            {business.isPending ? (
              <Skeleton lines={1} />
            ) : (
              products.map((p) => (
                <Counter key={p.id} label={name(p.id)} value={counts[p.id] ?? 0} onChange={(v) => setCounts({ ...counts, [p.id]: v })} />
              ))
            )}
            <RupeeField label={t("hisaab.sales")} paise={sales} onChange={setSales} />
            <RupeeField label={t("hisaab.expenses")} paise={expenses} onChange={setExpenses} />
            <Button wide icon="✔" disabled={make.isPending || Object.keys(fields()).length === 0} onClick={() => make.mutate({ fields: fields() })}>
              {t("hisaab.saveCounts")}
            </Button>
          </div>
        </>
      )}

      {notice && <p role="status" className="text-center text-lg">{notice}</p>}
      {error && <ErrorBanner message={error instanceof ApiError ? error.message : t("errors.generic")} />}

      <h2 className="text-lg font-semibold text-gray-700">{t("hisaab.history")}</h2>
      {ledger.isPending ? (
        <Skeleton lines={2} />
      ) : history.length === 0 ? (
        <EmptyState id="hisaab-empty" text={t("hisaab.empty")} />
      ) : (
        <ul className="flex flex-col gap-2">
          {history.map((e) => (
            <li key={e.entry_id} className="flex items-center justify-between gap-2 rounded-2xl bg-green-50 p-3">
              <div>
                <p className="font-semibold">{e.date}</p>
                <p className="text-base text-gray-700">
                  {Object.entries(e.units)
                    .map(([pid, n]) => `${name(pid)} ${n}`)
                    .join(", ")}
                  {e.sales_paise !== null ? ` · ${formatPaise(e.sales_paise, lang)}` : ""}
                </p>
              </div>
              {e.via === "orders" ? <Link className="text-green-800 underline" to={`/studio/${businessId}/orders`}>
                {e.expenses_paise ? formatPaise(e.expenses_paise,lang)+" · " : ""}{lang==="hi"?"ऑर्डर":"Orders"}
              </Link> : <Button variant="ghost" onClick={() => setEditing(e)}>
                ✏
                <span className="sr-only">{t("common.edit")}</span>
              </Button>}
            </li>
          ))}
        </ul>
      )}

      <EditSheet
        entry={editing}
        name={name}
        busy={update.isPending || confirm.isPending}
        onClose={() => setEditing(null)}
        onSave={(f) => {
          if (!editing) return;
          // A draft is saved with her edits in one step; a saved day is updated in place.
          if (editing.status === "draft") confirm.mutate({ id: editing.entry_id, edits: f });
          else update.mutate({ id: editing.entry_id, fields: f });
        }}
      />
    </section>
  );
}

function EditSheet({
  entry,
  name,
  busy,
  onClose,
  onSave,
}: {
  entry: LedgerEntry | null;
  name: (pid: string) => string;
  busy: boolean;
  onClose: () => void;
  onSave: (f: { units: Record<string, number>; sales_paise?: number; expenses_paise?: number }) => void;
}) {
  const { t } = useTranslation();
  const [units, setUnits] = useState<Record<string, number>>({});
  const [sales, setSales] = useState<number | null>(null);
  const [expenses, setExpenses] = useState<number | null>(null);
  const [loadedFor, setLoadedFor] = useState<string | null>(null);
  if (entry && loadedFor !== entry.entry_id) {
    setLoadedFor(entry.entry_id);
    setUnits(entry.units);
    setSales(entry.sales_paise);
    setExpenses(entry.expenses_paise);
  }
  return (
    <Sheet open={entry !== null} title={entry?.date ?? ""} onClose={onClose}>
      {entry && (
        <div className="flex flex-col gap-3">
          {Object.keys(units).map((pid) => (
            <Counter key={pid} label={name(pid)} value={units[pid] ?? 0} onChange={(v) => setUnits({ ...units, [pid]: v })} />
          ))}
          <RupeeField label={t("hisaab.sales")} paise={sales} onChange={setSales} />
          <RupeeField label={t("hisaab.expenses")} paise={expenses} onChange={setExpenses} />
          <Button
            wide
            icon="✔"
            disabled={busy}
            onClick={() => onSave({ units, ...(sales !== null ? { sales_paise: sales } : {}), ...(expenses !== null ? { expenses_paise: expenses } : {}) })}
          >
            {t("common.save")}
          </Button>
        </div>
      )}
    </Sheet>
  );
}

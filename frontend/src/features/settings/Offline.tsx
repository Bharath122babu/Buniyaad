import { useState } from "react";
import { useTranslation } from "react-i18next";

import { Button } from "../../components/Button";
import { EmptyState } from "../../components/States";
import { api } from "../../lib/api";
import { formatPaise } from "../../lib/i18n/format";
import { flushQueue, useQueue } from "../../lib/offline/queue";
import { useSession } from "../../lib/session";

// /offline — design v3, F8: entries typed without internet, waiting to be sent.
export function Offline() {
  const { t } = useTranslation();
  const lang = useSession((s) => s.language);
  const items = useQueue((s) => s.items);
  const remove = useQueue((s) => s.remove);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  return (
    <section className="flex flex-col gap-4">
      <h1 className="text-2xl font-bold">{t("offline.title")}</h1>
      {items.length === 0 ? (
        <EmptyState id="offline-none" text={t("offline.none")} />
      ) : (
        <>
          <ul className="flex flex-col gap-2">
            {items.map((i) => (
              <li key={i.id} className="flex items-center justify-between gap-2 rounded-2xl bg-green-50 p-3">
                <div>
                  <p className="font-semibold">{i.date}</p>
                  <p className="text-base text-gray-700">
                    {Object.entries(i.fields.units ?? {})
                      .map(([k, v]) => `${k} ${v}`)
                      .join(", ")}
                    {i.fields.sales_paise !== undefined ? ` · ${formatPaise(i.fields.sales_paise, lang)}` : ""}
                  </p>
                </div>
                <Button variant="ghost" onClick={() => remove(i.id)}>
                  {t("common.remove")}
                </Button>
              </li>
            ))}
          </ul>
          <Button
            wide
            icon="📤"
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              const sent = await flushQueue(api);
              setBusy(false);
              setNotice(sent > 0 ? t("offline.sent", { count: sent }) : t("offline.failed"));
            }}
          >
            {t("offline.sendNow")}
          </Button>
        </>
      )}
      {notice && <p role="status" className="text-center text-lg">{notice}</p>}
    </section>
  );
}

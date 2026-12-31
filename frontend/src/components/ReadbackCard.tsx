import { useState } from "react";
import { useTranslation } from "react-i18next";

import type { Issue } from "../lib/api/types";
import { Button } from "./Button";
import { ListenButton } from "./ListenButton";

interface Props {
  id: string;
  text: string;
  audioUrl?: string | null;
  warnings?: Issue[];
  busy?: boolean;
  okLabel?: string;
  wrongLabel?: string;
  onConfirm: (confirmWarnings: boolean) => void;
  onWrong: () => void;
}

// Nothing changes until she says yes to the readback (design v3, B4 and F4).
// Warnings (for example a price below cost) need a second, explicit "it's right anyway".
export function ReadbackCard({ id, text, audioUrl, warnings = [], busy, okLabel, wrongLabel, onConfirm, onWrong }: Props) {
  const { t } = useTranslation();
  const [warned, setWarned] = useState(false);
  const hasWarnings = warnings.length > 0;
  return (
    <section aria-label={t("readback.title")} className="flex flex-col gap-3 rounded-2xl border-2 border-green-700 bg-green-50 p-4">
      <div className="flex items-start gap-2">
        <p className="flex-1 text-lg font-medium">{text}</p>
        <ListenButton id={`rb-${id}`} text={text} url={audioUrl} />
      </div>
      {hasWarnings && (
        <div role="alert" className="rounded-xl bg-gray-100 p-3 text-gray-900">
          <p className="font-semibold">{t("common.warnings")}</p>
          <ul className="list-disc pl-5">
            {warnings.map((w) => (
              <li key={w.path + w.code}>{w.message}</li>
            ))}
          </ul>
        </div>
      )}
      <div className="flex flex-col gap-2">
        {hasWarnings && !warned ? (
          <Button wide icon="✔" disabled={busy} onClick={() => setWarned(true)}>
            {okLabel ?? t("readback.ok")}
          </Button>
        ) : (
          <Button wide icon="✔" disabled={busy} onClick={() => onConfirm(hasWarnings)}>
            {hasWarnings ? t("common.confirmAnyway") : (okLabel ?? t("readback.ok"))}
          </Button>
        )}
        <Button wide variant="secondary" icon="↺" disabled={busy} onClick={onWrong}>
          {wrongLabel ?? t("readback.wrong")}
        </Button>
      </div>
    </section>
  );
}

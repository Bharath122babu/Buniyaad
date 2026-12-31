import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";
import { useTranslation } from "react-i18next";

import { Button } from "../../components/Button";
import { ListenButton } from "../../components/ListenButton";
import { ProvenanceSheet } from "../../components/Provenance";
import { Sheet } from "../../components/Sheet";
import { ErrorBanner, Skeleton } from "../../components/States";
import { api, ApiError } from "../../lib/api";
import { useAsset, useAssets } from "../../lib/api/queries";
import type { Lang } from "../../lib/api/types";
import { useSession } from "../../lib/session";
import { statusLabel } from "./Home";

const KINDS = ["price_board", "catalog", "plan_30_day", "loan_report", "voice_summary"] as const;
type Kind = (typeof KINDS)[number];

function saveBlob(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// /kit/:kind — design v3, F4 "Asset viewer": see it, hear it, send it, download it,
// switch language, see what changed, tap any number for its source.
export function AssetViewer() {
  const { t } = useTranslation();
  const { kind = "" } = useParams();
  const businessId = useSession((s) => s.businessId) as string;
  const own = useSession((s) => s.language);
  const [lang, setLang] = useState<Lang>(own);
  const [placeholder, setPlaceholder] = useState<string | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [copied, setCopied] = useState(false);
  const [failed, setFailed] = useState(false);
  // The frame element itself, as state (a callback ref): it mounts only once the asset has loaded,
  // which may be after the markup arrived, and the numbers must be wired whichever came first.
  const [frame, setFrame] = useState<HTMLIFrameElement | null>(null);
  const valid = (KINDS as readonly string[]).includes(kind);
  const k = kind as Kind;

  const list = useAssets(businessId);
  const summary = list.data?.assets.find((a) => a.kind === k);
  const asset = useAsset(valid ? businessId : null, k, lang === own ? undefined : lang);
  const visual = k === "price_board" ? "svg" : k === "plan_30_day" || k === "loan_report" ? "html" : null;
  const markup = useQuery({
    queryKey: ["business", businessId, "markup", k, lang],
    queryFn: () => api.assetText(businessId, k, visual as "svg" | "html", lang === own ? undefined : lang),
    enabled: valid && visual !== null && summary?.status !== "not_built",
  });

  const srcDoc = useMemo(() => {
    if (!markup.data) return undefined;
    return visual === "svg" ? `<!doctype html><meta charset="utf-8"><body style="margin:0">${markup.data}</body>` : markup.data;
  }, [markup.data, visual]);

  // Numbers in the html carry data-ph; a tap opens where the number came from. Runs again when the
  // frame mounts or gets a new document, and on every load of the frame.
  useEffect(() => {
    const f = frame;
    if (!f || !srcDoc) return;
    const wire = () => {
      const doc = f.contentDocument;
      if (!doc) return;
      doc.querySelectorAll<HTMLElement>("[data-ph]").forEach((el) => {
        el.style.cursor = "pointer";
        el.style.textDecoration = "underline dotted";
        el.tabIndex = 0;
        el.setAttribute("role", "button");
        const open = () => setPlaceholder(el.dataset.ph ?? null);
        el.onclick = open;
        el.onkeydown = (e) => {
          if (e.key === "Enter" || e.key === " ") open();
        };
      });
    };
    f.addEventListener("load", wire);
    wire();
    return () => f.removeEventListener("load", wire);
  }, [frame, srcDoc]);

  if (!valid) return <ErrorBanner message={t("errors.generic")} />;
  if (asset.isPending || list.isPending) return <Skeleton />;
  if (asset.isError) {
    return (
      <section className="flex flex-col gap-4">
        <h1 className="text-2xl font-bold">{t(`kit.${k}`)}</h1>
        <ErrorBanner message={summary?.status === "not_built" ? t("kit.notBuilt") : t("errors.generic")} onRetry={() => asset.refetch()} />
      </section>
    );
  }

  const a = asset.data;
  const readable = a.translation?.text ?? a.speech_text ?? a.whatsapp_text ?? a.text ?? "";
  const audioUrl = a.audio_blob ? `/v1/audio/${a.audio_blob}` : null;
  const failedChecks = a.checks.filter((c) => !c.passed);
  const shareText = a.whatsapp_text ?? a.translation?.text ?? a.text ?? "";

  // Share is offered only where the phone can share or copy; it never claims a copy it did not make.
  const canShare = typeof navigator.share === "function" || navigator.clipboard !== undefined;
  async function share() {
    if (navigator.share) {
      try {
        await navigator.share({ title: t(`kit.${k}`), text: shareText });
        return;
      } catch {
        /* she closed the share sheet; fall back to copying */
      }
    }
    if (!navigator.clipboard) return;
    await navigator.clipboard.writeText(shareText);
    setCopied(true);
  }

  // Download the format the server has: audio only when a voice clip was made.
  async function download() {
    const format = visual ?? (k === "voice_summary" && a.audio_blob ? "audio" : "text");
    const ext = { svg: "svg", html: "html", audio: "wav", text: "txt" }[format];
    saveBlob(await api.assetBlob(businessId, k, format, lang === own ? undefined : lang), `${k}.${ext}`);
  }
  const run = (job: () => Promise<void>) => {
    setFailed(false);
    job().catch(() => setFailed(true));
  };

  return (
    <section className="flex flex-col gap-4">
      <div className="flex items-center justify-between gap-2">
        <h1 className="text-2xl font-bold">{a.title ?? t(`kit.${k}`)}</h1>
        <ListenButton id={`asset-${k}-${lang}`} text={readable} url={lang === own ? audioUrl : null} />
      </div>
      {summary && <p className={`text-base ${summary.status === "ready" ? "text-green-800" : "text-gray-700"}`}>{statusLabel(summary.status, t)}</p>}
      {k === "loan_report" && <p className="rounded-xl bg-gray-100 p-3">{t("kit.draftNote")}</p>}
      {a.translation?.note && <p className="rounded-xl bg-gray-100 p-3 text-base">{a.translation.note}</p>}
      {a.translation?.machine && !a.translation.note && <p className="text-base text-gray-600">{t("kit.machineTranslation")}</p>}

      {srcDoc ? (
        <>
          <iframe
            ref={setFrame}
            title={t(`kit.${k}`)}
            srcDoc={srcDoc}
            sandbox="allow-same-origin"
            className={`w-full rounded-2xl border bg-white ${visual === "svg" ? "aspect-square" : "h-[60dvh]"}`}
          />
          {visual === "html" && <p className="text-base text-gray-600">{t("kit.tapNumber")}</p>}
        </>
      ) : markup.isPending && visual ? (
        <Skeleton lines={4} />
      ) : (
        <pre className="whitespace-pre-wrap rounded-2xl bg-green-50 p-4 font-sans text-lg">{a.translation?.text ?? a.whatsapp_text ?? a.text ?? a.speech_text}</pre>
      )}

      {k === "voice_summary" && audioUrl && <audio controls src={audioUrl} className="w-full" />}

      <div className="grid grid-cols-2 gap-2">
        {canShare && (
          <Button variant="secondary" icon="📤" onClick={() => run(share)}>
            {copied ? t("common.copied") : t("common.share")}
          </Button>
        )}
        <Button variant="secondary" icon="⬇" onClick={() => run(download)}>
          {t("common.download")}
        </Button>
        {k === "catalog" && (
          <Button variant="secondary" icon="🛒" onClick={() => run(() => api.assetBlob(businessId, k, "ondc").then((b) => saveBlob(b, "catalog-ondc.json")))}>
            {t("kit.ondc")}
          </Button>
        )}
        <Button variant="secondary" icon="🌐" onClick={() => setLang(lang === "hi" ? "en" : "hi")}>
          {lang === "hi" ? "English" : "हिंदी"}
        </Button>
        <Button variant="secondary" icon="🕘" onClick={() => setHistoryOpen(true)}>
          {t("kit.history")}
        </Button>
      </div>

      {failed && <ErrorBanner message={t("errors.generic")} />}

      {failedChecks.length > 0 && (
        <div className="rounded-2xl bg-gray-100 p-4">
          <p className="font-semibold">{t("kit.issues")}</p>
          <ul className="list-disc pl-5">
            {failedChecks.map((c) => (
              <li key={c.rule}>{c.message}</li>
            ))}
          </ul>
        </div>
      )}
      <Link to="/change" className="text-center text-lg font-medium text-green-800 underline">
        {t("kit.wrong")}
      </Link>

      <ProvenanceSheet open={placeholder !== null} target={placeholder ? { placeholder } : null} onClose={() => setPlaceholder(null)} />
      <HistorySheet open={historyOpen} onClose={() => setHistoryOpen(false)} kind={k} version={summary?.version ?? null} />
    </section>
  );
}

function HistorySheet({ open, onClose, kind, version }: { open: boolean; onClose: () => void; kind: string; version: number | null }) {
  const { t } = useTranslation();
  const businessId = useSession((s) => s.businessId) as string;
  const q = useQuery({
    queryKey: ["business", businessId, "diff", kind, version],
    queryFn: () => api.assetDiff(businessId, kind),
    enabled: open,
    retry: false,
  });
  const first = q.error instanceof ApiError && q.error.status === 404;
  return (
    <Sheet open={open} title={t("kit.history")} onClose={onClose}>
      {first ? (
        <p className="text-lg">{t("kit.noHistory")}</p>
      ) : q.isPending ? (
        <Skeleton lines={2} />
      ) : q.isError ? (
        <ErrorBanner message={t("errors.generic")} />
      ) : (
        <div className="flex flex-col gap-3">
          <div className="flex items-start gap-2">
            <p className="flex-1 text-lg">{q.data.summary}</p>
            <ListenButton id={`diff-${kind}`} text={q.data.summary} url={q.data.summary_audio_url} />
          </div>
          <ul className="flex flex-col gap-2">
            {q.data.changed.map((c) => (
              <li key={c.placeholder} className="rounded-xl bg-white p-3 text-lg">
                {c.label}: <s className="text-gray-500">{c.before}</s> → <strong>{c.after}</strong>
              </li>
            ))}
          </ul>
        </div>
      )}
    </Sheet>
  );
}

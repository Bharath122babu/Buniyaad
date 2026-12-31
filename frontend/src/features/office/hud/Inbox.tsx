// What E at the founder's desk opens: the documents the agents brought, newest first, and those
// still on their way. Opening one shows it in full (which agent, which run, when) and marks it read.
// Beside them, the files agents dropped in her inbox (GET /v1/reports: PDF, DOCX, XLSX, CSV, PPTX or
// Markdown), each opened or downloaded in its own format and marked read (POST /v1/reports/{id}/read).
// The list's button she pressed goes away with the list, so the focus moves to the document's
// title, and back to that document's button in the list when she goes back.
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";

import { runtimeApi, type Report } from "../../../lib/api/runtime";
import { Chip, formatTime, useLang } from "../../workbench/ui";
import type { OfficeDocument } from "../state/reducer";
import { useOffice } from "../state/store";
import { Dialog } from "./Dialog";

function DocumentView({ doc, onBack }: { doc: OfficeDocument; onBack: () => void }) {
  const { t } = useTranslation();
  const lang = useLang();
  const title = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    title.current?.focus();
  }, [doc.id]);
  return (
    <article aria-labelledby="office-doc-title" className="flex flex-col gap-4">
      <button type="button" onClick={onBack} className="self-start font-semibold text-green-800 underline">
        ← {t("office.inbox.back")}
      </button>
      <div className="flex flex-col gap-1">
        <p className="text-sm font-semibold text-gray-600">{t("office.inbox.request")}</p>
        <h3 ref={title} id="office-doc-title" tabIndex={-1} className="break-words text-xl font-bold focus:outline-none focus-visible:ring-4 focus-visible:ring-amber-400">
          {doc.title}
        </h3>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Chip tone={doc.failed ? "bad" : "done"}>{doc.failed ? t("office.inbox.failedTag") : t(`office.inbox.${doc.kind}`)}</Chip>
        <span className="font-semibold">{t("office.inbox.from", { agent: doc.agent })}</span>
        <span className="text-sm text-gray-600">
          {t("office.inbox.finished")}: {formatTime(doc.at, lang, true)}
        </span>
      </div>
      {doc.body ? (
        <p className="whitespace-pre-wrap break-words rounded-xl border border-gray-200 bg-gray-50 p-4 text-lg">{doc.body}</p>
      ) : (
        <p className="text-gray-700">{doc.status === "canceled" ? t("office.inbox.canceled") : t("office.inbox.noText")}</p>
      )}
      {doc.error && (
        <p className="rounded-xl border border-red-700 bg-red-50 p-4 text-red-900">
          <span className="font-semibold">{t("office.inbox.failed")}:</span> {doc.error}
        </p>
      )}
      {doc.body && doc.status === "canceled" && <p className="text-gray-700">{t("office.inbox.canceled")}</p>}
      <Link to={`/workbench/runs/${encodeURIComponent(doc.runId)}`} className="self-start font-semibold text-green-800 underline">
        {t("office.inbox.openRun")}
      </Link>
    </article>
  );
}

/** Save a dropped file under its title and format (the session's own fetch: the file needs her token). */
export async function download(r: Report) {
  const blob = await runtimeApi.reportFile(r.id);
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${r.title.replace(/\.(zip|csv|md|eml|jpg)$/i,"").replace(/[^\p{L}\p{N} _-]+/gu, "-").slice(0, 60) || "report"}.${r.format}`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

function Files({ reports, onChanged }: { reports: readonly Report[]; onChanged: () => void }) {
  const { t } = useTranslation();
  const lang = useLang();
  const [error, setError] = useState(false);
  const markRead = async (r: Report) => {
    useOffice.getState().markRead(`report:${r.id}`);
    if (!r.read) {
      await runtimeApi.markReportRead(r.id);
      onChanged();
    }
  };
  return (
    <section aria-label={t("office.inbox.files")} className="flex flex-col gap-1">
      <h3 className="font-semibold text-gray-700">{t("office.inbox.files")}</h3>
      {error && (
        <p role="alert" className="rounded-lg bg-red-50 p-2 text-red-800">
          {t("office.inbox.fileError")}
        </p>
      )}
      {reports.length === 0 ? (
        <p className="text-gray-700">{t("office.inbox.noFiles")}</p>
      ) : (
        <ul className="flex flex-col gap-2">
          {reports.map((r) => (
            <li key={r.id} className="flex flex-wrap items-center gap-2 rounded-xl border border-gray-200 p-3">
              {!r.read && <Chip tone="wait">{t("office.inbox.new")}</Chip>}
              <span className="break-words font-semibold">{r.title}</span>
              <span className="text-sm text-gray-600">
                {t("office.inbox.from", { agent: r.agent })} · {r.format.toUpperCase()} · {formatTime(r.created_at, lang, true)}
              </span>
              <span className="ml-auto flex gap-2">
                {r.format==="md" && ((r.title==="Personal Agent · login" && r.agent==="Operations Manager") || (r.title==="Personal Agent · contact" && r.agent==="Scribe")) && <a className="rounded-lg bg-teal-800 p-2 text-white" target="_blank" rel="noopener noreferrer" href={"/astra/index.html#"+(r.agent==="Scribe"?"contact":"login")}>Review locally</a>}
                <button
                  type="button"
                  className="rounded-lg bg-green-700 px-3 py-1.5 text-sm font-semibold text-white hover:bg-green-800"
                  onClick={() => {
                    setError(false);
                    download(r)
                      .then(() => markRead(r))
                      .catch(() => setError(true));
                  }}
                >
                  {t("office.inbox.download", { format: r.format.toUpperCase() })}
                </button>
                {!r.read && (
                  <button type="button" className="rounded-lg px-3 py-1.5 text-sm font-semibold text-green-800 underline" onClick={() => void markRead(r).catch(() => setError(true))}>
                    {t("office.inbox.markRead")}
                  </button>
                )}
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export interface InboxProps {
  documents: readonly OfficeDocument[];
  /** GET /v1/reports: the files agents dropped. */
  reports?: readonly Report[];
  onReportsChanged?: () => void;
  read: Readonly<Record<string, true>>;
  open: string | undefined;
  onOpen: (docId: string | undefined) => void;
  onClose: () => void;
}

export function Inbox({ documents, reports = [], onReportsChanged = () => undefined, read, open, onOpen, onClose }: InboxProps) {
  const { t } = useTranslation();
  const lang = useLang();
  const doc = open ? documents.find((d) => d.id === open && d.delivered && d.kind !== "file") : undefined;
  // Dropped files are listed under Files, from the server's own list (with their format and read mark).
  const inTray = documents.filter((d) => d.delivered && d.kind !== "file");
  const coming = documents.filter((d) => !d.delivered);
  // The document last shown: back in the list, its button takes the focus again.
  const shown = useRef<string | null>(null);
  const buttons = useRef(new Map<string, HTMLButtonElement>());
  useEffect(() => {
    if (doc) shown.current = doc.id;
    else if (shown.current) {
      buttons.current.get(shown.current)?.focus();
      shown.current = null;
    }
  }, [doc]);
  return (
    <Dialog title={t("office.inbox.title")} onClose={onClose}>
      {doc ? (
        <DocumentView doc={doc} onBack={() => onOpen(undefined)} />
      ) : (
        <>
          <Link to="/projects#inbox" className="font-bold text-green-800 underline">Open mailbox · Agent conversations and attachments →</Link>
          {coming.length > 0 && (
            <section aria-label={t("office.inbox.incoming")} className="flex flex-col gap-1">
              <h3 className="font-semibold text-gray-700">{t("office.inbox.incoming")}</h3>
              <ul className="flex flex-col gap-1">
                {coming.map((d) => (
                  <li key={d.id} className="rounded-lg border border-dashed border-gray-300 px-3 py-2 text-gray-700">
                    <span className="font-semibold">{d.title}</span> · {t("office.inbox.bringing", { agent: d.agent })}
                  </li>
                ))}
              </ul>
            </section>
          )}
          {inTray.length === 0 ? (
            coming.length === 0 && <p className="text-gray-700">{t("office.inbox.empty")}</p>
          ) : (
            <ul aria-label={t("office.inbox.title")} className="flex flex-col gap-2">
              {inTray.map((d) => (
                <li key={d.id}>
                  <button
                    ref={(el) => {
                      if (el) buttons.current.set(d.id, el);
                      else buttons.current.delete(d.id);
                    }}
                    type="button"
                    onClick={() => onOpen(d.id)}
                    className="flex w-full flex-col gap-1 rounded-xl border border-gray-200 p-3 text-left hover:bg-green-50">
                    <span className="flex flex-wrap items-center gap-2">
                      {!read[d.id] && <Chip tone="wait">{t("office.inbox.new")}</Chip>}
                      {d.failed && <Chip tone="bad">{t("office.inbox.failedTag")}</Chip>}
                      <span className="break-words font-semibold">{d.title}</span>
                    </span>
                    <span className="text-sm text-gray-600">
                      {t("office.inbox.from", { agent: d.agent })} · {t(`office.inbox.${d.kind}`)} · {formatTime(d.at, lang, true)}
                    </span>
                    {(d.body || d.error) && <span className="line-clamp-2 text-gray-800">{d.body || d.error}</span>}
                  </button>
                </li>
              ))}
            </ul>
          )}
          <Files reports={reports} onChanged={onReportsChanged} />
        </>
      )}
    </Dialog>
  );
}

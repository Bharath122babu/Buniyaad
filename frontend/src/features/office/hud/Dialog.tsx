// A modal window over the 3D view (an agent's computer, the inbox). Esc closes it (the office's key
// handler does that), except while she types in one of its fields: there the first Esc only leaves
// the field. Tab stays inside it; the view and the HUD behind it are inert (OfficeScreen).
import { useEffect, useId, useRef, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { isTyping } from "../player/interaction";

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

export function Dialog({ title, subtitle, onClose, children }: { title: string; subtitle?: string; onClose: () => void; children: ReactNode }) {
  const { t } = useTranslation();
  const panel = useRef<HTMLDivElement>(null);
  const titleId = useId();
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    panel.current?.focus();
    return () => {
      if (before && document.contains(before)) before.focus();
    };
  }, []);
  return (
    <div className="absolute inset-0 z-20 flex items-center justify-center bg-slate-950/60 p-6">
      <div
        ref={panel}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        onKeyDown={(e) => {
          if (e.key === "Escape" && isTyping(e.target as Element)) {
            // Out of the field, onto the window; the window's own keys never see this Esc.
            e.stopPropagation();
            panel.current?.focus();
            return;
          }
          if (e.key !== "Tab" || !panel.current) return;
          const items = Array.from(panel.current.querySelectorAll<HTMLElement>(FOCUSABLE));
          if (items.length === 0) return;
          const first = items[0]!;
          const last = items[items.length - 1]!;
          if (e.shiftKey && (document.activeElement === first || document.activeElement === panel.current)) {
            e.preventDefault();
            last.focus();
          } else if (!e.shiftKey && document.activeElement === last) {
            e.preventDefault();
            first.focus();
          }
        }}
        className="flex max-h-full w-full max-w-5xl flex-col gap-3 overflow-hidden rounded-2xl bg-white p-6 text-gray-900 shadow-2xl focus:outline-none"
      >
        <div className="flex items-start justify-between gap-4">
          <div>
            <h2 id={titleId} className="text-2xl font-bold">
              {title}
            </h2>
            {subtitle && <p className="text-gray-600">{subtitle}</p>}
          </div>
          <button type="button" onClick={onClose} className="rounded-lg border border-gray-300 px-4 py-2 font-semibold hover:bg-gray-50">
            {t("office.computer.close")}
          </button>
        </div>
        <div className="flex min-h-0 flex-col gap-3 overflow-y-auto">{children}</div>
      </div>
    </div>
  );
}

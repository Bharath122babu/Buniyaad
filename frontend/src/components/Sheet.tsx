import { useEffect, useRef, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

// A sheet built on <dialog>, so focus is trapped and Escape closes it (design v3, F5); centred on a
// desktop screen (v6).
export function Sheet({ open, title, onClose, children }: { open: boolean; title: string; onClose: () => void; children: ReactNode }) {
  const { t } = useTranslation();
  const ref = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) {
      if (typeof d.showModal === "function") d.showModal();
      else d.setAttribute("open", "");
    } else if (!open && d.open) {
      if (typeof d.close === "function") d.close();
      else d.removeAttribute("open");
    }
  }, [open]);

  return (
    <dialog
      ref={ref}
      aria-label={title}
      onClose={onClose}
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
      className="fixed inset-0 m-auto h-fit w-full max-w-2xl rounded-3xl bg-white p-0 backdrop:bg-black/40"
    >
      {open && (
        <div className="flex max-h-[85dvh] flex-col gap-4 overflow-y-auto p-5">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-xl font-bold">{title}</h2>
            <button type="button" onClick={onClose} className="min-h-12 min-w-12 rounded-full text-xl" aria-label={t("common.close")}>
              <span aria-hidden="true">✕</span>
            </button>
          </div>
          {children}
        </div>
      )}
    </dialog>
  );
}

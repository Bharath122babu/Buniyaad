import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { ListenButton } from "./ListenButton";

// Shared loading, error and empty states (design v3, F7).

export function Skeleton({ lines = 3 }: { lines?: number }) {
  return (
    <div aria-busy="true" className="flex flex-col gap-3">
      {Array.from({ length: lines }, (_, i) => (
        <div key={i} className="h-16 animate-pulse rounded-2xl bg-gray-200" />
      ))}
    </div>
  );
}

export function ErrorBanner({ message, onRetry }: { message: string; onRetry?: () => void }) {
  const { t } = useTranslation();
  return (
    <div role="alert" className="flex items-center justify-between gap-3 rounded-2xl bg-red-50 p-4 text-red-900">
      <span>{message}</span>
      {onRetry && (
        <button type="button" onClick={onRetry} className="min-h-12 rounded-xl px-3 font-semibold underline">
          {t("app.retry")}
        </button>
      )}
    </div>
  );
}

export function EmptyState({ id, text, action }: { id: string; text: string; action?: ReactNode }) {
  return (
    <div className="flex flex-col items-center gap-4 rounded-2xl bg-green-50 p-6 text-center">
      <p className="text-xl">{text}</p>
      <ListenButton id={id} text={text} />
      {action}
    </div>
  );
}

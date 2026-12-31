import { useState } from "react";
import { useTranslation } from "react-i18next";

/** Typing is always offered next to the mic, so speech is never the only way in (design v3, F1). */
export function TextEntry({ onSend, disabled, autoFocus }: { onSend: (text: string) => void; disabled?: boolean; autoFocus?: boolean }) {
  const { t } = useTranslation();
  const [text, setText] = useState("");
  return (
    <form
      className="flex gap-2"
      onSubmit={(e) => {
        e.preventDefault();
        const v = text.trim();
        if (!v) return;
        onSend(v);
        setText("");
      }}
    >
      <input
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder={t("talk.typeHere")}
        aria-label={t("talk.typeHere")}
        disabled={disabled}
        autoFocus={autoFocus}
        className="h-14 min-w-0 flex-1 rounded-2xl border-2 border-gray-300 px-4 text-lg"
      />
      <button type="submit" disabled={disabled || !text.trim()} className="h-14 rounded-2xl bg-green-700 px-5 text-lg font-semibold text-white disabled:opacity-50">
        {t("common.send")}
      </button>
    </form>
  );
}

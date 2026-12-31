import { useTranslation } from "react-i18next";

// Big counter for one item: minus, the number, plus (design v3, F4 "Hisaab" counters).
export function Counter({ label, value, onChange, max = 9999 }: { label: string; value: number; onChange: (v: number) => void; max?: number }) {
  const { t } = useTranslation();
  return (
    <div className="flex items-center justify-between gap-3 rounded-2xl bg-green-50 p-3">
      <span className="flex-1 text-lg font-medium">{label}</span>
      {/* At 0 there is nothing to take away, so "−" is off rather than a button that does nothing. */}
      <button
        type="button"
        aria-label={`${label} −1`}
        disabled={value <= 0}
        onClick={() => onChange(Math.max(0, value - 1))}
        className="h-12 w-12 rounded-full bg-gray-100 text-2xl font-bold disabled:cursor-not-allowed disabled:text-gray-400"
      >
        −
      </button>
      <input
        inputMode="numeric"
        pattern="[0-9]*"
        aria-label={`${label} (${t("hisaab.units")})`}
        value={String(value)}
        onChange={(e) => {
          const n = Number(e.target.value.replace(/\D/g, "") || "0");
          onChange(Math.min(max, n));
        }}
        className="h-12 w-16 rounded-xl border-2 border-gray-300 text-center text-2xl font-bold"
      />
      <button type="button" aria-label={`${label} +1`} onClick={() => onChange(Math.min(max, value + 1))} className="h-12 w-12 rounded-full bg-green-700 text-2xl font-bold text-white">
        +
      </button>
    </div>
  );
}

/** A rupee amount typed as whole rupees, kept as paise. */
export function RupeeField({ label, paise, onChange }: { label: string; paise: number | null; onChange: (p: number | null) => void }) {
  return (
    <label className="flex flex-col gap-1 text-lg">
      <span>{label}</span>
      <input
        inputMode="numeric"
        pattern="[0-9]*"
        value={paise === null ? "" : String(Math.round(paise / 100))}
        onChange={(e) => {
          const digits = e.target.value.replace(/\D/g, "");
          onChange(digits === "" ? null : Number(digits) * 100);
        }}
        className="h-14 rounded-2xl border-2 border-gray-300 px-4 text-2xl"
      />
    </label>
  );
}

// Number and money formatting (design v3, F8). Money arrives from the API as
// integer paise and is only ever turned into rupees here, for display.

export type Lang = "hi" | "en";

const LOCALE: Record<Lang, string> = { hi: "hi-IN", en: "en-IN" };

/** "₹40,000" or "₹1,25,000.50" in Indian digit grouping, Latin digits. */
export function formatPaise(paise: number, lang: Lang): string {
  if (!Number.isInteger(paise)) throw new Error(`paise must be an integer, got ${paise}`);
  const rupees = paise / 100;
  const fraction = paise % 100 === 0 ? 0 : 2;
  return new Intl.NumberFormat(LOCALE[lang], {
    style: "currency",
    currency: "INR",
    minimumFractionDigits: fraction,
    maximumFractionDigits: fraction,
    numberingSystem: "latn",
  }).format(rupees);
}

/** Parse what she types on the keypad ("40,000", "40000.5") into paise; null if not a number. */
export function rupeesToPaise(input: string): number | null {
  const cleaned = input.replace(/[₹,\s]/g, "");
  if (!/^\d+(\.\d{1,2})?$/.test(cleaned)) return null;
  const [whole, frac = ""] = cleaned.split(".");
  return Number(whole) * 100 + Number(frac.padEnd(2, "0"));
}

/** Basis points (1% = 100 bp) as a whole-number percent, e.g. 6166 -> "61%". */
export function formatBp(bp: number | null | undefined, lang: Lang): string {
  if (bp == null) return "–";
  return new Intl.NumberFormat(LOCALE[lang], { style: "percent", maximumFractionDigits: 0, numberingSystem: "latn" })
    .format(Math.trunc(bp / 100) / 100);
}

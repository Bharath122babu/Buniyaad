import { formatPaise, rupeesToPaise } from "../../lib/i18n/format";
import type { StateDoc } from "../../lib/api/types";

// A small nearest-example intent classifier. No amounts or business records leave the browser.
const intents = {
  savings: ["savings", "budget", "I can invest", "I have left to invest", "money available", "available cash", "capital", "I have saved", "bachat", "बचत", "बजट", "मेरे पास"],
  price: ["selling price", "price", "sell for", "charge per", "charge", "per plate", "per meal", "daam", "दाम", "कीमत"],
  daily: ["daily sales target", "per day", "daily units", "every day", "daily", "a day", "roz", "रोज", "प्रतिदिन"],
};
export type Field = keyof typeof intents;
function words(s: string) {
  return new Set(s.toLowerCase().match(/[\p{L}\p{M}]+/gu) ?? []);
}
function classify(text: string): Field {
  const query = words(text);
  const scores = (Object.keys(intents) as Field[]).map(field => {
    const score = Math.max(...intents[field].map(sample => {
      const v = words(sample);
      const overlap = [...v].filter(w => query.has(w)).length;
      if (overlap < v.size) return 0;
      return overlap / Math.sqrt(v.size * Math.max(1, query.size));
    }));
    return {field, score};
  }).sort((a,b) => b.score - a.score);
  const first = scores[0]!;
  if (first.score < 0.27 || scores[1]!.score > 0)
    throw Error("Which amount changed? Try “My savings are ₹25,000” or choose a shortcut.");
  return first.field;
}

export function readChange(raw: string, state: StateDoc, productIndex: number, chosen?: Field) {
  const text = raw.toLowerCase().replace(/[०-९]/g, c => String(c.charCodeAt(0)-2406));
  const nums = text.match(/\d[\d,.]*/g);
  if (nums?.length !== 1 || /[%?]|\b(not|don't|never|if|from|or|double|half|minus|negative)\b|नहीं|[-−]\s*₹?\s*\d/.test(text))
    throw Error("Please give one new amount, for example “My savings are ₹25,000”.");
  const field = chosen ?? classify(text);
  if (field === "daily" && /₹|rupees|rs\b|रुपये/.test(text)) throw Error("Enter the number of units per day, without a price.");
  const product = state.products[productIndex];
  const item = product?.name.en || product?.name.hi || product?.id;
  const id = product?.id ?? "";
  const current = field === "savings" ? state.money.savings?.value :
    field === "price" ? product?.price?.value : state.plan.daily_units[id]?.value;
  if (field !== "savings" && !product) throw Error("Add a product first.");
  const number = nums[0]!.replace(/[.,]$/, "");
  if (!/^(?:\d+|\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d\d)*,\d{3})(?:\.\d{1,2})?$/.test(number))
    throw Error("Check the amount. For example, enter 25,000.");
  const scale = /\d\s*(?:k\b|thousand|hazaar|hazar|हजार|हज़ार)/.test(text) ? 1000 :
    /\d\s*(?:lakhs?|लाख)/.test(text) ? 100000 : 1;
  const paise = rupeesToPaise(number);
  if (paise === null || /\d\s*(?:crore|million|करोड़|m\b)/.test(text)) throw Error("Please type the full number.");
  const amount = paise * scale / (field === "daily" ? 100 : 1);
  const down = /\b(decrease|reduce|cut|lower|less|down|drop|decreased|reduced|fell)\b|कम/.test(text);
  const up = /\b(increase|raise|add|more|up|increased|raised)\b|बढ़/.test(text);
  const absolute = /\bto\s*(?:rs\.?\s*)?₹?\s*\d/.test(text);
  if (up && down || (up || down) && !absolute && !/\b(by|less|more)\b/.test(text))
    throw Error("Do you mean the new total or a difference? Try “Set savings to 25000” or “Reduce savings by 5000”.");
  const relative = !absolute && (down || up);
  if (relative && current == null) throw Error("Enter the new total first.");
  const value = relative ? current! + (down ? -amount : amount) : amount;
  if (!Number.isSafeInteger(value) || value < 0 || (field !== "savings" && !value))
    throw Error("Check the amount. Use a positive whole number for daily units.");
  if (value === current) throw Error("That is already in your plan. No change is needed.");
  const path = field === "savings" ? "/money/savings" : field === "price" ?
    `/products/${productIndex}/price` : `/plan/daily_units/${id.replace(/~/g,"~0").replace(/\//g,"~1")}`;
  const label = field === "savings" ? "Available savings" : field === "price" ? `Selling price for ${item}` : `Daily target for ${item}`;
  const show = (n: number) => field === "daily" ? n.toLocaleString("en-IN") + " units" : formatPaise(n, "en");
  return { field, label, before: current == null ? "Not set" : show(current), after: show(value), value,
    op: {op: "add" as const, path, value: {value, source: "founder_said"}} };
}

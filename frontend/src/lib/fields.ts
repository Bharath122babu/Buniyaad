// Turn a missing JSON Pointer into the strings key that names it for her (design v3, F4 "Talk").
const RULES: [RegExp, string][] = [
  [/^\/founder\/alias$/, "alias"],
  [/^\/idea/, "idea"],
  [/^\/founder\/location/, "location"],
  [/^\/money\/savings/, "savings"],
  [/^\/founder\/hours_per_day/, "hours"],
  [/^\/products\/\d+\/price/, "price"],
  [/^\/products\/\d+\/inputs/, "inputs"],
  [/^\/products\/\d+\/prep_minutes/, "prep"],
  [/^\/products/, "product"],
  [/^\/plan\/daily_units/, "units"],
  [/^\/plan\/open_days_per_month/, "days"],
  [/^\/plan\/one_time_costs/, "startup"],
  [/^\/plan\/fixed_costs/, "fixed"],
  [/^\/money\/loan_need/, "loan"],
];

export function fieldKey(path: string): string | null {
  for (const [re, key] of RULES) if (re.test(path)) return `fields.${key}`;
  return null;
}

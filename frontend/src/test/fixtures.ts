import type { Business, StateDoc } from "../lib/api/types";

export const state: StateDoc = {
  schema_version: "3.0",
  business_id: "b_1",
  version: 3,
  founder: { alias: "Sunita", language: "en", mode: "voice", skills: [] },
  money: { savings: { value: 4_000_000, source: "founder_said" } },
  products: [{ id: "thali", name: { en: "Thali", hi: "थाली" }, unit: "plate", inputs: [], price: { value: 6000, source: "founder_said" } }],
  channels: [],
  plan: { daily_units: { thali: { value: 30, source: "founder_said" } }, fixed_costs: [], one_time_costs: [] },
  derived: {},
};

export const builtBusiness: Business = {
  business_id: "b_1",
  version: 3,
  state,
  missing_fields: [],
  building: null,
  build: null,
  latest_build: {
    build_id: "bd_1",
    version: 3,
    stats: { nodes: 13, rebuilt: 13, reused: 0, outcomes: { ran: 13, cutoff: 0, clean: 0, memo: 0, waiting: 0, blocked: 0, failed: 0 }, ms: 5, tokens_in: 10, tokens_out: 5 },
    derived: {
      startup_budget: { total: 1_800_000, gap: 0 },
      monthly_pnl: { open_days: 26, units_per_day: 30, revenue: 4_680_000, variable_costs: 1_794_000, fixed_costs: 180_000, contribution_per_day: 111_000, profit: 2_706_000 },
      breakeven: { units_per_day: 2 },
      runway: { cash_after_start: 2_200_000, months: null, self_sustaining: true },
    },
  },
};

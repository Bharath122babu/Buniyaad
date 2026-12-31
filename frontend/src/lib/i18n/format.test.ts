import { describe, expect, it } from "vitest";

import { formatBp, formatPaise, rupeesToPaise } from "./format";

describe("formatPaise", () => {
  it("uses Indian grouping and drops zero paise", () => {
    expect(formatPaise(4_000_000, "en")).toBe("₹40,000");
    expect(formatPaise(12_500_000, "en")).toBe("₹1,25,000");
    expect(formatPaise(12_500_050, "en")).toBe("₹1,25,000.50");
  });

  it("keeps Latin digits in Hindi", () => {
    expect(formatPaise(4_000_000, "hi")).toMatch(/40,000/);
  });

  it("refuses non-integer paise", () => {
    expect(() => formatPaise(10.5, "en")).toThrow();
  });
});

describe("rupeesToPaise", () => {
  it.each([
    ["40000", 4_000_000],
    ["40,000", 4_000_000],
    ["₹ 1,25,000.5", 12_500_050],
    ["0.05", 5],
  ])("%s -> %d", (input, paise) => expect(rupeesToPaise(input)).toBe(paise));

  it.each(["", "abc", "1.234", "-5", "1e3"])("rejects %j", (input) => expect(rupeesToPaise(input)).toBeNull());
});

describe("formatBp", () => {
  it("shows whole percent", () => {
    expect(formatBp(6166, "en")).toBe("61%");
    expect(formatBp(null, "en")).toBe("–");
  });
});

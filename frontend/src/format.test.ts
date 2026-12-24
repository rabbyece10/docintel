import { expect, test } from "vitest";
import { formatAmount, formatDuration, plural } from "./format";

test("amounts are grouped without losing cents", () => {
  expect(formatAmount("1234567.10", "USD")).toBe("1,234,567.10 USD");
  expect(formatAmount("-99.5")).toBe("-99.5");
  expect(formatAmount("90071992547409931.05")).toBe("90,071,992,547,409,931.05");
  expect(formatAmount(null)).toBe("Missing");
});

test("durations use a readable unit", () => {
  expect(formatDuration(45)).toBe("45 ms");
  expect(formatDuration(4400)).toBe("4.4 s");
  expect(formatDuration(372_000)).toBe("6 min 12 s");
});

test("counts are written correctly", () => {
  expect(plural(1, "invoice")).toBe("1 invoice");
  expect(plural(1000, "page")).toBe("1,000 pages");
});

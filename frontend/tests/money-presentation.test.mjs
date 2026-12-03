import test from "node:test";
import assert from "node:assert/strict";
import { cashFlow, cashFlowClass, expenseFlow, formatMoney } from "../lib/money-presentation.ts";
import { activityDirection, signedAmount } from "../lib/manual-amount.ts";

test("outgoing and incoming transactions keep their signed amount in both feeds", () => {
  assert.equal(formatMoney("-24.50", "USD", true), "−USD 24.50");
  assert.equal(formatMoney("2500.00", "USD", true), "+USD 2,500.00");
  assert.equal(formatMoney("+0.01", "USD", true), "+USD 0.01");
  assert.equal(formatMoney("0.00", "USD", true), "USD 0.00");
});

test("colors use actual cash movement rather than provider category", () => {
  assert.equal(cashFlowClass(cashFlow("-100.00")), "text-act");
  assert.equal(cashFlowClass(cashFlow("100.00")), "text-good");
  assert.equal(cashFlowClass(cashFlow("0.00")), "text-ink");
  assert.equal(cashFlowClass(cashFlow("-0.00")), "text-ink");
  assert.equal(cashFlowClass(cashFlow("not-a-number")), "text-ink");
  // Expense summaries are positive magnitudes; credits exceeding expenses invert them.
  assert.equal(cashFlowClass(expenseFlow("100.00")), "text-act");
  assert.equal(cashFlowClass(expenseFlow("-10.00")), "text-good");
});

test("sign preview and the signed amount submitted to the API agree", () => {
  for (const [kind, direction, flow, signed] of [
    ["spending", "in", "out", "-12.00"],
    ["income", "out", "in", "12.00"],
    ["refund", "out", "in", "12.00"],
    ["card_payment", "out", "out", "-12.00"],
    ["card_payment", "in", "in", "12.00"],
    ["loan_payment", "out", "out", "-12.00"],
    ["unclassified", "in", "in", "12.00"],
  ]) {
    assert.equal(activityDirection(kind, direction), flow);
    assert.equal(signedAmount("12.00", kind, direction), signed);
  }
});

test("exact decimal formatting does not convert large money to floating point", () => {
  assert.equal(formatMoney("-9007199254740993.25", "USD", true), "−USD 9,007,199,254,740,993.25");
});

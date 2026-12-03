import test from "node:test";
import assert from "node:assert/strict";
import { signedAmount, signedOpeningBalance, magnitude, needsDirection } from "../lib/manual-amount.ts";

test("manual spending is always outgoing and income and refunds incoming", () => {
  assert.equal(signedAmount("24.50", "spending", "in"), "-24.50");
  assert.equal(signedAmount("2.15", "income", "out"), "2.15");
  assert.equal(signedAmount("2.15", "refund", "out"), "2.15");
});
test("ambiguous payments require a user-selected direction", () => {
  for (const kind of ["card_payment", "loan_payment", "unclassified"]) {
    assert.equal(needsDirection(kind), true);
    assert.equal(signedAmount("24.50", kind, "out"), "-24.50");
    assert.equal(signedAmount("24.50", kind, "in"), "24.50");
  }
  assert.equal(needsDirection("spending"), false);
});
test("signed input is not accepted and unpaired transfers are blocked", () => {
  for (const invalid of ["-1.00", "+1.00", "1.234", "NaN", "0", "0.00", "1e3", "", "  "]) {
    assert.throws(() => signedAmount(invalid, "income", "in"), invalid);
  }
  assert.throws(() => signedAmount("10.00", "transfer", "in"));
});
test("opening positions support zero, positive and negative without manual sign entry", () => {
  assert.equal(signedOpeningBalance("0.00", "held"), "0.00");
  assert.equal(signedOpeningBalance("0.00", "owed"), "0.00");
  assert.equal(signedOpeningBalance("250.00", "held"), "250.00");
  assert.equal(signedOpeningBalance("250.00", "owed"), "-250.00");
  assert.equal(magnitude("-123.45"), "123.45");
  assert.throws(() => signedOpeningBalance("-1.00", "owed"));
});

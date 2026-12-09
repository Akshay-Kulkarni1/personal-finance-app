import test from "node:test";
import assert from "node:assert/strict";
import { utilityMeterMessage, providerObservationWarning } from "../lib/bill-source-state.ts";
import { formatMoney } from "../lib/money-presentation.ts";

test("historical utility charges are not displayed as incoming cash", () => {
  assert.equal(formatMoney("156.96", "USD", false), "USD 156.96");
  assert.equal(formatMoney("0.00", "USD", false), "USD 0.00");
  assert.notEqual(formatMoney("156.96", "USD", false), formatMoney("156.96", "USD", true));
});

test("terminal empty or uncertain meters never offer repeated collection", () => {
  assert.match(utilityMeterMessage("empty", 0), /completed.*no bills/i);
  assert.match(utilityMeterMessage("needs_review", 0), /No automatic retry/i);
  assert.match(utilityMeterMessage("collecting", 0), /do not request it again/i);
  assert.match(utilityMeterMessage("ready", 12), /12 provider bills/);
});

test("partial accounting errors do not make old confirmed bills appear fresh", () => {
  const now = 200000;
  assert.equal(providerObservationWarning("confirmed", now, now, "connected", null), null);
  assert.match(providerObservationWarning("confirmed", now, now, "connected", "accounting unavailable"), /outdated/i);
  assert.match(providerObservationWarning("confirmed", now - 49*3600, now, "connected", null), /outdated/i);
  assert.match(providerObservationWarning("confirmed", now, now, "authorization_unavailable", null), /outdated/i);
  assert.equal(providerObservationWarning("history", now, now, "connected", "accounting unavailable"), null);
});

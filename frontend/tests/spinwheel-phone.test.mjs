import test from "node:test";
import assert from "node:assert/strict";
import { E164_PHONE_PATTERN, isE164Phone } from "../lib/spinwheel-phone.ts";

test("Spinwheel E.164 HTML pattern accepts valid international numbers", () => {
  assert.equal(E164_PHONE_PATTERN, String.raw`\+[1-9][0-9]{7,14}`);
  assert.equal(isE164Phone("+14155552671"), true);
  assert.equal(isE164Phone("+447911123456"), true);
});

test("Spinwheel E.164 pattern rejects noncanonical phone entries", () => {
  for (const value of ["14155552671", "+1 (415) 555-2671", "4155552671", "+", "++14155552671"])
    assert.equal(isE164Phone(value), false, value);
});

/** Presentation-layer input guard: users enter magnitude, the server continues
 * to receive canonical signed decimal strings for compatibility with Plaid.
 * Direction is explicit for ambiguous payments and unknown activity.
 */
export type MoneyDirection = "in" | "out";
export type ManualKind = "income" | "spending" | "card_payment" | "loan_payment" | "refund" | "unclassified" | "transfer";

export const needsDirection = (kind: ManualKind) => kind === "card_payment" || kind === "loan_payment" || kind === "unclassified";

export function magnitude(signed: string) {
  return signed.startsWith("-") || signed.startsWith("+") ? signed.slice(1) : signed;
}

function magnitudeInput(value: string, allowZero = false) {
  const trimmed = value.trim();
  if (!/^\d+(?:\.\d{1,2})?$/.test(trimmed) || (!allowZero && !/[1-9]/.test(trimmed))) {
    throw new Error("Enter an amount without a sign, using up to two decimal places.");
  }
  return trimmed;
}

/** The prefix is a preview of the same direction used for the saved signed amount. */
export function activityDirection(kind: ManualKind, direction: MoneyDirection): MoneyDirection {
  if (kind === "spending") return "out";
  if (kind === "income" || kind === "refund") return "in";
  return direction;
}

export function signedAmount(value: string, kind: ManualKind, direction: MoneyDirection) {
  if (kind === "transfer") throw new Error("Use the paired transfer form to move money between accounts.");
  const amount = magnitudeInput(value);
  return activityDirection(kind, direction) === "out" ? `-${amount}` : amount;
}

export function signedOpeningBalance(value: string, position: "held" | "owed") {
  const amount = magnitudeInput(value, true);
  return position === "owed" && /[1-9]/.test(amount) ? `-${amount}` : amount;
}

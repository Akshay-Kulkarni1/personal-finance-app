/** Shared display-only rules for cash movements. No JS Number conversion or rounding. */
export type CashFlow = "in" | "out" | "neutral";

export function cashFlow(amount: string): CashFlow {
  if (!/^[+-]?\d+(?:\.\d+)?$/.test(amount) || !/[1-9]/.test(amount)) return "neutral";
  return amount.startsWith("-") ? "out" : "in";
}

export function cashFlowClass(flow: CashFlow): string {
  return flow === "out" ? "text-act" : flow === "in" ? "text-good" : "text-ink";
}

/** Summary expenses are positive *magnitudes*, unlike signed transaction amounts. */
export function expenseFlow(amount: string): CashFlow {
  const flow = cashFlow(amount);
  return flow === "in" ? "out" : flow === "out" ? "in" : "neutral";
}

/** The sign is shown for cash movements; account balances can omit a leading plus. */
export function formatMoney(amount: string, currency: string, showIncomingSign = false): string {
  const flow = cashFlow(amount);
  const absolute = amount.replace(/^[+-]/, "");
  const [whole, fraction = ""] = absolute.split(".");
  const prefix = flow === "out" ? "−" : (showIncomingSign && flow === "in" ? "+" : "");
  return `${prefix}${currency} ${whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",")}.${fraction.padEnd(2, "0")}`;
}

/** Pure, testable presentation rules for provider observations and meter states. */
export type UtilityMeterState = "needs_collection" | "collecting" | "ready" | "empty" | "needs_review";

export function utilityMeterMessage(state: UtilityMeterState, count: number): string {
  switch (state) {
    case "ready": return `History available: ${count} provider bills. Click Check authorization & sync.`;
    case "collecting": return "Historical collection is requested or processing. Refresh status later; do not request it again.";
    case "needs_review": return "Collection outcome is uncertain or meter state is inconsistent. No automatic retry; contact the operator to reconcile it.";
    case "empty": return "Collection completed, but the provider returned no bills. Do not retry collection; contact support if this is unexpected.";
    case "needs_collection": return "Historical data has not been collected for this meter.";
  }
}

export function providerObservationWarning(kind: string, observedAt: number, checkedAt: number | null,
    sourceState: string, lastError: string | null): string | null {
  const old = checkedAt !== null && checkedAt - observedAt > 48 * 3600;
  const confirmationUnreliable = kind === "confirmed" && (sourceState !== "connected" || !!lastError);
  if (!old && !confirmationUnreliable) return null;
  return kind === "confirmed"
    ? "Provider obligation may be outdated; do not rely on it as currently due without verification."
    : "Provider data may be stale; refresh to verify.";
}

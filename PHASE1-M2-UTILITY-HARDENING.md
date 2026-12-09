# Ahead Phase 1 / Milestone 2 — UtilityAPI collection hardening

## Why

UtilityAPI authorizations and meters are real provider resources. Connecting a customer
creates an authorization, but does **not** collect historical bills. The earlier
manual collection script selected a DEMO meter under a different form authorization.
Ahead's existing form-scoped sync correctly imported nothing from that unrelated
meter. This patch moves meter selection and one-time historical collection into
Ahead so this mismatch cannot recur through the supported app workflow.

## App flow

1. **Create utility authorization** and complete the provider-hosted authorization.
2. **Refresh meter status**: Ahead looks up approved authorizations under the
   form created for this authenticated user, lists their meters and checks each
   meter via `GET /meters/{uid}`. It rejects mismatched meter ownership.
3. **Needs collection:** For each inactive meter, the user selects consent and
   **Collect 12 months of history**. Real meter collection is operator-disabled
   by default; DEMO collection is allowed because it is free test data.
4. **Collecting:** Ahead records a durable request before the provider POST.
   If the request fails or its response is ambiguous, Ahead refuses to retry
   it automatically because it may have been accepted and be billable.
5. **Ready:** The individual meter reports `bill_count > 0`. The user selects
   **Check authorization & sync** to import historical charges into the separate
   Utility History feed. These amounts are never promoted into payable totals.

## Security and reliability properties

- No global-meter search, first-meter selection, or client-supplied authorization
  ID is accepted for collection. The server derives authorized meters from the
  exact saved form and verifies each meter's `authorization_uid` with UtilityAPI.
- Each meter is separately consented and only the selected meter is sent to
  `POST /meters/historical-collection` with a fixed duration of 12 months.
- A durable SQL uniqueness constraint on `(source_link_id,meter_uid)` prevents
  concurrent duplicate submissions and repeat requests even if an HTTP response
  is lost. An operator must reconcile an uncertain provider outcome before any
  separate collection workflow is used. **Do not manually delete or reset
  collection claims just to force a retry.**
- `UTILITYAPI_ENABLE_REAL_COLLECTION=false` by default. Enable only after the
  organization has reviewed pricing and consent language. No real-meter charges
  are initiated by installation, migration, GET status, or ordinary sync.
- All authorization, meter and bill requests use a fixed UtilityAPI host. Listing
  pagination preserves the server-owned filters and fails closed on malformed
  or excessive pages before replacing previously imported records.
- Bill records that explicitly indicate a different `authorization_uid` are
  rejected. Rows remain user-scoped; privacy export includes collection consent
  metadata, but not provider IDs; disconnect and account deletion cascade data.
- No payment or ongoing monitoring is started.

## Operator checklist

- Apply migration 10 using the normal backend startup (SQLite or PostgreSQL).
- Leave `UTILITYAPI_ENABLE_REAL_COLLECTION=false` in development and staging.
- For existing DEMO meters with bills, choose **Refresh meter status** and
  **Check authorization & sync**. Do not request collection again.
- For a new DEMO meter, verify its authorization maps to the intended user,
  consent to collection exactly once, then refresh status and sync.
- In production, test with a provider-sanctioned test meter first. Enable real
  collection only after a review of UtilityAPI pricing, operator permissions,
  privacy/security, audit and consumer disclosures; the provider does not quote
  collection charges through the app.
- If a meter shows **Needs review**, use read-only UtilityAPI meter/event
  diagnostics and your collection audit to reconcile a lost/ambiguous request.
  Never blindly retry a POST.
- Test PostgreSQL migrations/concurrency and live end-to-end collection with
  real provider credentials in staging before calling the change production-ready.

## Out of scope / known limits

- This patch uses **manual status refresh** rather than a webhook receiver or
  scheduled worker. Configuring a signed provider webhook with verified
  authorization/meter IDs and a durable job would allow automatic sync later.
- No software can guarantee an external provider never fails. This change
  makes ownership violations, double collection, and ambiguous provider outcomes
  fail closed or become visible rather than silently importing the wrong data.
- The local regression suite uses mocked UtilityAPI responses and cannot prove
  real provider availability or billing behavior. Keep the existing staging
  release and production-readiness gates in place.

## References

- https://utilityapi.com/docs/api/authorizations/list
- https://utilityapi.com/docs/api/meters/list
- https://utilityapi.com/docs/api/meters/historical-collection
- https://utilityapi.com/docs/api/bills/list
- https://utilityapi.com/docs/webhooks

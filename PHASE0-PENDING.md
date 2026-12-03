# Ahead v5 — Phase 0 production verification (OPEN)

**Status: NOT signed off for public production launch.** The following checks are preserved from the Phase 1 handoff. Passing local backend tests, Sandbox walkthroughs, or a frontend build does **not** satisfy these hosted controls.

- [ ] **Real signed Plaid webhooks:** expose HTTPS staging callback; register the URL on existing and new Items; verify valid ES256 deliveries, replay/invalid signature behavior, de-duplicated queueing, retry/dead-letter handling, and receipt processing. Sending a Sandbox test request is not proof of delivery.
- [ ] **Managed PostgreSQL staging:** additive migrations including v6/v7/v8 on a backed-up non-production copy; multi-user isolation and FK cascade; PostgreSQL TLS; restore drill, rollover and rollback/recovery practice. This local implementation has not completed that hosted gate.
- [ ] **Deployed TLS/email/monitoring:** HTTPS origin, production cookies, email verification/recovery delivery, ops-token monitoring, worker heartbeats, alerts, log review and backup/retention handling.
- [ ] **Extended reconciliation:** provider outages and retries, multi-page sync mutation, pending-to-posted/repeated sync, revoked accounts, bank reconnect/disconnect, card and transfer ambiguity, overlapping workers, provider amount/currency anomalies and ledger reconciliation against statement data.
- [ ] **Independent security/privacy assessment:** authentication/session/MFA/CSRF/origin limits, account/data segregation, encryption/key management, export and deletion, third-party dependency review, data minimization, and user consents.
- [ ] **Performance and release validation:** API concurrency and pagination loads, rate limits, browser/device accessibility, backup/restore time objectives, safe migration plan, documented deployment and incident rollback, release sign-off.
- [ ] **Frontend/production verification:** Next.js lint/build and complete Chromium acceptance checks on a clean environment, then deployed smoke tests. Historical local successes and CI configuration are not hosted evidence.

**Restrictions:** No real-money transfers or payments; no automatic movements. Sandbox examples and shared demo data must never be shown as real customer balances. User data and existing encrypted Plaid tokens must not be destructively migrated or overwritten.

**Previously reported, not reverified here:** User manually exercised local Plaid Sandbox happy path (including repeat sync, reconnection and disconnection); historical Next.js 16.4.6 local build and audit were reported clean. Current Milestone 1 and Milestone 2 evidence is in `PHASE1-M1.md` and `PHASE1-M2.md` and is separate from production sign-off.

- [ ] Phase 1 M2 additive **migration 9** on managed PostgreSQL staging; signed/consented provider integration tests, downstream data deletion/revocation, rate limits, entitlement and credit-report privacy assessment. This does not close the original Phase 0 hosted checklist.

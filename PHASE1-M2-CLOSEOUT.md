# Ahead v5 — Phase 1 / Milestone 2 closeout verification

Status: **code review candidate, not production-approved**. This document supplements `PHASE1-M2.md`; it does **not** replace `PHASE0-PENDING.md` or imply any hosted check has passed.

## Changes in this incremental release-gate patch

- The provider feed uses an **independent bounded query for each kind** (`confirmed`, `predicted`, `incomplete`, `history`, and manual). An extensive UtilityAPI history can no longer consume the shared 300-result limit and hide provider-reported obligations. Each category's `truncated` flag is returned by the API; confirmed, predicted and historical views disclose truncation. This is a bounded *preview*, not full pagination or reporting/export coverage.
- Confirmed/provider-issued amounts, estimated recurring charges, manual schedules, and historical utility charges remain separate. **Never aggregate those kinds** or treat balances or historical charges as currently payable amounts.
- CI's frontend job now executes `test:money` and `test:sources`, in addition to the route tests, lint and Next.js build. Browser CI already exercises the Spinwheel mock using its authenticated API routes, wrong/correct OTP, debt normalization, refresh, and disconnection.
- Added regression tests for large historical datasets, preserved user-hidden provider records on repeat sync, and two-user isolation. No new migration and no provider credential changes.

## Reproducible local checks

Run from the existing Milestone 2 project root, without copying a ZIP over your current files:

```bash
python -m pytest -q backend/tests
cd frontend
npm ci
npm run test:routes && npm run test:money && npm run test:sources
npm run lint && npm run build
cd ..
AHEAD_VERIFY_PYTHON="$(command -v python)" ./scripts/verify-phase0-offline.sh
python scripts/check-repo-safety.py
```

**Browser:** Start the backend and frontend using the normal local launcher with `AHEAD_ENV=development`, `SPINWHEEL_ENV=sandbox`, and `SPINWHEEL_MOCK_MODE=true` in `backend/.env`, then run:

```bash
python -m pip install 'playwright>=1.50,<2.0'
python -m playwright install chromium
python scripts/browser-smoke.py --base http://127.0.0.1:3000
```

The mock must never be enabled in production; disable it after acceptance. Tests must use throwaway accounts and **no real personal/financial information**.

**PostgreSQL:** Only against a disposable **local** database named `ahead_ci` on loopback; the smoke script creates and drops its own random schema. Never run against production.

```bash
AHEAD_TEST_PG_URL='postgresql://YOUR_TEST_USER:YOUR_DISPOSABLE_PASSWORD@127.0.0.1:5432/ahead_ci' \
  python scripts/smoke-postgres.py
```

## External acceptance gates that cannot be fulfilled by an offline fixture

- [ ] **Plaid:** Confirm Recurring Transactions entitlement; run real Sandbox `/transactions/recurring/get` on an eligible Item and verify only outflow streams enter *Predicted*. Verify Liabilities consent through update mode and `liabilities/get` with a real authorized sandbox Item. Plaid Liabilities is an additional product, not a new API-key pair.
- [ ] **UtilityAPI:** With a consenting test authorization created **by Ahead**, verify DEMO bills import into *Utility History*, not *Confirmed*. If approved non-DEMO accounting summaries are available, verify amount due and due date originate from the summary fields. Check revocation. Do not activate paid meters or monitoring without explicit approval.
- [x] **Spinwheel local mock:** User reports local mock working. The code has backend coverage, and the Chromium script includes the simulated consent/OTP/profile/remove journey. This is not equivalent to live Spinwheel SMS verification.
- [ ] **Live Spinwheel sandbox:** Separately validate its real consent, OTP, account ID, liability fields and provider disconnect with an approved sandbox identity; mock mode must be `false`. A real SMS-capable number may be required; this is not needed for the local mock.
- [ ] **Browser + frontend build:** Run local Next.js lint/build and the actual Chromium test on the updated branch. Verify exclusive tabs, manual paid status without money movement, source histories, reload, and no double counting.
- [ ] **Staging PostgreSQL:** Execute migration/backup/recovery and consent/privacy tests in disposable, managed staging as part of release qualification.
- [ ] **Cross-provider duplicates:** Plaid and Spinwheel may report the same account. The UI explicitly warns and does not sum them, but production-grade automatic identity matching / deduplication is **not implemented**; do not show a combined confirmed total until it is.
- [ ] **Production security/ops:** Complete the still-open items in `PHASE0-PENDING.md` (signed hosted Plaid webhooks, HTTPS/email/monitoring, managed database recovery, reconciliation failure drills, independent privacy/security review, performance/release tests). Do not enable payment execution.

## Verification performed in this isolated development environment

- 172 backend tests passed (including two additional provider-feed regressions).
- 15 Node frontend unit tests passed (5 route, 8 money, 2 Spinwheel phone).
- Phase 0 offline HTTP/worker/privacy/SQLite-backup smoke passed.
- TS/TSX syntax parsing and `git diff --check` passed.
- Full Next.js lint/build and Chromium end-to-end **not executed** here because `npm ci` was blocked by unavailable npm packages. PostgreSQL staging and real provider calls not executed here.

**Do not merge as production-approved while the external gates above are open.** A draft PR and controlled sandbox review are appropriate once local checks pass.

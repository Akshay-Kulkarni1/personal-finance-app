# Ahead v5 — Milestone 2 corrective delta against uploaded working tree

This patch starts **after** the initial UtilityAPI hardening changes that were already present in the uploaded working tree at Git commit `cecf5ba91b285686700ce1330bef53c0b8a1d116`. Do not apply any earlier hardening/consolidated patch.

## Scope

- Migration 11: historical bill snapshots, user-scoped Spinwheel profile quotas, authorization references, real-meter collection safety claims, per-user form and real-collection request quotas.
- Strict authorization + meter ownership checks for history and summaries, paginated verified UtilityAPI revoke, optional Accounting failures do not block history.
- Prevent duplicate real collection across reconnect using stable service identity HMAC; real collection stays disabled unless both operator flags are true, an operator-managed secret key is present, and the user consents. This requires operator review of real provider identity shape and billing before enabling.
- Explicit meter states including completed-with-no-bills, stale observations and neutral historical amounts.
- Regression tests and PostgreSQL schema smoke updates.

## Apply from the project root

```sh
git status --short
git apply --check /path/to/ahead-m2-current-tree-hardening-delta.patch
git apply /path/to/ahead-m2-current-tree-hardening-delta.patch
python -m pytest -q backend/tests
cd frontend && npm ci && npm run test:routes && npm run test:money && npm run test:sources && npm run lint && npm run build
```

Patch application is expected only for a tree matching the uploaded code. The uploaded archive did **not** include `backend/.env.example`, so this delta intentionally does not change it. The real collection flags are OFF by default. Only after a production governance review, document `UTILITYAPI_ENABLE_REAL_COLLECTION`, `UTILITYAPI_REAL_COLLECTION_OPERATOR_APPROVED` and `UTILITYAPI_REAL_METER_HMAC_KEY` (long stable secret) in your environment template. **Do not turn those flags on just to test the DEMO flow.**

## Release status

**HOLD.** Local backend tests and standalone frontend tests are necessary but not a deployment release. CI must verify the complete current branch (including files not contained in the upload), PostgreSQL migrations/restore/concurrency, clean Next.js install/lint/build, browser E2E and provider-sanctioned staging behavior. Real-meter cost/consent review and the hosted Phase 0 gates are outstanding. A provider cannot be guaranteed never to fail.

### Safety and data migration notes

- Backfill for previously settled bills uses the current bill values; earlier overwritten historical values cannot be recovered.
- Persisted quota and authorization-reference tables are security controls. Do not clear them to retry provider operations.
- Backup and test restoration before applying migrations 10/11 to a production-like database.
- Disconnects that cannot confirm complete provider revocation intentionally retain the local connection for support reconciliation.

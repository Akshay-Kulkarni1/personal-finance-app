# Ahead v5 · Phase 1 · Milestone 1 — Unified income and expense tracking

**Review branch name:** `phase1/m1-unified-income-expenses`
**Baseline:** supplied `ahead-v5-main.zip`, with matching public GitHub `main` `tsconfig.json` viewed during this implementation. The archive contains no `.git` history/commit SHA, so apply the patch to a verified clean local `main` checkout, rather than assuming any deployed or private state.

## Navigation correction (post-delivery)

**Root cause found:** The initial Phase 1 release added the `/activity` link to `Nav` and `LiveHome`, but did **not** add the route to the `AuthGate` personal-route allowlist. For signed-in users outside demo mode, `router.replace("/")` immediately returned them to Home. This was a frontend functional regression missed by the backend-only validation; the initial build **must not be called production-verified**.

**Fix:** `frontend/lib/route-access.ts` now defines the personal/demo navigation policy once, used by both `Nav` and `AuthGate`. The new `frontend/tests/route-access.test.mjs` runs under Node 22 with `npm run test:routes` (no npm packages required for this test), and CI also invokes it. The Chromium test now clicks **Track manually**, reloads Activity, then enters Activity through the navigation bar, before running the manual transaction workflow. That end-to-end browser test remains **unverified in this environment** until Next.js dependencies can be installed and the real services started.

After applying the incremental correction to an existing Milestone 1 checkout, restart the Next.js dev server. Do not discard your existing local `.env` or data. See `PHASE0-PENDING.md` for continuing production gates.

## What was implemented

- New authenticated `/tracking/*` API independent of legacy Maya demo endpoints. The existing `/bank/*`, session, CSRF, Plaid Link and worker APIs remain in place.
- Additive **migration 6** for per-user categories, manual accounts and transactions, transaction overrides, and integer-scaled bank amounts. Existing bank transaction IDs are retained. Old rows are backfilled from `amount_decimal` (or, where absent, their historic float representation). No destructive schema/data migration.
- Exact financial arithmetic: bank and manual amounts use signed **base-currency × 100** integer amounts for totals, with canonical two-decimal strings in API responses. Reject non-finite, sub-cent or out-of-range amounts. Currency summaries are separated; currencies are **never summed together**. Currently up to two fractional units are supported, even for zero/three-minor-unit currencies; do not use for arbitrary sub-cent assets or foreign-exchange accounting.
- Conservative Plaid classification: income, expense, transfer, card payment, loan payment, refund, and unclassified. Provider category/detail and account type inform classification; unknown incoming transactions are excluded from income until categorized. Transfer/payment principal is excluded from spending. Users can override category/activity on bank records without mutating provider records.
- **Paired manual transfers** between owned same-currency manual accounts, with atomic opposite entries and paired deletion. Manual writes use client request UUIDs and uniqueness constraints for retry safety. Categories can be created, renamed and deleted; bank overrides follow pending authorization to posted transaction while the pending entry is removed.
- Multi-account feed with account, date, category, activity and currency filters, deterministic ordering, bounded offset pagination, pending badges, loading/error/empty states, category editor, manual account/entry/transfer forms and summary cards. Only **posted** entries contribute to totals; unclassified incoming amounts and pending counts are disclosed separately.
- `LiveHome` now includes recent transactions from the unified feed. Phase 0 bank balances remain provider-reported and read-only; manual transactions do not change them.
- Phase 0 privacy export now includes manual accounts/transactions, user categories and overrides (never passwords, tokens or MFA secrets). Account deletion cascades to the new tables.

## Backend endpoints

Authenticated, CSRF-protected for writes, responses marked `Cache-Control: no-store`:

- `GET /tracking/accounts`, `POST /tracking/accounts`, `DELETE /tracking/accounts/{id}` (empty manual accounts only)
- `GET /tracking/categories`, `POST /tracking/categories`, `PATCH/DELETE /tracking/categories/{id}`
- `GET /tracking/transactions?start_date=&end_date=&account=&category=&activity=&currency=&limit=30&offset=0`
- `POST /tracking/transactions` (manual entry, requires UUID `request_id`)
- `PATCH/DELETE /tracking/transactions/manual/{id}`
- `PATCH /tracking/transactions/bank/{id}` and `DELETE /tracking/transactions/bank/{id}/override`
- `POST /tracking/transfers` and `DELETE /tracking/transfers/{transfer_id}`

`amount` is a string such as `"-24.50"`; manual activity must be explicit. Transfers require **positive input amount**, two different owned manual accounts and matching currencies. Bank transactions are provider-owned; edits only affect the Ahead classification/label.

## Local review instructions

**For a clean checkout already on `main`:**

```bash
git status --short
git switch main
git pull --ff-only
git switch -c phase1/m1-unified-income-expenses
# Apply the supplied .patch using: git apply --check ahead-v5-phase1-m1.patch
# Then: git apply ahead-v5-phase1-m1.patch
```

An alternative complete source ZIP is included for inspection or disposable local startup. Never overwrite an existing `.env`, SQLite/PostgreSQL database, Plaid encryption key, or working branch with the ZIP. Compare the patch against the latest real `main` before applying if the source has changed.

**Fresh local setup (macOS/Linux):**

```bash
./scripts/start-local.sh --setup
./scripts/start-local.sh
```

**Windows:** `powershell -File scripts/start-local.ps1 -Setup` then `powershell -File scripts/start-local.ps1`.

Open `http://127.0.0.1:3000/login`, register a test account, then choose **Activity**. Add a manual account and category, record a negative expense and positive income, review the posted-only summary, edit and filter, and optionally create a paired same-currency transfer. For optional fictional Plaid data, add **Sandbox** credentials privately to `backend/.env`, connect via **Banks** and initiate Sync; bank accounts and transactions should appear without changing Sandbox credentials. Do not use production accounts to test new behavior.

**Test commands:**

```bash
cd backend && python -m pytest -q tests
cd ../frontend && npm ci && npm run test:routes && npm run lint && npm run build
# For a running frontend + backend with Playwright Chromium installed:
python scripts/browser-smoke.py --base http://127.0.0.1:3000
# Optional, DISPOSABLE PG test database only (see scripts/smoke-postgres.py):
AHEAD_TEST_PG_URL='postgresql://...' python scripts/smoke-postgres.py
```

Phase 0 verification remains available via `./scripts/verify-phase0-offline.sh` and the **OPEN** `PHASE0-PENDING.md` checklist. Do not mistake local or CI passing for production sign-off.

## Validation for this delivery

- Original uploaded baseline: **127 backend tests passed** before changes.
- Updated backend suite: **136 passed**, including **9 new Phase 1 tests** (SQLite, mock Plaid, authentication/privacy, exact totals, filters/pagination, idempotency, pending-to-posted, repeated sync, category override and manual paired transfers).
- `AHEAD_VERIFY_PYTHON=$(command -v python) ./scripts/verify-phase0-offline.sh`: **passed**, including real loopback HTTP authentication/CSRF/privacy, worker status and SQLite restore using temporary test-only data.
- TypeScript/TSX syntax transpilation passed on modified frontend files using globally available TypeScript.
- **Not verified in this execution environment:** Next.js lint, TypeScript full typecheck and build, full browser UI, live PostgreSQL, real Plaid webhook delivery, production integrations and independent security review. `npm ci --offline` failed due to missing cached package tarballs; network-backed `npm ci` timed out. The repository's CI remains configured to run frontend lint/build, disposable PostgreSQL smoke and browser journeys on a machine with dependencies and services.

## Known limitations / follow-up before production sign-off

- Review classification for provider-specific financial categories, merchant heuristics and internal transfers; bank categories may be ambiguous. Unknown positive inflows are deliberately **unclassified** rather than treated as wages. All two-sided manual transfers are explicitly recorded; bank transfer labels alone do not prove both counterpart accounts belong to the user.
- Offset pagination is bounded but can shift if sync inserts new transactions mid-navigation; keyset pagination is a follow-up for high-volume production feeds.
- No automatic bank balance adjustment from manual entries, no FX conversion, no split transactions and no real-money movement. Imported bank balances are provider-reported and may be delayed.
- Very large datasets and historic provider rows should be rehearsed in staging before applying migration 6; all additions are non-destructive, but a deployed DB always requires a backup and migration rehearsal.
- Clean frontend/Chromium and PostgreSQL checks must be completed. Do not mark the Phase 0 pending checklist done until each hosted gate has evidence.

## Follow-up: manual-entry sign UX and dashboard balances (additive migration 7)

- Manual transaction forms now accept **unsigned magnitudes**; activity automatically maps expense to outgoing and income/refund to incoming. Card/loan payments and unclassified entries ask for direction explicitly. Paired transfers retain their dedicated flow, avoiding ambiguous standalone transfers. Existing signed API requests remain supported and validated for backward compatibility.
- Manual accounts have an editable opening balance (independent of income and expense) and an exact calculated balance: opening balance plus *all* recorded account entries, including both legs of a paired transfer on their respective accounts. Existing manual accounts migrate to a zero opening balance without altering entries. Set their opening positions explicitly if they predate your tracking history.
- Home displays manual balances in a separate section, never combines different currencies, and does not alter Plaid provider balances. Privacy export includes opening balances. Phase 0 hosted verification remains pending.
- Run `npm run test:routes`, `npm run test:money`, `npm run lint`, `npm run build` and `python -m pytest -q tests` plus Activity/Home browser scenarios after application; do not merge before checks.

## Final M1 follow-up: consistent money-direction presentation

- Transaction history on **Home** and **Activity** once again shows `−` for money leaving and `+` for money arriving; negative cash movements use the existing red `act` color and incoming movements the existing green `good` color. Zero values stay neutral. Labels and signs remain readable without relying only on color.
- Manual *new entry* and *edit* forms continue to accept **unsigned** magnitudes. The read-only red `−` or green `+` prefix is shown immediately before the amount input and derives from the selected activity/direction via the same helper that signs the API payload. Ambiguous payments still require the selected direction. The paired-transfer form shows an outgoing prefix and explains the matching incoming leg.
- Income and expense summary figures use green/red by **financial meaning** (gross expense totals are positive magnitudes but represent outflows). Manual account and Plaid account **balances** remain neutral as positions rather than being incorrectly labeled as income or spending. No DB/API changes.
- Check `npm run test:money`, `npm run test:routes`, `npm run lint`, `npm run build`, and `python -m pytest -q tests`, then exercise sign-prefix switching and Home/Activity colors in a real browser. The Phase 0 hosted checklist is still pending.

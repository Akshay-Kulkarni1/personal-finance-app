# Revised Milestone 2 — Provider-backed bill discovery and verified obligations

This is the **provider-backed continuation** of the original manual bill scheduler, not a replacement for existing records. The implementation is available for sandbox and local testing; **live provider connectivity and production release are not verified** because provider accounts, additional Plaid entitlements, and consumer consent are external dependencies. The original manual scheduling features below remain intact.

## Provider coverage and source-of-truth policy

- **Confirmed tab:** Only payable amounts **and** due dates actually supplied by Plaid Liabilities, UtilityAPI Accounting Billing Summaries, or Spinwheel statement/minimum-payment fields. A credit limit, outstanding balance, statement balance, or payoff quote is *not* treated as a payment due. Missing amounts/dates appear as **Incomplete**, not confirmed.
- **Predicted tab:** Plaid Recurring Transactions **outflow** streams with expected amount/next charge date. This is an inference from transaction history, not a provider-issued statement or due date. Predictions have `estimated_charge` provenance.
- **Manual tab:** Existing user-entered schedules and confirmation history; never merged into an aggregate amount due with either provider data or estimates.
- The frontend has **three mutually exclusive views**, not a mixed list. The backend `GET /bills/sources/feed` returns four distinct keys `confirmed`, `predicted`, `incomplete`, `manual`. No total across these sets is computed. Provider names, freshness, and sandbox/test labels are visible. Duplicate liabilities may appear across providers and **are not summed**; automatic cross-provider matching is not yet implemented.
- Confirming a manual bill paid does not create transactions, change account balances, or trigger a payment. No live bill-payment integration is enabled.

## Connections and consent

| Provider | Consent / access | Sync route | Environment |
| --- | --- | --- | --- |
| Plaid Recurring | Existing, owned Plaid Item with eligible Transactions + recurring add-on | `POST /bills/sources/plaid/recurring/sync` | Existing `PLAID_ENV` |
| Plaid Liabilities | `/plaid/consent-link-token` for Link update mode, including additional `liabilities` consent | `POST /bills/sources/plaid/liabilities/sync` | Existing Plaid credentials; **Liabilities product enablement and pricing are separate** |
| UtilityAPI | `POST /bills/sources/utilityapi/authorization-form`, followed by user completing the **provider-hosted** authorization | `POST /bills/sources/utilityapi/sync` | Server-only `UTILITYAPI_TOKEN`; only supported utilities/Accounting summary fields |
| Spinwheel | Explicit written consent + SMS identity verification; `POST /bills/sources/spinwheel/connect`, `/verify`, `/profile` | `/spinwheel/sync` reads cached profile; `/profile` triggers a **separate explicit bureau request**, no more often than once per 24 hours | Server-only `SPINWHEEL_API_KEY`; `SPINWHEEL_ENV=sandbox` by default |

Use **sandbox accounts and fictional identities only** during development. Never commit credentials or genuine credit profiles. Spinwheel credit-profile requests may be billable and subject to consumer-reporting requirements. Do not turn on live access before independent legal/security approval. Only user-owned connections may sync, hide, or disconnect source records. UtilityAPI disconnect revokes provider authorizations; Spinwheel disconnect deletes its linked provider user; existing Plaid Items remain managed through Banks. Account deletion requires explicit provider disconnect first.

## Data model and API

**Additive migration 9:** `app_bill_source_links` (user-scoped consent, state, environment, sync timestamps/errors) and `app_bill_source_records` (user-scoped provider-specific key, confirmed/predicted/incomplete classification, integer-cent amount, dates, freshness, hidden/active status). Repeated sync upserts by stable provider key and deactivates missing records; no payment/accounting mutations. Privacy export includes only the non-secret tracking subset; upstream payloads and access tokens are never returned to the browser.

- `GET /bills/sources` — connected source states, bank choices, provider configuration, and `payments_enabled=false`.
- `GET /bills/sources/feed` — separate buckets (`confirmed`, `predicted`, `incomplete`, `manual`).
- `PATCH /bills/sources/records/{id}` with `{"hidden": true|false}` — suppress a provider observation from the feed without changing bank transactions.
- `DELETE /bills/sources/{connection_id}` — revoke or delete source authorization where supported, then delete user-owned observations.

## Local setup and release gates

1. Preserve/commit Milestone 1 and apply the original Milestone 2 patch if it is not already in the working tree; then apply **only** the incremental provider patch. Back up your local SQLite data before the additive migration.
2. In `backend/.env`, retain existing Plaid Sandbox credentials. If approved, set `UTILITYAPI_TOKEN=...`, `SPINWHEEL_API_KEY=...`, and `SPINWHEEL_ENV=sandbox`. These variables are optional: the UI reports that the provider is not configured. Plaid's recurring add-on and Liabilities product may need separate activation **on the same existing Plaid developer account**.
3. Run `./scripts/start-local.sh`, open `/bills`, and verify Confirmed, Predicted, Manual are exclusive; try empty/failed sync, consent cancellation, incomplete amount/date, repeat sync, deletion and user isolation.
4. Test:

```bash
cd frontend
npm ci
npm run test:routes && npm run test:money
npm run lint && npm run build
cd ../backend
python -m pytest -q tests
cd ..
python scripts/browser-smoke.py --base http://127.0.0.1:3000
# With AHEAD_TEST_PG_URL set to a **disposable** PostgreSQL DB:
python scripts/smoke-postgres.py
```

**Current verification:** Backend suite passed **163 tests** (previous 150 plus 13 source-provider tests), TypeScript/TSX **syntax** parsing passed. Full frontend lint/build, live/sandbox provider callbacks and remote PostgreSQL migration/recovery **have not** been executed in this environment. Do not equate fixture-based unit tests with confirmed API vendor access. Hosted Phase 0 verification remains open in `PHASE0-PENDING.md`.

## Remaining production acceptance

Provider-issued authorization/consent flows and response schemas must be validated against real approved vendor sandbox environments; live deployments require commercial entitlement, privacy/legal review for credit data, provider revocation and account deletion drills, monitoring/refresh/webhook strategy, cross-provider identity reconciliation, and security/performance audits. The current build does not claim verified live utility coverage, automatic matching of duplicate debt obligations, bill payment execution, notification delivery, or a publicly deployed application.

---

# Ahead v5 — Phase 1, Milestone 2: Bill management and due dates

**Target branch:** `phase1/m2-bills-due-dates`, based on the user's current Milestone 1 branch **after** its signed-amount/color improvement. This is an **incremental patch**, not an old snapshot or a replacement repository. Keep the M1 PR independent; open the M2 PR against the M1 branch until M1 is merged, then rebase/retarget M2 on `main`. Do not reset or overwrite the user's local working tree, `.env`, database, or Plaid tokens.

## Functional scope

- **Bills** is a personal-only navigation tab with an authenticated `/bills` page. Users add, edit, archive, restore and (only if history-free) delete bill schedules.
- Bill schedule fields: payee, expected **unsigned magnitude**, currency, first due date, cadence (`once`, `weekly`, `monthly`, `yearly`), and optional notes. A read-only red minus precedes expected amounts. Money isn't sent.
- Month-end scheduling is **anchored**: January 31 repeats February 28/29, March 31, April 30, etc., instead of drifting to the 28th forever. Leap-year February 29 yearly recurrences clamp to February 28 in non-leap years.
- A bounded time-window due-date list shows upcoming, due today, overdue, paid and skipped occurrences. User-local date (`as_of`) controls relative labels; filters allow looking at other date windows. Default view: 60 days back, 90 days ahead. Date range capped to 366 days; bill listing capped to 100 per page.
- Users may **mark paid**, **skip**, or **undo** an occurrence. Paid can optionally link a *previously recorded, posted outgoing* manual/Plaid transaction in the **same currency**. Duplicate transaction links to two bill occurrences are rejected. Linked records deleted later are disclosed as missing instead of being treated as bank-verified proof.
- Confirming a bill paid is **purely informational**. It does **not** create an outgoing transaction, change any balance, alter Plaid data, or initiate a transfer/payment. User-confirmed status is not bank reconciliation. The UI says so explicitly.
- Home shows a separate bills preview with overdue and next-30-day obligations. The preview fails independently of bank/home data so a bills API problem cannot blank the main dashboard.
- No background reminders, SMS/email, autopay, credit card-specific statement logic, subscription detection, or financial-calendar integration yet; those are distinct follow-up milestones.

## Backend and migration

- `backend/bills.py`: `GET /bills`, `GET /bills/upcoming`, `POST /bills`, `PATCH/DELETE /bills/{id}`, and `PUT /bills/{id}/occurrences/{YYYY-MM-DD}`. Server-side session and CSRF protection; every query scopes by `user_id`. `Cache-Control: no-store`.
- **Additive app schema version 8** creates `app_bills` and `app_bill_occurrences`, scoped by user and bill ID. Historical paid/skipped decisions reside in a separate table; changing a settled schedule's recurrence/currency requires archival and a new schedule. Full account deletion cascades through both tables; password-confirmed export includes both.
- Amount fields use integer ×100 minor units and decimal text, never SQL floating-point sums. UI refuses manual signs. No legacy demo ledger calls.
- M1 and Phase 0 functionality remain unchanged. Phase 0's hosted verification checklist in `PHASE0-PENDING.md` stays **OPEN** (now includes migration 8).

## Run locally

From the existing `phase1-milestone-1` checkout after M1 is fully applied, with the new patch saved to your computer:

```bash
# First preserve M1 on its own branch. If M1 is not committed yet,
# review and commit/push its changes BEFORE creating the M2 branch.
git status --short
# If M1 is already committed, create a branch at your current M1 HEAD:
git switch -c phase1/m2-bills-due-dates

git apply --check ~/Downloads/ahead-v5-phase1-m2-bills.patch
git apply ~/Downloads/ahead-v5-phase1-m2-bills.patch

./scripts/start-local.sh
```

Startup runs version 8 automatically against your current configured local DB. **Back up your local database before applying a new migration**; never test production data. For hosted PostgreSQL use a disposable staging database and a rollback plan.

Open `http://127.0.0.1:3000/login`, sign in as a test user, then navigate to **Bills**. Test a new one-time bill, monthly month-end bill, paid/undo/skip, a selected outgoing transaction link, and the Home preview. Refresh and confirm persistence. Confirm Activity summaries and manual account balances **do not change** when you mark a bill paid.

## Test commands

```bash
cd frontend
npm ci
npm run test:routes
npm run test:money
npm run lint && npm run build
cd ../backend
python -m pytest -q tests
cd ..
# With local services running and Chromium/Playwright installed:
python scripts/browser-smoke.py --base http://127.0.0.1:3000
# With AHEAD_TEST_PG_URL set to a disposable PostgreSQL test database:
python scripts/smoke-postgres.py
```

Run `git diff --check`, review the diff for secrets and destructive edits, then stage **only** intended Milestone 2 files. Do not commit any uncommitted M1 files accidentally into M2: the M1 baseline must be committed independently first. Do not merge until the above frontend/browser and staging checks pass, followed by user approval. Never label local `127.0.0.1` as publicly deployed.

## Validation in this development environment

- **150 backend tests passed**, including **11 new Milestone 2 tests** covering recurrence, month-end/leap year, CSRF, isolation, exact amounts, due/status transitions, link duplication/deletion, privacy export/deletion, local date and version-8 migration rehearsal.
- **13 frontend Node tests passed** (5 route authorization + 8 money entry/presentation).
- Frontend `npm ci`, Next.js lint/build, live browser and PostgreSQL staging **not confirmed here**: dependency installation stalled in this container. Run and verify these on the user's Mac before review/merge.

## Known limitations / operational checks

- Bill due dates are **user-entered**. No bank/provider invoice confirmation is implied. A manual “paid” decision isn't evidence of a cleared payment; even an optional linked bank entry may be removed by provider reconciliation. Deleting a linked transaction leaves the confirmation intact but flags the link as missing.
- Upcoming dashboard preview covers the last 60 days and next 30 days, and first 100 active bill schedules. It discloses truncation rather than silently treating the subset as all bills. The full Bills page supports a bounded historical date window and pages through schedules.
- This milestone does not perform external transfers or recurring automatic debit. Invoice reminders and payment initiation will require explicit user consent and separate approval.
- Existing limitations (Phase 0 hosted Plaid webhooks, PostgreSQL backup/recovery, deployed TLS/email/monitoring, independent assessment, performance) remain listed in `PHASE0-PENDING.md`. Passing new local tests does not sign off production.


## Spinwheel local end-to-end mock (optional)

To test the whole Spinwheel flow **without a mobile phone, live SMS, provider charges,
or contacting Spinwheel**, set the following in `backend/.env`:

```dotenv
AHEAD_ENV=development
SPINWHEEL_ENV=sandbox
SPINWHEEL_MOCK_MODE=true
```

`SPINWHEEL_API_KEY` can stay configured; while mock mode is active, **no Spinwheel
HTTP requests are made**, and the key is never used by the mock. Restart the
backend after editing `.env`. The mock is **disabled by default**, and it fails
closed if `AHEAD_ENV=production` or `SPINWHEEL_ENV=production`.

1. Sign in and open **Bills → Confirmed bills**.
2. Under **Spinwheel**, accept the *local simulation* acknowledgement, then
   select **Start mock verification**. No phone number or date of birth is needed.
3. You can reload the page and select **Continue verification**. Enter mock OTP
   **`000000`** and select **Verify code**. Any other code fails.
4. Choose **Load mock debt profile** and accept the confirmation dialog.
5. Observe **Ahead Mock Credit Card** ($45.67 minimum), **Ahead Mock Auto Loan**
   ($210.25 minimum), and an incomplete mock loan separately under *Bills needing
   more details*. The dates are synthetic and relative to the test day.
6. Use **Refresh cached profile**; no duplicates should appear. Confirm the
   **Predicted** tab does not include these records.
7. Select **Disconnect & delete profile** to remove the local mock link and
   all its stored observations. There is nothing to revoke at Spinwheel.

This uses Ahead's ordinary authenticated, CSRF-protected billing endpoints and
user-isolated store, not a fake frontend-only rendering. It never records bank
transactions, marks bills paid, queries a credit bureau, or moves money.
Mock records are labeled as synthetic; never treat them as actual amounts due.

Verification commands:

```bash
cd backend && python -m pytest -q tests
cd ../frontend && npm run test:routes && npm run test:money && npm run test:sources
npm run lint && npm run build
# With both services started and SPINWHEEL_MOCK_MODE=true:
cd .. && python scripts/browser-smoke.py
```

The CI integration job enables `SPINWHEEL_MOCK_MODE=true` for its disposable
browser-test account. The ordinary (non-mock) Spinwheel sandbox integration
remains subject to separate live-provider acceptance testing. Revert the mock
flag to `false` after testing and delete mock connections first; records from
one mode cannot be operated on in the other mode.

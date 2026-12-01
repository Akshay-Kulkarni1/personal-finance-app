# Ahead v5 Phase 1 / Milestone 1 — Activity navigation correction

## Impact and root cause

In the first Milestone 1 delivery, both the Home page's **Track manually** button and the new **Activity** tab linked to `/activity`, but `frontend/lib/auth.tsx` omitted `/activity` from `PERSONAL_PATHS`. The client `AuthGate` therefore redirected authenticated users in regular (non-demo) mode to `/`. This made the new feature inaccessible despite passing backend tests.

**Do not consider the first M1 delivery production-verified.** This is a corrective patch, not evidence of full frontend or production readiness.

## Apply safely (choose ONE path)

**If you already applied the original `ahead-v5-phase1-m1.patch`:**

```bash
# From the same checkout containing the original M1 changes.
git status --short
git apply --check /path/to/ahead-v5-phase1-m1-navigation-fix.patch
git apply /path/to/ahead-v5-phase1-m1-navigation-fix.patch
```

**If you have a clean checkout of the matching uploaded `main` baseline and have NOT applied the first M1 patch:**

```bash
git status --short
git apply --check /path/to/ahead-v5-phase1-m1-corrected.patch
git apply /path/to/ahead-v5-phase1-m1-corrected.patch
```

If `git apply --check` fails, **stop** and review the changed files: do not force a patch onto a changed checkout, discard local edits, or replace `.env`/database files. No database migration or bank credential change is necessary for this corrective patch (the earlier M1 migration is unchanged).

## Validate

```bash
cd frontend
npm run test:routes      # Node 22; no dependency installation required
npm ci                   # only if local npm dependencies are not installed
npm run lint
npm run build
```

Restart the development servers if they were already running (for example `./scripts/start-local.sh` from the project root). Sign in with an ordinary, non-demo test user and test the real journey: click **Track manually** on Home, verify URL remains `/activity`, reload and verify it stays there, return Home and click the **Activity** nav tab. Create a manual account and category, record a test expense, inspect/edit it and check summaries. For automated end-to-end acceptance run `python scripts/browser-smoke.py` with local Next.js and FastAPI started and Chromium Playwright available.

## Verification boundary

The corrected source passes the new navigation policy tests and the backend test suite in the implementation environment; TypeScript syntax parsing also succeeds. The real Next.js build and Chromium journey are **not yet executed** in this environment (frontend package installation was unavailable). The CI browser journey is strengthened to test the previously broken links before M1 can be considered verified. Phase 0's separate hosted verification checklist in `PHASE0-PENDING.md` remains open.

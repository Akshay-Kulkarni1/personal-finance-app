#!/usr/bin/env python3
"""Milestone 6: real Chromium end-to-end registration + privacy flow.

Requires a running Next.js frontend with a live FastAPI rewrite and the
Playwright Python client + Chromium installed. Test accounts are removed at the
end; no Plaid credentials or bank connection is required.

Local optional setup (in a disposable development environment):
    python -m pip install playwright
    python -m playwright install chromium
    python scripts/browser-smoke.py --base http://127.0.0.1:3000

CI runs this test after its Next.js/FastAPI HTTP smoke test.
"""
import argparse
import re
import sys
import uuid
from urllib.parse import urlsplit


def run(base):
    parsed = urlsplit(base)
    if parsed.hostname not in ("localhost", "127.0.0.1", "::1") or parsed.scheme != "http":
        raise ValueError("Browser smoke test is restricted to the local development server")
    try:
        from playwright.sync_api import sync_playwright, expect
    except ImportError as exc:
        raise RuntimeError("Install Playwright: python -m pip install playwright; python -m playwright install chromium") from exc
    email = f"ahead-m6-browser-{uuid.uuid4().hex[:12]}@example.test"
    password = "Ahead-Local-Browser-Test-Password-1234"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(base_url=base, accept_downloads=True)
        page = context.new_page()
        page.set_default_timeout(20000)
        try:
            page.goto("/login", wait_until="domcontentloaded")
            expect(page.get_by_role("heading", name="Welcome to Ahead")).to_be_visible()
            page.get_by_role("button", name="New to Ahead? Create an account").click()
            page.get_by_label("Email", exact=True).fill(email)
            page.get_by_label("Password (12+ characters)").fill(password)
            page.get_by_role("button", name="Create account").click()
            expect(page.get_by_role("heading", name="Your financial home")).to_be_visible()
            expect(page.get_by_text(f"Signed in as {email}")).to_be_visible()
            expect(page.get_by_role("heading", name="Connect your first bank account")).to_be_visible()
            print("PASS: registration from real Chromium, authenticated personal home, no seeded bank data")

            # Phase 1: reproduce the exact Home -> Track manually -> Activity journey.
            # This previously failed for non-demo users because AuthGate did not
            # allow /activity and silently sent them back to /.
            page.get_by_role("link", name="Track manually").click()
            expect(page).to_have_url(re.compile(r"/activity/?$"))
            expect(page.get_by_role("heading", name="Income & expenses")).to_be_visible()
            expect(page.get_by_text("No transactions match your filters.", exact=False)).to_be_visible()
            # A full reload checks the initial auth/bootstrap path as well.
            page.reload(wait_until="domcontentloaded")
            expect(page.get_by_role("heading", name="Income & expenses")).to_be_visible()
            expect(page).to_have_url(re.compile(r"/activity/?$"))
            # And exercise the actual Activity nav item, not just a direct URL.
            nav = page.get_by_role("navigation", name="Main")
            nav.get_by_role("link", name="Home").click()
            expect(page.get_by_role("heading", name="Your financial home")).to_be_visible()
            nav.get_by_role("link", name="Activity").click()
            expect(page.get_by_role("heading", name="Income & expenses")).to_be_visible()
            expect(page).to_have_url(re.compile(r"/activity/?$"))
            print("PASS: real authenticated navigation to Activity via both links and reload")
            tracking = page.get_by_role("region", name="Manual financial tracking")
            tracking.get_by_label("Account name").fill("Browser test wallet")
            tracking.get_by_label("Opening amount").fill("100.00")
            tracking.get_by_role("button", name="Add account").click()
            expect(page.get_by_text("Manual account created.", exact=True)).to_be_visible()
            tracking.get_by_label("Category name").fill("Browser groceries")
            tracking.get_by_role("button", name="Add category").click()
            expect(page.get_by_text("Category created.", exact=True)).to_be_visible()
            tracking.get_by_role("combobox", name="Manual account", exact=True).select_option(label="Browser test wallet (USD)")
            # Minus indicator is read-only and changes when activity changes.
            assert tracking.locator("input[aria-label='Amount (no sign)']").count() == 1
            expect(tracking.locator("input[aria-label='Amount (no sign)']").locator("xpath=preceding-sibling::span")).to_have_text("−")
            tracking.get_by_label("Amount (no sign)").fill("34.25")
            tracking.get_by_label("Description").fill("Browser test purchase")
            tracking.get_by_role("combobox", name="Transaction category", exact=True).select_option(label="Browser groceries")
            tracking.get_by_role("button", name="Record transaction").click()
            expect(page.get_by_text("Transaction recorded.", exact=True)).to_be_visible()
            summary = page.get_by_role("region", name="Financial summaries")
            expect(summary.get_by_text("USD 34.25").first).to_be_visible()
            rows = page.get_by_role("region", name="Unified transaction feed")
            expect(rows.get_by_text("Browser test purchase")).to_be_visible()
            outgoing = rows.get_by_text("−USD 34.25", exact=True)
            expect(outgoing).to_have_class(re.compile(r"\btext-act\b"))
            rows.get_by_role("button", name="Edit").click()
            rows.get_by_label("Amount (no sign)").fill("32.15")
            rows.get_by_role("button", name="Save edits").click()
            expect(summary.get_by_text("USD 32.15").first).to_be_visible()
            print("PASS: browser-created manual account, category, unsigned-entry UX, exact summary and edit")

            # The home dashboard must reflect manual accounts, including the
            # opening balance, without claiming their values are Plaid-verified.
            nav.get_by_role("link", name="Home").click()
            expect(page.get_by_role("heading", name="Manually tracked accounts")).to_be_visible()
            expect(page.get_by_text("USD 67.85", exact=True)).to_be_visible()  # 100 - 32.15
            expect(page.get_by_text("Manually tracked", exact=False).last).to_be_visible()
            recent_outflow = page.get_by_text("−USD 32.15", exact=True)
            expect(recent_outflow).to_have_class(re.compile(r"\btext-act\b"))
            nav.get_by_role("link", name="Activity").click()
            tracking = page.get_by_role("region", name="Manual financial tracking")
            tracking.get_by_role("button", name="Edit opening balance").click()
            tracking.get_by_label("Opening amount").first.fill("200.00")
            tracking.get_by_role("button", name="Save opening balance").click()
            expect(page.get_by_text("Opening balance updated.", exact=True)).to_be_visible()
            nav.get_by_role("link", name="Home").click()
            expect(page.get_by_text("USD 167.85", exact=True)).to_be_visible()
            print("PASS: manual account balance on Home and editable opening balance")
            nav.get_by_role("link", name="Activity").click()
            tracking = page.get_by_role("region", name="Manual financial tracking")
            # The entry form remounts on navigation, so its account selection resets.
            tracking.get_by_role("combobox", name="Manual account", exact=True).select_option(label="Browser test wallet (USD)")
            tracking.get_by_label("Activity").last.select_option("income")
            prefix = tracking.locator("input[aria-label='Amount (no sign)']").locator("xpath=preceding-sibling::span")
            expect(prefix).to_have_text("+")
            tracking.get_by_label("Amount (no sign)").fill("10.00")
            tracking.get_by_label("Description").fill("Browser income")
            tracking.get_by_role("button", name="Record transaction").click()
            expect(page.get_by_text("Transaction recorded.", exact=True)).to_be_visible()
            incoming = page.get_by_role("region", name="Unified transaction feed").get_by_text("+USD 10.00", exact=True)
            expect(incoming).to_have_class(re.compile(r"\btext-good\b"))

            # Phase 1 / M2: navigate to user-owned Bills, add an obligation,
            # confirm paid without creating an extra financial transaction,
            # and ensure Home presents the unpaid due item before confirmation.
            nav.get_by_role("link", name="Bills").click()
            expect(page).to_have_url(re.compile(r"/bills/?$"))
            expect(page.get_by_role("heading", name="Bills & due dates")).to_be_visible()
            # Distinct views, never one mixed total of actual + predicted.
            expect(page.get_by_role("tab", name="Confirmed bills")).to_have_attribute("aria-selected", "true")
            expect(page.get_by_role("region", name="Confirmed bills")).to_be_visible()
            expect(page.get_by_role("region", name="Predicted bills")).to_have_count(0)
            page.get_by_role("tab", name="Predicted charges").click()
            expect(page.get_by_role("region", name="Predicted bills")).to_be_visible()
            expect(page.get_by_role("region", name="Confirmed bills")).to_have_count(0)
            page.get_by_role("tab", name="Manual bills").click()
            expect(page.get_by_role("region", name="Confirmed bills")).to_have_count(0)
            expect(page.get_by_role("region", name="Predicted bills")).to_have_count(0)
            form = page.get_by_role("region", name="Create manual bill")
            form.get_by_label("Payee").fill("Browser test internet")
            form.get_by_label("Expected amount (no sign)").fill("42.75")
            form.get_by_label("Repeat").select_option("once")
            form.get_by_role("button", name="Add bill").click()
            expect(page.get_by_text("Bill added.", exact=True)).to_be_visible()
            due = page.get_by_role("region", name="Bill due dates")
            expect(due.get_by_text("Browser test internet", exact=True)).to_be_visible()
            nav.get_by_role("link", name="Home").click()
            expect(page.get_by_role("heading", name="Bills coming due")).to_be_visible()
            expect(page.locator('[aria-label="Upcoming bills"]').get_by_text("Browser test internet")).to_be_visible()
            nav.get_by_role("link", name="Bills").click()
            # Wait for Next.js client navigation before reloading. Without this,
            # a fast reload can refresh Home instead of the destination page.
            expect(page).to_have_url(re.compile(r"/bills/?$"))
            expect(page.get_by_role("heading", name="Bills & due dates")).to_be_visible()
            page.reload(wait_until="domcontentloaded")
            expect(page.get_by_role("heading", name="Bills & due dates")).to_be_visible()
            page.get_by_role("tab", name="Manual bills").click()
            due = page.get_by_role("region", name="Bill due dates")
            due.get_by_role("button", name="Mark paid").click()
            due.get_by_label("Amount paid").fill("42.75")
            due.get_by_role("button", name="Confirm paid").click()
            expect(page.get_by_text("Marked as paid (no money was moved).", exact=True)).to_be_visible()
            expect(due.get_by_text("Paid", exact=True)).to_be_visible()
            nav.get_by_role("link", name="Activity").click()
            # Marking a bill paid must not create a second spending entry.
            expect(page.get_by_role("region", name="Unified transaction feed").get_by_text("Browser test internet")).to_have_count(0)
            print("PASS: bills navigation, recurring UI, Home preview, paid status, no duplicate spending")

            # Spinwheel-only mock E2E runs in CI with SPINWHEEL_MOCK_MODE=true.
            # No SMS, external provider requests or real credit profile is used.
            nav.get_by_role("link", name="Bills").click()
            page.get_by_role("tab", name="Confirmed bills").click()
            provider = page.get_by_role("region", name="Spinwheel connection")
            mock_mode = context.request.get(base + "/api/ahead/bills/sources").json().get("spinwheel_mock", False)
            if mock_mode:
                expect(provider.get_by_text("Spinwheel local mock enabled", exact=False)).to_be_visible()
                expect(provider.get_by_label("Mobile number (E.164)")).to_have_count(0)
                provider.get_by_role("checkbox").check()
                provider.get_by_role("button", name="Start mock verification").click()
                expect(provider.get_by_text("Mock verification ready", exact=False)).to_be_visible()
                page.reload(wait_until="domcontentloaded")
                provider = page.get_by_role("region", name="Spinwheel connection")
                provider.get_by_role("button", name="Continue verification").click()
                provider.get_by_label("6-digit verification code").fill("123456")
                provider.get_by_role("button", name="Verify code").click()
                expect(page.get_by_text("Incorrect mock code", exact=False)).to_be_visible()
                provider.get_by_label("6-digit verification code").fill("000000")
                provider.get_by_role("button", name="Verify code").click()
                expect(page.get_by_text("Spinwheel verified.", exact=False)).to_be_visible()
                page.once("dialog", lambda dialog: dialog.accept())
                provider.get_by_role("button", name="Load mock debt profile").click()
                expect(page.get_by_text("Synthetic debt profile loaded.", exact=True)).to_be_visible()
                confirmed = page.get_by_role("region", name="Confirmed bills")
                expect(confirmed.get_by_text("Ahead Mock Credit Card", exact=True)).to_be_visible()
                expect(confirmed.get_by_text("Ahead Mock Auto Loan", exact=True)).to_be_visible()
                expect(confirmed.get_by_text("−USD 45.67", exact=True)).to_be_visible()
                expect(confirmed.get_by_text("−USD 210.25", exact=True)).to_be_visible()
                assert confirmed.get_by_text("Ahead Mock Credit Card", exact=True).count() == 1
                provider.get_by_role("button", name="Refresh cached profile").click()
                expect(page.get_by_text("Spinwheel cached debt details refreshed.", exact=True)).to_be_visible()
                assert confirmed.get_by_text("Ahead Mock Credit Card", exact=True).count() == 1
                page.get_by_role("tab", name="Predicted charges").click()
                expect(page.get_by_role("region", name="Confirmed bills")).to_have_count(0)
                expect(page.get_by_role("region", name="Predicted bills").get_by_text("Ahead Mock Credit Card")).to_have_count(0)
                page.get_by_role("tab", name="Confirmed bills").click()
                page.once("dialog", lambda dialog: dialog.accept())
                provider.get_by_role("button", name="Disconnect & delete profile").click()
                expect(page.get_by_text("Spinwheel connection deleted.", exact=True)).to_be_visible()
                expect(page.get_by_role("region", name="Confirmed bills").get_by_text("Ahead Mock Credit Card")).to_have_count(0)
                print("PASS: Spinwheel local mock consent, wrong/correct OTP, synthetic debts, caching and deletion")
            else:
                print("NOTE: Spinwheel mock browser journey skipped (SPINWHEEL_MOCK_MODE is off)")

            page.goto("/accounts", wait_until="domcontentloaded")
            expect(page.get_by_role("heading", name="Connected banks")).to_be_visible()
            expect(page.get_by_text("No banks connected yet.")).to_be_visible()
            print("PASS: bank connection screen renders without Plaid credentials")

            page.goto("/settings/security", wait_until="domcontentloaded")
            expect(page.get_by_role("heading", name="Security settings")).to_be_visible()
            expect(page.get_by_role("heading", name="Active sessions")).to_be_visible()
            print("PASS: authenticated security settings")

            page.goto("/settings/privacy", wait_until="domcontentloaded")
            expect(page.get_by_role("heading", name="Your data & privacy")).to_be_visible()
            page.get_by_label("Current password").fill(password)
            with page.expect_download() as info:
                page.get_by_role("button", name="Export my data").click()
            download = info.value
            assert download.suggested_filename.endswith(".json"), "Expected JSON personal export"
            expect(page.get_by_text("Your data export has been prepared.", exact=False)).to_be_visible()
            print("PASS: privacy export produces browser download")

            page.get_by_label("Type DELETE to confirm").fill("DELETE")
            page.get_by_role("button", name="Permanently delete active account data").click()
            expect(page.get_by_role("heading", name="Welcome to Ahead")).to_be_visible()
            page.get_by_label("Email", exact=True).fill(email)
            page.get_by_label("Password (12+ characters)").fill(password)
            page.get_by_role("button", name="Sign in", exact=True).click()
            expect(page.get_by_text("Invalid email or password", exact=True)).to_be_visible()
            print("PASS: deletion redirects to login and prevents signing in again")
        except Exception:
            # Don't emit private test account details or browser screenshots.
            raise
        finally:
            # Best-effort cleanup if a UI assertion fails after registration.
            # This only touches the browser-test user's own account.
            try:
                session = context.request.get(base + "/api/ahead/auth/me", timeout=4000)
                if session.ok:
                    csrf = session.json().get("csrf_token", "")
                    context.request.post(
                        base + "/api/ahead/auth/privacy/delete",
                        headers={"X-CSRF-Token": csrf},
                        data={"password": password}, timeout=4000,
                    )
            except Exception:
                print("NOTE: Browser test account cleanup was inconclusive; check local test accounts", file=sys.stderr)
            context.close()
            browser.close()


def main():
    parser = argparse.ArgumentParser(description="Test Ahead registration and deletion in Chromium")
    parser.add_argument("--base", default="http://127.0.0.1:3000")
    args = parser.parse_args()
    try:
        run(args.base.rstrip("/"))
    except Exception as exc:
        print(f"FAIL: browser smoke test ({type(exc).__name__}): {exc}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()

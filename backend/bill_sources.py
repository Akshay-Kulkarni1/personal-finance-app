"""Permissioned bill data adapters for Plaid, UtilityAPI and Spinwheel.

No payments, no raw credit reports, no provider secrets in responses/storage.
Bill schedules in bills.py remain manual, never inferred from these records.
Amounts and dates are only confirmed when the provider explicitly reports both.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import os
import re
import time
import uuid
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

import appdb
import bank
import spinwheel_mock
from auth import require
from money_tracking import amount_x100, as_text

router = APIRouter(prefix="/bills/sources", tags=["bill sources"])
UTILITY_BASE = "https://utilityapi.com/api/v2"
SPINWHEEL_SANDBOX = "https://sandbox-api.spinwheel.io/v1"
SPINWHEEL_PRODUCTION = "https://api.spinwheel.io/v1"


def _date(value):
    try:
        if not isinstance(value, str) or len(value) < 10:
            return None
        return date.fromisoformat(value[:10]).isoformat()
    except ValueError:
        return None


def _value(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        v = amount_x100(str(value))
        return v if v >= 0 else None
    except (ValueError, OverflowError):
        return None


def _label(value, default="Unknown biller"):
    if not isinstance(value, str):
        return default
    return value.strip()[:120] or default


def _currency(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Z]{3}", value) else "USD"


def _record(provider, key, kind, payee, amount, due, role, account=None, currency="USD", statement=None):
    """Only complete actual obligations can be marked confirmed.

    Missing fields remain review-only incomplete records; they must never be
    presented as confirmed dues. Predicted dates are NOT due dates.
    """
    amount_cents = _value(amount)
    due_date = _date(due)
    if kind == "confirmed" and (amount_cents is None or due_date is None):
        kind = "incomplete"
    return dict(provider=provider, external_key=str(key), kind=kind,
                payee=_label(payee), account_label=_label(account, "") if account else None,
                amount_x100=amount_cents, due_date=due_date, currency=_currency(currency),
                amount_role=role, statement_date=_date(statement))


def normalize_recurring(result, connection_id):
    """Plaid's positive outflow amounts are converted into positive *estimates*.
    Never consume recurring inflows as bill obligations.
    """
    records = []
    for item in result.get("outflow_streams") or []:
        sid = item.get("stream_id")
        if not sid:
            continue
        value = item.get("last_amount") or item.get("average_amount") or {}
        records.append(_record("plaid_recurring", f"{connection_id}:{sid}", "predicted",
            item.get("merchant_name") or item.get("description"),
            value.get("amount") if isinstance(value, dict) else None,
            item.get("predicted_next_date"), "estimated_charge", item.get("account_id"),
            (value.get("iso_currency_code") if isinstance(value, dict) else None) or "USD"))
    return records


def normalize_liabilities(result, connection_id):
    liabilities = result.get("liabilities") or {}
    accounts = {a.get("account_id"): a for a in result.get("accounts") or []}
    specs = {
        "credit": ("minimum_payment_amount", "minimum_due"),
        "student": ("minimum_payment_amount", "minimum_due"),
        "mortgage": ("next_monthly_payment", "scheduled_payment"),
        "loan": ("next_payment_amount", "scheduled_payment"),
        "line_of_credit": ("next_payment_amount", "scheduled_payment"),
    }
    records = []
    for kind, (field, role) in specs.items():
        for item in liabilities.get(kind) or []:
            aid = item.get("account_id")
            if not aid:
                continue
            account = accounts.get(aid) or {}
            amount = item.get(field)
            if kind == "line_of_credit" and amount is None:
                amount = item.get("minimum_payment_amount")
            records.append(_record("plaid_liabilities", f"{connection_id}:{kind}:{aid}", "confirmed",
                account.get("official_name") or account.get("name") or item.get("loan_name") or kind.replace("_", " ").title(),
                amount, item.get("next_payment_due_date"), role,
                account.get("name") or aid, account.get("balances", {}).get("iso_currency_code") or "USD",
                item.get("last_statement_issue_date")))
    return records


def normalize_utility(result, link_id):
    records = []
    for item in result.get("billing_summaries") or []:
        if not item.get("uid"):
            continue
        base = item.get("base") or {}
        if not isinstance(base, dict):
            base = {}
        records.append(_record("utilityapi", f"{link_id}:{item['uid']}", "confirmed",
            item.get("name") or "Utility statement", base.get("amount_due"),
            base.get("amount_due_date"), "amount_due", item.get("billing_account_uid"), "USD",
            base.get("statement_date")))
    return records


def normalize_utility_history(result, link_id):
    """Historical utility bills are charges for a period, NOT amounts due.

    The ordinary UtilityAPI /bills endpoint is available in DEMO even when
    Accounting Billing Summaries are unavailable. Never promote historical
    bill totals to confirmed payment obligations.
    """
    rows = []
    for item in result.get("bills") or []:
        if not isinstance(item, dict) or not item.get("uid"):
            continue
        base = item.get("base") or {}
        if not isinstance(base, dict):
            base = {}
        rows.append(_record(
            "utilityapi", f"{link_id}:history:{item['uid']}", "history",
            item.get("utility") or "Utility bill", base.get("bill_total_cost"),
            None, "historical_bill_total", item.get("meter_uid"), "USD",
            base.get("bill_end_date") or base.get("bill_start_date")))
    return rows


def normalize_spinwheel(result, link_id):
    """Only documented payment fields, never a balance or payoff quote.

    Spinwheel's cached response may contain multiple bureau/profile variants;
    normalize only explicitly named account-level fields. Other records remain
    incomplete and do not enter confirmed dues.
    """
    data = result.get("data") or result
    rows = []
    if not isinstance(data, dict):
        return rows
    kinds = {
        "creditCards": "creditCardId", "autoLoans": "autoLoanId",
        "homeLoans": "homeLoanId", "studentLoans": "studentLoanId",
        "personalLoans": "personalLoanId",
        "miscellaneousLiabilities": "miscellaneousLiabilityId",
    }
    for collection, provider_id_field in kinds.items():
        for item in data.get(collection) or []:
            if not isinstance(item, dict):
                continue
            profile = item.get("cardProfile") or item.get("liabilityProfile") or {}
            statement = item.get("statementSummary") or {}
            creditor = item.get("creditor") or {}
            if not all(isinstance(v, dict) for v in (profile, statement, creditor)):
                continue
            key = (item.get(provider_id_field) or item.get("liabilityId")
                   or item.get("id"))
            if not key:
                continue
            def pick(*values):
                return next((v for v in values if v is not None), None)
            amount = pick(statement.get("minimumPaymentAmount"), profile.get("minimumPaymentAmount"),
                          item.get("minimumPaymentAmount"))
            due = pick(statement.get("dueDate"), profile.get("dueDate"), item.get("dueDate"))
            name = pick(item.get("displayName"), creditor.get("originalName"),
                        creditor.get("name"), creditor.get("displayName"),
                        collection.replace("Liabilities", "").replace("Loans", " Loan"))
            rows.append(_record("spinwheel", f"{link_id}:{collection}:{key}", "confirmed", name,
                amount, due, "minimum_due", collection, "USD",
                pick(statement.get("statementDate"),
                     (statement.get("statementDateWithFormat") or {}).get("value"),
                     item.get("reportedDate"))))
    return rows


def _upsert_link(c, uid, provider, external_id, state, environment, consent_at=None):
    """Server-generated references only; can't claim ownership of outside IDs."""
    row = appdb.execute(c, "SELECT id FROM app_bill_source_links WHERE user_id=? AND provider=? AND external_id=?",
                        (uid, provider, external_id)).fetchone()
    if row:
        appdb.execute(c, "UPDATE app_bill_source_links SET state=?,environment=?,consent_at=COALESCE(?,consent_at) WHERE id=? AND user_id=?",
                      (state, environment, consent_at, row["id"], uid))
        return row["id"]
    link_id = str(uuid.uuid4())
    appdb.execute(c, """INSERT INTO app_bill_source_links
        (id,user_id,provider,external_id,state,environment,consent_at,created_at)
        VALUES (?,?,?,?,?,?,?,?)""",
        (link_id, uid, provider, external_id, state, environment, consent_at, int(time.time())))
    return link_id


def _save(c, uid, link, provider, records):
    """Atomically replace a source's current observations; preserve hidden flags.
    Old snapshots are deactivated, not turned into paid/settled transactions.
    """
    keys = set()
    now = int(time.time())
    for item in records:
        if item["provider"] != provider or not item["external_key"] or item["external_key"] in keys:
            continue
        keys.add(item["external_key"])
        appdb.execute(c, """INSERT INTO app_bill_source_records
            (id,user_id,source_link_id,provider,external_key,kind,payee,account_label,due_date,
             amount_x100,currency,amount_role,statement_date,observed_at,active,user_hidden)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,0)
            ON CONFLICT(user_id,provider,external_key) DO UPDATE SET
            kind=excluded.kind,payee=excluded.payee,account_label=excluded.account_label,
            due_date=excluded.due_date,amount_x100=excluded.amount_x100,
            currency=excluded.currency,amount_role=excluded.amount_role,
            statement_date=excluded.statement_date,observed_at=excluded.observed_at,
            active=1""",
            (str(uuid.uuid4()), uid, link, provider, item["external_key"], item["kind"],
             item["payee"], item["account_label"], item["due_date"], item["amount_x100"],
             item["currency"], item["amount_role"], item["statement_date"], now))
    # Avoid SQL param-count issues and preserve 'user_hidden' on repeat sync.
    stored = appdb.execute(c, "SELECT id,external_key FROM app_bill_source_records WHERE user_id=? AND source_link_id=?",
                           (uid, link)).fetchall()
    for row in stored:
        if row["external_key"] not in keys:
            appdb.execute(c, "UPDATE app_bill_source_records SET active=0 WHERE id=? AND user_id=?", (row["id"], uid))
    appdb.execute(c, "UPDATE app_bill_source_links SET state='connected',last_success_at=?,last_error=NULL WHERE id=? AND user_id=?",
                  (now, link, uid))
    return len(keys)


def _failure(uid, link, reason="Sync unavailable. Please reconnect or retry."):
    # Do not expose raw upstream errors or credentials to users or logs.
    with appdb.connect() as c:
        appdb.execute(c, "UPDATE app_bill_source_links SET last_error=? WHERE id=? AND user_id=?",
                      (reason, link, uid))


def _utility(method, path, json_body=None, params=None):
    secret = os.getenv("UTILITYAPI_TOKEN")
    if not secret:
        raise HTTPException(503, "UtilityAPI is not configured")
    # Fixed host and fixed paths; URLs are never passed in from clients.
    try:
        with httpx.Client(timeout=20, follow_redirects=False) as client:
            result = client.request(method, UTILITY_BASE + path,
                headers={"Authorization": f"Bearer {secret}"}, json=json_body, params=params)
        if result.status_code == 202:
            raise HTTPException(503, "UtilityAPI is preparing the data; retry later")
        if result.status_code == 429:
            raise HTTPException(429, "UtilityAPI rate limit reached; retry later")
        result.raise_for_status()
        return result.json() if result.content else {}
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, "UtilityAPI request unavailable") from exc


def _spinwheel_mock_requested():
    return os.getenv("SPINWHEEL_MOCK_MODE", "false").lower() == "true"


def _spinwheel_mock_enabled():
    return (_spinwheel_mock_requested()
            and os.getenv("AHEAD_ENV", "development").lower() in ("development", "test")
            and os.getenv("SPINWHEEL_ENV", "sandbox").lower() == "sandbox")


def _spinwheel_link_mode(link):
    # A mode change must never route a real connection to the simulator or
    # send a mock identifier to Spinwheel's actual API.
    if (link["environment"] == "mock") != _spinwheel_mock_enabled():
        raise HTTPException(409, "This Spinwheel connection belongs to a different mode. Switch modes to manage it")


def _spinwheel(method, path, data=None, params=None):
    if _spinwheel_mock_requested():
        if not _spinwheel_mock_enabled():
            raise HTTPException(503, "Spinwheel mock requires Ahead development mode and SPINWHEEL_ENV=sandbox")
        return spinwheel_mock.respond(method, path, data, params)
    if "/users/mock-" in path or str((params or {}).get("userId", "")).startswith("mock-"):
        raise HTTPException(409, "Enable Spinwheel mock mode to manage this test connection")
    secret = os.getenv("SPINWHEEL_API_KEY")
    if not secret:
        raise HTTPException(503, "Spinwheel is not configured")
    env = os.getenv("SPINWHEEL_ENV", "sandbox").lower()
    if env not in ("sandbox", "production"):
        raise HTTPException(503, "Invalid Spinwheel environment")
    base = SPINWHEEL_SANDBOX if env == "sandbox" else SPINWHEEL_PRODUCTION
    try:
        with httpx.Client(timeout=20, follow_redirects=False) as client:
            res = client.request(method, base + path,
                headers={"Authorization": f"Bearer {secret}"}, json=data, params=params)
        if res.status_code == 429:
            raise HTTPException(429, "Spinwheel SMS request limit reached. Retry later; repeated attempts may lock verification temporarily.")
        if res.status_code == 401:
            raise HTTPException(502, "Spinwheel authentication failed. Check your sandbox API key and environment configuration.")
        if res.status_code == 403:
            raise HTTPException(502, "Spinwheel rejected access to this API. Confirm SMS Connect is enabled for your sandbox key.")
        if res.status_code == 400:
            # Provider errors sometimes contain identity information. Do not
            # forward upstream payloads, phone numbers or birth dates to clients.
            raise HTTPException(400, "Spinwheel rejected the SMS request. Check the US mobile number and sandbox test date of birth.")
        res.raise_for_status()
        return res.json() if res.content else {}
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, "Spinwheel request unavailable") from exc


class BankSource(BaseModel):
    connection_id: str = Field(min_length=1, max_length=120)


@router.get("")
def source_overview(who=Depends(require)):
    with appdb.connect() as c:
        links = appdb.execute(c, """SELECT id,provider,state,environment,consent_at,created_at,
            last_success_at,last_error FROM app_bill_source_links WHERE user_id=? ORDER BY created_at DESC""",
            (who["id"],)).fetchall()
        bank_connections = appdb.execute(c, """SELECT id,institution_name FROM app_bank_connections
            WHERE user_id=? AND status='connected' ORDER BY institution_name""", (who["id"],)).fetchall()
    return {"connections": [dict(r) for r in links], "bank_connections": [dict(r) for r in bank_connections],
            "configured": {"plaid": bank.configured(),
                           "utilityapi": bool(os.getenv("UTILITYAPI_TOKEN")),
                           "spinwheel": bool(os.getenv("SPINWHEEL_API_KEY")) or _spinwheel_mock_enabled()},
            "spinwheel_mock": _spinwheel_mock_enabled(),
            "payments_enabled": False}


@router.get("/feed")
def feed(who=Depends(require)):
    """Three independent namespaces: actual provider, predictions, manual.

    No cross-kind total or implicit reconciliation. Unknown values are null,
    and sandbox observations are clearly identified as non-live.
    """
    # Never apply a shared LIMIT across different kinds of financial data:
    # a lengthy utility history must not crowd actual obligations off the feed.
    # Each category has its own bounded query and a visible truncation flag.
    limit = 300
    categories = ("confirmed", "predicted", "incomplete", "history")
    rows = []
    truncated = {}
    with appdb.connect() as c:
        for kind in categories:
            order = ("r.statement_date DESC, r.id DESC" if kind == "history" else
                     "CASE WHEN r.due_date IS NULL THEN 1 ELSE 0 END, "
                     "r.due_date ASC, r.payee ASC, r.id ASC")
            # `order` is chosen from fixed code literals, never a request value.
            result = appdb.execute(c, f"""SELECT r.id,r.provider,r.kind,r.payee,r.account_label,r.due_date,
                r.amount_x100,r.currency,r.amount_role,r.statement_date,r.observed_at,r.active,
                l.environment,l.last_success_at,l.last_error
                FROM app_bill_source_records r JOIN app_bill_source_links l
                  ON l.id=r.source_link_id AND l.user_id=r.user_id
                WHERE r.user_id=? AND r.kind=? AND r.active=1 AND r.user_hidden=0
                ORDER BY {order} LIMIT ?""",
                (who["id"], kind, limit + 1)).fetchall()
            truncated[kind] = len(result) > limit
            rows.extend(result[:limit])
        manual = appdb.execute(c, """SELECT id,payee,amount_x100,currency,first_due_date,frequency,status
            FROM app_bills WHERE user_id=? AND status='active'
            ORDER BY first_due_date,id LIMIT ?""", (who["id"], limit + 1)).fetchall()
    truncated["manual"] = len(manual) > limit
    manual = manual[:limit]
    out = {"confirmed": [], "predicted": [], "incomplete": [], "history": [],
           "manual": [], "truncated": truncated, "payments_enabled": False}
    for r in rows:
        item = dict(r)
        item["amount"] = as_text(item.pop("amount_x100")) if r["amount_x100"] is not None else None
        environment = item.pop("environment")
        item["sandbox"] = environment != "production"
        item["mock"] = environment == "mock"
        item.pop("active")
        out[r["kind"]].append(item)
    out["manual"] = [{"id": r["id"], "payee": r["payee"], "amount": as_text(r["amount_x100"]),
                      "currency": r["currency"], "due_date": r["first_due_date"],
                      "frequency": r["frequency"], "source": "user_entered"} for r in manual]
    return out


@router.post("/plaid/consent-link-token")
def plaid_consent_link_token(body: BankSource, who=Depends(require)):
    """Additional product consent via existing Item; never silently upgrade."""
    with appdb.connect() as c:
        _, token = bank._get_owned_connection(c, who["id"], body.connection_id)
    result = bank._call("/link/token/create", {
        "client_name": "Ahead", "language": "en", "country_codes": ["US"],
        "user": {"client_user_id": who["id"]}, "access_token": token,
        "additional_consented_products": ["liabilities"],
    })
    return {"link_token": result["link_token"]}


@router.post("/plaid/recurring/sync")
def sync_plaid_recurring(body: BankSource, who=Depends(require)):
    uid = who["id"]
    with appdb.connect() as c:
        _, token = bank._get_owned_connection(c, uid, body.connection_id)
        link = _upsert_link(c, uid, "plaid_recurring", body.connection_id, "connected",
                            os.getenv("PLAID_ENV", "sandbox"))
    try:
        response = bank._call("/transactions/recurring/get", {"access_token": token})
        records = normalize_recurring(response, body.connection_id)
    except Exception:
        _failure(uid, link, "Recurring stream unavailable; check Plaid add-on access")
        raise HTTPException(502, "Recurring stream unavailable; check Plaid add-on access") from None
    with appdb.connect() as c:
        count = _save(c, uid, link, "plaid_recurring", records)
    return {"synced": count, "kind": "predicted", "sandbox": os.getenv("PLAID_ENV", "sandbox") != "production"}


@router.post("/plaid/liabilities/sync")
def sync_plaid_liabilities(body: BankSource, who=Depends(require)):
    uid = who["id"]
    with appdb.connect() as c:
        _, token = bank._get_owned_connection(c, uid, body.connection_id)
    # Let Plaid enforce product entitlements on the original Item; never
    # interpret 'a connected bank' as permission to pull debt details.
    try:
        response = bank._call("/liabilities/get", {"access_token": token})
    except Exception:
        raise HTTPException(403, "Liabilities unavailable. Grant access in Plaid Link and enable the product") from None
    records = normalize_liabilities(response, body.connection_id)
    with appdb.connect() as c:
        link = _upsert_link(c, uid, "plaid_liabilities", body.connection_id, "connected",
                            os.getenv("PLAID_ENV", "sandbox"), int(time.time()))
        count = _save(c, uid, link, "plaid_liabilities", records)
    return {"synced": count, "kind": "confirmed", "sandbox": os.getenv("PLAID_ENV", "sandbox") != "production"}


@router.post("/utilityapi/authorization-form", status_code=201)
def utility_authorization_form(who=Depends(require)):
    """One provider-hosted form per user, not a user-supplied authorization UID."""
    data = _utility("POST", "/forms", {})
    form_id, url = str(data.get("uid") or ""), data.get("url")
    parsed = urlparse(url or "")
    if not form_id or not re.fullmatch(r"[a-zA-Z0-9_-]{1,120}", form_id):
        raise HTTPException(502, "UtilityAPI did not issue a valid form")
    if parsed.scheme != "https" or parsed.hostname != "utilityapi.com" or not parsed.path.startswith(("/authorize/", "/portal/")):
        raise HTTPException(502, "UtilityAPI did not return a trusted authorization URL")
    with appdb.connect() as c:
        link = _upsert_link(c, who["id"], "utilityapi", form_id, "awaiting_authorization", "provider")
    return {"connection_id": link, "authorization_url": url}


class SourceLink(BaseModel):
    connection_id: str


def _owned(c, uid, link_id, provider):
    row = appdb.execute(c, "SELECT * FROM app_bill_source_links WHERE id=? AND user_id=? AND provider=?",
                        (link_id, uid, provider)).fetchone()
    if not row:
        raise HTTPException(404, "Connection not found")
    return row


@router.post("/utilityapi/sync")
def sync_utility(body: SourceLink, who=Depends(require)):
    uid = who["id"]
    with appdb.connect() as c:
        link = _owned(c, uid, body.connection_id, "utilityapi")
    auths = _utility("GET", "/authorizations", params={"forms": link["external_id"], "limit": 100})
    approved = [r for r in (auths.get("authorizations") or [])
                if r.get("form_uid") == link["external_id"] and
                   not (r.get("is_revoked") or r.get("is_declined") or r.get("is_expired"))]
    if not approved:
        raise HTTPException(409, "Utility authorization is still pending or unavailable")
    records = []
    for a in approved:
        uid_ref = str(a.get("uid") or "")
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,120}", uid_ref):
            continue
        # Query only authorizations tied to this user's Ahead-created form.
        # Both endpoints are read-only: do not activate meters or monitoring.
        # DEMO is not in UtilityAPI's documented Accounting API rollout.
        # Do not block bill-history imports by requesting unsupported summaries.
        if a.get("utility") != "DEMO":
            summaries = _utility("GET", "/accounting/billing-summaries",
                                 params={"authorizations": uid_ref})
            records.extend(normalize_utility(summaries, link["id"]))
        bills = _utility("GET", "/bills", params={
            "authorizations": uid_ref, "limit": 100, "order": "latest_first"})
        records.extend(normalize_utility_history(bills, link["id"]))
    sandbox = any(a.get("is_test") for a in approved)
    with appdb.connect() as c:
        count = _save(c, uid, link["id"], "utilityapi", records)
        appdb.execute(c, "UPDATE app_bill_source_links SET environment=? WHERE user_id=? AND id=?",
                      ("sandbox" if sandbox else "production", uid, link["id"]))
    return {"synced": count, "confirmed": sum(r["kind"] == "confirmed" for r in records),
            "incomplete": sum(r["kind"] == "incomplete" for r in records),
            "history": sum(r["kind"] == "history" for r in records),
            "sandbox": sandbox}


class SpinwheelConnect(BaseModel):
    phone_number: str = Field(pattern=r"^\+[1-9][0-9]{7,14}$")
    date_of_birth: date
    consent: bool


@router.post("/spinwheel/connect", status_code=201)
def spinwheel_connect(body: SpinwheelConnect, who=Depends(require)):
    if not body.consent:
        raise HTTPException(422, "Explicit Spinwheel credit-profile consent is required")
    uid = who["id"]
    with appdb.connect() as c:
        existing = appdb.execute(c, """SELECT id,created_at,state FROM app_bill_source_links
            WHERE user_id=? AND provider='spinwheel' AND environment=? ORDER BY created_at DESC LIMIT 1""",
            (uid, "mock" if _spinwheel_mock_enabled() else os.getenv("SPINWHEEL_ENV", "sandbox"))).fetchone()
    if existing and existing["state"] == "awaiting_verification" and time.time() - existing["created_at"] < 60:
        raise HTTPException(429, "Wait before requesting another verification code")
    ext = str(uuid.uuid4())
    now = int(time.time())
    # No birth date or phone persisted, logged, or sent to frontend.
    result = _spinwheel("POST", "/users/connect/sms", {
        "phoneNumber": body.phone_number, "dateOfBirth": body.date_of_birth.isoformat(),
        "extUserId": ext,
        # Spinwheel's Connect SMS contract includes the accepted agreement
        # version/language and the form of user consent, not just its timestamp.
        "audit": {"consentTimestamp": datetime.fromtimestamp(now, timezone.utc).isoformat(),
                  "tosVersion": "v1.1", "tosLanguage": "en", "consentType": "WRITTEN"},
    })
    provider_id = result.get("userId") or (result.get("data") or {}).get("userId")
    if not isinstance(provider_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,120}", provider_id):
        raise HTTPException(502, "Spinwheel returned an invalid connection identifier")
    with appdb.connect() as c:
        link = _upsert_link(c, uid, "spinwheel", provider_id, "awaiting_verification",
                            "mock" if _spinwheel_mock_enabled() else os.getenv("SPINWHEEL_ENV", "sandbox"), now)
    return {"connection_id": link, "verification_required": True}


class SpinwheelCode(BaseModel):
    connection_id: str
    code: str = Field(pattern=r"^[0-9]{6}$")


@router.post("/spinwheel/verify")
def spinwheel_verify(body: SpinwheelCode, who=Depends(require)):
    with appdb.connect() as c:
        link = _owned(c, who["id"], body.connection_id, "spinwheel")
        _spinwheel_link_mode(link)
        if link["state"] != "awaiting_verification" or int(time.time()) - link["created_at"] > 300:
            raise HTTPException(409, "Verification expired or already completed")
    _spinwheel("POST", f"/users/{link['external_id']}/connect/sms/verify", {"code": body.code})
    with appdb.connect() as c:
        appdb.execute(c, "UPDATE app_bill_source_links SET state='connected' WHERE id=? AND user_id=?",
                      (link["id"], who["id"]))
    return {"connected": True}


@router.post("/spinwheel/profile")
def spinwheel_profile(body: SourceLink, who=Depends(require)):
    """Explicit, rate-limited bureau pull. Never persists/returns raw credit data."""
    uid = who["id"]
    now = int(time.time())
    with appdb.connect() as c:
        link = _owned(c, uid, body.connection_id, "spinwheel")
        _spinwheel_link_mode(link)
        if link["state"] != "connected" or not link["consent_at"]:
            raise HTTPException(409, "Explicit Spinwheel consent and verification are required")
        if link["profile_requested_at"] and now - link["profile_requested_at"] < 86400:
            raise HTTPException(429, "A Spinwheel credit profile can be requested only once per 24 hours")
        # Reserve the slot before the upstream request to prevent repeat pulls.
        appdb.execute(c, "UPDATE app_bill_source_links SET profile_requested_at=? WHERE id=? AND user_id=?",
                      (now, body.connection_id, uid))
    try:
        response = _spinwheel("POST", f"/users/{link['external_id']}/debtProfile", {
            "creditReport": {"type": "1_BUREAU.FULL"},
            "creditScore": {"model": "VANTAGE_SCORE_3_0"},
        })
    except Exception:
        # Conservatively keep the reservation; upstream might have processed
        # the charge even if network response failed. Retry after 24 hours.
        _failure(uid, link["id"], "Debt profile request status unknown; retry tomorrow")
        raise HTTPException(502, "Debt profile could not be retrieved; retry after 24 hours") from None
    records = normalize_spinwheel(response, link["id"])
    with appdb.connect() as c:
        count = _save(c, uid, link["id"], "spinwheel", records)
    return {"synced": count, "kind": "confirmed", "sandbox": link["environment"] != "production"}


@router.post("/spinwheel/sync")
def spinwheel_sync(body: SourceLink, who=Depends(require)):
    uid = who["id"]
    with appdb.connect() as c:
        link = _owned(c, uid, body.connection_id, "spinwheel")
        _spinwheel_link_mode(link)
        if link["state"] != "connected":
            raise HTTPException(409, "Complete Spinwheel verification first")
    # Read cached profile; do not initiate an unbounded series of credit pulls.
    result = _spinwheel("GET", "/users", params={"userId": link["external_id"]})
    records = normalize_spinwheel(result, link["id"])
    with appdb.connect() as c:
        count = _save(c, uid, link["id"], "spinwheel", records)
    return {"synced": count, "kind": "confirmed", "sandbox": link["environment"] != "production"}


class BillSourceVisibility(BaseModel):
    hidden: bool


@router.patch("/records/{record_id}")
def set_record_visibility(record_id: str, body: BillSourceVisibility, who=Depends(require)):
    with appdb.connect() as c:
        row = appdb.execute(c, "SELECT id FROM app_bill_source_records WHERE user_id=? AND id=?",
                            (who["id"], record_id)).fetchone()
        if row is None:
            raise HTTPException(404, "Bill record not found")
        appdb.execute(c, "UPDATE app_bill_source_records SET user_hidden=? WHERE user_id=? AND id=?",
                      (1 if body.hidden else 0, who["id"], record_id))
    return {"updated": True}


@router.delete("/{connection_id}")
def remove_source(connection_id: str, who=Depends(require)):
    """Revokes *external* access before removing any local authorization record.

    Plaid Items are managed by the Banks page; unlinking their bill records
    does not claim to revoke banking access.
    """
    uid = who["id"]
    with appdb.connect() as c:
        link = appdb.execute(c, "SELECT * FROM app_bill_source_links WHERE user_id=? AND id=?",
                            (uid, connection_id)).fetchone()
    if not link:
        raise HTTPException(404, "Connection not found")
    if link["provider"] == "utilityapi":
        auths = _utility("GET", "/authorizations", params={"forms": link["external_id"], "limit": 100})
        approved = [a for a in auths.get("authorizations") or [] if a.get("form_uid") == link["external_id"]]
        for a in approved:
            external_id = str(a.get("uid", ""))
            if re.fullmatch(r"[a-zA-Z0-9_-]{1,120}", external_id) and not a.get("is_revoked"):
                _utility("POST", f"/authorizations/{external_id}/revoke")
    elif link["provider"] == "spinwheel":
        _spinwheel_link_mode(link)
        _spinwheel("DELETE", f"/users/{link['external_id']}")
    with appdb.connect() as c:
        appdb.execute(c, "DELETE FROM app_bill_source_records WHERE user_id=? AND source_link_id=?",
                      (uid, connection_id))
        appdb.execute(c, "DELETE FROM app_bill_source_links WHERE user_id=? AND id=?",
                      (uid, connection_id))
    return {"deleted": True, "provider_revoked":
            link["provider"] in ("utilityapi", "spinwheel") and link["environment"] != "mock"}

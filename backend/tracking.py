from __future__ import annotations
"""Phase 1 / Milestone 1: user-scoped income and expense tracking.

Never reads the legacy shared demo ledger. Bank rows are provider-owned, with
separate user overrides; manual rows have idempotent writes and owned accounts.
Financial summaries use integer fixed-point arithmetic and exclude pending rows.
"""
from datetime import date as CalendarDate
import re
import time
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

import appdb
from auth import require
from money_tracking import amount_x100, as_text

router = APIRouter(prefix="/tracking", tags=["personal transactions"])
Kind = Literal["income", "spending", "transfer", "card_payment", "loan_payment", "refund", "unclassified"]
CURRENCY = re.compile(r"^[A-Z]{3}$")


class NewAccount(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    opening_balance: str = Field(default="0.00", min_length=1, max_length=32)


class OpeningBalanceEdit(BaseModel):
    opening_balance: str = Field(min_length=1, max_length=32)


class CategoryName(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class NewTransaction(BaseModel):
    request_id: uuid.UUID
    account_id: str = Field(min_length=1, max_length=100)
    date: CalendarDate
    amount: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=160)
    merchant: str | None = Field(default=None, max_length=160)
    category_id: str | None = None
    activity_type: Kind


class ManualEdit(BaseModel):
    date: CalendarDate | None = None
    amount: str | None = Field(default=None, max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=160)
    merchant: str | None = Field(default=None, max_length=160)
    category_id: str | None = None
    activity_type: Kind | None = None


class BankEdit(BaseModel):
    category_id: str | None = None
    activity_type: Kind | None = None


class NewTransfer(BaseModel):
    request_id: uuid.UUID
    from_account_id: str
    to_account_id: str
    date: CalendarDate
    amount: str = Field(min_length=1, max_length=32)
    name: str = Field(default="Internal transfer", min_length=1, max_length=160)


def _label(value, maximum):
    value = value.strip()
    if not value or len(value) > maximum:
        raise HTTPException(422, "A non-empty name is required")
    return value


def _money(value, *, positive=False):
    if not isinstance(value, str) or not re.fullmatch(r"[+-]?\d+(?:\.\d{1,2})?", value):
        raise HTTPException(422, "Enter an exact amount such as -12.50 or 200.00")
    try:
        units = amount_x100(value, positive=positive)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if units == 0:
        raise HTTPException(422, "Amount must not be zero")
    return units


def _opening_balance(value):
    # Unlike a transaction, an opening balance may be zero or overdrawn.
    if not isinstance(value, str) or not re.fullmatch(r"[+-]?\d+(?:\.\d{1,2})?", value):
        raise HTTPException(422, "Enter an exact opening balance, such as 250.00 or -25.00")
    try:
        return amount_x100(value)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _check_kind(kind, amount):
    if kind == "spending" and amount >= 0:
        raise HTTPException(422, "Spending must be an outgoing (negative) amount")
    if kind in ("income", "refund") and amount <= 0:
        raise HTTPException(422, "Income and refunds must be incoming (positive) amounts")


def _category_owned(c, user_id, category_id):
    if category_id is None:
        return
    row = appdb.execute(c, "SELECT id FROM app_transaction_categories WHERE user_id=? AND id=?",
                        (user_id, category_id)).fetchone()
    if not row:
        raise HTTPException(422, "Category is not available")


def _account_owned(c, uid, account_id):
    account = appdb.execute(c, "SELECT * FROM app_manual_accounts WHERE user_id=? AND id=?",
                            (uid, account_id)).fetchone()
    if not account:
        raise HTTPException(404, "Manual account not found")
    return account


@router.get("/accounts")
def accounts(who=Depends(require)):
    with appdb.connect() as c:
        bank = appdb.execute(c, """SELECT id,name,currency,type,subtype,mask FROM app_bank_accounts
            WHERE user_id=? ORDER BY name,id""", (who["id"],)).fetchall()
        manual = appdb.execute(c, """SELECT a.id,a.name,a.currency,a.opening_balance_x100,
                COALESCE(SUM(t.amount_x100),0) AS activity_x100
            FROM app_manual_accounts a
            LEFT JOIN app_manual_transactions t ON t.user_id=a.user_id AND t.account_id=a.id
            WHERE a.user_id=?
            GROUP BY a.id,a.name,a.currency,a.opening_balance_x100
            ORDER BY a.name,a.id""", (who["id"],)).fetchall()
    return {"accounts": [dict(r) | {"key": "bank:"+r["id"], "source": "bank"} for r in bank] +
                        [{"id": r["id"], "key": "manual:"+r["id"], "source": "manual",
                          "name": r["name"], "currency": r["currency"],
                          "opening_balance": as_text(r["opening_balance_x100"]),
                          "balance": as_text(r["opening_balance_x100"] + r["activity_x100"]),
                          "balance_basis": "opening_plus_entries"} for r in manual]}


@router.post("/accounts", status_code=201)
def create_account(body: NewAccount, who=Depends(require)):
    uid, account_id = who["id"], str(uuid.uuid4())
    opening = _opening_balance(body.opening_balance)
    with appdb.connect() as c:
        appdb.execute(c, """INSERT INTO app_manual_accounts
            (id,user_id,name,currency,opening_balance_x100,created_at) VALUES (?,?,?,?,?,?)""",
            (account_id, uid, _label(body.name, 80), body.currency, opening, int(time.time())))
    return {"id": account_id, "key": "manual:"+account_id, "name": body.name.strip(),
            "currency": body.currency, "source": "manual", "opening_balance": as_text(opening),
            "balance": as_text(opening), "balance_basis": "opening_plus_entries"}


@router.patch("/accounts/{account_id}")
def update_opening_balance(account_id: str, body: OpeningBalanceEdit, who=Depends(require)):
    amount = _opening_balance(body.opening_balance)
    with appdb.connect() as c:
        _account_owned(c,who["id"],account_id)
        appdb.execute(c, """UPDATE app_manual_accounts SET opening_balance_x100=?
            WHERE id=? AND user_id=?""", (amount,account_id,who["id"]))
    return {"updated": True, "opening_balance": as_text(amount)}


@router.delete("/accounts/{account_id}")
def delete_account(account_id: str, who=Depends(require)):
    """Require a zero-entry manual account. No implicit data loss or half-transfer."""
    with appdb.connect() as c:
        _account_owned(c, who["id"], account_id)
        occupied = appdb.execute(c, """SELECT id FROM app_manual_transactions
            WHERE user_id=? AND account_id=? LIMIT 1""", (who["id"],account_id)).fetchone()
        if occupied:
            raise HTTPException(409, "Delete or move manual transactions before removing this account")
        appdb.execute(c, "DELETE FROM app_manual_accounts WHERE user_id=? AND id=?",
                      (who["id"],account_id))
    return {"deleted": True}


@router.get("/categories")
def categories(who=Depends(require)):
    with appdb.connect() as c:
        custom = appdb.execute(c, """SELECT id,name FROM app_transaction_categories
            WHERE user_id=? ORDER BY name_key,id""", (who["id"],)).fetchall()
        provider = appdb.execute(c, """SELECT DISTINCT t.category FROM app_bank_transactions t
            LEFT JOIN app_transaction_overrides o
              ON o.user_id=t.user_id AND o.bank_transaction_id=t.id
            WHERE t.user_id=? AND t.category IS NOT NULL
              AND (o.category_set IS NULL OR o.category_set=0)
            ORDER BY t.category""", (who["id"],)).fetchall()
    return {"categories": [{"key": "custom:"+r["id"], "id": r["id"], "name": r["name"],
                            "source": "custom"} for r in custom] +
                           [{"key": "provider:"+r["category"], "id": None,
                             "name": r["category"].replace("_", " ").title(), "source": "provider"}
                            for r in provider]}


@router.post("/categories", status_code=201)
def add_category(body: CategoryName, who=Depends(require)):
    name, category_id = _label(body.name, 60), str(uuid.uuid4())
    with appdb.connect() as c:
        try:
            appdb.execute(c, """INSERT INTO app_transaction_categories
                (id,user_id,name,name_key,created_at) VALUES (?,?,?,?,?)""",
                (category_id,who["id"],name,name.casefold(),int(time.time())))
        except (appdb.sqlite3.IntegrityError, _pg_unique_error()):
            raise HTTPException(409, "Category already exists")
    return {"id": category_id, "key": "custom:"+category_id, "name": name, "source": "custom"}


def _pg_unique_error():
    # psycopg is an optional deployment dependency, not required for SQLite.
    try:
        from psycopg.errors import UniqueViolation
        return UniqueViolation
    except ImportError:
        return type("NoPostgresUniqueError", (Exception,), {})


@router.patch("/categories/{category_id}")
def rename_category(category_id: str, body: CategoryName, who=Depends(require)):
    name = _label(body.name, 60)
    with appdb.connect() as c:
        try:
            updated = appdb.execute(c, """UPDATE app_transaction_categories SET name=?,name_key=?
                WHERE id=? AND user_id=?""", (name,name.casefold(),category_id,who["id"]))
        except (appdb.sqlite3.IntegrityError, _pg_unique_error()):
            raise HTTPException(409, "Category already exists")
        if updated.rowcount == 0:
            raise HTTPException(404, "Category not found")
    return {"id": category_id, "name": name}


@router.delete("/categories/{category_id}")
def remove_category(category_id: str, who=Depends(require)):
    with appdb.connect() as c:
        result = appdb.execute(c, "DELETE FROM app_transaction_categories WHERE id=? AND user_id=?",
                               (category_id,who["id"]))
        if result.rowcount == 0:
            raise HTTPException(404, "Category not found")
    return {"deleted": True}


@router.post("/transactions", status_code=201)
def create_transaction(body: NewTransaction, who=Depends(require)):
    uid = who["id"]
    amount = _money(body.amount)
    _check_kind(body.activity_type, amount)
    name = _label(body.name, 160)
    rid = str(body.request_id)
    with appdb.connect() as c:
        account = _account_owned(c,uid,body.account_id)
        _category_owned(c,uid,body.category_id)
        existing = appdb.execute(c, "SELECT * FROM app_manual_transactions WHERE user_id=? AND request_id=?",
                                 (uid,rid)).fetchone()
        if existing:
            match = (existing["account_id"] == body.account_id and existing["date"] == body.date.isoformat()
                     and existing["amount_x100"] == amount and existing["name"] == name
                     and existing["merchant"] == body.merchant and existing["category_id"] == body.category_id
                     and existing["activity_type"] == body.activity_type and existing["transfer_group_id"] is None)
            if not match:
                raise HTTPException(409, "Request ID already used for another transaction")
            return {"id": existing["id"], "created": False}
        transaction_id = str(uuid.uuid4())
        inserted = appdb.execute(c, """INSERT INTO app_manual_transactions
            (id,user_id,request_id,account_id,date,amount_x100,currency,name,merchant,
             category_id,activity_type,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
             ON CONFLICT(user_id,request_id) DO NOTHING""",
            (transaction_id,uid,rid,body.account_id,body.date.isoformat(),amount,account["currency"],
             name,body.merchant,body.category_id,body.activity_type,int(time.time())))
        if inserted.rowcount == 0:
            # Another request may have committed this key while ours waited.
            existing = appdb.execute(c, "SELECT * FROM app_manual_transactions WHERE user_id=? AND request_id=?",
                                     (uid,rid)).fetchone()
            if existing and (existing["account_id"],existing["date"],existing["amount_x100"],
                             existing["name"],existing["merchant"],existing["category_id"],
                             existing["activity_type"],existing["transfer_group_id"]) == (
                             body.account_id,body.date.isoformat(),amount,name,body.merchant,
                             body.category_id,body.activity_type,None):
                return {"id": existing["id"], "created": False}
            raise HTTPException(409, "Request ID already used for another transaction")
    return {"id": transaction_id, "created": True}


@router.patch("/transactions/manual/{transaction_id}")
def edit_manual(transaction_id: str, body: ManualEdit, who=Depends(require)):
    fields = body.model_dump(exclude_unset=True)
    if not fields:
        raise HTTPException(422, "No changes supplied")
    with appdb.connect() as c:
        row = appdb.execute(c, "SELECT * FROM app_manual_transactions WHERE id=? AND user_id=?",
                            (transaction_id,who["id"])).fetchone()
        if not row:
            raise HTTPException(404, "Transaction not found")
        if row["transfer_group_id"]:
            raise HTTPException(409, "Paired transfers must be deleted together")
        _category_owned(c,who["id"],fields.get("category_id"))
        changes = {}
        for field in fields:
            value = fields[field]
            if field == "date":
                value = value.isoformat() if value else None
            if field == "amount":
                changes["amount_x100"] = _money(value)
            elif field == "name":
                changes[field] = _label(value,160)
            elif field in ("date","activity_type") and value is None:
                raise HTTPException(422, f"{field} cannot be empty")
            else:
                changes[field] = value
        _check_kind(changes.get("activity_type",row["activity_type"]),
                    changes.get("amount_x100",row["amount_x100"]))
        assigns = ",".join(f"{k}=?" for k in changes)
        appdb.execute(c, f"UPDATE app_manual_transactions SET {assigns} WHERE id=? AND user_id=?",
                      (*changes.values(),transaction_id,who["id"]))
    return {"updated": True}


@router.delete("/transactions/manual/{transaction_id}")
def delete_manual(transaction_id: str, who=Depends(require)):
    with appdb.connect() as c:
        row = appdb.execute(c, "SELECT transfer_group_id FROM app_manual_transactions WHERE id=? AND user_id=?",
                            (transaction_id,who["id"])).fetchone()
        if not row:
            raise HTTPException(404, "Transaction not found")
        if row["transfer_group_id"]:
            raise HTTPException(409, "Paired transfers must be deleted together")
        appdb.execute(c, "DELETE FROM app_manual_transactions WHERE id=? AND user_id=?",
                      (transaction_id,who["id"]))
    return {"deleted": True}


@router.post("/transfers", status_code=201)
def create_transfer(body: NewTransfer, who=Depends(require)):
    uid = who["id"]
    amount = _money(body.amount, positive=True)
    if body.from_account_id == body.to_account_id:
        raise HTTPException(422, "Choose two different manual accounts")
    rid = str(body.request_id)
    transfer_name = _label(body.name, 160)
    with appdb.connect() as c:
        a = _account_owned(c, uid, body.from_account_id)
        b = _account_owned(c, uid, body.to_account_id)
        if a["currency"] != b["currency"]:
            raise HTTPException(422, "Transfers require matching account currencies")
        found = appdb.execute(c, """SELECT * FROM app_manual_transactions
            WHERE user_id=? AND request_id=?""", (uid,rid+":out")).fetchone()
        if found:
            if (found["account_id"],found["amount_x100"],found["date"],found["name"]) != (
                body.from_account_id,-amount,body.date.isoformat(),transfer_name):
                raise HTTPException(409, "Request ID already used for another transfer")
            other = appdb.execute(c, """SELECT account_id,amount_x100 FROM app_manual_transactions
                WHERE user_id=? AND request_id=?""", (uid,rid+":in")).fetchone()
            if not other or other["account_id"] != body.to_account_id or other["amount_x100"] != amount:
                raise HTTPException(409, "Request ID already used for another transfer")
            return {"transfer_id": found["transfer_group_id"], "created": False}
        group_id = str(uuid.uuid4())
        for direction, account_id, value in (("out",body.from_account_id,-amount),("in",body.to_account_id,amount)):
            inserted = appdb.execute(c, """INSERT INTO app_manual_transactions
                (id,user_id,request_id,account_id,date,amount_x100,currency,name,
                 activity_type,transfer_group_id,created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(user_id,request_id) DO NOTHING""",
                (str(uuid.uuid4()),uid,rid+":"+direction,account_id,body.date.isoformat(),value,
                 a["currency"],transfer_name,"transfer",group_id,int(time.time())))
            if inserted.rowcount != 1:
                # Roll back the pair if two requests compete for the same key.
                raise HTTPException(409, "Transfer request was recorded concurrently; retry")
    return {"transfer_id": group_id, "created": True}


@router.delete("/transfers/{transfer_id}")
def delete_transfer(transfer_id: str, who=Depends(require)):
    with appdb.connect() as c:
        count = appdb.execute(c, "DELETE FROM app_manual_transactions WHERE user_id=? AND transfer_group_id=?",
                              (who["id"],transfer_id)).rowcount
        if count != 2:
            # A malformed pair is not safe to partially delete; rollback.
            raise HTTPException(404, "Transfer not found")
    return {"deleted": True}


@router.patch("/transactions/bank/{transaction_id}")
def override_bank(transaction_id: str, body: BankEdit, who=Depends(require)):
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(422, "No changes supplied")
    with appdb.connect() as c:
        target = appdb.execute(c, "SELECT id FROM app_bank_transactions WHERE user_id=? AND id=?",
                               (who["id"], transaction_id)).fetchone()
        if not target:
            raise HTTPException(404, "Transaction not found")
        _category_owned(c,who["id"],changes.get("category_id"))
        appdb.execute(c, """INSERT INTO app_transaction_overrides
            (user_id,bank_transaction_id) VALUES (?,?)
            ON CONFLICT(user_id,bank_transaction_id) DO NOTHING""", (who["id"],transaction_id))
        if "activity_type" in changes:
            appdb.execute(c, """UPDATE app_transaction_overrides SET activity_type=?
                WHERE user_id=? AND bank_transaction_id=?""",
                (changes["activity_type"],who["id"],transaction_id))
        if "category_id" in changes:
            appdb.execute(c, """UPDATE app_transaction_overrides SET category_id=?,category_set=1
                WHERE user_id=? AND bank_transaction_id=?""",
                (changes["category_id"],who["id"],transaction_id))
    return {"updated": True}


@router.delete("/transactions/bank/{transaction_id}/override")
def reset_bank_override(transaction_id: str, who=Depends(require)):
    with appdb.connect() as c:
        target = appdb.execute(c, "SELECT id FROM app_bank_transactions WHERE user_id=? AND id=?",
                               (who["id"],transaction_id)).fetchone()
        if not target:
            raise HTTPException(404, "Transaction not found")
        appdb.execute(c, "DELETE FROM app_transaction_overrides WHERE user_id=? AND bank_transaction_id=?",
                      (who["id"],transaction_id))
    return {"reset": True}


# Each union branch is explicitly bound to the authenticated user; overrides
# can only join the same user's bank transaction. No demo fallback exists.
FEED = """SELECT 'bank' AS source,t.id,t.account_id,'bank:'||t.account_id AS account_key,
    a.name AS account_name,t.date,t.amount_x100,COALESCE(t.currency,a.currency,'XXX') AS currency,t.name,t.merchant,
    CASE WHEN o.category_set=1 THEN o.category_id ELSE NULL END AS category_id,
    CASE WHEN o.category_set=1 THEN cat.name ELSE t.category END AS category_name,
    CASE WHEN o.category_set=1 THEN
      CASE WHEN o.category_id IS NULL THEN 'uncategorized' ELSE 'custom:'||o.category_id END
    ELSE CASE WHEN t.category IS NULL THEN 'uncategorized' ELSE 'provider:'||t.category END END AS category_key,
    COALESCE(o.activity_type,t.activity_type,'unclassified') AS activity_type,
    t.pending,t.category AS provider_category,t.category_detail,t.pending_transaction_id,
    NULL AS transfer_group_id
    FROM app_bank_transactions t
    JOIN app_bank_accounts a ON a.user_id=t.user_id AND a.id=t.account_id
    LEFT JOIN app_transaction_overrides o ON o.user_id=t.user_id AND o.bank_transaction_id=t.id
    LEFT JOIN app_transaction_categories cat ON cat.id=o.category_id AND cat.user_id=t.user_id
    WHERE t.user_id=?
UNION ALL
SELECT 'manual' AS source,m.id,m.account_id,'manual:'||m.account_id AS account_key,
    a.name AS account_name,m.date,m.amount_x100,m.currency,m.name,m.merchant,
    m.category_id,cat.name AS category_name,
    CASE WHEN m.category_id IS NULL THEN 'uncategorized' ELSE 'custom:'||m.category_id END AS category_key,
    m.activity_type,0 AS pending,NULL AS provider_category,NULL AS category_detail,
    NULL AS pending_transaction_id,m.transfer_group_id
    FROM app_manual_transactions m
    JOIN app_manual_accounts a ON a.user_id=m.user_id AND a.id=m.account_id
    LEFT JOIN app_transaction_categories cat ON cat.id=m.category_id AND cat.user_id=m.user_id
    WHERE m.user_id=?"""


def _filters(start_date, end_date, account, category, activity, currency):
    clauses, params = [], []
    if start_date:
        clauses.append("date>=?")
        params.append(start_date.isoformat())
    if end_date:
        clauses.append("date<=?")
        params.append(end_date.isoformat())
    if account:
        clauses.append("account_key=?")
        params.append(account)
    if category:
        clauses.append("category_key=?")
        params.append(category)
    if activity:
        clauses.append("activity_type=?")
        params.append(activity)
    if currency:
        clauses.append("currency=?")
        params.append(currency)
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), params


@router.get("/transactions")
def transactions(start_date: CalendarDate | None = None, end_date: CalendarDate | None = None,
                 account: str | None = Query(default=None, max_length=120),
                 category: str | None = Query(default=None, max_length=150),
                 activity: Kind | None = None,
                 currency: str | None = Query(default=None, pattern=r"^[A-Z]{3}$"),
                 limit: int = Query(default=30, ge=1, le=100),
                 offset: int = Query(default=0, ge=0, le=1_000_000),
                 who=Depends(require)):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(422, "Start date must not be after end date")
    where, args = _filters(start_date,end_date,account,category,activity,currency)
    base = f"SELECT * FROM ({FEED}) AS unified{where}"
    params = (who["id"],who["id"],*args)
    with appdb.connect() as c:
        page = appdb.execute(c, base + " ORDER BY date DESC,id DESC,source DESC LIMIT ? OFFSET ?",
                             (*params,limit+1,offset)).fetchall()
        # Int sums are exact in SQLite and PostgreSQL; never SUM floating amounts.
        sums = appdb.execute(c, f"""SELECT currency, COUNT(*) AS transactions,
            COALESCE(SUM(CASE WHEN pending=0 AND activity_type='income' AND amount_x100>0 THEN amount_x100 ELSE 0 END),0) AS income,
            COALESCE(SUM(CASE WHEN pending=0 AND activity_type='spending' AND amount_x100<0 THEN -amount_x100 ELSE 0 END),0) AS spending,
            COALESCE(SUM(CASE WHEN pending=0 AND activity_type='refund' AND amount_x100>0 THEN amount_x100 ELSE 0 END),0) AS refunds,
            COALESCE(SUM(CASE WHEN pending=0 AND activity_type='unclassified' AND amount_x100>0 THEN amount_x100 ELSE 0 END),0) AS unclassified_inflows,
            COALESCE(SUM(CASE WHEN pending=1 THEN 1 ELSE 0 END),0) AS pending_count
            FROM ({FEED}) AS unified{where} GROUP BY currency ORDER BY currency""", params).fetchall()
    return {
        "transactions": [dict(r) | {"amount": as_text(r["amount_x100"])} for r in page[:limit]],
        "next_offset": offset+limit if len(page)>limit else None,
        "limit": limit, "offset": offset,
        "summaries": [{"currency":r["currency"], "transactions":r["transactions"],
                       "income":as_text(r["income"]), "spending":as_text(r["spending"]),
                       "refunds":as_text(r["refunds"]), "net_spending":as_text(r["spending"]-r["refunds"]),
                       "unclassified_inflows":as_text(r["unclassified_inflows"]),
                       "pending_count":r["pending_count"]} for r in sums],
        "summary_scope": "posted_only",
    }

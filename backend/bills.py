"""Phase 1 / Milestone 2: user-owned bill schedules and due-date confirmations.

This module NEVER executes a payment, edits the underlying ledger, or infers
that Plaid transactions paid a bill. Confirmations are user actions only.
Occurrences are generated from an anchored recurrence in a bounded date window;
their settlement state is stored separately, so no cron jobs or future rows are
needed and the month-end schedule does not drift.
"""
from __future__ import annotations

import calendar
from datetime import date, timedelta
import re
import time
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

import appdb
from auth import require
from money_tracking import amount_x100, as_text

router = APIRouter(prefix="/bills", tags=["personal bills"])
Frequency = Literal["once", "weekly", "monthly", "yearly"]
BillStatus = Literal["active", "archived"]
SettlementStatus = Literal["paid", "skipped", "unpaid"]


class BillCreate(BaseModel):
    payee: str = Field(min_length=1, max_length=120)
    amount: str = Field(min_length=1, max_length=32)
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    first_due_date: date
    frequency: Frequency = "monthly"
    notes: str = Field(default="", max_length=500)


class BillEdit(BaseModel):
    payee: str | None = Field(default=None, min_length=1, max_length=120)
    amount: str | None = Field(default=None, min_length=1, max_length=32)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    first_due_date: date | None = None
    frequency: Frequency | None = None
    notes: str | None = Field(default=None, max_length=500)
    status: BillStatus | None = None


class BillSettlement(BaseModel):
    status: SettlementStatus
    # A typed link to a *previously existing* posted outflow. No new transaction
    # is generated, and links are never auto-assigned by matching amounts/dates.
    transaction_key: str | None = Field(default=None, max_length=150)
    paid_amount: str | None = Field(default=None, max_length=32)


def money(value: str) -> int:
    if not isinstance(value, str) or not re.fullmatch(r"\d+(?:\.\d{1,2})?", value):
        raise HTTPException(422, "Enter a positive amount without a sign, e.g. 49.99")
    try:
        return amount_x100(value, positive=True)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def text(value: str, max_length: int) -> str:
    if not isinstance(value, str):
        raise HTTPException(422, "A non-empty payee is required")
    trimmed = value.strip()
    if not trimmed or len(trimmed) > max_length:
        raise HTTPException(422, "A non-empty payee is required")
    return trimmed


def _shift_month(anchor: date, months: int) -> date:
    y, m = divmod(anchor.year * 12 + anchor.month - 1 + months, 12)
    if y < 1 or y > 9999:
        raise HTTPException(422, "Bill recurrence is outside the supported date range")
    return date(y, m + 1, min(anchor.day, calendar.monthrange(y, m + 1)[1]))


def occurrences(anchor: date, frequency: Frequency, start: date, end: date):
    """Yield anchored dates in range, skipping directly to the first candidate."""
    if end < anchor or end < start:
        return
    if frequency == "once":
        if start <= anchor <= end:
            yield anchor
        return
    if frequency == "weekly":
        n = max(0, (start - anchor).days // 7)
        point = anchor + timedelta(weeks=n)
        while point < start:
            point += timedelta(days=7)
        while point <= end:
            yield point
            point += timedelta(days=7)
        return
    stride = 1 if frequency == "monthly" else 12
    months = max(0, (start.year - anchor.year) * 12 + start.month - anchor.month)
    n = months // stride
    point = _shift_month(anchor, n * stride)
    while point < start:
        n += 1
        point = _shift_month(anchor, n * stride)
    while point <= end:
        yield point
        n += 1
        point = _shift_month(anchor, n * stride)


def _bill(c, uid, bill_id):
    row = appdb.execute(c, "SELECT * FROM app_bills WHERE user_id=? AND id=?", (uid, bill_id)).fetchone()
    if not row:
        raise HTTPException(404, "Bill not found")
    return row


def _serialize_bill(row):
    return {"id": row["id"], "payee": row["payee"], "amount": as_text(row["amount_x100"]),
            "currency": row["currency"], "first_due_date": row["first_due_date"],
            "frequency": row["frequency"], "notes": row["notes"], "status": row["status"],
            "created_at": row["created_at"], "updated_at": row["updated_at"]}


def _window(start, end):
    today = date.today()
    start = start or (today - timedelta(days=60))
    end = end or (today + timedelta(days=90))
    if end < start or (end - start).days > 366:
        raise HTTPException(422, "Choose an ordered date window of 366 days or less")
    return start, end


def _visible(c, uid, start, end, include_archived, limit, offset, as_of):
    where = "user_id=?" + ("" if include_archived else " AND status='active'")
    rows = appdb.execute(c, f"""SELECT * FROM app_bills WHERE {where}
        ORDER BY LOWER(payee),id LIMIT ? OFFSET ?""", (uid, limit + 1, offset)).fetchall()
    truncated = len(rows) > limit
    rows = rows[:limit]
    bill_ids = {r["id"] for r in rows}
    # Fetch only the selected window, never entire payment history into RAM.
    settled = []
    if bill_ids:
        placeholders = ",".join("?" for _ in bill_ids)
        settled = appdb.execute(c, f"""SELECT o.*,
            CASE WHEN o.transaction_source='manual' THEN
                (SELECT COUNT(*) FROM app_manual_transactions t WHERE t.user_id=o.user_id AND t.id=o.transaction_id)
            WHEN o.transaction_source='bank' THEN
                (SELECT COUNT(*) FROM app_bank_transactions t WHERE t.user_id=o.user_id AND t.id=o.transaction_id)
            ELSE NULL END AS link_exists
        FROM app_bill_occurrences o
        WHERE o.user_id=? AND o.due_date>=? AND o.due_date<=? AND o.bill_id IN ({placeholders})""",
            (uid, start.isoformat(), end.isoformat(), *bill_ids)).fetchall()
    by_occurrence = {(r["bill_id"], r["due_date"]): r for r in settled if r["bill_id"] in bill_ids}
    events = []
    today = as_of
    for row in rows:
        anchor = date.fromisoformat(row["first_due_date"])
        for due in occurrences(anchor, row["frequency"], start, end):
            due_text = due.isoformat()
            record = by_occurrence.get((row["id"], due_text))
            # An archived bill keeps its recorded history, never creates
            # imaginary upcoming obligations in the archived view.
            if row["status"] == "archived" and record is None:
                continue
            state = record["status"] if record else ("overdue" if due < today else "due_today" if due == today else "upcoming")
            events.append({"bill_id": row["id"],
                           "payee": (record["payee_at_settlement"] if record and record["payee_at_settlement"] else row["payee"]),
                           "due_date": due_text,
                           "currency": row["currency"],
                           "amount": as_text(record["expected_amount_x100"] if record and record["expected_amount_x100"] is not None else row["amount_x100"]),
                           "status": state, "paid_at": record["paid_at"] if record else None,
                           "paid_amount": as_text(record["paid_amount_x100"]) if record and record["paid_amount_x100"] is not None else None,
                           "transaction_key": (record["transaction_source"] + ":" + record["transaction_id"])
                               if record and record["transaction_source"] and record["transaction_id"] else None,
                           "link_missing": bool(record and record["transaction_source"] and not record["link_exists"])})
    events.sort(key=lambda r: (r["due_date"], r["payee"].lower(), r["bill_id"]))
    return {"bills": [_serialize_bill(r) for r in rows], "occurrences": events,
            "from_date": start.isoformat(), "through_date": end.isoformat(),
            "next_offset": offset + limit if truncated else None, "limit": limit, "offset": offset,
            "truncated": truncated, "payments_enabled": False}


@router.get("")
def list_bills(from_date: date | None = None, through_date: date | None = None,
               include_archived: bool = False, limit: int = Query(100, ge=1, le=100),
               offset: int = Query(0, ge=0), as_of: date | None = None, who=Depends(require)):
    start, end = _window(from_date, through_date)
    with appdb.connect() as c:
        return _visible(c, who["id"], start, end, include_archived, limit, offset, as_of or date.today())


@router.get("/upcoming")
def upcoming(as_of: date | None = None, who=Depends(require)):
    """Compact Home preview, bounded to 100 bills and 90 days."""
    today = as_of or date.today()
    if today < date(1, 3, 2) or today > date(9999, 12, 1):
        raise HTTPException(422, "Date is outside the supported preview range")
    with appdb.connect() as c:
        page = _visible(c, who["id"], today - timedelta(days=60), today + timedelta(days=30), False, 100, 0, today)
    unsettled = [e for e in page["occurrences"] if e["status"] in ("overdue", "due_today", "upcoming")]
    # Older overdue items first; this is not a payment reminder or a bank reconciliation.
    return {"items": unsettled[:5], "overdue": sum(e["status"] == "overdue" for e in unsettled),
            "due_soon": sum(e["status"] in ("due_today", "upcoming") for e in unsettled),
            "truncated": page["truncated"], "payments_enabled": False}


@router.post("", status_code=201)
def create_bill(body: BillCreate, who=Depends(require)):
    now = int(time.time())
    bill_id = str(uuid.uuid4())
    payee, amount = text(body.payee, 120), money(body.amount)
    with appdb.connect() as c:
        appdb.execute(c, """INSERT INTO app_bills
            (id,user_id,payee,amount_x100,currency,first_due_date,frequency,notes,status,created_at,updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (bill_id, who["id"], payee, amount, body.currency, body.first_due_date.isoformat(),
             body.frequency, body.notes.strip(), "active", now, now))
    return {"id": bill_id, "payee": payee, "amount": as_text(amount), "currency": body.currency,
            "first_due_date": body.first_due_date.isoformat(), "frequency": body.frequency,
            "notes": body.notes.strip(), "status": "active", "created_at": now, "updated_at": now}


@router.patch("/{bill_id}")
def edit_bill(bill_id: str, body: BillEdit, who=Depends(require)):
    updates = body.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(422, "Provide fields to update")
    if "payee" in updates:
        updates["payee"] = text(updates["payee"], 120)
    if "amount" in updates:
        updates["amount_x100"] = money(updates.pop("amount"))
    if "first_due_date" in updates:
        updates["first_due_date"] = updates["first_due_date"].isoformat()
    if "notes" in updates:
        if updates["notes"] is None:
            raise HTTPException(422, "Notes must be text")
        updates["notes"] = updates["notes"].strip()
    if any(value is None for value in updates.values()):
        raise HTTPException(422, "Bill fields cannot be null")
    with appdb.connect() as c:
        row = _bill(c, who["id"], bill_id)
        if any(x in updates and updates[x] != row[x] for x in ("first_due_date", "frequency", "currency")):
            occupied = appdb.execute(c, """SELECT 1 FROM app_bill_occurrences
                WHERE user_id=? AND bill_id=? LIMIT 1""", (who["id"], bill_id)).fetchone()
            if occupied:
                raise HTTPException(409, "Cannot change schedule or currency after confirmations; archive and create a new bill")
        updates["updated_at"] = int(time.time())
        sql = ",".join(f"{key}=?" for key in updates)
        appdb.execute(c, "UPDATE app_bills SET " + sql + " WHERE user_id=? AND id=?",
                      (*updates.values(), who["id"], bill_id))
        return _serialize_bill(_bill(c, who["id"], bill_id))


@router.delete("/{bill_id}")
def delete_bill(bill_id: str, who=Depends(require)):
    """No destructive deletion of historical paid/skipped bill occurrences."""
    with appdb.connect() as c:
        _bill(c, who["id"], bill_id)
        occupied = appdb.execute(c, "SELECT 1 FROM app_bill_occurrences WHERE user_id=? AND bill_id=? LIMIT 1",
                                 (who["id"], bill_id)).fetchone()
        if occupied:
            raise HTTPException(409, "Bill has history; archive it instead")
        appdb.execute(c, "DELETE FROM app_bills WHERE user_id=? AND id=?", (who["id"], bill_id))
    return {"deleted": True}


def _verify_link(c, uid, key, currency):
    if not re.fullmatch(r"(manual|bank):[A-Za-z0-9._-]{1,100}", key):
        raise HTTPException(422, "Choose a valid transaction from Activity")
    source, tx_id = key.split(":", 1)
    if source == "manual":
        row = appdb.execute(c, """SELECT t.amount_x100 AS amount, t.currency AS currency
            FROM app_manual_transactions t WHERE t.user_id=? AND t.id=?""", (uid, tx_id)).fetchone()
    else:
        row = appdb.execute(c, """SELECT t.amount_x100 AS amount,
            COALESCE(t.currency, a.currency, 'USD') AS currency, t.pending
            FROM app_bank_transactions t LEFT JOIN app_bank_accounts a ON a.user_id=t.user_id AND a.id=t.account_id
            WHERE t.user_id=? AND t.id=?""", (uid, tx_id)).fetchone()
    if not row:
        raise HTTPException(422, "Linked transaction was not found in your Activity history")
    if source == "bank" and row["pending"]:
        raise HTTPException(422, "Only posted bank transactions can confirm a bill")
    if row["amount"] is None or row["amount"] >= 0:
        raise HTTPException(422, "Linked transaction must be an outgoing payment")
    if row["currency"] != currency:
        raise HTTPException(422, "Linked transaction currency differs from the bill")
    return source, tx_id, -row["amount"]


@router.put("/{bill_id}/occurrences/{due_date}")
def set_occurrence(bill_id: str, due_date: date, body: BillSettlement, who=Depends(require)):
    with appdb.connect() as c:
        bill = _bill(c, who["id"], bill_id)
        scheduled = next(occurrences(date.fromisoformat(bill["first_due_date"]), bill["frequency"], due_date, due_date), None)
        if scheduled != due_date:
            raise HTTPException(422, "This date is not part of the bill schedule")
        if bill["status"] != "active":
            raise HTTPException(409, "Restore the archived bill before changing its due dates")
        if body.status == "unpaid":
            if body.paid_amount is not None or body.transaction_key is not None:
                raise HTTPException(422, "Unpaid bills cannot include a payment")
            appdb.execute(c, """DELETE FROM app_bill_occurrences WHERE user_id=? AND bill_id=? AND due_date=?""",
                          (who["id"], bill_id, due_date.isoformat()))
            return {"bill_id": bill_id, "due_date": due_date.isoformat(), "status": "unpaid"}
        if body.status != "paid" and (body.paid_amount is not None or body.transaction_key is not None):
            raise HTTPException(422, "Skipped bills cannot include a payment")
        source = tx_id = None
        paid_amount = money(body.paid_amount) if body.paid_amount is not None else bill["amount_x100"]
        if body.status == "paid" and body.transaction_key:
            source, tx_id, actual = _verify_link(c, who["id"], body.transaction_key, bill["currency"])
            if body.paid_amount is not None and paid_amount != actual:
                raise HTTPException(422, "Recorded payment amount does not match the selected transaction")
            paid_amount = actual
        if body.status == "skipped":
            paid_amount = None
        now = int(time.time())
        try:
            appdb.execute(c, """INSERT INTO app_bill_occurrences
                (user_id,bill_id,due_date,status,paid_at,paid_amount_x100,transaction_source,transaction_id,updated_at,
                 expected_amount_x100,payee_at_settlement)
                VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(user_id,bill_id,due_date) DO UPDATE SET
                status=excluded.status,paid_at=excluded.paid_at,paid_amount_x100=excluded.paid_amount_x100,
                transaction_source=excluded.transaction_source,transaction_id=excluded.transaction_id,
                updated_at=excluded.updated_at,
                expected_amount_x100=COALESCE(app_bill_occurrences.expected_amount_x100,excluded.expected_amount_x100),
                payee_at_settlement=COALESCE(app_bill_occurrences.payee_at_settlement,excluded.payee_at_settlement)""",
                (who["id"], bill_id, due_date.isoformat(), body.status,
                    now if body.status == "paid" else None, paid_amount, source, tx_id, now,
                    bill["amount_x100"], bill["payee"]))
        except Exception as exc:
            # Transaction reuse cannot be confirmed as paying multiple bills.
            if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
                raise HTTPException(409, "This transaction is already linked to another bill occurrence") from exc
            raise
        return {"bill_id": bill_id, "due_date": due_date.isoformat(), "status": body.status,
                "paid_amount": as_text(paid_amount) if paid_amount is not None else None,
                "transaction_key": body.transaction_key if body.status == "paid" else None}

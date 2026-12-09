"""Phase 1/Milestone 2: bill schedules, confirmations, user ownership, privacy."""
from datetime import date, timedelta
import json
import sqlite3
import uuid

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

import appdb
import bills
import main

PASS = "StrongBillTestPassword_12345"


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_DB_PATH", str(tmp_path / "bills.sqlite3"))
    monkeypatch.delenv("APP_DATABASE_URL", raising=False)
    monkeypatch.setenv("AHEAD_ENV", "development")
    monkeypatch.setenv("AHEAD_DEMO_MODE", "false")
    monkeypatch.setenv("AHEAD_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("DEV_MAIL_OUTBOX", str(tmp_path / "mail"))
    return tmp_path


def register(client, email):
    r = client.post("/auth/register", json={"email": email, "password": PASS})
    assert r.status_code == 201, r.text
    client.headers["X-CSRF-Token"] = r.json()["csrf_token"]
    return r.json()["user"]["id"]


def new_bill(client, **extra):
    data = {"payee": "Internet", "amount": "75.25", "currency": "USD",
            "first_due_date": "2026-01-31", "frequency": "monthly"} | extra
    r = client.post("/bills", json=data)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def settle(client, bill, due, status="paid", **extra):
    return client.put(f"/bills/{bill}/occurrences/{due}", json={"status": status} | extra)


def test_calendar_month_end_leap_year_and_weekly():
    assert [d.isoformat() for d in bills.occurrences(date(2024, 1, 31), "monthly", date(2024, 1, 1), date(2024, 4, 30))] == [
        "2024-01-31", "2024-02-29", "2024-03-31", "2024-04-30"]
    assert [d.isoformat() for d in bills.occurrences(date(2024, 2, 29), "yearly", date(2025, 1, 1), date(2028, 12, 31))] == [
        "2025-02-28", "2026-02-28", "2027-02-28", "2028-02-29"]
    assert list(bills.occurrences(date(2026, 1, 2), "weekly", date(2026, 1, 16), date(2026, 1, 30))) == [
        date(2026, 1, 16), date(2026, 1, 23), date(2026, 1, 30)]
    assert list(bills.occurrences(date(2026, 1, 2), "once", date(2026, 1, 3), date(2026, 12, 31))) == []


def test_auth_csrf_dont_expose_demo_and_empty_states(isolated):
    with TestClient(main.app) as c:
        assert c.get("/bills").status_code == 401
        assert c.get("/bills/upcoming").status_code == 401
        register(c, "bill-auth@example.test")
        assert c.get("/bills").json()["bills"] == []
        assert c.get("/bills").json()["occurrences"] == []
        assert c.get("/bills/upcoming").json()["items"] == []
        assert c.get("/bills").headers["cache-control"] == "no-store"
        assert c.get("/summary").status_code == 503  # legacy demo is still gated
        c.headers.pop("X-CSRF-Token")
        assert c.post("/bills", json={"payee": "A", "amount": "5", "first_due_date": "2026-12-01"}).status_code == 403


def test_bill_crud_occurrences_pagination_and_archival(isolated):
    with TestClient(main.app) as c:
        register(c, "bill-crud@example.test")
        one = new_bill(c)
        second = new_bill(c, payee="Rent", frequency="once", first_due_date="2026-03-01")
        page = c.get("/bills", params={"from_date": "2026-01-01", "through_date": "2026-04-30", "limit": 1}).json()
        assert page["next_offset"] == 1
        page2 = c.get("/bills", params={"from_date": "2026-01-01", "through_date": "2026-04-30", "limit": 1, "offset": 1}).json()
        assert {page["bills"][0]["id"], page2["bills"][0]["id"]} == {one, second}
        data = c.get("/bills", params={"from_date": "2026-01-01", "through_date": "2026-04-30"}).json()
        dates = [o["due_date"] for o in data["occurrences"] if o["bill_id"] == one]
        assert dates == ["2026-01-31", "2026-02-28", "2026-03-31", "2026-04-30"]
        assert c.patch(f"/bills/{one}", json={"payee": "Fiber", "amount": "79.99", "notes": "Auto-pay on provider website"}).json()["amount"] == "79.99"
        assert c.patch(f"/bills/{one}", json={"status": "archived"}).json()["status"] == "archived"
        assert len(c.get("/bills").json()["bills"]) == 1
        assert len(c.get("/bills", params={"include_archived": True}).json()["bills"]) == 2
        assert c.delete(f"/bills/{one}").status_code == 200
        assert c.delete(f"/bills/{second}").status_code == 200
        assert c.get("/bills", params={"include_archived": True}).json()["bills"] == []


def test_confirm_unconfirm_and_history_protection(isolated):
    with TestClient(main.app) as c:
        register(c, "bill-paid@example.test")
        bill = new_bill(c)
        due = "2026-02-28"
        paid = settle(c, bill, due)
        assert paid.status_code == 200, paid.text
        assert paid.json()["paid_amount"] == "75.25"
        assert settle(c, bill, due).status_code == 200  # repeat confirmation doesn't duplicate
        data = c.get("/bills", params={"from_date": "2026-02-01", "through_date": "2026-03-01"}).json()
        assert [(r["status"],r["paid_amount"]) for r in data["occurrences"]] == [("paid", "75.25")]
        assert c.patch(f"/bills/{bill}", json={"frequency": "weekly"}).status_code == 409
        assert c.patch(f"/bills/{bill}", json={"currency": "EUR"}).status_code == 409
        assert c.patch(f"/bills/{bill}", json={"payee": "Fiber"}).status_code == 200
        assert c.delete(f"/bills/{bill}").status_code == 409
        assert settle(c, bill, due, "skipped").json()["status"] == "skipped"
        assert settle(c, bill, due, "unpaid").json()["status"] == "unpaid"
        assert c.delete(f"/bills/{bill}").json()["deleted"] is True


def test_validation_bad_amount_date_and_settlements(isolated):
    with TestClient(main.app) as c:
        register(c, "bill-validation@example.test")
        for bad in ["-5.00", "+5.00", "0", "NaN", "1.234", "1e9", "99999999999999999999"]:
            assert c.post("/bills",json={"payee":"X", "amount":bad, "first_due_date":"2026-03-01"}).status_code == 422, bad
        assert c.post("/bills",json={"payee":"   ","amount":"5","first_due_date":"2026-03-01"}).status_code == 422
        assert c.post("/bills",json={"payee":"X","amount":"5","currency":"usd","first_due_date":"2026-03-01"}).status_code == 422
        bill = new_bill(c)
        assert c.get("/bills",params={"from_date":"2026-04-01","through_date":"2026-02-01"}).status_code == 422
        assert c.get("/bills",params={"from_date":"2026-01-01","through_date":"2028-01-01"}).status_code == 422
        assert c.get("/bills",params={"limit":101}).status_code == 422
        assert c.get("/bills/upcoming",params={"as_of":"0001-01-01"}).status_code == 422
        assert settle(c,bill,"2026-02-27").status_code == 422
        assert settle(c,bill,"2026-02-28", "skipped",paid_amount="75.25").status_code == 422
        assert settle(c,bill,"2026-02-28", "unpaid", transaction_key="manual:oops").status_code == 422
        assert c.patch(f"/bills/{bill}",json={"payee":None}).status_code == 422
        assert c.patch(f"/bills/{bill}",json={"amount":None}).status_code == 422


def test_isolation_across_bills_settlements_and_links(isolated):
    with TestClient(main.app) as a, TestClient(main.app) as b:
        alice = register(a,"bill-alice@example.test")
        bob = register(b,"bill-bob@example.test")
        bill = new_bill(a)
        assert alice != bob
        assert b.get("/bills").json()["bills"] == []
        assert b.patch(f"/bills/{bill}",json={"payee":"Stolen"}).status_code == 404
        assert b.delete(f"/bills/{bill}").status_code == 404
        assert settle(b,bill,"2026-02-28").status_code == 404
        assert settle(a,bill,"2026-02-28", transaction_key="manual:not-owned").status_code == 422
        assert a.get("/bills",params={"from_date":"2026-02-01", "through_date":"2026-03-01"}).json()["occurrences"][0]["status"] != "paid"


def test_link_outgoing_transaction_without_double_counting(isolated):
    with TestClient(main.app) as c:
        register(c,"bill-linked@example.test")
        acc = c.post("/tracking/accounts",json={"name":"Cash", "opening_balance":"100.00"}).json()["id"]
        txn = c.post("/tracking/transactions",json={"request_id":str(uuid.uuid4()), "account_id":acc,
            "date":"2026-02-28", "amount":"-75.25", "name":"Internet", "activity_type":"spending"})
        assert txn.status_code == 201, txn.text
        txid = txn.json()["id"]
        b1, b2 = new_bill(c), new_bill(c,payee="Duplicate")
        row = settle(c,b1,"2026-02-28",transaction_key="manual:"+txid)
        assert row.status_code == 200,row.text
        assert row.json()["paid_amount"] == "75.25"
        assert settle(c,b2,"2026-02-28",transaction_key="manual:"+txid).status_code == 409
        assert settle(c,b1,"2026-02-28",transaction_key="manual:"+txid,paid_amount="45.00").status_code == 422
        feed = c.get("/tracking/transactions").json()["transactions"]
        assert len(feed) == 1 and feed[0]["amount"] == "-75.25"
        assert c.get("/tracking/accounts").json()["accounts"][0]["balance"] == "24.75"
        # A deleted source payment leaves a user-confirmed bill marked paid,
        # but the missing link is disclosed rather than shown as bank proof.
        assert c.delete("/tracking/transactions/manual/"+txid).status_code == 200
        linked = c.get("/bills",params={"from_date":"2026-02-01","through_date":"2026-03-01"}).json()
        assert next(o for o in linked["occurrences"] if o["bill_id"]==b1)["link_missing"] is True
        assert settle(c,b1,"2026-02-28", "unpaid").status_code == 200
        assert settle(c,b2,"2026-02-28",transaction_key="manual:"+txid).status_code == 422


def test_reject_incoming_cross_currency_and_fake_link(isolated):
    with TestClient(main.app) as c:
        register(c,"bill-unmatch@example.test")
        a = c.post("/tracking/accounts",json={"name":"Cash"}).json()["id"]
        e = c.post("/tracking/accounts",json={"name":"EUR", "currency":"EUR"}).json()["id"]
        def tx(acc, amount, kind):
            r = c.post("/tracking/transactions",json={"request_id":str(uuid.uuid4()), "account_id":acc,
                "date":"2026-02-28", "amount":amount,"name":"x", "activity_type":kind})
            assert r.status_code == 201,r.text
            return r.json()["id"]
        incoming=tx(a,"75.25","income")
        eur_out=tx(e,"-75.25","spending")
        bill=new_bill(c)
        assert settle(c,bill,"2026-02-28",transaction_key="manual:"+incoming).status_code == 422
        assert settle(c,bill,"2026-02-28",transaction_key="manual:"+eur_out).status_code == 422
        assert settle(c,bill,"2026-02-28",transaction_key="manual:bogus").status_code == 422
        assert settle(c,bill,"2026-02-28",transaction_key="bank:bogus").status_code == 422


def test_privacy_export_and_delete_cascade(isolated):
    with TestClient(main.app) as c:
        user=register(c,"bill-privacy@example.test")
        bill = new_bill(c, notes="Test only")
        assert settle(c,bill,"2026-02-28").status_code == 200
        response=c.post("/auth/privacy/export",json={"password":PASS})
        assert response.status_code == 200,response.text
        payload=response.json()
        assert len(payload["bills"]) == 1
        assert len(payload["bill_occurrences"]) == 1
        assert "password_hash" not in response.text
        assert c.post("/auth/privacy/delete",json={"password":PASS}).status_code == 200
        with appdb.connect() as db:
            assert appdb.execute(db,"SELECT COUNT(*) AS n FROM app_bills WHERE user_id=?",(user,)).fetchone()["n"]==0
            assert appdb.execute(db,"SELECT COUNT(*) AS n FROM app_bill_occurrences WHERE user_id=?",(user,)).fetchone()["n"]==0


def test_migration_8_keeps_phase1_data(isolated, monkeypatch):
    # Rehearse additive upgrade from a v7 schema populated with a manual account.
    path = isolated / "bills.sqlite3"
    with sqlite3.connect(path) as db:
        db.row_factory=sqlite3.Row
        for ddl in appdb.DDL: db.execute(ddl)
        for ddl in appdb.M3_DDL+appdb.M6_DDL+appdb.M7_DDL+appdb.P1_DDL: db.execute(ddl)
        for columns in (appdb.M2_COLUMNS, appdb.M3_COLUMNS, appdb.M7_COLUMNS, appdb.P1_COLUMNS, appdb.P1_BALANCE_COLUMNS):
            appdb._add_columns(db, False, columns)
        db.executemany("INSERT INTO app_schema_migrations VALUES (?,0)",[(i,) for i in range(1,8)])
        db.execute("INSERT INTO app_users(id,email,password_hash,created_at) VALUES('existing','existing@example.test','x',1)")
        db.execute("INSERT INTO app_manual_accounts(id,user_id,name,currency,created_at,opening_balance_x100) VALUES('acc','existing','Cash','USD',1,2500)")
    appdb.initialize()
    with appdb.connect() as c:
        assert [r["version"] for r in appdb.execute(c,"SELECT version FROM app_schema_migrations ORDER BY version")] == list(range(1,12))
        assert appdb.execute(c,"SELECT opening_balance_x100 FROM app_manual_accounts WHERE id='acc'").fetchone()[0] == 2500
    appdb.INITIALIZED.discard(tuple(map(str, appdb._settings())))
    appdb.initialize()
    with appdb.connect() as c:
        assert appdb.execute(c,"SELECT COUNT(*) AS n FROM app_schema_migrations").fetchone()["n"] == 11


def test_due_today_uses_user_local_date_and_home_preview(isolated):
    with TestClient(main.app) as c:
        register(c,"bill-local-date@example.test")
        target = date(2026, 12, 10)
        bill = new_bill(c, payee="Local due", first_due_date=target.isoformat(), frequency="once")
        params={"from_date":"2026-12-09", "through_date":"2026-12-11"}
        today = c.get("/bills", params=params | {"as_of":"2026-12-10"}).json()
        event=next(o for o in today["occurrences"] if o["bill_id"]==bill)
        assert event["status"]=="due_today"
        before = c.get("/bills", params=params | {"as_of":"2026-12-09"}).json()
        assert before["occurrences"][0]["status"]=="upcoming"
        after = c.get("/bills", params=params | {"as_of":"2026-12-11"}).json()
        assert after["occurrences"][0]["status"]=="overdue"
        preview = c.get("/bills/upcoming", params={"as_of":"2026-12-10"}).json()
        assert preview["due_soon"]==1 and preview["overdue"]==0
        assert settle(c, bill, target.isoformat()).status_code==200
        assert c.get("/bills/upcoming",params={"as_of":"2026-12-10"}).json()["items"]==[]


def test_settlement_snapshot_survives_bill_amount_and_payee_edits(isolated):
    with TestClient(main.app) as c:
        register(c, "bill-settlement-snapshot@example.test")
        bid = new_bill(c, payee="Original payee")
        assert settle(c, bid, "2026-02-28", "paid").status_code == 200
        assert settle(c, bid, "2026-03-31", "skipped").status_code == 200
        response = c.patch(f"/bills/{bid}", json={"amount": "90.00", "payee": "Changed payee"})
        assert response.status_code == 200, response.text
        page = c.get("/bills", params={"from_date": "2026-02-01", "through_date": "2026-04-30"}).json()
        events = {e["due_date"]: e for e in page["occurrences"] if e["bill_id"] == bid}
        assert events["2026-02-28"]["amount"] == "75.25"
        assert events["2026-03-31"]["amount"] == "75.25"
        assert events["2026-02-28"]["payee"] == "Original payee"
        assert events["2026-03-31"]["payee"] == "Original payee"
        assert events["2026-02-28"]["paid_amount"] == "75.25"
        # Unsettled future occurrences reflect the edited plan.
        assert events["2026-04-30"]["amount"] == "90.00"
        # Editing the payment confirmation itself does not silently resnapshot the plan.
        assert settle(c, bid, "2026-02-28", "paid", paid_amount="76.00").status_code == 200
        new_page = c.get("/bills", params={"from_date": "2026-02-01", "through_date": "2026-03-01"}).json()
        past = next(e for e in new_page["occurrences"] if e["bill_id"] == bid)
        assert past["amount"] == "75.25" and past["paid_amount"] == "76.00"

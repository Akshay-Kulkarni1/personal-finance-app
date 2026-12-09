"""Phase 1 / Milestone 1: user isolation, exact totals, editing and sync reconciliation."""
import json
import sqlite3
import uuid
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

import appdb
import bank
import main
from money_tracking import amount_x100, classify

PASS = "SecurePhase1Password_1234"


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_DB_PATH", str(tmp_path / "phase1.sqlite3"))
    monkeypatch.delenv("APP_DATABASE_URL", raising=False)
    monkeypatch.setenv("AHEAD_ENV", "development")
    monkeypatch.setenv("AHEAD_DEMO_MODE", "false")
    monkeypatch.setenv("PLAID_ENV", "sandbox")
    monkeypatch.setenv("PLAID_CLIENT_ID", "test-client")
    monkeypatch.setenv("PLAID_SECRET", "test-secret")
    monkeypatch.setenv("AHEAD_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("DEV_MAIL_OUTBOX", str(tmp_path / "mail"))
    return tmp_path


def register(client, name):
    r = client.post("/auth/register", json={"email": name + "@example.test", "password": PASS})
    assert r.status_code == 201, r.text
    client.headers["X-CSRF-Token"] = r.json()["csrf_token"]
    return r.json()["user"]["id"]


def create_account(c, name="Cash", currency="USD"):
    r = c.post("/tracking/accounts", json={"name": name, "currency": currency})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def create_tx(c, account, amount, activity, **kwargs):
    value = {"request_id": kwargs.pop("request_id", str(uuid.uuid4())), "account_id": account,
             "date": kwargs.pop("date", "2026-11-15"), "amount": amount,
             "name": kwargs.pop("name", "Test entry"), "activity_type": activity, **kwargs}
    return c.post("/tracking/transactions", json=value)


def feed(c, **params):
    r = c.get("/tracking/transactions", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def test_empty_requires_login_and_csrf_and_no_demo_leak(isolated):
    with TestClient(main.app) as c:
        assert c.get("/tracking/transactions").status_code == 401
        register(c, "empty")
        assert feed(c) == {"transactions": [], "summaries": [], "offset": 0, "limit": 30,
                           "next_offset": None, "summary_scope": "posted_only"}
        c.headers.pop("X-CSRF-Token")
        assert c.post("/tracking/accounts", json={"name":"Cash"}).status_code == 403
        assert c.patch("/tracking/transactions/bank/other", json={"activity_type":"spending"}).status_code == 403
        assert c.get("/summary").status_code == 503
        assert c.get("/tracking/transactions").headers["cache-control"] == "no-store"


def test_manual_transactions_precise_summaries_and_filters(isolated):
    with TestClient(main.app) as c:
        register(c,"manual")
        usd = create_account(c,"Wallet")
        eur = create_account(c,"Vacation","EUR")
        groceries = c.post("/tracking/categories",json={"name":"Groceries"}).json()["id"]
        assert create_tx(c,usd,"2500.00","income").status_code == 201
        assert create_tx(c,usd,"-0.10","spending",category_id=groceries).status_code == 201
        assert create_tx(c,usd,"-0.20","spending",category_id=groceries).status_code == 201
        assert create_tx(c,usd,"0.05","refund").status_code == 201
        assert create_tx(c,usd,"42.00","unclassified").status_code == 201
        assert create_tx(c,usd,"-100.00","card_payment").status_code == 201
        assert create_tx(c,usd,"-75.00","loan_payment").status_code == 201
        assert create_tx(c,eur,"-12.30","spending").status_code == 201
        result = feed(c)
        assert len(result["transactions"]) == 8
        summaries = {r["currency"]:r for r in result["summaries"]}
        assert summaries["USD"]["income"] == "2500.00"
        assert summaries["USD"]["spending"] == "0.30"  # 0.10 + 0.20 exact
        assert summaries["USD"]["refunds"] == "0.05"
        assert summaries["USD"]["net_spending"] == "0.25"
        assert summaries["USD"]["unclassified_inflows"] == "42.00"
        assert summaries["EUR"]["spending"] == "12.30"
        assert len(feed(c,category="custom:"+groceries)["transactions"]) == 2
        assert len(feed(c,activity="spending")["transactions"]) == 3
        assert len(feed(c,account="manual:"+eur)["transactions"]) == 1
        assert len(feed(c,currency="EUR")["transactions"]) == 1
        assert len(feed(c,start_date="2026-11-16")["transactions"]) == 0
        assert len(feed(c,end_date="2026-11-14")["transactions"]) == 0
        assert c.get("/tracking/transactions",params={"start_date":"2026-11-16","end_date":"2026-11-15"}).status_code == 422
        assert c.get("/tracking/transactions",params={"limit":999}).status_code == 422
        assert c.get("/tracking/transactions",params={"offset":-1}).status_code == 422


def test_manual_idempotency_validation_and_account_isolation(isolated):
    with TestClient(main.app) as alice, TestClient(main.app) as bob:
        aid = register(alice,"alice1")
        bid = register(bob,"bob1")
        assert aid != bid
        acc = create_account(alice)
        cat = alice.post("/tracking/categories",json={"name":"Food"}).json()["id"]
        request_id = str(uuid.uuid4())
        one = create_tx(alice,acc,"-15.10","spending",category_id=cat,request_id=request_id)
        assert one.status_code == 201, one.text
        two = create_tx(alice,acc,"-15.10","spending",category_id=cat,request_id=request_id)
        assert two.json() == {"id":one.json()["id"], "created":False}
        assert create_tx(alice,acc,"-16.10","spending",request_id=request_id).status_code == 409
        assert len(feed(alice)["transactions"]) == 1
        assert feed(bob)["transactions"] == []
        assert bob.get("/tracking/accounts").json()["accounts"] == []
        assert create_tx(bob,acc,"-10.00","spending").status_code == 404
        assert bob.delete("/tracking/accounts/"+acc).status_code == 404
        assert alice.delete("/tracking/accounts/"+acc).status_code == 409
        assert create_tx(bob,create_account(bob),"-10.00","spending",category_id=cat).status_code == 422
        assert bob.patch(f"/tracking/transactions/manual/{one.json()['id']}",json={"name":"stolen"}).status_code == 404
        assert bob.delete(f"/tracking/transactions/manual/{one.json()['id']}").status_code == 404
        assert bob.delete("/tracking/categories/"+cat).status_code == 404
        assert create_tx(alice,acc,"10.00","spending").status_code == 422
        assert create_tx(alice,acc,"-10.00","income").status_code == 422
        for bad in ("NaN","Infinity","0.001","1.234","0", "1e99999", "999999999999999999999999999"):
            assert create_tx(alice,acc,bad,"unclassified").status_code == 422, bad
        assert alice.post("/tracking/accounts",json={"name":"Cash","currency":"usd"}).status_code == 422
        assert alice.post("/tracking/categories",json={"name":"fOoD"}).status_code == 409


def test_manual_edit_category_rename_and_privacy_export(isolated):
    with TestClient(main.app) as c:
        register(c,"edit")
        acc = create_account(c)
        cat = c.post("/tracking/categories",json={"name":"Groceries"}).json()["id"]
        entry = create_tx(c,acc,"-100.50","spending",category_id=cat).json()["id"]
        assert c.patch("/tracking/transactions/manual/"+entry,json={"amount":"-10.25","name":"Updated", "date":"2026-11-16"}).status_code == 200
        assert c.patch("/tracking/categories/"+cat,json={"name":"Food"}).status_code == 200
        item = feed(c)["transactions"][0]
        assert (item["amount"],item["name"],item["category_name"]) == ("-10.25","Updated","Food")
        assert c.patch("/tracking/transactions/manual/"+entry,json={"activity_type":"income"}).status_code == 422
        exported = c.post("/auth/privacy/export",json={"password":PASS})
        assert exported.status_code == 200
        doc = exported.json()
        assert len(doc["manual_transactions"]) == 1
        assert len(doc["manual_accounts"]) == 1
        assert len(doc["transaction_categories"]) == 1
        assert "password_hash" not in exported.text
        assert c.delete("/tracking/categories/"+cat).status_code == 200
        assert feed(c)["transactions"][0]["category_name"] is None
        assert c.delete("/tracking/transactions/manual/"+entry).json() == {"deleted": True}
        assert feed(c)["transactions"] == []
        assert c.delete("/tracking/accounts/"+acc).status_code == 200
        assert c.post("/auth/privacy/delete", json={"password":PASS}).status_code == 200
        with appdb.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM app_manual_accounts").fetchone()[0] == 0


def test_paired_manual_transfer_consistency_idempotency_and_currency(isolated):
    with TestClient(main.app) as c:
        register(c,"transfers")
        a,b,eur = create_account(c,"Checking"),create_account(c,"Savings"),create_account(c,"Euro","EUR")
        request = {"request_id":str(uuid.uuid4()),"from_account_id":a,"to_account_id":b,
                   "amount":"500.50","date":"2026-11-13","name":"Rainy day"}
        first = c.post("/tracking/transfers",json=request)
        assert first.status_code == 201,first.text
        assert c.post("/tracking/transfers",json=request).json()["created"] is False
        rows = feed(c)["transactions"]
        assert len(rows) == 2 and {r["amount"] for r in rows} == {"500.50","-500.50"}
        assert all(r["activity_type"] == "transfer" for r in rows)
        assert feed(c)["summaries"][0]["spending"] == "0.00"
        assert c.patch("/tracking/transactions/manual/"+rows[0]["id"],json={"amount":"3.00"}).status_code == 409
        assert c.delete("/tracking/transactions/manual/"+rows[0]["id"]).status_code == 409
        assert c.post("/tracking/transfers",json=request | {"to_account_id":eur,"request_id":str(uuid.uuid4())}).status_code == 422
        assert c.post("/tracking/transfers",json=request | {"to_account_id":a,"request_id":str(uuid.uuid4())}).status_code == 422
        assert c.delete("/tracking/transfers/"+first.json()["transfer_id"]).json() == {"deleted": True}
        assert feed(c)["transactions"] == []


def test_pagination_order_and_filters(isolated):
    with TestClient(main.app) as c:
        register(c,"pages")
        acc = create_account(c)
        for i in range(65):
            assert create_tx(c,acc,"-0.01","spending",name=f"Line {i}",date=f"2026-11-{(i%20)+1:02d}").status_code == 201
        first = feed(c,limit=30)
        second = feed(c,limit=30,offset=first["next_offset"])
        last = feed(c,limit=30,offset=second["next_offset"])
        assert [len(x["transactions"]) for x in (first,second,last)] == [30,30,5]
        assert last["next_offset"] is None
        assert len({r["id"] for part in (first,second,last) for r in part["transactions"]}) == 65
        assert first["summaries"][0]["spending"] == "0.65"
        assert second["summaries"] == first["summaries"]
        assert all(first["transactions"][i]["date"] >= first["transactions"][i+1]["date"] for i in range(29))


def test_bank_sync_pending_posted_override_survives_repeated_sync(isolated, monkeypatch):
    stage = {"value":0}
    account = {"account_id":"b-account", "name":"Checking", "type":"depository", "subtype":"checking",
               "balances":{"current":150,"iso_currency_code":"USD"}}
    def provider(endpoint, body):
        if endpoint == "/item/public_token/exchange":
            return {"item_id":"bank-item", "access_token":"provider-secret"}
        if endpoint == "/accounts/get":
            return {"accounts":[account]}
        if endpoint == "/transactions/sync":
            if stage["value"] == 0:
                return {"added":[{"transaction_id":"pend-1","account_id":"b-account","amount":12.10,"pending":True,
                                   "date":"2026-11-10","name":"Store", "personal_finance_category":{"primary":"GENERAL_MERCHANDISE"}}],
                        "modified":[],"removed":[],"next_cursor":"1","has_more":False}
            if stage["value"] == 1:
                return {"added":[{"transaction_id":"posted-1","pending_transaction_id":"pend-1",
                                   "account_id":"b-account","amount":12.34,"pending":False,
                                   "date":"2026-11-12","name":"Store final", "personal_finance_category":{"primary":"GENERAL_MERCHANDISE"}}],
                        "modified":[],"removed":[],"next_cursor":"2","has_more":False}
            return {"added":[],"modified":[],"removed":[],"next_cursor":"3","has_more":False}
        if endpoint == "/item/remove":
            return {"removed":True}
        raise AssertionError(endpoint)
    monkeypatch.setattr(bank,"_call",provider)
    with TestClient(main.app) as alice, TestClient(main.app) as bob:
        register(alice,"plaiduser")
        register(bob,"otheruser")
        category = alice.post("/tracking/categories",json={"name":"Shopping"}).json()["id"]
        connected = alice.post("/bank/exchange",json={"public_token":"sandbox-public-token"})
        assert connected.status_code == 201, connected.text
        cid = connected.json()["connection_id"]
        assert alice.post("/bank/sync",json={"connection_id":cid}).status_code == 200
        pending = feed(alice)
        assert pending["transactions"][0]["pending"] == 1
        assert pending["summaries"][0]["spending"] == "0.00"
        assert pending["summaries"][0]["pending_count"] == 1
        override = {"category_id":category,"activity_type":"loan_payment"}
        assert bob.patch("/tracking/transactions/bank/pend-1",json=override).status_code == 404
        assert alice.patch("/tracking/transactions/bank/pend-1",json=override).status_code == 200
        stage["value"] = 1
        result = alice.post("/bank/sync",json={"connection_id":cid})
        assert result.status_code == 200,result.text
        only = feed(alice)
        assert len(only["transactions"]) == 1
        assert only["transactions"][0]["id"] == "posted-1"
        assert only["transactions"][0]["amount"] == "-12.34"
        assert only["transactions"][0]["category_name"] == "Shopping"
        assert only["transactions"][0]["activity_type"] == "loan_payment"
        assert only["summaries"][0]["spending"] == "0.00"
        stage["value"] = 2
        assert alice.post("/bank/sync",json={"connection_id":cid}).status_code == 200
        assert len(feed(alice)["transactions"]) == 1
        assert bob.get("/tracking/categories").json()["categories"] == []
        assert bob.get("/tracking/transactions").json()["transactions"] == []
        assert alice.delete("/tracking/transactions/bank/posted-1/override").status_code == 200
        assert feed(alice)["summaries"][0]["spending"] == "12.34"
        assert alice.post("/bank/disconnect",json={"connection_id":cid}).status_code == 200
        assert feed(alice)["transactions"] == []
        with appdb.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM app_transaction_overrides").fetchone()[0] == 0


def test_classification_is_not_sign_only():
    assert classify("INCOME","INCOME_WAGES",1000) == "income"
    assert classify("TRANSFER_IN", "TRANSFER_IN_CASH_ADVANCES_AND_LOANS", 1000) == "transfer"
    assert classify("TRANSFER_OUT",None,-200) == "transfer"
    assert classify("LOAN_PAYMENTS","LOAN_PAYMENTS_CAR_PAYMENT",-300) == "loan_payment"
    assert classify("LOAN_PAYMENTS","LOAN_PAYMENTS_CREDIT_CARD_PAYMENT",-300) == "card_payment"
    assert classify("OTHER","OTHER_REFUND",500) == "refund"
    assert classify(None,None,500) == "unclassified"
    assert classify(None,None,500,"Payment Received","credit", "credit card") == "card_payment"
    assert classify(None,None,-500) == "spending"
    assert amount_x100("0.10")+amount_x100("0.20") == 30
    assert amount_x100("1.000") == 100
    with pytest.raises(ValueError):
        amount_x100("1.001")


def test_additive_migration_preserves_old_transaction_and_is_repeatable(isolated):
    path = appdb._settings()[1]
    with sqlite3.connect(path) as db:
        db.row_factory = sqlite3.Row
        for statement in appdb.DDL:
            db.execute(statement)
        for statement in appdb.M3_DDL:
            db.execute(statement)
        for statement in appdb.M6_DDL:
            db.execute(statement)
        appdb._add_columns(db,False,appdb.M2_COLUMNS)
        appdb._add_columns(db,False,appdb.M3_COLUMNS)
        appdb._add_columns(db,False,appdb.M7_COLUMNS)
        db.execute("INSERT INTO app_users(id,email,password_hash,created_at) VALUES ('u1','old@example.test','hash',1)")
        db.execute("""INSERT INTO app_bank_connections(id,user_id,item_id,encrypted_token,status,created_at,updated_at)
            VALUES ('c1','u1','item','encrypted','connected',0,0)""")
        db.execute("""INSERT INTO app_bank_accounts(user_id,id,connection_id,name,currency,updated_at)
            VALUES ('u1','a1','c1','Checking','USD',0)""")
        db.execute("""INSERT INTO app_bank_transactions
            (user_id,id,connection_id,account_id,date,amount,amount_decimal,name,category,pending)
            VALUES ('u1','t1','c1','a1','2026-11-10',-10.1,'-10.10','Groceries','FOOD_AND_DRINK',0)""")
        db.executemany("INSERT INTO app_schema_migrations VALUES (?,0)",[(n,) for n in range(1,6)])
    appdb.initialize()
    with appdb.connect() as db:
        row = db.execute("SELECT amount_decimal,amount_x100,activity_type FROM app_bank_transactions WHERE id='t1'").fetchone()
        assert tuple(row) == ("-10.10",-1010,"spending")
        assert [r["version"] for r in db.execute("SELECT version FROM app_schema_migrations")] == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]
    appdb.initialize()
    with appdb.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM app_bank_transactions").fetchone()[0] == 1


def test_manual_balance_opening_position_income_payments_and_paired_transfer(isolated):
    """Balances include every signed entry, not merely cash-flow classifications."""
    with TestClient(main.app) as c:
        register(c, "balances")
        one = c.post("/tracking/accounts", json={"name": "Cash", "currency": "USD", "opening_balance": "1000.00"})
        assert one.status_code == 201, one.text
        cash = one.json()["id"]
        savings = create_account(c, "Savings")
        overdrawn = c.post("/tracking/accounts", json={"name": "Overdraft", "opening_balance": "-1.05"})
        assert overdrawn.status_code == 201, overdrawn.text
        overdraft_id = overdrawn.json()["id"]
        assert create_tx(c, cash, "50.01", "income").status_code == 201
        assert create_tx(c, cash, "-20.02", "spending").status_code == 201
        assert create_tx(c, cash, "10.00", "refund").status_code == 201
        assert create_tx(c, cash, "-5.00", "card_payment").status_code == 201
        assert create_tx(c, cash, "-2.00", "loan_payment").status_code == 201
        transfer = c.post("/tracking/transfers", json={"request_id": str(uuid.uuid4()),
            "from_account_id": cash, "to_account_id": savings,
            "amount": "125.00", "date": "2026-11-15", "name": "Savings"})
        assert transfer.status_code == 201, transfer.text
        data = {a["id"]: a for a in c.get("/tracking/accounts").json()["accounts"] if a["source"] == "manual"}
        assert data[cash]["opening_balance"] == "1000.00"
        assert data[cash]["balance"] == "907.99"  # 1000+50.01-20.02+10-5-2-125
        assert data[savings]["balance"] == "125.00"
        assert data[overdraft_id]["balance"] == "-1.05"
        assert data[cash]["balance_basis"] == "opening_plus_entries"
        # Moving money across owned accounts must not change combined tracked value.
        assert amount_x100(data[cash]["balance"]) + amount_x100(data[savings]["balance"]) == 103299
        assert c.patch(f"/tracking/accounts/{cash}", json={"opening_balance": "1500.00"}).status_code == 200
        changed = {a["id"]: a for a in c.get("/tracking/accounts").json()["accounts"]}
        assert changed[cash]["balance"] == "1407.99"
        assert feed(c)["summaries"][0]["income"] == "50.01"  # opening not counted as income
        export = c.post("/auth/privacy/export", json={"password": PASS})
        assert export.status_code == 200
        assert {a["id"]: a["opening_balance_x100"] for a in export.json()["manual_accounts"]}[cash] == 150000
        assert c.delete("/tracking/transfers/" + transfer.json()["transfer_id"]).status_code == 200
        result = {a["id"]: a for a in c.get("/tracking/accounts").json()["accounts"]}
        assert result[cash]["balance"] == "1532.99" and result[savings]["balance"] == "0.00"


def test_opening_balance_validation_isolation_and_legacy_default(isolated):
    with TestClient(main.app) as alice, TestClient(main.app) as bob:
        register(alice, "opening-a")
        register(bob, "opening-b")
        account = create_account(alice)
        assert alice.get("/tracking/accounts").json()["accounts"][0]["opening_balance"] == "0.00"
        assert bob.patch(f"/tracking/accounts/{account}",json={"opening_balance": "75.00"}).status_code == 404
        assert bob.get("/tracking/accounts").json()["accounts"] == []
        assert alice.patch(f"/tracking/accounts/{account}",json={"opening_balance": "-0.01"}).status_code == 200
        assert alice.get("/tracking/accounts").json()["accounts"][0]["balance"] == "-0.01"
        for invalid in ["nan", "1e3", "0.001", "99.999", "--10", "99999999999999999999999"]:
            assert alice.patch(f"/tracking/accounts/{account}",json={"opening_balance": invalid}).status_code == 422, invalid
        assert alice.post("/tracking/accounts",json={"name": "Invalid", "opening_balance": "-0.0001"}).status_code == 422
        assert alice.get("/tracking/accounts").json()["accounts"][0]["balance"] == "-0.01"
        alice.headers.pop("X-CSRF-Token")
        assert alice.patch(f"/tracking/accounts/{account}",json={"opening_balance": "1.00"}).status_code == 403
        # Both the new column and migration marker survive an idempotent reinitialize.
        with appdb.connect() as db:
            assert db.execute("SELECT opening_balance_x100 FROM app_manual_accounts WHERE id=?", (account,)).fetchone()[0] == -1
            assert [r[0] for r in db.execute("SELECT version FROM app_schema_migrations ORDER BY version")] == list(range(1,12))


def test_v7_migration_keeps_existing_manual_entries_and_assumes_zero_opening(isolated):
    """Upgrade a genuine v6-shaped database without deleting manual activity."""
    path = appdb._settings()[1]
    with sqlite3.connect(path) as db:
        db.row_factory = sqlite3.Row
        for statement in appdb.DDL:
            db.execute(statement)
        appdb._add_columns(db, False, appdb.M2_COLUMNS)
        appdb._add_columns(db, False, appdb.M3_COLUMNS)
        for statement in appdb.M3_DDL:
            db.execute(statement)
        for statement in appdb.M6_DDL:
            db.execute(statement)
        appdb._add_columns(db, False, appdb.M7_COLUMNS)
        for statement in appdb.M7_DDL:
            db.execute(statement)
        appdb._add_columns(db, False, appdb.P1_COLUMNS)
        for statement in appdb.P1_DDL:
            db.execute(statement)
        db.executemany("INSERT INTO app_schema_migrations VALUES (?,0)", [(i,) for i in range(1,7)])
        db.execute("INSERT INTO app_users(id,email,password_hash,created_at) VALUES('existing','existing@example.test','hash',1)")
        db.execute("""INSERT INTO app_manual_accounts(id,user_id,name,currency,created_at)
            VALUES('wallet','existing','Cash wallet','USD',1)""")
        db.execute("""INSERT INTO app_manual_transactions
            (id,user_id,request_id,account_id,date,amount_x100,currency,name,activity_type,created_at)
            VALUES('entry','existing','request','wallet','2026-11-15',-155,'USD','Coffee','spending',1)""")
    appdb.initialize()
    with appdb.connect() as db:
        account = db.execute("SELECT opening_balance_x100 FROM app_manual_accounts WHERE id='wallet'").fetchone()
        assert account["opening_balance_x100"] == 0
        assert db.execute("SELECT amount_x100 FROM app_manual_transactions WHERE id='entry'").fetchone()[0] == -155
        assert db.execute("SELECT COUNT(*) FROM app_schema_migrations").fetchone()[0] == 11

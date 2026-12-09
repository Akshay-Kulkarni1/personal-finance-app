"""Provider normalization, ingestion, authorization and nonpayment invariants."""
from datetime import date
import time

import pytest
from fastapi.testclient import TestClient
from cryptography.fernet import Fernet

import appdb
import bill_sources as sources
import bank
import main


@pytest.fixture
def client(monkeypatch,tmp_path):
    monkeypatch.setenv("APP_DB_PATH",str(tmp_path/"sources.sqlite"))
    monkeypatch.delenv("APP_DATABASE_URL",raising=False)
    monkeypatch.setenv("AHEAD_ENV","development")
    monkeypatch.setenv("AHEAD_DEMO_MODE","false")
    # Do not inherit SPINWHEEL_MOCK_MODE=true from local backend/.env in provider-contract tests.
    monkeypatch.setenv("SPINWHEEL_MOCK_MODE", "false")
    monkeypatch.setenv("AHEAD_ENCRYPTION_KEY",Fernet.generate_key().decode())
    monkeypatch.setenv("DEV_MAIL_OUTBOX",str(tmp_path/"mail"))
    with TestClient(main.app) as c:
        yield c


def user(c,email):
    r=c.post("/auth/register",json={"email":email,"password":"ValidPassw0rd-Its-A-Test!"})
    assert r.status_code==201, r.text
    c.headers["X-CSRF-Token"]=r.json()["csrf_token"]
    return r.json()["user"]["id"]


def record(provider,key,kind="confirmed",amount="44.12",due="2026-12-18"):
    return sources._record(provider,key,kind,"Utility",amount,due,"amount_due")


def test_actual_incomplete_predicted_are_independent():
    normal=sources.normalize_utility({"billing_summaries":[
        {"uid":"q1","billing_account_uid":"acct","base":{"amount_due":120.13,"amount_due_date":"2026-12-20T00:00:00+00:00","statement_date":"2026-11-18"}},
        {"uid":"q2","base":{"new_balance_amount":9000.00,"amount_due_date":"2026-12-22"}},
        {"uid":"q3","base":{"amount_due":0,"amount_due_date":None}}]},"link")
    assert normal[0]["kind"]=="confirmed" and normal[0]["amount_x100"]==12013
    assert normal[1]["kind"]=="incomplete" and normal[1]["amount_x100"] is None
    assert normal[2]["kind"]=="incomplete" and normal[2]["amount_x100"]==0
    assert all(x["amount_role"]=="amount_due" for x in normal)


def test_plaid_recurring_not_income_and_never_confirmed():
    data={"outflow_streams":[{"stream_id":"s1","description":"Netflix","average_amount":{"amount":16.35,"iso_currency_code":"USD"},"predicted_next_date":"2026-12-20"}],
          "inflow_streams":[{"stream_id":"i1","description":"Paycheck","average_amount":{"amount":2000}}]}
    rows=sources.normalize_recurring(data,"conn")
    assert len(rows)==1 and rows[0]["kind"]=="predicted"
    assert rows[0]["amount_x100"]==1635
    assert rows[0]["due_date"]=="2026-12-20"


def test_liabilities_minimum_not_statement_balance():
    rows=sources.normalize_liabilities({"accounts":[{"account_id":"c1","name":"Credit account"}],
        "liabilities":{"credit":[{"account_id":"c1","minimum_payment_amount":35.12,"last_statement_balance":10000,"next_payment_due_date":"2026-12-31"}],
                       "student":[{"account_id":"c2","minimum_payment_amount":None,"next_payment_due_date":"2026-12-14"}],
                       "mortgage":[{"account_id":"c3","next_monthly_payment":1275.01,"next_payment_due_date":"2027-01-01"}]}} ,"conn")
    assert [r["kind"] for r in rows]==["confirmed","incomplete","confirmed"]
    assert [r["amount_x100"] for r in rows]==[3512,None,127501]
    assert rows[0]["amount_role"]=="minimum_due"


def test_spinwheel_no_balance_as_due():
    rows=sources.normalize_spinwheel({"data":{"creditCards":[
        {"id":"card1","cardProfile":{"balance":4500},"statementSummary":{"minimumPaymentAmount":85.0,"dueDate":"2026-12-18"},"creditor":{"name":"Example Bank"}},
        {"id":"card2","balanceDetails":{"balance":4000},"statementSummary":{"dueDate":"2026-12-18"}}]}},"my-link")
    assert len(rows)==2
    assert rows[0]["kind"]=="confirmed" and rows[0]["amount_x100"]==8500
    assert rows[1]["kind"]=="incomplete" and rows[1]["amount_x100"] is None


def test_spinwheel_documented_card_id_and_issuer_shape():
    """Actual Spinwheel objects use creditCardId and creditor.originalName,
    not the generic id/name keys found in simpler synthetic examples.
    """
    rows = sources.normalize_spinwheel({"data": {"creditCards": [{
        "creditCardId": "card-actual", "displayName": "Daily Credit",
        "creditor": {"originalName": "Example Bank"},
        "balanceDetails": {"outstandingBalance": 4300},
        "statementSummary": {"minimumPaymentAmount": 95.33,
                             "dueDate": "2026-12-24T00:00:00.000Z",
                             "statementDateWithFormat": {"value": "2026-11-25"}},
    }] }}, "connection-1")
    assert len(rows) == 1
    assert rows[0]["external_key"] == "connection-1:creditCards:card-actual"
    assert rows[0]["kind"] == "confirmed"
    assert rows[0]["payee"] == "Daily Credit"
    assert rows[0]["amount_x100"] == 9533
    assert rows[0]["statement_date"] == "2026-11-25"


def test_spinwheel_only_balance_without_minimum_payment_stays_incomplete():
    rows = sources.normalize_spinwheel({"data": {"autoLoans": [{
        "autoLoanId": "auto1", "balanceDetails": {"outstandingBalance": 9300},
        "statementSummary": {"dueDate": "2026-12-24"},
    }] }}, "connection-2")
    assert len(rows) == 1
    assert rows[0]["kind"] == "incomplete"
    assert rows[0]["amount_x100"] is None


def test_no_unauthenticated_access_or_provider_sync_without_bank(client):
    assert client.get("/bills/sources/feed").status_code==401
    assert client.get("/bills/sources").status_code==401
    user(client,"source-auth@example.test")
    assert client.get("/bills/sources/feed").json()=={
        "confirmed":[],"predicted":[],"incomplete":[],"history":[],"manual":[],
        "truncated": {"confirmed":False,"predicted":False,"incomplete":False,
                      "history":False,"manual":False}, "payments_enabled":False}
    assert client.post("/bills/sources/plaid/recurring/sync",json={"connection_id":"other"}).status_code==404
    client.headers.pop("X-CSRF-Token")
    assert client.post("/bills/sources/spinwheel/connect",json={"consent":True,"phone_number":"+14155552671","date_of_birth":"1990-02-01"}).status_code==403


def test_repeated_ingestion_is_idempotent_and_user_scoped(client):
    uid=user(client,"source-ingest@example.test")
    with appdb.connect() as db:
        link=sources._upsert_link(db,uid,"utilityapi","form_a","connected","sandbox")
        assert sources._save(db,uid,link,"utilityapi",[record("utilityapi","a"),record("utilityapi","b")])==2
        assert sources._save(db,uid,link,"utilityapi",[record("utilityapi","a",amount="12.00")])==1
        assert appdb.execute(db,"SELECT COUNT(*) AS n FROM app_bill_source_records WHERE user_id=?",(uid,)).fetchone()["n"]==2
    feed=client.get("/bills/sources/feed").json()
    assert len(feed["confirmed"])==1 and feed["confirmed"][0]["amount"]=="12.00"
    assert feed["confirmed"][0]["sandbox"] is True
    # No bank transaction and no manual occurrence generated.
    with appdb.connect() as db:
        for table in ("app_bank_transactions","app_bill_occurrences"):
            assert appdb.execute(db,f"SELECT COUNT(*) AS n FROM {table} WHERE user_id=?",(uid,)).fetchone()["n"]==0
    other=TestClient(main.app)
    try:
        user(other,"source-other@example.test")
        assert other.get("/bills/sources/feed").json()["confirmed"]==[]
        linkid=client.get("/bills/sources").json()["connections"][0]["id"]
        assert other.post("/bills/sources/utilityapi/sync",json={"connection_id":linkid}).status_code==404
        assert other.delete("/bills/sources/"+linkid).status_code==404
    finally:
        other.close()


def test_records_preserved_on_failed_sync(client,monkeypatch):
    uid=user(client,"failure@example.test")
    with appdb.connect() as db:
        link=sources._upsert_link(db,uid,"utilityapi","form_a","connected","sandbox")
        sources._save(db,uid,link,"utilityapi",[record("utilityapi","bill_a")])
    monkeypatch.setattr(sources,"_utility",lambda *a,**kw: (_ for _ in ()).throw(Exception("down")))
    # An upstream exception does not erase existing data.
    with pytest.raises(Exception):
        sources.sync_utility(sources.SourceLink(connection_id=link),{"id":uid})
    assert len(client.get("/bills/sources/feed").json()["confirmed"])==1


def test_utility_owned_authorization_not_cross_user(client,monkeypatch):
    uid=user(client,"utility-owner@example.test")
    with appdb.connect() as db:
        link=sources._upsert_link(db,uid,"utilityapi","formA","awaiting_authorization","sandbox")
    requested=[]
    def fake(method,path,json_body=None,params=None):
        requested.append((path,params))
        if path=="/authorizations":
            return {"authorizations":[{"uid":"mine","form_uid":"formA","is_test":True,"is_revoked":False}]}
        if path=="/bills":
            return {"bills": []}
        return {"billing_summaries":[{"uid":"bill","authorization_uid":"mine","base":{"amount_due":40.01,"amount_due_date":"2026-12-20"}}]}
    monkeypatch.setattr(sources,"_utility",fake)
    res=client.post("/bills/sources/utilityapi/sync",json={"connection_id":link})
    assert res.status_code==200,res.text
    assert requested==[("/authorizations",{"forms":"formA","limit":100}),
                       ("/bills",{"authorizations":"mine","limit":100,"order":"latest_first"}),
                       ("/accounting/billing-summaries",{"authorizations":"mine"})]
    assert client.get("/bills/sources/feed").json()["confirmed"][0]["sandbox"] is True


def test_utility_revoke_before_delete(client,monkeypatch):
    uid=user(client,"utility-revoke@example.test")
    with appdb.connect() as db:
        link=sources._upsert_link(db,uid,"utilityapi","formB","connected","sandbox")
        sources._save(db,uid,link,"utilityapi",[record("utilityapi","fact")])
    operations=[]
    def fake(method,path,json_body=None,params=None):
        operations.append((method,path))
        if path=="/authorizations":
            return {"authorizations":[{"uid":"au1","form_uid":"formB"}]}
        return {"uid":"au1","form_uid":"formB","is_revoked":True}
    monkeypatch.setattr(sources,"_utility",fake)
    response=client.delete("/bills/sources/"+link)
    assert response.status_code==200,response.text
    assert operations==[("GET","/authorizations"),("POST","/authorizations/au1/revoke"),
                       ("GET","/authorizations/au1")]
    assert client.get("/bills/sources/feed").json()["confirmed"]==[]


def test_spinwheel_consent_and_bureau_rate_limit(client,monkeypatch):
    uid=user(client,"spinwheel-owner@example.test")
    assert client.post("/bills/sources/spinwheel/connect",json={"phone_number":"+14155552671","date_of_birth":"1990-02-01","consent":False}).status_code==422
    calls=[]
    def fake(method,path,data=None,params=None):
        calls.append((method,path))
        if path=="/users/connect/sms":
            return {"userId":"valid_user"}
        if path.endswith("/debtProfile"):
            return {"data":{"creditCards":[{"id":"c","statementSummary":{"minimumPaymentAmount":55,"dueDate":"2026-12-17"}}]}}
        return {"status":"connected"}
    monkeypatch.setenv("SPINWHEEL_API_KEY","sandbox-only")
    monkeypatch.setattr(sources,"_spinwheel",fake)
    started=client.post("/bills/sources/spinwheel/connect",json={"phone_number":"+14155552671","date_of_birth":"1990-02-01","consent":True})
    assert started.status_code==201,started.text
    link=started.json()["connection_id"]
    assert client.post("/bills/sources/spinwheel/profile",json={"connection_id":link}).status_code==409
    assert client.post("/bills/sources/spinwheel/verify",json={"connection_id":link,"code":"123456"}).status_code==200
    ok=client.post("/bills/sources/spinwheel/profile",json={"connection_id":link})
    assert ok.status_code==200,ok.text
    assert client.post("/bills/sources/spinwheel/profile",json={"connection_id":link}).status_code==429
    assert client.get("/bills/sources/feed").json()["confirmed"][0]["amount"]=="55.00"
    assert calls.count(("POST","/users/valid_user/debtProfile"))==1
    assert "phone_number" not in str(client.get("/bills/sources").json())


def test_privacy_export_and_delete_blocked_until_provider_removed(client,monkeypatch):
    uid=user(client,"source-privacy@example.test")
    with appdb.connect() as db:
        link=sources._upsert_link(db,uid,"spinwheel","provideruid","connected","sandbox")
        sources._save(db,uid,link,"spinwheel",[record("spinwheel","item")])
    export=client.post("/auth/privacy/export",json={"password":"ValidPassw0rd-Its-A-Test!"})
    assert export.status_code==200
    data=export.json()
    assert len(data["bill_source_records"])==1 and len(data["bill_source_links"])==1
    assert "provideruid" not in str(data["bill_source_links"])
    assert client.post("/auth/privacy/delete",json={"password":"ValidPassw0rd-Its-A-Test!"}).status_code==409
    monkeypatch.setattr(sources,"_spinwheel",lambda *args,**kwargs:{"ok":True})
    assert client.delete("/bills/sources/"+link).status_code==200
    assert client.post("/auth/privacy/delete",json={"password":"ValidPassw0rd-Its-A-Test!"}).status_code==200


def test_utility_history_is_separate_and_never_amount_due():
    docs = {"bills": [{
        "uid": "historic-1", "utility": "DEMO", "base": {
            "bill_total_cost": 94.27,
            "bill_start_date": "2026-07-01T00:00:00Z",
            "bill_end_date": "2026-07-31T00:00:00Z",
            "billing_account": "DEMO-ACCOUNT",
        }
    }]}
    rows = sources.normalize_utility_history(docs, "link")
    assert len(rows) == 1
    assert rows[0]["kind"] == "history"
    assert rows[0]["amount_x100"] == 9427
    assert rows[0]["due_date"] is None
    assert rows[0]["statement_date"] == "2026-07-31"
    assert rows[0]["amount_role"] == "historical_bill_total"


def test_demo_utility_history_visible_after_sync_not_confirmed(client, monkeypatch):
    uid = user(client, "demo-history@example.test")
    with appdb.connect() as db:
        link = sources._upsert_link(db, uid, "utilityapi", "ourForm", "awaiting_authorization", "sandbox")

    calls = []
    def fake(method, path, json_body=None, params=None):
        calls.append((method,path,params))
        if path == "/authorizations":
            return {"authorizations": [
                {"uid": "ours", "form_uid": "ourForm", "is_test": True, "utility": "DEMO"}]}
        if path == "/accounting/billing-summaries":
            return {"billing_summaries": []}
        if path == "/meters/test_meter":
            return {"uid":"test_meter", "authorization_uid":"ours"}
        if path == "/bills":
            return {"bills": [{"uid": "h1", "authorization_uid": "ours", "meter_uid": "test_meter", "utility": "DEMO", "base": {
                "bill_total_cost": 108.12, "bill_end_date": "2025-12-31"}}]}
        raise AssertionError(path)
    monkeypatch.setattr(sources, "_utility", fake)
    r = client.post("/bills/sources/utilityapi/sync", json={"connection_id": link})
    assert r.status_code == 200, r.text
    assert r.json()["history"] == 1
    assert r.json()["confirmed"] == 0
    feed = client.get("/bills/sources/feed").json()
    assert feed["confirmed"] == [] and feed["predicted"] == []
    assert feed["history"][0]["amount"] == "108.12"
    assert feed["history"][0]["due_date"] is None
    assert feed["history"][0]["sandbox"] is True
    assert len([x for x in calls if x[1] == "/bills"]) == 1
    assert not any(x[1] == "/accounting/billing-summaries" for x in calls)
    # A refresh keeps the source idempotent.
    assert client.post("/bills/sources/utilityapi/sync",json={"connection_id": link}).status_code == 200
    assert len(client.get("/bills/sources/feed").json()["history"]) == 1
    with appdb.connect() as db:
        assert appdb.execute(db,"SELECT COUNT(*) n FROM app_bank_transactions WHERE user_id=?", (uid,)).fetchone()["n"] == 0


def test_spinwheel_sms_connect_includes_documented_consent_metadata(client, monkeypatch):
    user(client, "spinwheel-connect-contract@example.test")
    captured = []

    def fake(method, path, data=None, params=None):
        captured.append((method, path, data))
        return {"data": {"userId": "spinwheel-sandbox-user"}}

    monkeypatch.setattr(sources, "_spinwheel", fake)
    result = client.post("/bills/sources/spinwheel/connect", json={
        "phone_number": "+14155552671",
        "date_of_birth": "1967-06-08",  # documented sandbox scenario
        "consent": True,
    })
    assert result.status_code == 201, result.text
    assert result.json()["verification_required"] is True
    assert len(captured) == 1
    method, path, payload = captured[0]
    assert (method, path) == ("POST", "/users/connect/sms")
    assert payload["phoneNumber"] == "+14155552671"
    assert payload["dateOfBirth"] == "1967-06-08"
    assert payload["audit"]["tosVersion"] == "v1.1"
    assert payload["audit"]["tosLanguage"] == "en"
    assert payload["audit"]["consentType"] == "WRITTEN"
    assert payload["audit"]["consentTimestamp"]
    assert payload["extUserId"]
    assert "+14155552671" not in str(client.get("/bills/sources").json())


def test_spinwheel_rejected_sms_has_actionable_but_redacted_error(client, monkeypatch):
    import httpx

    user(client, "spinwheel-connect-error@example.test")

    class FailedClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def request(self, *args, **kwargs):
            return httpx.Response(400, json={
                "status": {"messages": [{"desc": "Error for private-phone 14155552671"}]}
            })

    monkeypatch.setenv("SPINWHEEL_API_KEY", "not-a-real-key")
    monkeypatch.setenv("SPINWHEEL_ENV", "sandbox")
    monkeypatch.setattr(sources.httpx, "Client", FailedClient)
    response = client.post("/bills/sources/spinwheel/connect", json={
        "phone_number": "+14155552671", "date_of_birth": "1967-06-08", "consent": True,
    })
    assert response.status_code == 400, response.text
    assert "sandbox test date of birth" in response.json()["detail"]
    assert "private-phone" not in response.text
    assert "14155552671" not in response.text


def test_spinwheel_mock_full_consent_otp_profile_refresh_delete(client, monkeypatch):
    """The full authenticated flow is exercised without a vendor key or network."""
    import httpx

    monkeypatch.setenv("SPINWHEEL_MOCK_MODE", "true")
    monkeypatch.setenv("SPINWHEEL_ENV", "sandbox")
    monkeypatch.delenv("SPINWHEEL_API_KEY", raising=False)
    monkeypatch.setattr(httpx, "Client", lambda *a, **kw: pytest.fail("Mock called external HTTP"))

    uid = user(client, "spinwheel-mock-owner@example.test")
    overview = client.get("/bills/sources").json()
    assert overview["spinwheel_mock"] is True
    assert overview["configured"]["spinwheel"] is True
    payload = {"phone_number": "+15555550123", "date_of_birth": "1990-01-01", "consent": True}
    assert client.post("/bills/sources/spinwheel/connect", json={**payload, "consent": False}).status_code == 422
    connected = client.post("/bills/sources/spinwheel/connect", json=payload)
    assert connected.status_code == 201, connected.text
    link = connected.json()["connection_id"]
    assert connected.json()["verification_required"] is True
    overview = client.get("/bills/sources").json()
    assert overview["connections"][0]["state"] == "awaiting_verification"
    assert overview["connections"][0]["environment"] == "mock"
    assert "+15555550123" not in str(overview)
    assert "1990-01-01" not in str(overview)

    assert client.post("/bills/sources/spinwheel/verify", json={"connection_id": link, "code": "999999"}).status_code == 422
    assert client.post("/bills/sources/spinwheel/profile", json={"connection_id": link}).status_code == 409
    assert client.post("/bills/sources/spinwheel/verify", json={"connection_id": link, "code": "000000"}).status_code == 200
    assert client.post("/bills/sources/spinwheel/verify", json={"connection_id": link, "code": "000000"}).status_code == 409

    loaded = client.post("/bills/sources/spinwheel/profile", json={"connection_id": link})
    assert loaded.status_code == 200, loaded.text
    assert loaded.json()["synced"] == 3
    feed = client.get("/bills/sources/feed").json()
    assert len(feed["confirmed"]) == 2 and len(feed["incomplete"]) == 1
    assert feed["predicted"] == feed["history"] == feed["manual"] == []
    assert {r["amount"] for r in feed["confirmed"]} == {"45.67", "210.25"}
    assert all(r["sandbox"] and r["provider"] == "spinwheel" for r in feed["confirmed"])
    assert feed["incomplete"][0]["amount"] is None
    assert client.post("/bills/sources/spinwheel/profile", json={"connection_id": link}).status_code == 429
    assert client.post("/bills/sources/spinwheel/sync", json={"connection_id": link}).json()["synced"] == 3
    assert len(client.get("/bills/sources/feed").json()["confirmed"]) == 2
    with appdb.connect() as c:
        assert appdb.execute(c, "SELECT COUNT(*) AS n FROM app_bank_transactions WHERE user_id=?", (uid,)).fetchone()["n"] == 0
        assert appdb.execute(c, "SELECT COUNT(*) AS n FROM app_bill_occurrences WHERE user_id=?", (uid,)).fetchone()["n"] == 0

    result = client.delete("/bills/sources/" + link)
    assert result.status_code == 200 and result.json() == {"deleted": True, "provider_revoked": False}
    assert client.get("/bills/sources/feed").json()["confirmed"] == []
    assert client.get("/bills/sources").json()["connections"] == []


def test_spinwheel_mock_user_isolation_and_switch_to_live_is_safe(client, monkeypatch):
    monkeypatch.setenv("SPINWHEEL_MOCK_MODE", "true")
    monkeypatch.setenv("SPINWHEEL_ENV", "sandbox")
    user(client, "spinwheel-mock-creator@example.test")
    result = client.post("/bills/sources/spinwheel/connect", json={
        "phone_number": "+15555550123", "date_of_birth": "1990-01-01", "consent": True})
    link = result.json()["connection_id"]

    with TestClient(main.app) as other:
        user(other, "spinwheel-mock-other@example.test")
        for path in ("verify", "profile", "sync"):
            payload = {"connection_id": link}
            if path == "verify":
                payload["code"] = "000000"
            assert other.post("/bills/sources/spinwheel/" + path, json=payload).status_code == 404
        assert other.delete("/bills/sources/" + link).status_code == 404
        assert other.get("/bills/sources/feed").json()["confirmed"] == []

    monkeypatch.setenv("SPINWHEEL_MOCK_MODE", "false")
    monkeypatch.setenv("SPINWHEEL_API_KEY", "not-a-real-key")
    assert client.post("/bills/sources/spinwheel/verify", json={"connection_id": link, "code": "000000"}).status_code == 409
    assert client.delete("/bills/sources/" + link).status_code == 409

    monkeypatch.setenv("SPINWHEEL_MOCK_MODE", "true")
    assert client.delete("/bills/sources/" + link).status_code == 200


def test_spinwheel_mock_refuses_production_and_production_provider_env(client, monkeypatch):
    monkeypatch.setenv("SPINWHEEL_MOCK_MODE", "true")
    monkeypatch.setenv("SPINWHEEL_ENV", "production")
    user(client, "spinwheel-mock-blocked@example.test")
    payload = {"phone_number": "+15555550123", "date_of_birth": "1990-01-01", "consent": True}
    assert client.get("/bills/sources").json()["spinwheel_mock"] is False
    assert client.post("/bills/sources/spinwheel/connect", json=payload).status_code == 503
    monkeypatch.setenv("SPINWHEEL_ENV", "sandbox")
    monkeypatch.setenv("AHEAD_ENV", "production")
    assert client.post("/bills/sources/spinwheel/connect", json=payload).status_code == 503
    assert client.get("/bills/sources").json()["connections"] == []


def test_large_utility_history_cannot_crowd_out_confirmed_or_predicted(client):
    """Independent bounds prevent historical charges masking payable bills."""
    from datetime import timedelta

    uid = user(client, "feed-bounds@example.test")
    history = [sources._record(
        "utilityapi", f"demo-history-{i}", "history", "DEMO electricity",
        str(i + 1), None, "historical_bill_total",
        statement=(date(2025, 1, 1) + timedelta(days=i)).isoformat(),
    ) for i in range(315)]
    obligations = [record("utilityapi", f"payable-{i}", amount=f"{i + 10}.00") for i in range(2)]
    forecast = [record("plaid_recurring", "forecast", "predicted", "21.05", "2026-12-15")]
    with appdb.connect() as db:
        ulink = sources._upsert_link(db, uid, "utilityapi", "test-form", "connected", "sandbox")
        plink = sources._upsert_link(db, uid, "plaid_recurring", "test-item", "connected", "sandbox")
        assert sources._save(db, uid, ulink, "utilityapi", history + obligations) == 317
        assert sources._save(db, uid, plink, "plaid_recurring", forecast) == 1

    payload = client.get("/bills/sources/feed").json()
    assert len(payload["history"]) == 300
    assert payload["truncated"]["history"] is True
    assert payload["history"][0]["statement_date"] == "2025-11-11"
    assert len(payload["confirmed"]) == 2
    assert len(payload["predicted"]) == 1
    assert all(not payload["truncated"][key] for key in ("confirmed", "predicted", "incomplete", "manual"))
    assert "total_due" not in payload
    assert "combined_total" not in payload
    # The feed is a read-only view; bill syncing may not mutate bank cash flow.
    with appdb.connect() as db:
        assert appdb.execute(db, "SELECT COUNT(*) AS n FROM app_bank_transactions WHERE user_id=?", (uid,)).fetchone()["n"] == 0


def test_hidden_observation_stays_hidden_after_sync(client):
    """User overrides survive provider refresh and stay scoped to the owner."""
    uid = user(client, "hidden-owner@example.test")
    with appdb.connect() as db:
        link = sources._upsert_link(db, uid, "plaid_recurring", "hidden-item", "connected", "sandbox")
        sources._save(db, uid, link, "plaid_recurring", [record("plaid_recurring", "same", "predicted")])
    item_id = client.get("/bills/sources/feed").json()["predicted"][0]["id"]
    assert client.patch(f"/bills/sources/records/{item_id}", json={"hidden": True}).status_code == 200
    with appdb.connect() as db:
        sources._save(db, uid, link, "plaid_recurring", [record("plaid_recurring", "same", "predicted", amount="99.00")])
    assert client.get("/bills/sources/feed").json()["predicted"] == []
    with TestClient(main.app) as other:
        user(other, "hidden-other@example.test")
        assert other.patch(f"/bills/sources/records/{item_id}", json={"hidden": False}).status_code == 404
    assert client.patch(f"/bills/sources/records/{item_id}", json={"hidden": False}).status_code == 200
    assert client.get("/bills/sources/feed").json()["predicted"][0]["amount"] == "99.00"


# Historical collection is a *separate*, potentially billable provider action.
# These tests reproduce the original failure: two DEMO authorizations on one
# token, only one of which belongs to the Ahead-created form.
def utility_fake(form="our_form", activated=False, count=0, meter_ids=("ours_meter",)):
    calls = []

    def api(method, path, json_body=None, params=None):
        calls.append((method, path, json_body, params))
        if path == "/authorizations":
            all_auths = [
                {"uid": "other_auth", "form_uid": "other_form", "utility": "DEMO", "is_test": True},
                {"uid": "our_auth", "form_uid": form, "utility": "DEMO", "is_test": True},
            ]
            return {"authorizations": [a for a in all_auths if not params or a["form_uid"] == params.get("forms")]}
        if path == "/authorizations/our_auth/revoke" or path == "/authorizations/our_auth":
            return {"uid":"our_auth", "form_uid":form, "is_revoked":True}
        if path == "/meters":
            assert params["authorizations"] == "our_auth"
            return {"meters": [{"uid": mid} for mid in meter_ids]}
        if path == "/meters/historical-collection":
            return {"success": True, "meters": json_body["meters"],
                    "collection_duration": json_body["collection_duration"]}
        if path.startswith("/meters/"):
            mid = path.split("/")[-1]
            return {"uid": mid, "authorization_uid": "our_auth", "utility": "DEMO",
                    "is_activated": activated, "bill_count": count, "status": "updated"}
        if path == "/bills":
            return {"bills": [{"uid": f"bill-{i}", "authorization_uid":"our_auth",
                "meter_uid": meter_ids[0], "utility": "DEMO", "base": {
                "bill_total_cost": 100 + i, "bill_end_date": "2026-12-01"}} for i in range(count)]}
        raise AssertionError(path)

    return api, calls


def test_utility_status_only_looks_up_our_form_and_actual_meter(client, monkeypatch):
    owner = user(client, "utility-status@example.test")
    with appdb.connect() as db:
        link = sources._upsert_link(db, owner, "utilityapi", "our_form", "awaiting_authorization", "sandbox")
    fake, calls = utility_fake()
    monkeypatch.setattr(sources, "_utility", fake)
    response = client.get("/bills/sources/utilityapi/status", params={"connection_id": link})
    assert response.status_code == 200, response.text
    status = response.json()
    assert status["authorized"] is True
    assert status["meters"] == [{"meter_id": "ours_meter", "utility": "DEMO", "demo": True,
                                 "state": "needs_collection", "bill_count": 0, "can_collect": True}]
    assert ("GET", "/meters", None, {"authorizations": "our_auth"}) in calls
    assert not any(call[1] == "/meters" and call[3] == {"authorizations": "other_auth"} for call in calls)
    assert not any(call[0] == "POST" for call in calls)


def test_utility_collection_rejects_foreign_meter_and_requires_consent(client, monkeypatch):
    owner = user(client, "utility-foreign-meter@example.test")
    with appdb.connect() as db:
        link = sources._upsert_link(db, owner, "utilityapi", "our_form", "connected", "sandbox")
    fake, calls = utility_fake()
    monkeypatch.setattr(sources, "_utility", fake)
    endpoint = "/bills/sources/utilityapi/collect-history"
    assert client.post(endpoint, json={"connection_id": link, "meter_id": "ours_meter", "consent": False}).status_code == 422
    assert client.post(endpoint, json={"connection_id": link, "meter_id": "other_meter", "consent": True}).status_code == 404
    assert not any(c[1] == "/meters/historical-collection" for c in calls)


def test_utility_demo_collection_at_most_once_and_history_import(client, monkeypatch):
    owner = user(client, "utility-collect@example.test")
    with appdb.connect() as db:
        link = sources._upsert_link(db, owner, "utilityapi", "our_form", "awaiting_authorization", "sandbox")
        assert appdb.execute(db, "SELECT COUNT(*) n FROM app_schema_migrations WHERE version=10").fetchone()["n"] == 1
    fake, calls = utility_fake()
    monkeypatch.setattr(sources, "_utility", fake)
    endpoint = "/bills/sources/utilityapi/collect-history"
    payload = {"connection_id": link, "meter_id": "ours_meter", "consent": True}
    first = client.post(endpoint, json=payload)
    assert first.status_code == 200, first.text
    assert first.json() == {"accepted": True, "demo": True, "duration_months": 12}
    assert client.post(endpoint, json=payload).status_code == 409
    posts = [c for c in calls if c[1] == "/meters/historical-collection"]
    assert len(posts) == 1 and posts[0][2] == {"meters": ["ours_meter"], "collection_duration": 12}
    assert client.get("/bills/sources/utilityapi/status", params={"connection_id": link}).json()["meters"][0]["state"] == "collecting"
    with appdb.connect() as db:
        attempt = appdb.execute(db, "SELECT * FROM app_utility_meter_collections WHERE user_id=?", (owner,)).fetchone()
        assert attempt["authorization_uid"] == "our_auth" and attempt["meter_uid"] == "ours_meter"
        assert attempt["consent_at"] and attempt["state"] == "accepted"
    loaded, _ = utility_fake(activated=True, count=12)
    monkeypatch.setattr(sources, "_utility", loaded)
    meter = client.get("/bills/sources/utilityapi/status", params={"connection_id": link}).json()["meters"][0]
    assert meter["state"] == "ready" and meter["bill_count"] == 12
    assert meter["can_collect"] is False
    synced = client.post("/bills/sources/utilityapi/sync", json={"connection_id": link})
    assert synced.status_code == 200, synced.text
    assert synced.json()["history"] == 12 and synced.json()["confirmed"] == 0
    feed = client.get("/bills/sources/feed").json()
    assert len(feed["history"]) == 12 and feed["confirmed"] == []
    assert client.post("/bills/sources/utilityapi/sync", json={"connection_id": link}).status_code == 200
    assert len(client.get("/bills/sources/feed").json()["history"]) == 12


def test_utility_collection_uncertain_response_is_never_retried(client, monkeypatch):
    from fastapi import HTTPException
    owner = user(client, "utility-uncertain@example.test")
    with appdb.connect() as db:
        link = sources._upsert_link(db, owner, "utilityapi", "our_form", "connected", "sandbox")
    fake, calls = utility_fake()
    def fails(method, path, json_body=None, params=None):
        if path == "/meters/historical-collection":
            calls.append((method, path, json_body, params))
            raise HTTPException(502, "Simulated lost provider response")
        return fake(method, path, json_body, params)
    monkeypatch.setattr(sources, "_utility", fails)
    payload = {"connection_id": link, "meter_id": "ours_meter", "consent": True}
    endpoint = "/bills/sources/utilityapi/collect-history"
    assert client.post(endpoint, json=payload).status_code == 502
    assert client.post(endpoint, json=payload).status_code == 409
    assert len([c for c in calls if c[1] == "/meters/historical-collection"]) == 1
    meter = client.get("/bills/sources/utilityapi/status", params={"connection_id": link}).json()["meters"][0]
    assert meter["state"] == "needs_review" and meter["can_collect"] is False
    with appdb.connect() as db:
        assert appdb.execute(db, "SELECT state FROM app_utility_meter_collections WHERE user_id=?",(owner,)).fetchone()["state"] == "uncertain"


def test_utility_real_collection_requires_operator_flag(client, monkeypatch):
    owner = user(client, "utility-real@example.test")
    with appdb.connect() as db:
        link = sources._upsert_link(db, owner, "utilityapi", "live_form", "awaiting_authorization", "provider")
    fake, calls = utility_fake(form="live_form")
    def live(method,path,json_body=None,params=None):
        result = fake(method,path,json_body,params)
        if path == "/authorizations":
            result["authorizations"][-1].update({"utility":"PG&E","is_test":False})
        elif path.startswith("/meters/"):
            result["utility"]="PG&E"
            result["base"] = {"service_identifier": "TEST-SERVICE-A"}
        return result
    monkeypatch.setattr(sources, "_utility", live)
    monkeypatch.delenv("UTILITYAPI_ENABLE_REAL_COLLECTION", raising=False)
    endpoint = "/bills/sources/utilityapi/collect-history"
    payload={"connection_id":link,"meter_id":"ours_meter","consent":True}
    assert client.post(endpoint,json=payload).status_code == 403
    assert not any(c[1] == "/meters/historical-collection" for c in calls)
    status=client.get("/bills/sources/utilityapi/status",params={"connection_id":link}).json()
    assert status["meters"][0]["can_collect"] is False
    monkeypatch.setenv("UTILITYAPI_ENABLE_REAL_COLLECTION", "true")
    assert client.post(endpoint,json=payload).status_code == 403
    monkeypatch.setenv("UTILITYAPI_REAL_COLLECTION_OPERATOR_APPROVED", "true")
    monkeypatch.setenv("UTILITYAPI_REAL_METER_HMAC_KEY", "test-only-stable-utility-identity-key-1234")
    assert client.post(endpoint,json=payload).status_code == 200
    assert len([c for c in calls if c[1]=="/meters/historical-collection"])==1


def test_utility_multiple_meters_collection_only_selected(client,monkeypatch):
    owner=user(client,"utility-multimeter@example.test")
    with appdb.connect() as db:
        link=sources._upsert_link(db,owner,"utilityapi","our_form","connected","sandbox")
    fake,calls=utility_fake(meter_ids=("meter_one","meter_two"))
    monkeypatch.setattr(sources,"_utility",fake)
    result=client.post("/bills/sources/utilityapi/collect-history",json={"connection_id":link,"meter_id":"meter_two","consent":True})
    assert result.status_code==200,result.text
    assert [c[2]["meters"] for c in calls if c[1]=="/meters/historical-collection"]==[["meter_two"]]
    status=client.get("/bills/sources/utilityapi/status",params={"connection_id":link}).json()
    assert [m["state"] for m in status["meters"]]==["needs_collection","collecting"]


def test_utility_pagination_rejects_foreign_next_and_preserves_snapshot(client,monkeypatch):
    owner=user(client,"utility-pagination@example.test")
    with appdb.connect() as db:
        link=sources._upsert_link(db,owner,"utilityapi","our_form","connected","sandbox")
        sources._save(db,owner,link,"utilityapi",[record("utilityapi","prior")])
    fake,_=utility_fake()
    def malicious(method,path,json_body=None,params=None):
        if path=="/bills":
            return {"bills":[],"next":"https://evil.example/api/v2/bills?after=anything"}
        return fake(method,path,json_body,params)
    monkeypatch.setattr(sources,"_utility",malicious)
    result=client.post("/bills/sources/utilityapi/sync",json={"connection_id":link})
    assert result.status_code==502
    assert len(client.get("/bills/sources/feed").json()["confirmed"])==1


def test_utility_full_pagination_imports_all_bills(client,monkeypatch):
    owner=user(client,"utility-full-pagination@example.test")
    with appdb.connect() as db:
        link=sources._upsert_link(db,owner,"utilityapi","our_form","connected","sandbox")
    fake,_=utility_fake()
    def paginated(method,path,json_body=None,params=None):
        if path=="/bills":
            after=params.get("after")
            n=2 if after else 1
            return {"bills":[{"uid":f"bill{n}","authorization_uid":"our_auth", "meter_uid":"ours_meter",
                                 "utility":"DEMO","base":{"bill_total_cost":n}}],
                    "next":None if after else "https://utilityapi.com/api/v2/bills?authorizations=our_auth&after=page2"}
        return fake(method,path,json_body,params)
    monkeypatch.setattr(sources,"_utility",paginated)
    result=client.post("/bills/sources/utilityapi/sync",json={"connection_id":link})
    assert result.status_code==200,result.text
    assert result.json()["history"]==2


def test_utility_collection_cascades_and_privacy_export(client,monkeypatch):
    owner=user(client,"utility-privacy@example.test")
    with appdb.connect() as db:
        link=sources._upsert_link(db,owner,"utilityapi","our_form","connected","sandbox")
    fake,_=utility_fake()
    monkeypatch.setattr(sources,"_utility",fake)
    assert client.post("/bills/sources/utilityapi/collect-history",json={"connection_id":link,"meter_id":"ours_meter","consent":True}).status_code==200
    export=client.post("/auth/privacy/export",json={"password":"ValidPassw0rd-Its-A-Test!"})
    assert export.status_code==200
    entries=export.json()["utility_meter_collections"]
    assert len(entries)==1 and entries[0]["duration_months"]==12
    assert "ours_meter" not in str(entries) and "our_auth" not in str(entries)
    assert client.delete("/bills/sources/"+link).status_code==200
    with appdb.connect() as db:
        assert appdb.execute(db,"SELECT COUNT(*) n FROM app_utility_meter_collections WHERE user_id=?",(owner,)).fetchone()["n"]==0


def test_utility_cross_authorization_bill_rejected(client,monkeypatch):
    owner=user(client,"utility-cross-bill@example.test")
    with appdb.connect() as db:
        link=sources._upsert_link(db,owner,"utilityapi","our_form","connected","sandbox")
        sources._save(db,owner,link,"utilityapi",[record("utilityapi","old_safe")])
    fake,_=utility_fake()
    def malicious(method,path,json_body=None,params=None):
        if path=="/bills":
            return {"bills":[{"uid":"foreign_bill","authorization_uid":"other_auth","utility":"DEMO",
                              "base":{"bill_total_cost":123}}]}
        return fake(method,path,json_body,params)
    monkeypatch.setattr(sources,"_utility",malicious)
    result=client.post("/bills/sources/utilityapi/sync",json={"connection_id":link})
    assert result.status_code==502,result.text
    feed=client.get("/bills/sources/feed").json()
    assert len(feed["confirmed"])==1 and not feed["history"]


def test_utility_status_and_collection_reject_other_user_link(client,monkeypatch):
    owner=user(client,"utility-link-owner@example.test")
    with appdb.connect() as db:
        link=sources._upsert_link(db,owner,"utilityapi","our_form","connected","sandbox")
    fake,calls=utility_fake()
    monkeypatch.setattr(sources,"_utility",fake)
    other=TestClient(main.app)
    try:
        user(other,"utility-link-other@example.test")
        assert other.get("/bills/sources/utilityapi/status",params={"connection_id":link}).status_code==404
        assert other.post("/bills/sources/utilityapi/collect-history",json={"connection_id":link,
                            "meter_id":"ours_meter","consent":True}).status_code==404
        assert not calls
    finally:
        other.close()

# Release-hardening adversarial cases. No vendor requests, credit pulls, or
# meter activations occur in these tests; _utility and _spinwheel are mocked.

def test_release_utility_bills_missing_or_foreign_ownership_never_replace_last_good(client, monkeypatch):
    uid = user(client, "release-bill-owner@example.test")
    with appdb.connect() as db:
        link = sources._upsert_link(db, uid, "utilityapi", "owner_form", "connected", "sandbox")
        sources._save(db, uid, link, "utilityapi", [record("utilityapi", "good-old")])
    original = {"uid": "bill-1", "authorization_uid": "owner_auth", "meter_uid": "owner_meter",
                "base": {"bill_total_cost": 19.24, "bill_end_date": "2026-10-01"}}
    for change in (
        {"authorization_uid": None}, {"authorization_uid": "stranger_auth"},
        {"meter_uid": None}, {"meter_uid": "stranger_meter"},
    ):
        item = {**original, **change}
        calls = []
        def provider(method, path, json_body=None, params=None):
            calls.append(path)
            if path == "/authorizations":
                return {"authorizations": [{"uid": "owner_auth", "form_uid": "owner_form", "utility": "DEMO", "is_test": True}]}
            if path == "/bills":
                return {"bills": [item]}
            if path.startswith("/meters/"):
                meter_id = path.rsplit("/", 1)[1]
                return {"uid": meter_id, "authorization_uid": "owner_auth" if meter_id == "owner_meter" else "stranger_auth"}
            raise AssertionError(path)
        monkeypatch.setattr(sources, "_utility", provider)
        response = client.post("/bills/sources/utilityapi/sync", json={"connection_id": link})
        assert response.status_code == 502, (change, response.text)
        feed = client.get("/bills/sources/feed").json()
        assert len(feed["confirmed"]) == 1 and feed["confirmed"][0]["amount"] == "44.12"
        assert feed["history"] == []
    # Even when the bill's claimed owner is right, the meter GET must agree.
    def foreign_meter(method, path, json_body=None, params=None):
        if path == "/authorizations":
            return {"authorizations": [{"uid": "owner_auth", "form_uid": "owner_form", "utility": "DEMO", "is_test": True}]}
        if path == "/bills":
            return {"bills": [original]}
        if path == "/meters/owner_meter":
            return {"uid": "owner_meter", "authorization_uid": "stranger_auth"}
        raise AssertionError(path)
    monkeypatch.setattr(sources, "_utility", foreign_meter)
    assert client.post("/bills/sources/utilityapi/sync", json={"connection_id": link}).status_code == 502


def test_release_revoke_paginates_confirms_every_auth_and_preserves_link_on_failure(client, monkeypatch):
    uid = user(client, "release-revocation@example.test")
    with appdb.connect() as db:
        link = sources._upsert_link(db, uid, "utilityapi", "owned_form", "connected", "sandbox")
    revoked = set()
    calls = []
    def provider(method, path, json_body=None, params=None):
        calls.append((method, path))
        if path == "/authorizations":
            if params.get("after"):
                return {"authorizations": [{"uid": "auth2", "form_uid": "owned_form"}], "next": None}
            return {"authorizations": [{"uid": "auth1", "form_uid": "owned_form"}],
                    "next": "https://utilityapi.com/api/v2/authorizations?forms=owned_form&after=page2"}
        if path.endswith("/revoke"):
            auth = path.split("/")[2]
            revoked.add(auth)
            return {"uid": auth, "is_revoked": True}
        if path.startswith("/authorizations/"):
            auth = path.split("/")[-1]
            return {"uid": auth, "form_uid": "owned_form", "is_revoked": auth in revoked}
        raise AssertionError(path)
    monkeypatch.setattr(sources, "_utility", provider)
    response = client.delete("/bills/sources/" + link)
    assert response.status_code == 200, response.text
    assert revoked == {"auth1", "auth2"}
    assert ("GET", "/authorizations/auth2") in calls
    with appdb.connect() as db:
        assert appdb.execute(db, "SELECT 1 FROM app_bill_source_links WHERE id=?", (link,)).fetchone() is None


def test_release_revoke_rejects_foreign_page_without_revoking_anything(client, monkeypatch):
    uid = user(client, "release-revocation-foreign@example.test")
    with appdb.connect() as db:
        link = sources._upsert_link(db, uid, "utilityapi", "owned_form", "connected", "sandbox")
    calls = []
    def provider(method, path, json_body=None, params=None):
        calls.append((method, path))
        if path == "/authorizations":
            if params.get("after"):
                return {"authorizations": [{"uid": "foreign", "form_uid": "different_form"}]}
            return {"authorizations": [{"uid": "our_auth", "form_uid": "owned_form"}],
                    "next": "https://utilityapi.com/api/v2/authorizations?after=page2"}
        raise AssertionError(path)
    monkeypatch.setattr(sources, "_utility", provider)
    assert client.delete("/bills/sources/" + link).status_code == 502
    assert not any(path.endswith("/revoke") for _, path in calls)
    with appdb.connect() as db:
        assert appdb.execute(db, "SELECT 1 FROM app_bill_source_links WHERE id=?", (link,)).fetchone()


def test_release_revoke_partial_vendor_failure_retains_local_link(client, monkeypatch):
    from fastapi import HTTPException
    uid = user(client, "release-revoke-partial@example.test")
    with appdb.connect() as db:
        link = sources._upsert_link(db, uid, "utilityapi", "owned_form", "connected", "sandbox")
    revoked = set()
    def provider(method, path, json_body=None, params=None):
        if path == "/authorizations":
            return {"authorizations": [{"uid": "auth1", "form_uid": "owned_form"},
                                       {"uid": "auth2", "form_uid": "owned_form"}]}
        if path.endswith("/revoke"):
            auth = path.split("/")[2]
            if auth == "auth2":
                raise HTTPException(503, "temporary outage")
            revoked.add(auth)
            return {"uid": auth, "is_revoked": True}
        if path.startswith("/authorizations/"):
            auth = path.split("/")[-1]
            return {"uid": auth, "form_uid": "owned_form", "is_revoked": auth in revoked}
        raise AssertionError(path)
    monkeypatch.setattr(sources, "_utility", provider)
    assert client.delete("/bills/sources/" + link).status_code == 503
    assert revoked == {"auth1"}
    with appdb.connect() as db:
        assert appdb.execute(db, "SELECT 1 FROM app_bill_source_links WHERE id=?", (link,)).fetchone()


def test_release_revocation_ack_without_verified_get_is_not_disconnect(client, monkeypatch):
    uid = user(client, "release-revoke-not-verified@example.test")
    with appdb.connect() as db:
        link = sources._upsert_link(db, uid, "utilityapi", "owned_form", "connected", "sandbox")
    def provider(method, path, json_body=None, params=None):
        if path == "/authorizations":
            return {"authorizations": [{"uid": "auth1", "form_uid": "owned_form"}]}
        if path.endswith("/revoke"):
            return {"uid": "auth1", "is_revoked": True}
        if path == "/authorizations/auth1":
            return {"uid": "auth1", "form_uid": "owned_form", "is_revoked": False}
        raise AssertionError(path)
    monkeypatch.setattr(sources, "_utility", provider)
    assert client.delete("/bills/sources/" + link).status_code == 502
    with appdb.connect() as db:
        assert appdb.execute(db, "SELECT 1 FROM app_bill_source_links WHERE id=?", (link,)).fetchone()


def test_release_accounting_unsupported_does_not_block_histories_or_refresh_payable(client, monkeypatch):
    from fastapi import HTTPException
    uid = user(client, "release-accounting-unsupported@example.test")
    with appdb.connect() as db:
        link = sources._upsert_link(db, uid, "utilityapi", "owned_form", "connected", "production")
        sources._save(db, uid, link, "utilityapi", [record("utilityapi", "prior_confirmed")])
    with appdb.connect() as db:
        before = appdb.execute(db, "SELECT observed_at FROM app_bill_source_records WHERE user_id=?", (uid,)).fetchone()["observed_at"]
    calls = []
    def provider(method, path, json_body=None, params=None):
        calls.append(path)
        if path == "/authorizations":
            return {"authorizations": [{"uid": "owned_auth", "form_uid": "owned_form", "utility": "SOMEUTILITY", "is_test": False}]}
        if path == "/bills":
            return {"bills": [{"uid": "history1", "authorization_uid": "owned_auth", "meter_uid": "owned_meter",
                              "utility": "SOMEUTILITY", "base": {"bill_total_cost": 80, "bill_end_date": "2026-11-10"}}]}
        if path == "/meters/owned_meter":
            return {"uid": "owned_meter", "authorization_uid": "owned_auth"}
        if path == "/accounting/billing-summaries":
            raise HTTPException(404, "Accounting unsupported")
        raise AssertionError(path)
    monkeypatch.setattr(sources, "_utility", provider)
    response = client.post("/bills/sources/utilityapi/sync", json={"connection_id": link})
    assert response.status_code == 200, response.text
    assert response.json()["history"] == 1 and response.json()["accounting_unavailable"] is True
    feed = client.get("/bills/sources/feed").json()
    assert len(feed["history"]) == 1
    assert len(feed["confirmed"]) == 1 and feed["confirmed"][0]["observed_at"] == before
    assert feed["confirmed"][0]["last_error"] is not None
    assert calls.index("/bills") < calls.index("/accounting/billing-summaries")


def test_release_spinwheel_user_quota_survives_new_connection_and_disconnection(client, monkeypatch):
    uid = user(client, "release-spinwheel-quota@example.test")
    with appdb.connect() as db:
        links = [sources._upsert_link(db, uid, "spinwheel", "sw_" + str(i), "connected", "sandbox", 123456)
                 for i in range(3)]
    calls = []
    monkeypatch.setattr(sources, "_spinwheel", lambda *args, **kwargs: (calls.append(args), {"data": {"creditCards": []}})[1])
    endpoint = "/bills/sources/spinwheel/profile"
    assert client.post(endpoint, json={"connection_id": links[0]}).status_code == 200
    assert client.post(endpoint, json={"connection_id": links[1]}).status_code == 429
    assert client.delete("/bills/sources/" + links[0]).status_code == 200
    assert client.post(endpoint, json={"connection_id": links[2]}).status_code == 429
    assert sum(args[1].endswith("/debtProfile") for args in calls) == 1
    with appdb.connect() as db:
        assert appdb.execute(db, "SELECT requested_at FROM app_spinwheel_profile_quota WHERE user_id=?", (uid,)).fetchone()


def test_release_zero_bill_terminal_status_and_ambiguous_state():
    assert sources._utility_collection_state({"is_activated": True, "status": "updated", "bill_count": 0},
                                             {"state": "accepted"})[0] == "empty"
    assert sources._utility_collection_state({"is_activated": True, "status": "errored", "bill_count": 0},
                                             {"state": "accepted"})[0] == "needs_review"
    assert sources._utility_collection_state({"is_activated": True, "status": "updated", "bill_count": 0},
                                             {"state": "uncertain"})[0] == "needs_review"


def test_release_form_generation_is_user_rate_limited(client, monkeypatch):
    user(client, "release-utility-forms@example.test")
    calls = []
    def provider(method, path, json_body=None, params=None):
        calls.append(path)
        return {"uid": "safe_form", "url": "https://utilityapi.com/authorize/safe_form"}
    monkeypatch.setattr(sources, "_utility", provider)
    path = "/bills/sources/utilityapi/authorization-form"
    first = client.post(path)
    assert first.status_code == 201, first.text
    assert client.post(path).status_code == 429
    assert calls == ["/forms"]


def test_release_real_collection_requires_two_flags_and_user_level_budget(client, monkeypatch):
    user_id = user(client, "release-real-collection-budget@example.test")
    with appdb.connect() as db:
        link1 = sources._upsert_link(db, user_id, "utilityapi", "form1", "connected", "production")
        link2 = sources._upsert_link(db, user_id, "utilityapi", "form2", "connected", "production")
    posts = []
    def provider(method, path, json_body=None, params=None):
        form = (params or {}).get("forms", "form1")
        auth = "auth1" if form == "form1" else "auth2"
        meter_id = "meter1" if form == "form1" else "meter2"
        if path == "/authorizations":
            return {"authorizations": [{"uid": auth, "form_uid": form, "utility": "REAL", "is_test": False}]}
        if path == "/meters":
            selected = "meter1" if params["authorizations"] == "auth1" else "meter2"
            return {"meters": [{"uid": selected}]}
        if path == "/meters/historical-collection":
            posts.append(json_body)
            return {"success": True, "meters": json_body["meters"]}
        if path.startswith("/meters/"):
            selected = path.rsplit("/", 1)[1]
            selected_auth = "auth1" if selected == "meter1" else "auth2"
            return {"uid": selected, "authorization_uid": selected_auth, "utility": "REAL", "is_activated": False,
                    "status": "updated", "bill_count": 0, "base": {"service_identifier": selected}}
        raise AssertionError(path)
    monkeypatch.setattr(sources, "_utility", provider)
    endpoint = "/bills/sources/utilityapi/collect-history"
    data = {"connection_id": link1, "meter_id": "meter1", "consent": True}
    monkeypatch.setenv("UTILITYAPI_ENABLE_REAL_COLLECTION", "true")
    monkeypatch.delenv("UTILITYAPI_REAL_COLLECTION_OPERATOR_APPROVED", raising=False)
    assert client.post(endpoint, json=data).status_code == 403
    assert posts == []
    monkeypatch.setenv("UTILITYAPI_REAL_COLLECTION_OPERATOR_APPROVED", "true")
    monkeypatch.setenv("UTILITYAPI_REAL_METER_HMAC_KEY", "test-only-stable-utility-identity-key-1234")
    assert client.post(endpoint, json=data).status_code == 200
    denied = client.post(endpoint, json={"connection_id": link2, "meter_id": "meter2", "consent": True})
    assert denied.status_code == 429, denied.text
    assert posts == [{"meters": ["meter1"], "collection_duration": 12}]


def test_release_bound_authorization_change_of_form_fails_closed(client, monkeypatch):
    uid = user(client, "release-auth-moved@example.test")
    with appdb.connect() as db:
        old = sources._upsert_link(db, uid, "utilityapi", "first_form", "connected", "sandbox")
        newer = sources._upsert_link(db, uid, "utilityapi", "second_form", "connected", "sandbox")
    def provider(method, path, json_body=None, params=None):
        if path == "/authorizations":
            return {"authorizations": [{"uid": "same_auth", "form_uid": params["forms"],
                                        "utility": "DEMO", "is_test": True}]}
        if path == "/bills":
            return {"bills": []}
        if path == "/authorizations/same_auth":
            return {"uid": "same_auth", "form_uid": "second_form", "is_revoked": False}
        raise AssertionError(path)
    monkeypatch.setattr(sources, "_utility", provider)
    assert client.post("/bills/sources/utilityapi/sync", json={"connection_id": old}).status_code == 200
    # Provider says the same authorization is now on a different form.
    assert client.post("/bills/sources/utilityapi/sync", json={"connection_id": newer}).status_code == 409
    # Disconnect cannot guess whether to revoke the moved live authorization.
    # It retains both local links for operator reconciliation.
    def moved(method, path, json_body=None, params=None):
        if path == "/authorizations":
            return {"authorizations": []}
        if path == "/authorizations/same_auth":
            return {"uid": "same_auth", "form_uid": "second_form", "is_revoked": False}
        raise AssertionError(path)
    monkeypatch.setattr(sources, "_utility", moved)
    assert client.delete("/bills/sources/" + old).status_code == 409
    with appdb.connect() as db:
        assert appdb.execute(db, "SELECT COUNT(*) AS n FROM app_bill_source_links WHERE user_id=?", (uid,)).fetchone()["n"] == 2


def test_release_real_collection_same_service_reconnection_is_blocked(client, monkeypatch):
    uid = user(client, "release-real-same-service@example.test")
    with appdb.connect() as db:
        old = sources._upsert_link(db, uid, "utilityapi", "form1", "connected", "production")
        newer = sources._upsert_link(db, uid, "utilityapi", "form2", "connected", "production")
    posts = []
    def provider(method, path, json_body=None, params=None):
        if path == "/authorizations":
            form = params["forms"]
            return {"authorizations": [{"uid": "a"+form, "form_uid": form, "utility": "REAL", "is_test": False}]}
        if path == "/meters":
            return {"meters": [{"uid": "m"+params["authorizations"]}]}
        if path == "/meters/historical-collection":
            posts.append(json_body)
            return {"success": True, "meters": json_body["meters"]}
        if path.startswith("/meters/"):
            meter = path.rsplit("/", 1)[1]
            return {"uid": meter, "authorization_uid": meter[1:], "utility": "REAL", "is_activated": False,
                    "status": "updated", "bill_count": 0,
                    "base": {"service_identifier": "THE-SAME-SERVICE"}}
        raise AssertionError(path)
    monkeypatch.setattr(sources, "_utility", provider)
    monkeypatch.setenv("UTILITYAPI_ENABLE_REAL_COLLECTION", "true")
    monkeypatch.setenv("UTILITYAPI_REAL_COLLECTION_OPERATOR_APPROVED", "true")
    monkeypatch.setenv("UTILITYAPI_REAL_METER_HMAC_KEY", "test-only-stable-utility-identity-key-1234")
    endpoint = "/bills/sources/utilityapi/collect-history"
    assert client.post(endpoint, json={"connection_id": old, "meter_id": "maform1", "consent": True}).status_code == 200
    # Simulate 25 hours passing for the *per-user* rate budget. Persistent
    # service fingerprint must still deny a repeat collection on a new meter UID.
    with appdb.connect() as db:
        appdb.execute(db, "UPDATE app_utility_real_collection_quota SET requested_at=0 WHERE user_id=?", (uid,))
    response = client.post(endpoint, json={"connection_id": newer, "meter_id": "maform2", "consent": True})
    assert response.status_code == 409, response.text
    assert len(posts) == 1
    with appdb.connect() as db:
        assert appdb.execute(db, "SELECT COUNT(*) AS n FROM app_utility_real_service_claims WHERE user_id=?", (uid,)).fetchone()["n"] == 1

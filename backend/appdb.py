"""User-scoped application store, independent of Ahead's legacy shared demo ledger.

Local development uses SQLite; APP_DATABASE_URL selects PostgreSQL for deployment.
Every user data table includes user_id. No financial data falls back to a demo persona.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
import threading
import time
import uuid

from config import ROOT

INITIALIZED = set()
INIT_LOCK = threading.Lock()

DDL = [
    """CREATE TABLE IF NOT EXISTS app_users (
        id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,
        created_at BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS app_sessions (
        token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        csrf TEXT NOT NULL, expires_at BIGINT NOT NULL, created_at BIGINT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS app_sessions_user ON app_sessions(user_id)",
    """CREATE TABLE IF NOT EXISTS app_schema_migrations (
        version INTEGER PRIMARY KEY, applied_at BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS app_login_attempts (
        key TEXT PRIMARY KEY, count INTEGER NOT NULL, start_at BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS app_bank_connections (
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        item_id TEXT NOT NULL UNIQUE, encrypted_token TEXT NOT NULL, institution_id TEXT,
        institution_name TEXT, cursor TEXT, status TEXT NOT NULL,
        created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS app_bank_connections_user ON app_bank_connections(user_id)",
    """CREATE TABLE IF NOT EXISTS app_bank_accounts (
        user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL, connection_id TEXT NOT NULL REFERENCES app_bank_connections(id) ON DELETE CASCADE,
        name TEXT NOT NULL, mask TEXT, type TEXT, subtype TEXT, currency TEXT,
        current_balance DOUBLE PRECISION, available_balance DOUBLE PRECISION,
        updated_at BIGINT NOT NULL, PRIMARY KEY (user_id, id))""",
    """CREATE TABLE IF NOT EXISTS app_bank_transactions (
        user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        id TEXT NOT NULL, connection_id TEXT NOT NULL REFERENCES app_bank_connections(id) ON DELETE CASCADE,
        account_id TEXT NOT NULL, date TEXT NOT NULL, amount DOUBLE PRECISION NOT NULL,
        name TEXT, merchant TEXT, category TEXT, pending INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(user_id,id))""",
    "CREATE INDEX IF NOT EXISTS app_bank_transactions_user_date ON app_bank_transactions(user_id,date)",
    """CREATE TABLE IF NOT EXISTS app_bank_sync_jobs (
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        connection_id TEXT NOT NULL UNIQUE REFERENCES app_bank_connections(id) ON DELETE CASCADE,
        status TEXT NOT NULL, claim_token TEXT, rerun_requested INTEGER NOT NULL DEFAULT 0,
        attempts INTEGER NOT NULL DEFAULT 0, next_run_at BIGINT NOT NULL,
        lease_until BIGINT, last_error TEXT, last_success_at BIGINT,
        created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS app_sync_jobs_due ON app_bank_sync_jobs(status,next_run_at)",
    """CREATE TABLE IF NOT EXISTS app_audit (
        id TEXT PRIMARY KEY, user_id TEXT, action TEXT NOT NULL, created_at BIGINT NOT NULL,
        detail TEXT)""",
]


# Additive, version-tracked migrations from Milestones 1 and 2, retaining rows.
# Review and rehearse staging/rollback for live deployments.
M2_COLUMNS = {
    "app_bank_connections": {"last_synced_at": "BIGINT"},
    "app_bank_transactions": {
        "pending_transaction_id": "TEXT", "currency": "TEXT", "amount_decimal": "TEXT",
    },
}
M3_COLUMNS = {
    "app_users": {
        "email_verified_at": "BIGINT", "mfa_secret": "TEXT", "mfa_pending": "TEXT",
        "mfa_pending_expires": "BIGINT",
    },
    "app_sessions": {"id": "TEXT"},
}
# Milestone 6: durable, secret-free worker heartbeat for operator monitoring.
M6_DDL = [
    """CREATE TABLE IF NOT EXISTS app_worker_heartbeat (
        service TEXT PRIMARY KEY, last_seen_at BIGINT NOT NULL)""",
]
# Milestone 7: supporting indexes for security cleanup and account-scoped
# transaction reconciliation. All are additive; existing records are retained.
M7_COLUMNS = {"app_sessions": {"created_at_ns": "BIGINT"}}
M7_DDL = [
    "CREATE INDEX IF NOT EXISTS app_sessions_expiry ON app_sessions(expires_at)",
    "CREATE INDEX IF NOT EXISTS app_auth_tokens_expiry ON app_auth_tokens(expires_at)",
    "CREATE INDEX IF NOT EXISTS app_mfa_challenges_expiry ON app_mfa_challenges(expires_at)",
    "CREATE INDEX IF NOT EXISTS app_login_attempts_start ON app_login_attempts(start_at)",
    "CREATE INDEX IF NOT EXISTS app_bank_transactions_connection ON app_bank_transactions(connection_id,account_id)",
]

# Phase 1 / Milestone 1: additive user-owned tracking. No legacy tables are dropped.
P1_COLUMNS = {"app_bank_transactions": {
    "amount_x100": "BIGINT", "activity_type": "TEXT", "category_detail": "TEXT",
}}
P1_DDL = [
    """CREATE TABLE IF NOT EXISTS app_transaction_categories (
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        name TEXT NOT NULL, name_key TEXT NOT NULL, created_at BIGINT NOT NULL,
        UNIQUE(user_id,name_key), UNIQUE(user_id,id))""",
    """CREATE TABLE IF NOT EXISTS app_manual_accounts (
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        name TEXT NOT NULL, currency TEXT NOT NULL, created_at BIGINT NOT NULL,
        UNIQUE(user_id,id))""",
    """CREATE TABLE IF NOT EXISTS app_manual_transactions (
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        request_id TEXT NOT NULL, account_id TEXT NOT NULL, date TEXT NOT NULL,
        amount_x100 BIGINT NOT NULL, currency TEXT NOT NULL, name TEXT NOT NULL,
        merchant TEXT, category_id TEXT, activity_type TEXT NOT NULL,
        transfer_group_id TEXT, created_at BIGINT NOT NULL,
        FOREIGN KEY (user_id,account_id) REFERENCES app_manual_accounts(user_id,id) ON DELETE CASCADE,
        FOREIGN KEY (category_id) REFERENCES app_transaction_categories(id) ON DELETE SET NULL,
        UNIQUE(user_id,request_id))""",
    "CREATE INDEX IF NOT EXISTS app_manual_transactions_date ON app_manual_transactions(user_id,date,id)",
    """CREATE TABLE IF NOT EXISTS app_transaction_overrides (
        user_id TEXT NOT NULL, bank_transaction_id TEXT NOT NULL,
        activity_type TEXT, category_id TEXT, category_set INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(user_id,bank_transaction_id),
        FOREIGN KEY (user_id,bank_transaction_id)
            REFERENCES app_bank_transactions(user_id,id) ON DELETE CASCADE,
        FOREIGN KEY (category_id)
            REFERENCES app_transaction_categories(id) ON DELETE SET NULL)""",
    "CREATE INDEX IF NOT EXISTS app_bank_transactions_user_date_id ON app_bank_transactions(user_id,date,id)",
]


# Phase 1 / Milestone 1 follow-up: preserve all existing manual accounts.
# An explicit starting position avoids mislabeling the net change in entered
# transactions as the account's complete balance.
P1_BALANCE_COLUMNS = {"app_manual_accounts": {"opening_balance_x100": "BIGINT NOT NULL DEFAULT 0"}}


# Phase 1 / Milestone 2: user-owned bill plans and *confirmation-only* history.
# Calendar dates use ISO strings, amounts are fixed-point integers, and no
# financial-account balances are affected by a bill confirmation.
P1_BILL_DDL = [
    """CREATE TABLE IF NOT EXISTS app_bills (
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        payee TEXT NOT NULL, amount_x100 BIGINT NOT NULL, currency TEXT NOT NULL,
        first_due_date TEXT NOT NULL, frequency TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'active', created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL,
        UNIQUE(user_id,id))""",
    "CREATE INDEX IF NOT EXISTS app_bills_user_status ON app_bills(user_id,status,first_due_date)",
    """CREATE TABLE IF NOT EXISTS app_bill_occurrences (
        user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        bill_id TEXT NOT NULL, due_date TEXT NOT NULL, status TEXT NOT NULL,
        paid_at BIGINT, paid_amount_x100 BIGINT, transaction_source TEXT, transaction_id TEXT,
        updated_at BIGINT NOT NULL, PRIMARY KEY(user_id,bill_id,due_date),
        FOREIGN KEY(user_id,bill_id) REFERENCES app_bills(user_id,id) ON DELETE CASCADE)""",
    "CREATE INDEX IF NOT EXISTS app_bill_occurrences_window ON app_bill_occurrences(user_id,due_date)",
    """CREATE UNIQUE INDEX IF NOT EXISTS app_bill_unique_link
        ON app_bill_occurrences(user_id,transaction_source,transaction_id)
        WHERE transaction_source IS NOT NULL AND transaction_id IS NOT NULL""",
]


# Phase 1 / Milestone 2 provider ingestion. Raw financial/credit reports and
# credentials are deliberately never stored. Every source reference is scoped to
# an authenticated Ahead user and a separately consented connection.
P1_BILL_SOURCE_DDL = [
    """CREATE TABLE IF NOT EXISTS app_bill_source_links (
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        provider TEXT NOT NULL, external_id TEXT NOT NULL,
        state TEXT NOT NULL, environment TEXT NOT NULL, consent_at BIGINT,
        created_at BIGINT NOT NULL, last_success_at BIGINT, last_error TEXT,
        profile_requested_at BIGINT,
        UNIQUE(user_id,provider,external_id), UNIQUE(user_id,id))""",
    "CREATE INDEX IF NOT EXISTS app_bill_source_links_user ON app_bill_source_links(user_id,provider)",
    """CREATE TABLE IF NOT EXISTS app_bill_source_records (
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        source_link_id TEXT NOT NULL, provider TEXT NOT NULL, external_key TEXT NOT NULL,
        kind TEXT NOT NULL, payee TEXT NOT NULL, account_label TEXT,
        due_date TEXT, amount_x100 BIGINT, currency TEXT,
        amount_role TEXT NOT NULL, statement_date TEXT, observed_at BIGINT NOT NULL,
        active INTEGER NOT NULL DEFAULT 1, user_hidden INTEGER NOT NULL DEFAULT 0,
        UNIQUE(user_id,provider,external_key),
        FOREIGN KEY(user_id,source_link_id) REFERENCES app_bill_source_links(user_id,id) ON DELETE CASCADE)""",
    "CREATE INDEX IF NOT EXISTS app_bill_source_records_user ON app_bill_source_records(user_id,kind,due_date)",
]


# Milestone 2 hardening: at-most-once historical collection per user-owned meter.
# An in-flight/ambiguous provider request is NOT retried automatically: the
# upstream may have accepted a billable operation before the connection failed.
P1_UTILITY_COLLECTION_DDL = [
    """CREATE TABLE IF NOT EXISTS app_utility_meter_collections (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        source_link_id TEXT NOT NULL,
        authorization_uid TEXT NOT NULL,
        meter_uid TEXT NOT NULL,
        state TEXT NOT NULL,
        duration_months INTEGER NOT NULL,
        consent_at BIGINT NOT NULL,
        requested_at BIGINT NOT NULL,
        updated_at BIGINT NOT NULL,
        UNIQUE(source_link_id,meter_uid),
        FOREIGN KEY(user_id,source_link_id)
            REFERENCES app_bill_source_links(user_id,id) ON DELETE CASCADE)""",
    "CREATE INDEX IF NOT EXISTS app_utility_meter_collections_user ON app_utility_meter_collections(user_id,source_link_id)",
]


# Phase 1 / Milestone 2 release hardening: historical snapshots and durable
# per-user provider-request quotas survive disconnect/reconnection.
P1_M2_RELEASE_COLUMNS = {"app_bill_occurrences": {
    "expected_amount_x100": "BIGINT", "payee_at_settlement": "TEXT",
}}
P1_M2_RELEASE_DDL = [
    """CREATE TABLE IF NOT EXISTS app_utility_real_service_claims (
        user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        service_hash TEXT NOT NULL, requested_at BIGINT NOT NULL,
        consent_version TEXT NOT NULL, PRIMARY KEY(user_id,service_hash))""",
    """CREATE TABLE IF NOT EXISTS app_utility_authorization_refs (
        authorization_uid TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        source_link_id TEXT NOT NULL,
        discovered_at BIGINT NOT NULL,
        FOREIGN KEY(user_id,source_link_id)
            REFERENCES app_bill_source_links(user_id,id) ON DELETE CASCADE)""",
    "CREATE INDEX IF NOT EXISTS app_utility_authorization_refs_link ON app_utility_authorization_refs(user_id,source_link_id)",
    """CREATE TABLE IF NOT EXISTS app_utility_form_quota (
        user_id TEXT PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
        requested_at BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS app_spinwheel_profile_quota (
        user_id TEXT PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
        requested_at BIGINT NOT NULL, consent_at BIGINT NOT NULL,
        consent_version TEXT NOT NULL, connection_id TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS app_utility_real_collection_quota (
        user_id TEXT PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
        requested_at BIGINT NOT NULL, consent_at BIGINT NOT NULL,
        consent_version TEXT NOT NULL)""",
]


def _backfill_bill_snapshots(c):
    """Legacy rows have no prior plan versions; best available backfill only.

    Previously edited bills cannot be reconstructed; after this migration a
    settlement always retains the amount/payee seen when it was recorded.
    """
    execute(c, """UPDATE app_bill_occurrences
        SET expected_amount_x100=(SELECT b.amount_x100 FROM app_bills b
                                    WHERE b.user_id=app_bill_occurrences.user_id
                                      AND b.id=app_bill_occurrences.bill_id)
        WHERE expected_amount_x100 IS NULL""")
    execute(c, """UPDATE app_bill_occurrences
        SET payee_at_settlement=(SELECT b.payee FROM app_bills b
                                  WHERE b.user_id=app_bill_occurrences.user_id
                                    AND b.id=app_bill_occurrences.bill_id)
        WHERE payee_at_settlement IS NULL""")


def _backfill_phase1(c):
    """Reconcile existing Plaid rows from canonical decimal text, not SQL floats."""
    from money_tracking import amount_x100, as_text, classify
    rows = execute(c, """SELECT t.user_id,t.id,t.amount_decimal,t.amount,t.category,t.name,
        a.type,a.subtype FROM app_bank_transactions t
        LEFT JOIN app_bank_accounts a ON a.user_id=t.user_id AND a.id=t.account_id""").fetchall()
    for row in rows:
        original = row["amount_decimal"] if row["amount_decimal"] is not None else row["amount"]
        value = amount_x100(original)
        kind = classify(row["category"], None, value, row["name"], row["type"], row["subtype"])
        execute(c, """UPDATE app_bank_transactions SET amount_x100=?,amount_decimal=?,activity_type=?
            WHERE user_id=? AND id=?""", (value, as_text(value), kind, row["user_id"], row["id"]))


M3_DDL = [
    """CREATE TABLE IF NOT EXISTS app_auth_tokens (
        token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        purpose TEXT NOT NULL, expires_at BIGINT NOT NULL, created_at BIGINT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS app_auth_tokens_user ON app_auth_tokens(user_id,purpose)",
    """CREATE TABLE IF NOT EXISTS app_mfa_challenges (
        token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        attempts INTEGER NOT NULL DEFAULT 0, expires_at BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS app_mfa_recovery_codes (
        user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        code_hash TEXT NOT NULL, PRIMARY KEY (user_id,code_hash))""",
]


def _add_columns(c, pg, mapping):
    for table, columns in mapping.items():
        if pg:
            existing = {r["column_name"] for r in c.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name=%s",
                (table,)).fetchall()}
        else:
            existing = {r["name"] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
        for name, dtype in columns.items():
            if name not in existing:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {dtype}")


def _migrate(c, pg):
    applied = {r["version"] for r in execute(c, "SELECT version FROM app_schema_migrations").fetchall()}
    if 1 not in applied:
        execute(c, "INSERT INTO app_schema_migrations(version,applied_at) VALUES (?,?)", (1, int(time.time())))
    if 2 not in applied:
        _add_columns(c, pg, M2_COLUMNS)
        execute(c, "INSERT INTO app_schema_migrations(version,applied_at) VALUES (?,?)", (2, int(time.time())))
    if 3 not in applied:
        for sql in M3_DDL:
            c.execute(sql)
        _add_columns(c, pg, M3_COLUMNS)
        # Retain sessions from prior milestones without exposing raw token hashes.
        rows = execute(c, "SELECT token_hash FROM app_sessions WHERE id IS NULL").fetchall()
        for row in rows:
            execute(c, "UPDATE app_sessions SET id=? WHERE token_hash=?",
                    (str(uuid.uuid4()), row["token_hash"]))
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS app_sessions_id ON app_sessions(id)")
        execute(c, "INSERT INTO app_schema_migrations(version,applied_at) VALUES (?,?)", (3, int(time.time())))
    if 4 not in applied:
        for statement in M6_DDL:
            c.execute(statement)
        execute(c, "INSERT INTO app_schema_migrations(version,applied_at) VALUES (?,?)", (4, int(time.time())))
    if 5 not in applied:
        _add_columns(c, pg, M7_COLUMNS)
        for statement in M7_DDL:
            c.execute(statement)
        execute(c, "INSERT INTO app_schema_migrations(version,applied_at) VALUES (?,?)", (5, int(time.time())))
    if 6 not in applied:
        _add_columns(c, pg, P1_COLUMNS)
        for statement in P1_DDL:
            c.execute(statement)
        _backfill_phase1(c)
        execute(c, "INSERT INTO app_schema_migrations(version,applied_at) VALUES (?,?)", (6, int(time.time())))
    if 7 not in applied:
        _add_columns(c, pg, P1_BALANCE_COLUMNS)
        execute(c, "INSERT INTO app_schema_migrations(version,applied_at) VALUES (?,?)", (7, int(time.time())))
    if 8 not in applied:
        for statement in P1_BILL_DDL:
            c.execute(statement)
        execute(c, "INSERT INTO app_schema_migrations(version,applied_at) VALUES (?,?)", (8, int(time.time())))
    if 9 not in applied:
        for statement in P1_BILL_SOURCE_DDL:
            c.execute(statement)
        execute(c, "INSERT INTO app_schema_migrations(version,applied_at) VALUES (?,?)", (9, int(time.time())))
    if 10 not in applied:
        for statement in P1_UTILITY_COLLECTION_DDL:
            c.execute(statement)
        execute(c, "INSERT INTO app_schema_migrations(version,applied_at) VALUES (?,?)", (10, int(time.time())))
    if 11 not in applied:
        _add_columns(c, pg, P1_M2_RELEASE_COLUMNS)
        for statement in P1_M2_RELEASE_DDL:
            c.execute(statement)
        _backfill_bill_snapshots(c)
        execute(c, "INSERT INTO app_schema_migrations(version,applied_at) VALUES (?,?)", (11, int(time.time())))


def _settings():
    url = os.getenv("APP_DATABASE_URL", "")
    if url and not url.startswith(("postgres://", "postgresql://")):
        raise RuntimeError("APP_DATABASE_URL must be a PostgreSQL URL")
    path = Path(os.getenv("APP_DB_PATH", "data/ahead.sqlite3"))
    if not path.is_absolute():
        path = ROOT / path
    return url, path


def is_pg():
    return bool(_settings()[0])


def _open():
    url, path = _settings()
    if url:
        import psycopg
        from psycopg.rows import dict_row
        return psycopg.connect(url, row_factory=dict_row, connect_timeout=5)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=15000")
    if path.exists():
        os.chmod(path, 0o600)
    return conn


def execute(c, sql, params=()):
    if is_pg():
        sql = sql.replace("?", "%s")
    return c.execute(sql, params)


def initialize():
    key = tuple(map(str, _settings()))
    with INIT_LOCK:
        if key in INITIALIZED:
            return
        c = _open()
        try:
            pg = is_pg()
            if not pg:
                c.execute("PRAGMA journal_mode=WAL")
            else:
                # Serializes migrations across API and worker processes.
                c.execute("SELECT pg_advisory_xact_lock(636925031)")
            for sql in DDL:
                c.execute(sql)
            # Existing installations predate version tracking. Their tables and
            # records are kept; migration 3 is additive, and is repeatable.
            _migrate(c, pg)
            c.commit()
            INITIALIZED.add(key)
        finally:
            c.close()


@contextmanager
def connect():
    initialize()
    c = _open()
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()

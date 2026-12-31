"""Database layer: Postgres in production (DATABASE_URL), SQLite for local testing."""
import os
import sqlite3
from datetime import datetime, timezone

from flask import g

DATABASE_URL = os.environ.get("DATABASE_URL", "")
IS_PG = DATABASE_URL.startswith(("postgres://", "postgresql://"))

if IS_PG:
    import psycopg
    from psycopg.rows import dict_row


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _connect():
    if IS_PG:
        return psycopg.connect(DATABASE_URL, row_factory=dict_row, autocommit=True)
    conn = sqlite3.connect(os.environ.get("SQLITE_PATH", "wedding.db"), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def conn():
    if "db" not in g:
        g.db = _connect()
    return g.db


def close(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def _sql(sql):
    return sql.replace("?", "%s") if IS_PG else sql


def query(sql, params=(), one=False):
    cur = conn().execute(_sql(sql), params)
    rows = cur.fetchall() if cur.description else []
    rows = [dict(r) for r in rows]
    return (rows[0] if rows else None) if one else rows


def execute(sql, params=(), sync=True):
    """Run a statement. If it ends in RETURNING id, the new id is returned.
    sync=False marks housekeeping writes (rate limits, codes) that don't need backing up."""
    cur = conn().execute(_sql(sql), params)
    if sync:
        g.dirty = True
    if cur.description:
        row = cur.fetchone()
        return dict(row)["id"] if row else None
    return None


PK = "BIGSERIAL PRIMARY KEY" if IS_PG else "INTEGER PRIMARY KEY AUTOINCREMENT"

SCHEMA = [
    f"""CREATE TABLE IF NOT EXISTS invitations (
        id {PK},
        label TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    )""",
    f"""CREATE TABLE IF NOT EXISTS guests (
        id {PK},
        invitation_id BIGINT REFERENCES invitations(id) ON DELETE SET NULL,
        first_name TEXT NOT NULL,
        last_name TEXT NOT NULL DEFAULT '',
        phone TEXT NOT NULL DEFAULT '',
        email TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        meal TEXT NOT NULL DEFAULT '',
        dietary TEXT NOT NULL DEFAULT '',
        song TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        responded_at TEXT,
        responded_by TEXT NOT NULL DEFAULT '',
        verified_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    f"""CREATE TABLE IF NOT EXISTS activity (
        id {PK},
        guest_id BIGINT,
        actor TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL,
        detail TEXT NOT NULL DEFAULT '',
        at TEXT NOT NULL
    )""",
    f"""CREATE TABLE IF NOT EXISTS notifications (
        id {PK},
        invitation_id BIGINT,
        label TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT 'rsvp',
        headline TEXT NOT NULL DEFAULT '',
        body TEXT NOT NULL DEFAULT '',
        actor TEXT NOT NULL DEFAULT '',
        at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS codes (
        guest_id BIGINT PRIMARY KEY,
        code_hash TEXT NOT NULL DEFAULT '',
        expires_at DOUBLE PRECISION NOT NULL DEFAULT 0,
        attempts INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS throttle (
        key TEXT PRIMARY KEY,
        count INTEGER NOT NULL,
        window_start DOUBLE PRECISION NOT NULL
    )""",
    f"""CREATE TABLE IF NOT EXISTS registry_items (
        id {PK},
        url TEXT NOT NULL DEFAULT '',
        title TEXT NOT NULL,
        image TEXT NOT NULL DEFAULT '',
        price TEXT NOT NULL DEFAULT '',
        store TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        qty INTEGER NOT NULL DEFAULT 1,
        sort INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    )""",
    f"""CREATE TABLE IF NOT EXISTS photos (
        id {PK},
        token TEXT NOT NULL,
        filename TEXT NOT NULL DEFAULT '',
        caption TEXT NOT NULL DEFAULT '',
        width INTEGER NOT NULL DEFAULT 0,
        height INTEGER NOT NULL DEFAULT 0,
        bytes INTEGER NOT NULL DEFAULT 0,
        mime TEXT NOT NULL DEFAULT 'image/jpeg',
        sort INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    )""",
    f"""CREATE TABLE IF NOT EXISTS vendors (
        id {PK},
        name TEXT NOT NULL DEFAULT '',
        service TEXT NOT NULL DEFAULT '',
        contact TEXT NOT NULL DEFAULT '',
        phone TEXT NOT NULL DEFAULT '',
        email TEXT NOT NULL DEFAULT '',
        total INTEGER NOT NULL DEFAULT 0,
        notes TEXT NOT NULL DEFAULT '',
        doc_id INTEGER,
        sort INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    )""",
    f"""CREATE TABLE IF NOT EXISTS vendor_payments (
        id {PK},
        vendor_id INTEGER NOT NULL,
        label TEXT NOT NULL DEFAULT '',
        amount INTEGER NOT NULL DEFAULT 0,
        due TEXT NOT NULL DEFAULT '',
        paid_on TEXT NOT NULL DEFAULT '',
        refundable INTEGER NOT NULL DEFAULT 0,
        notes TEXT NOT NULL DEFAULT ''
    )""",
    f"""CREATE TABLE IF NOT EXISTS payment_splits (
        id {PK},
        payment_id INTEGER NOT NULL,
        payer TEXT NOT NULL DEFAULT '',
        amount INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS payer_pledges (
        payer TEXT PRIMARY KEY,
        amount INTEGER NOT NULL DEFAULT 0
    )""",
    f"""CREATE TABLE IF NOT EXISTS wedding_party (
        id {PK},
        name TEXT NOT NULL DEFAULT '',
        role TEXT NOT NULL DEFAULT '',
        side TEXT NOT NULL DEFAULT 'Bride',
        phone TEXT NOT NULL DEFAULT '',
        email TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        sort INTEGER NOT NULL DEFAULT 0
    )""",
    f"""CREATE TABLE IF NOT EXISTS documents (
        id {PK},
        token TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT '',
        vendor TEXT NOT NULL DEFAULT '',
        category TEXT NOT NULL DEFAULT 'Contract',
        notes TEXT NOT NULL DEFAULT '',
        filename TEXT NOT NULL DEFAULT '',
        bytes INTEGER NOT NULL DEFAULT 0,
        mime TEXT NOT NULL DEFAULT 'application/pdf',
        sort INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    )""",
    f"""CREATE TABLE IF NOT EXISTS registry_claims (
        id {PK},
        item_id BIGINT NOT NULL,
        guest_id BIGINT NOT NULL,
        qty INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL
    )""",
    f"""CREATE TABLE IF NOT EXISTS gift_givers (
        id {PK},
        name TEXT NOT NULL,
        address TEXT NOT NULL DEFAULT '',
        gift TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        created_by TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    )""",
    f"""CREATE TABLE IF NOT EXISTS outside_givers (
        id {PK},
        name TEXT NOT NULL,
        phone TEXT NOT NULL DEFAULT '',
        email TEXT NOT NULL DEFAULT '',
        address TEXT NOT NULL DEFAULT '',
        city TEXT NOT NULL DEFAULT '',
        state TEXT NOT NULL DEFAULT '',
        zip TEXT NOT NULL DEFAULT '',
        verified_at TEXT,
        created_at TEXT NOT NULL
    )""",
    f"""CREATE TABLE IF NOT EXISTS imports (
        id {PK},
        payload TEXT NOT NULL,
        created_by TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    )""",
]


MIGRATIONS = [
    "ALTER TABLE vendor_payments ADD COLUMN paid_by TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE vendor_payments ADD COLUMN plan_by TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE invitations ADD COLUMN address TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE invitations ADD COLUMN city TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE invitations ADD COLUMN state TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE invitations ADD COLUMN zip TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE invitations ADD COLUMN phone TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE invitations ADD COLUMN email TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE invitations ADD COLUMN verified_at TEXT",
    "ALTER TABLE invitations ADD COLUMN responded_at TEXT",
    "ALTER TABLE invitations ADD COLUMN hotel TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE registry_claims ADD COLUMN invitation_id BIGINT",
    "ALTER TABLE guests ADD COLUMN vegan INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE registry_claims ADD COLUMN giver_id BIGINT",
    "ALTER TABLE invitations ADD COLUMN addr_verified INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE outside_givers ADD COLUMN addr_verified INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE gift_givers ADD COLUMN addr_verified INTEGER NOT NULL DEFAULT 0",
]


def init():
    c = _connect()
    try:
        for stmt in SCHEMA:
            c.execute(stmt)
        for stmt in MIGRATIONS:  # add newer columns to older databases
            try:
                c.execute(stmt.replace("ADD COLUMN", "ADD COLUMN IF NOT EXISTS") if IS_PG else stmt)
            except Exception:
                pass  # column already exists
    finally:
        c.close()


def get_setting(key, default=""):
    row = query("SELECT value FROM settings WHERE key = ?", (key,), one=True)
    return row["value"] if row else default


def set_setting(key, value):
    execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def log(kind, detail="", guest_id=None, actor=""):
    execute(
        "INSERT INTO activity (guest_id, actor, kind, detail, at) VALUES (?, ?, ?, ?, ?)",
        (guest_id, actor, kind, detail, now_iso()),
    )

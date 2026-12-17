"""Local memory (SQLite). Survives restarts: companies, careers pages, every job seen, applied status."""
import sqlite3
import threading
from datetime import datetime, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    website TEXT,
    domain TEXT UNIQUE,
    origin TEXT,               -- osm / places / manual
    category TEXT,
    relevant INTEGER,          -- NULL = not judged yet, 1 = could hire software people, 0 = skip
    careers_checked_at TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY,
    company_id INTEGER NOT NULL,
    kind TEXT NOT NULL,        -- greenhouse / lever / workday / ... / generic
    ref TEXT NOT NULL,         -- board token, or URL for generic pages
    url TEXT,
    scans INTEGER DEFAULT 0,   -- successful scans so far
    fails INTEGER DEFAULT 0,
    page_hash TEXT,
    last_ok_at TEXT,
    active INTEGER DEFAULT 1,
    UNIQUE(kind, ref)
);
CREATE TABLE IF NOT EXISTS jobs (
    key TEXT PRIMARY KEY,
    source_id INTEGER,
    company TEXT,
    title TEXT,
    location TEXT,
    url TEXT,
    posted_at TEXT,            -- ISO date or datetime when the site shows it
    remote INTEGER,
    first_seen TEXT,
    last_seen TEXT,
    missing_count INTEGER DEFAULT 0,
    matched INTEGER,           -- NULL = not judged, 1/0
    reason TEXT,
    notion_page_id TEXT,
    applied INTEGER DEFAULT 0,
    status TEXT,
    emailed INTEGER DEFAULT 0,
    email_eligible INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS jobs_source ON jobs(source_id);
CREATE TABLE IF NOT EXISTS decisions (
    cache_key TEXT PRIMARY KEY, -- normalized title + location
    screen INTEGER,
    verify INTEGER,
    reason TEXT,
    decided_at TEXT
);
CREATE TABLE IF NOT EXISTS places_seen (
    place_id TEXT PRIMARY KEY,
    looked_up INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS blocked (
    key TEXT PRIMARY KEY,      -- co:<domain> (couldn't get in to find the careers page) or src:<hash> (a careers source)
    company_id INTEGER,
    source_id INTEGER,
    company TEXT,
    link TEXT,
    reason TEXT,               -- bot / robots / failing
    detail TEXT,
    first_blocked TEXT,
    last_blocked TEXT,
    resolved_at TEXT,          -- set when the site can be read again
    notion_page_id TEXT,
    notion_sig TEXT            -- what Notion last got, so unchanged rows aren't re-sent
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
"""

_lock = threading.RLock()


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DB:
    def __init__(self, path=config.DB_PATH):
        self.conn = sqlite3.connect(path, check_same_thread=False, timeout=60)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def q(self, sql, args=()):
        with _lock:
            return self.conn.execute(sql, args).fetchall()

    def one(self, sql, args=()):
        with _lock:
            return self.conn.execute(sql, args).fetchone()

    def x(self, sql, args=()):
        with _lock:
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur

    def get(self, key, default=None):
        row = self.one("SELECT value FROM kv WHERE key=?", (key,))
        return row["value"] if row else default

    def set(self, key, value):
        self.x("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, str(value)))

    # --- companies ---
    def add_company(self, name, website, domain, origin, category=""):
        with _lock:
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO companies(name, website, domain, origin, category, created_at) "
                "VALUES(?,?,?,?,?,?)", (name, website, domain, origin, category, now_iso()))
            self.conn.commit()
            return cur.rowcount > 0

    # --- sources ---
    def upsert_source(self, company_id, kind, ref, url):
        with _lock:
            self.conn.execute(
                "INSERT INTO sources(company_id, kind, ref, url) VALUES(?,?,?,?) "
                "ON CONFLICT(kind, ref) DO UPDATE SET active=1, url=excluded.url",
                (company_id, kind, ref, url))
            self.conn.commit()

"""SQLite storage: users, measurement recipes, and the index of recorded files.

The CSV files themselves are the record of truth; the `recordings` table is an index
(search, calendar, checksum) that can be rebuilt from the files and their .json sidecars.
"""

import sqlite3
import threading
import time
from contextlib import contextmanager

from . import config

SCHEMA = [
    # version 1
    """
    CREATE TABLE users (
        username      TEXT PRIMARY KEY COLLATE NOCASE,
        password_hash TEXT NOT NULL,
        role          TEXT NOT NULL CHECK (role IN ('admin', 'operator')),
        must_change   INTEGER NOT NULL DEFAULT 0,
        failures      INTEGER NOT NULL DEFAULT 0,
        locked_until  REAL NOT NULL DEFAULT 0,
        created_at    TEXT NOT NULL
    );
    CREATE TABLE recipes (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        name         TEXT NOT NULL UNIQUE COLLATE NOCASE,
        patient_name TEXT NOT NULL DEFAULT '',
        weight_kg    REAL,
        height_cm    REAL,
        duration_s   INTEGER NOT NULL,
        description  TEXT NOT NULL DEFAULT '',
        created_at   TEXT NOT NULL,
        updated_at   TEXT NOT NULL,
        updated_by   TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE recordings (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        file_name    TEXT NOT NULL,
        rel_path     TEXT NOT NULL UNIQUE,
        day          TEXT NOT NULL,
        started_at   TEXT NOT NULL,
        ended_at     TEXT NOT NULL,
        planned_s    INTEGER NOT NULL,
        actual_s     REAL NOT NULL,
        recipe_name  TEXT NOT NULL DEFAULT '',
        patient_name TEXT NOT NULL DEFAULT '',
        meta_json    TEXT NOT NULL DEFAULT '{}',
        rows         INTEGER NOT NULL DEFAULT 0,
        size_bytes   INTEGER NOT NULL DEFAULT 0,
        sha256       TEXT NOT NULL DEFAULT '',
        status       TEXT NOT NULL,
        note         TEXT NOT NULL DEFAULT '',
        created_by   TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX recordings_day ON recordings(day);
    """,
    # version 2: device settings changed in the UI (linked device)
    """
    CREATE TABLE settings (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """,
]

_lock = threading.RLock()
_conn = None


def now_text():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def connect():
    global _conn
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    _conn = sqlite3.connect(str(config.DB_PATH), check_same_thread=False, isolation_level=None)
    _conn.row_factory = sqlite3.Row
    _conn.execute("PRAGMA journal_mode=WAL")
    _conn.execute("PRAGMA synchronous=FULL")   # an index row must survive a power cut
    _conn.execute("PRAGMA foreign_keys=ON")
    version = _conn.execute("PRAGMA user_version").fetchone()[0]
    for number, script in enumerate(SCHEMA, 1):
        if number > version:
            with transaction():
                _run_script(script)   # not executescript(): it would commit mid-transaction
                _conn.execute(f"PRAGMA user_version={number}")
    return _conn


def _run_script(script):
    for statement in script.split(";"):
        if statement.strip():
            _conn.execute(statement)


@contextmanager
def transaction():
    with _lock:
        _conn.execute("BEGIN IMMEDIATE")
        try:
            yield _conn
        except BaseException:
            _conn.execute("ROLLBACK")
            raise
        _conn.execute("COMMIT")


def query(sql, args=()):
    with _lock:
        return [dict(r) for r in _conn.execute(sql, args).fetchall()]


def query_one(sql, args=()):
    rows = query(sql, args)
    return rows[0] if rows else None


def execute(sql, args=()):
    with _lock:
        cur = _conn.execute(sql, args)
        return cur.lastrowid, cur.rowcount

"""SQLite storage. One short-lived connection per operation; WAL mode for concurrent readers."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from . import paths

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at TEXT NOT NULL, expires_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS mcp_tokens (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT UNIQUE NOT NULL,
  can_approve_continue INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, last_used_at TEXT);

-- Knowledge graph. Level 1 = system, Level 2 = per-service details.
CREATE TABLE IF NOT EXISTS nodes (
  id TEXT PRIMARY KEY, level INTEGER NOT NULL, service TEXT, type TEXT NOT NULL, kind TEXT NOT NULL,
  name TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '', details TEXT NOT NULL DEFAULT '{}',
  source_file TEXT, source_line INTEGER, flagged INTEGER NOT NULL DEFAULT 0, flag_note TEXT,
  incomplete INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL, updated_commit TEXT, run_id INTEGER);
CREATE INDEX IF NOT EXISTS nodes_service ON nodes(service);
CREATE INDEX IF NOT EXISTS nodes_source ON nodes(source_file);
CREATE TABLE IF NOT EXISTS edges (
  id INTEGER PRIMARY KEY, src TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
  dst TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE, type TEXT NOT NULL,
  details TEXT NOT NULL DEFAULT '{}', updated_at TEXT NOT NULL, UNIQUE(src, dst, type));
CREATE INDEX IF NOT EXISTS edges_dst ON edges(dst);

CREATE TABLE IF NOT EXISTS summaries (
  scope TEXT PRIMARY KEY, content TEXT NOT NULL, updated_at TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS log_suggestions (
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL, title TEXT NOT NULL,
  vps TEXT, service TEXT, reason TEXT NOT NULL, commands TEXT, explanation TEXT, effects TEXT,
  diff TEXT, patch TEXT, jev TEXT, block_reason TEXT, attempts INTEGER NOT NULL DEFAULT 0,
  run_id INTEGER, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS changes (
  id INTEGER PRIMARY KEY, suggestion_id INTEGER REFERENCES log_suggestions(id), vps TEXT NOT NULL,
  service TEXT, status TEXT NOT NULL, summary TEXT NOT NULL, commands TEXT NOT NULL, effects TEXT,
  diff TEXT, jev TEXT, output TEXT, backups TEXT, reload_commands TEXT, undo_output TEXT,
  created_at TEXT NOT NULL, undone_at TEXT);

CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL, tokens_used INTEGER NOT NULL DEFAULT 0,
  token_budget INTEGER NOT NULL, started_at TEXT NOT NULL, ended_at TEXT, from_commit TEXT, to_commit TEXT,
  error TEXT, pause_reason TEXT, state TEXT);
CREATE TABLE IF NOT EXISTS run_events (
  id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  ts TEXT NOT NULL, type TEXT NOT NULL, content TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS run_events_run ON run_events(run_id, id);

CREATE TABLE IF NOT EXISTS vps_status (
  name TEXT PRIMARY KEY, ssh_ok INTEGER, ssh_error TEXT, checked_at TEXT, os TEXT,
  prometheus_up TEXT, last_discovery TEXT);

CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    paths.ensure_dirs()
    conn = sqlite3.connect(paths.db_file(), timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init() -> None:
    with connect() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def query(sql: str, args: tuple | list = ()) -> list[dict[str, Any]]:
    conn = connect()
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


def one(sql: str, args: tuple | list = ()) -> dict[str, Any] | None:
    rows = query(sql, args)
    return rows[0] if rows else None


def execute(sql: str, args: tuple | list = ()) -> int:
    """Run a write; returns lastrowid."""
    with tx() as c:
        return c.execute(sql, args).lastrowid


def kv_get(key: str, default: str | None = None) -> str | None:
    r = one("SELECT value FROM kv WHERE key=?", (key,))
    return r["value"] if r else default


def kv_set(key: str, value: str) -> None:
    execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def j(value: Any) -> str | None:
    return None if value is None else json.dumps(value)


def unj(value: str | None) -> Any:
    return None if value is None else json.loads(value)

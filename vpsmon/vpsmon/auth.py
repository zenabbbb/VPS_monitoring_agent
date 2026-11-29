"""Dashboard users (all equal), cookie sessions, and MCP bearer tokens."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from . import db

SESSION_DAYS = 14
COOKIE = "vpsmon_session"


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(pw.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, salt_b64, dk_b64 = stored.split("$")
        salt, dk = base64.b64decode(salt_b64), base64.b64decode(dk_b64)
    except ValueError:
        return False
    got = hashlib.scrypt(pw.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024)
    return hmac.compare_digest(got, dk)


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


token_hash = _h

# ---- login backoff: 5 failures for a username or an IP -> 15 minutes locked; at most 4 scrypt checks at once ----
import threading
import time as _time

MAX_FAILS, LOCK_S, WINDOW_S = 5, 15 * 60, 15 * 60
_fails: dict[str, list[float]] = {}
_fail_lock = threading.Lock()
_scrypt_slots = threading.BoundedSemaphore(4)


def _keys(username: str, ip: str) -> list[str]:
    return [f"u:{username.strip().lower()}", f"ip:{ip}"]


def login_blocked(username: str, ip: str) -> int:
    """Seconds left on a lockout, or 0."""
    now = _time.time()
    with _fail_lock:
        left = 0
        for k in _keys(username, ip):
            recent = [t for t in _fails.get(k, []) if now - t < WINDOW_S]
            _fails[k] = recent
            if len(recent) >= MAX_FAILS:
                left = max(left, int(recent[-1] + LOCK_S - now))
        return max(left, 0)


def login_failed(username: str, ip: str) -> None:
    with _fail_lock:
        for k in _keys(username, ip):
            _fails.setdefault(k, []).append(_time.time())


def login_ok(username: str, ip: str) -> None:
    with _fail_lock:
        _fails.pop(f"u:{username.strip().lower()}", None)


def check_password_rules(pw: str) -> None:
    if len(pw) < 10:
        raise ValueError("password must be at least 10 characters")


def create_user(username: str, password: str) -> dict:
    username = username.strip()
    if not username or len(username) > 64:
        raise ValueError("username must be 1-64 characters")
    check_password_rules(password)
    if db.one("SELECT id FROM users WHERE username=?", (username,)):
        raise ValueError("username already exists")
    uid = db.execute("INSERT INTO users(username, password_hash, created_at) VALUES(?,?,?)",
                     (username, hash_password(password), db.now()))
    return db.one("SELECT id, username, created_at FROM users WHERE id=?", (uid,))  # type: ignore[return-value]


def login(username: str, password: str) -> str | None:
    u = db.one("SELECT * FROM users WHERE username=?", (username,))
    with _scrypt_slots:  # each check costs ~32 MB of scrypt memory; cap how many run at once
        if u is None:
            hash_password(password)  # same timing for unknown users
            return None
        if not verify_password(password, u["password_hash"]):
            return None
    token = secrets.token_urlsafe(32)
    exp = (datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds")
    db.execute("INSERT INTO sessions(token_hash, user_id, created_at, expires_at) VALUES(?,?,?,?)",
               (_h(token), u["id"], db.now(), exp))
    db.execute("DELETE FROM sessions WHERE expires_at < ?", (db.now(),))
    return token


def session_user(token: str | None) -> dict | None:
    if not token:
        return None
    return db.one("""SELECT u.id, u.username FROM sessions s JOIN users u ON u.id=s.user_id
                     WHERE s.token_hash=? AND s.expires_at > ?""", (_h(token), db.now()))


def logout(token: str | None) -> None:
    if token:
        db.execute("DELETE FROM sessions WHERE token_hash=?", (_h(token),))


def create_mcp_token(name: str, can_approve_continue: bool) -> dict:
    token = "vpsm_" + secrets.token_urlsafe(32)
    tid = db.execute("INSERT INTO mcp_tokens(name, token_hash, can_approve_continue, created_at) VALUES(?,?,?,?)",
                     (name.strip() or "token", _h(token), int(can_approve_continue), db.now()))
    row = mcp_token_row(tid)
    row["token"] = token
    return row


def mcp_token_row(tid: int) -> dict:
    r = db.one("SELECT id, name, can_approve_continue, created_at, last_used_at FROM mcp_tokens WHERE id=?", (tid,))
    r["can_approve_continue"] = bool(r["can_approve_continue"])  # type: ignore[index]
    return r  # type: ignore[return-value]


def list_mcp_tokens() -> list[dict]:
    return [mcp_token_row(r["id"]) for r in db.query("SELECT id FROM mcp_tokens ORDER BY id")]


def verify_mcp_token(token: str) -> dict | None:
    r = db.one("SELECT id FROM mcp_tokens WHERE token_hash=?", (_h(token),))
    if r is None:
        return None
    db.execute("UPDATE mcp_tokens SET last_used_at=? WHERE id=?", (db.now(), r["id"]))
    return mcp_token_row(r["id"])

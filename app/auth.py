"""Sign-in for the web app: one password, long-lived sessions, personal access keys for tools."""
import hashlib
import secrets
from datetime import datetime, timedelta

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHashError

from . import db

hasher = PasswordHasher()
SESSION_DAYS = 400                     # phones stay signed in; revoke from Settings
KEY_PREFIX = "wsk_"


def password_is_set():
    return bool(db.get_setting("password_hash"))


def set_password(password):
    if len(password) < 10:
        raise ValueError("Use at least 10 characters.")
    db.set_setting("password_hash", hasher.hash(password))


def check_password(password):
    stored = db.get_setting("password_hash")
    if not stored:
        return False
    try:
        return hasher.verify(stored, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def too_many_attempts(ip):
    row = db.one("SELECT count(*) AS n FROM login_attempts WHERE ip = %s AND NOT ok AND at > now() - interval '15 minutes'", (ip,))
    return row["n"] >= 8


def log_attempt(ip, ok):
    with db.tx() as cur:
        cur.execute("INSERT INTO login_attempts (ip, ok) VALUES (%s, %s)", (ip, ok))
        cur.execute("DELETE FROM login_attempts WHERE at < now() - interval '30 days'")


# ---------- web sessions ----------

def new_session(user_agent):
    sid = secrets.token_urlsafe(32)
    with db.tx() as cur:
        cur.execute("INSERT INTO web_sessions (id, user_agent) VALUES (%s, %s)", (sid, (user_agent or "")[:300]))
    return sid


def session_valid(sid):
    if not sid:
        return False
    row = db.one("SELECT last_seen, revoked_at, created_at FROM web_sessions WHERE id = %s", (sid,))
    if not row or row["revoked_at"] or row["created_at"] < datetime.now(row["created_at"].tzinfo) - timedelta(days=SESSION_DAYS):
        return False
    if row["last_seen"] < datetime.now(row["last_seen"].tzinfo) - timedelta(minutes=10):
        with db.tx() as cur:
            cur.execute("UPDATE web_sessions SET last_seen = now() WHERE id = %s", (sid,))
    return True


def end_session(sid):
    with db.tx() as cur:
        cur.execute("UPDATE web_sessions SET revoked_at = now() WHERE id = %s AND revoked_at IS NULL", (sid,))


def end_all_sessions(except_sid=None):
    with db.tx() as cur:
        cur.execute("UPDATE web_sessions SET revoked_at = now() WHERE revoked_at IS NULL AND id <> %s", (except_sid or "",))


def sessions():
    return db.all_("SELECT * FROM web_sessions WHERE revoked_at IS NULL ORDER BY last_seen DESC")


# ---------- personal access keys ----------

def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def create_key(name):
    name = (name or "").strip()[:80] or "Unnamed key"
    token = KEY_PREFIX + secrets.token_urlsafe(32)
    with db.tx() as cur:
        cur.execute("INSERT INTO api_keys (name, prefix, token_hash) VALUES (%s, %s, %s) RETURNING id",
                    (name, token[:10], _hash(token)))
        key_id = cur.fetchone()["id"]
    return key_id, token


def revoke_key(key_id):
    with db.tx() as cur:
        cur.execute("UPDATE api_keys SET revoked_at = now() WHERE id = %s AND revoked_at IS NULL", (key_id,))


def keys():
    return db.all_("SELECT id, name, prefix, created_at, last_used_at, revoked_at FROM api_keys ORDER BY revoked_at NULLS FIRST, created_at DESC")


def check_key(token):
    """Returns the key row for a valid, not revoked key, else None."""
    if not token or not token.startswith(KEY_PREFIX):
        return None
    row = db.one("SELECT id, name, last_used_at FROM api_keys WHERE token_hash = %s AND revoked_at IS NULL", (_hash(token),))
    if row and (row["last_used_at"] is None or row["last_used_at"] < datetime.now(row["last_used_at"].tzinfo) - timedelta(minutes=1)):
        with db.tx() as cur:
            cur.execute("UPDATE api_keys SET last_used_at = now() WHERE id = %s", (row["id"],))
    return row

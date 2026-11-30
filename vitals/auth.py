"""Accounts, password hashing and signed session tokens.

Same model as the reference app (C:\\v3.14 app/services/auth.py + routers/accounts.py):
PBKDF2-SHA256 password hashes, and HMAC-signed expiring tokens so sessions survive a
service restart without a session table. Additions:
  * accounts live in SQLite, not a JSON file;
  * a token carries a fingerprint of the password hash, so changing or resetting a
    password signs out every other session of that user;
  * repeated wrong passwords lock the account for a few minutes;
  * the first admin account must change its default password before doing anything else.

Roles: admin (everything, incl. Network and user management) and operator (measure,
recipes, download, analysis).
"""

import hashlib
import hmac
import json
import os
import secrets
import time

from fastapi import Depends, Header, HTTPException

from . import config, db

PBKDF2_ITERATIONS = 260_000
DEFAULT_ADMIN = ("admin", "admin")   # forced password change at first login


def hash_password(password, salt=None):
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return f"{salt.hex()}${digest.hex()}"


def verify_password(password, stored):
    try:
        salt_hex, digest_hex = stored.split("$", 1)
    except ValueError:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), PBKDF2_ITERATIONS)
    return hmac.compare_digest(digest.hex(), digest_hex)


def _load_secret():
    try:
        data = config.SECRET_FILE.read_bytes().strip()
        if len(data) >= 32:
            return data
    except OSError:
        pass
    secret = secrets.token_hex(32).encode()
    config.SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.SECRET_FILE.write_bytes(secret)
    try:
        os.chmod(config.SECRET_FILE, 0o600)
    except OSError:
        pass
    return secret


_secret = None


def _sign(body):
    global _secret
    if _secret is None:
        _secret = _load_secret()
    return hmac.new(_secret, body.encode(), hashlib.sha256).hexdigest()


def _fingerprint(password_hash):
    return hashlib.sha256(password_hash.encode()).hexdigest()[:12]


def issue_token(user):
    payload = {"u": user["username"], "r": user["role"], "p": _fingerprint(user["password_hash"]),
               "exp": int(time.time()) + config.TOKEN_TTL_S}
    body = json.dumps(payload, separators=(",", ":")).encode().hex()
    return f"{body}.{_sign(body)}"


def verify_token(token):
    """Return the current user row for a valid token, else None."""
    if not token or "." not in token:
        return None
    body, _, sig = token.partition(".")
    if not hmac.compare_digest(sig, _sign(body)):
        return None
    try:
        data = json.loads(bytes.fromhex(body))
    except (ValueError, json.JSONDecodeError):
        return None
    if data.get("exp", 0) < time.time():
        return None
    user = get_user(data.get("u", ""))
    if not user or _fingerprint(user["password_hash"]) != data.get("p"):
        return None   # password changed or account deleted since the token was issued
    return user


# ── accounts ────────────────────────────────────────────────────────────────

def get_user(username):
    return db.query_one("SELECT * FROM users WHERE username = ?", (username,))


def public(user):
    return {"username": user["username"], "role": user["role"], "must_change": bool(user["must_change"])}


def ensure_default_admin():
    if not db.query_one("SELECT 1 AS x FROM users LIMIT 1"):
        db.execute("INSERT INTO users (username, password_hash, role, must_change, created_at) "
                   "VALUES (?, ?, 'admin', 1, ?)", (DEFAULT_ADMIN[0], hash_password(DEFAULT_ADMIN[1]), db.now_text()))


def check_password_policy(password):
    if len(password) < config.MIN_PASSWORD_LEN:
        raise HTTPException(400, f"Password must be at least {config.MIN_PASSWORD_LEN} characters.")
    if password.lower() in {"password", "12345678", "admin123", "administrator"}:
        raise HTTPException(400, "That password is too common. Choose another.")


def login(username, password):
    user = get_user(username)
    now = time.time()
    if user and user["locked_until"] > now:
        wait = int(user["locked_until"] - now) + 1
        raise HTTPException(429, f"Too many failed attempts. Try again in {wait} s.")
    if not user or not verify_password(password, user["password_hash"]):
        if user:
            failures = user["failures"] + 1
            locked = now + config.LOCKOUT_S if failures >= config.MAX_LOGIN_FAILURES else 0
            db.execute("UPDATE users SET failures = ?, locked_until = ? WHERE username = ?",
                       (0 if locked else failures, locked, user["username"]))
        raise HTTPException(401, "Incorrect username or password.")
    db.execute("UPDATE users SET failures = 0, locked_until = 0 WHERE username = ?", (user["username"],))
    return user


def set_password(username, password, must_change=False):
    db.execute("UPDATE users SET password_hash = ?, must_change = ?, failures = 0, locked_until = 0 "
               "WHERE username = ?", (hash_password(password), int(must_change), username))


# ── FastAPI dependencies ────────────────────────────────────────────────────

def _token(authorization):
    # Header only, never a URL parameter: URLs end up in logs and browser history.
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


def session_user(authorization: str = Header(None)):
    """Any signed-in user, including one who still has to change the default password."""
    user = verify_token(_token(authorization))
    if not user:
        raise HTTPException(401, "Please sign in.")
    return user


def require_user(user=Depends(session_user)):
    if user["must_change"]:
        raise HTTPException(403, "Change your password before continuing.")
    return user


def require_admin(user=Depends(require_user)):
    if user["role"] != "admin":
        raise HTTPException(403, "Administrator access required.")
    return user

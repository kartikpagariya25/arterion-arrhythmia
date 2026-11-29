"""Password hashing (scrypt), JWT creation/verification and a small login-failure lockout."""
import hashlib
import hmac
import os
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt

from . import db

ALGORITHM = "HS256"
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 15, 8, 1
SCRYPT_MAXMEM = 128 * 1024 * 1024
MIN_PASSWORD_LENGTH = 10
MIN_SECRET_LENGTH = 32
MAX_FAILURES = 5            # failed logins per email and address before that address is locked out
GLOBAL_MAX_FAILURES = 25    # failed logins per email from anywhere before everyone is locked out
LOCKOUT_SECONDS = 15 * 60
MAX_TRACKED = 10000         # cap on remembered failures so they cannot be used to exhaust memory

_secret_cache: Optional[str] = None
_failures: dict = {}
_lock = threading.Lock()


# ---------- passwords ----------

_COMMON_PASSWORDS = frozenset("""
password123 password1234 password12345 password123456 passw0rd123 p@ssw0rd123 password1! 1234567890 12345678910
123456789012 0123456789 qwertyuiop qwerty1234 qwerty12345 qwertyuiop123 1q2w3e4r5t 1qaz2wsx3edc iloveyou123
letmein1234 welcome1234 welcome123! admin12345 administrator abcdefghij abcd123456 abc1234567 changeme123
monkey12345 dragon12345 football123 baseball123 trustno1234 superman123 passwordpassword
""".split())


def password_problem(password: str, email: str = "", name: str = "") -> Optional[str]:
    """Why a new password is not acceptable, or None when it is fine."""
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Use at least {MIN_PASSWORD_LENGTH} characters."
    if len(password) > 128:
        return "Use at most 128 characters."
    low = password.lower()
    if low in _COMMON_PASSWORDS or len(set(low)) <= 2:
        return "That password is too easy to guess. Choose something less common."
    squashed = "".join(c for c in low if c.isalnum())
    mail = email.strip().lower()
    identity = {mail, mail.split("@")[0], "".join(c for c in name.lower() if c.isalnum())} - {""}
    if low in identity or squashed in identity:
        return "Your password cannot be your email address or your name."
    return None


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32, maxmem=SCRYPT_MAXMEM)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${digest.hex()}"


def needs_rehash(stored: str) -> bool:
    """True when a stored hash was made with weaker parameters than the current ones."""
    try:
        scheme, n, r, p, _, _ = stored.split("$")
        return scheme != "scrypt" or (int(n), int(r), int(p)) != (SCRYPT_N, SCRYPT_R, SCRYPT_P)
    except ValueError:
        return True


def password_fingerprint(stored_hash: str) -> str:
    """Ties a token to the password it was issued for, so changing the password signs every other session out."""
    return hashlib.sha256(stored_hash.encode()).hexdigest()[:16]


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt" or not (2 ** 10 <= int(n) <= 2 ** 20) or not (1 <= int(r) <= 16) or not (1 <= int(p) <= 4):
            return False
        candidate = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=32, maxmem=SCRYPT_MAXMEM)
        return hmac.compare_digest(candidate, bytes.fromhex(digest))
    except (ValueError, TypeError):
        return False


_DUMMY_HASH = hash_password("dummy-password-for-timing")


def burn_password_check(password: str) -> None:
    """Spend the same time as a real check so unknown emails cannot be told apart by timing."""
    verify_password(password, _DUMMY_HASH)


# ---------- tokens ----------

def validate_config() -> None:
    """Refuse to start with a JWT secret that is too short to be safe."""
    env = os.environ.get("JWT_SECRET")
    if env and len(env) < MIN_SECRET_LENGTH:
        raise RuntimeError(f"JWT_SECRET must be at least {MIN_SECRET_LENGTH} characters. Generate one with: openssl rand -hex 32")


def _secret() -> str:
    global _secret_cache
    env = os.environ.get("JWT_SECRET")
    if env:
        return env
    if _secret_cache:
        return _secret_cache
    path = os.path.join(db.data_dir(), "jwt_secret")
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    try:  # created private from the first byte, never world-readable even briefly
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    with open(path, encoding="utf-8") as f:
        _secret_cache = f.read().strip()
    return _secret_cache


def create_token(user_id: int, expires_minutes: Optional[int] = None, pwf: Optional[str] = None) -> str:
    minutes = expires_minutes if expires_minutes is not None else int(os.environ.get("JWT_EXPIRE_MINUTES", "480"))
    now = datetime.now(timezone.utc)
    payload = {"sub": str(user_id), "iat": now, "exp": now + timedelta(minutes=minutes)}
    if pwf:
        payload["pwf"] = pwf
    return jwt.encode(payload, _secret(), algorithm=ALGORITHM)


def decode_claims(token: str) -> Optional[dict]:
    try:
        data = jwt.decode(token, _secret(), algorithms=[ALGORITHM], options={"require": ["exp", "sub"]})
        return {"id": int(data["sub"]), "pwf": data.get("pwf")}
    except (jwt.PyJWTError, ValueError, KeyError, TypeError):
        return None


def decode_token(token: str) -> Optional[int]:
    claims = decode_claims(token)
    return claims["id"] if claims else None


# ---------- login lockout ----------
# A failure counts against the email from that address, and against the email overall. Locking per address means
# a stranger cannot lock someone out of their own account; the overall limit still stops a distributed guesser.

def _recent(key, now):
    return [t for t in _failures.get(key, []) if now - t < LOCKOUT_SECONDS]


def _prune(now: float) -> None:
    for key in [k for k in _failures if not _recent(k, now)]:
        del _failures[key]
    if len(_failures) > MAX_TRACKED:
        for key in sorted(_failures, key=lambda k: max(_failures[k]))[: len(_failures) // 2]:
            del _failures[key]


def register_failure(email: str, ip: str = "") -> None:
    now = time.time()
    with _lock:
        for key in (("ip", email, ip), ("email", email)):
            _failures[key] = _recent(key, now) + [now]
        if len(_failures) > MAX_TRACKED:
            _prune(now)


def is_locked(email: str, ip: str = "") -> bool:
    now = time.time()
    with _lock:
        return len(_recent(("ip", email, ip), now)) >= MAX_FAILURES or len(_recent(("email", email), now)) >= GLOBAL_MAX_FAILURES


def clear_failures(email: str, ip: str = "") -> None:
    with _lock:
        _failures.pop(("ip", email, ip), None)


def reset_login_failures() -> None:
    with _lock:
        _failures.clear()

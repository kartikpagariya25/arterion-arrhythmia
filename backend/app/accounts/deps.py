"""FastAPI dependencies: who is calling, and are they allowed to."""
import os
from typing import Optional

from fastapi import Depends, HTTPException, Request

from . import db, security


def _unauthorized(detail: str = "Sign in to continue.") -> HTTPException:
    return HTTPException(status_code=401, detail=detail, headers={"WWW-Authenticate": "Bearer"})


def _bearer(request: Request) -> Optional[str]:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


def _load_user(user_id: int):
    with db.connect() as conn:
        row = conn.execute("SELECT id, email, name, role, created_at, password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row:
        return None
    user = dict(row)
    user["pwf"] = security.password_fingerprint(user.pop("password_hash"))
    return user


def _user_for(token: str) -> Optional[dict]:
    """The account a token belongs to, or None. A token stops working when the account is deleted or its password
    changes, and tokens issued without a password fingerprint are never accepted."""
    claims = security.decode_claims(token)
    if claims is None or not claims["pwf"]:
        return None
    user = _load_user(claims["id"])
    if user is None or user["pwf"] != claims["pwf"]:
        return None
    return user


def optional_user(request: Request) -> Optional[dict]:
    """The signed-in user, or None for anonymous use. A bad token is an error, never silently anonymous."""
    token = _bearer(request)
    if token is None:
        if os.environ.get("REQUIRE_AUTH", "").lower() in ("1", "true", "yes"):
            raise _unauthorized()
        return None
    user = _user_for(token)
    if user is None:
        raise _unauthorized("Your session has expired. Please sign in again.")
    return user


def current_user(request: Request) -> dict:
    token = _bearer(request)
    if token is None:
        raise _unauthorized()
    user = _user_for(token)
    if user is None:
        raise _unauthorized("Your session has expired. Please sign in again.")
    return user


def require_doctor(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "doctor":
        raise HTTPException(status_code=403, detail="This area is for doctor accounts.")
    return user

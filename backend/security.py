import base64
import hashlib
import hmac
import time

from fastapi import Depends, Header, HTTPException

from . import config

_PBKDF2_ROUNDS = 200_000


def _admin_account(db=None):
    """Best-effort AdminAccount lookup; None if DB/table unavailable."""
    try:
        from . import models
        if db is not None:
            return db.get(models.AdminAccount, 1)
        from .database import SessionLocal
        session = SessionLocal()
        try:
            return session.get(models.AdminAccount, 1)
        finally:
            session.close()
    except Exception:
        return None


def current_token_version(db=None) -> int:
    account = _admin_account(db)
    return int(account.token_version or 0) if account is not None else 0


def make_token(db=None, token_version: int | None = None) -> str:
    exp = int(time.time()) + config.TOKEN_TTL_SECONDS
    version = current_token_version(db) if token_version is None else int(token_version)
    payload = f"admin.{exp}.{version}"
    sig = hmac.new(config.SECRET_KEY.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}.{sig}".encode()).decode()


def verify_token(token: str, db=None) -> bool:
    try:
        raw = base64.urlsafe_b64decode(token.encode()).decode()
        parts = raw.rsplit(".", 3)
        if len(parts) == 4:  # admin.exp.version.sig
            role, exp, version, sig = parts
            payload = f"{role}.{exp}.{version}"
            token_version = int(version)
        else:  # legacy admin.exp.sig, valid only before any password change
            role, exp, sig = raw.rsplit(".", 2)
            payload = f"{role}.{exp}"
            token_version = 0
        expected = hmac.new(config.SECRET_KEY.encode(), payload.encode(),
                            hashlib.sha256).hexdigest()
        return (role == "admin" and int(exp) > time.time()
                and hmac.compare_digest(sig, expected)
                and token_version == current_token_version(db))
    except Exception:
        return False


def require_admin(authorization: str = Header(default="")):
    token = authorization.removeprefix("Bearer ").strip()
    if not token or not verify_token(token):
        raise HTTPException(status_code=401, detail="Admin login required")
    return True

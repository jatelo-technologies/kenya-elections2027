"""Per-user accounts, PBKDF2 password hashing, signed bearer tokens, optional TOTP 2FA."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct
import time

from fastapi import Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models import Role, User

ITER = 200_000


def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, ITER)
    return f"pbkdf2${ITER}${salt.hex()}${dk.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, it, salt, dk = stored.split("$")
        new = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), int(it))
        return hmac.compare_digest(new.hex(), dk)
    except Exception:
        return False


# ---- TOTP (RFC 6238) ----
def new_totp_secret() -> str:
    return base64.b32encode(os.urandom(10)).decode()


def totp_now(secret: str, t: float | None = None, step: int = 30) -> str:
    key = base64.b32decode(secret)
    counter = int((t or time.time()) // step)
    h = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    code = (struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def verify_totp(secret: str, code: str) -> bool:
    now = time.time()
    return any(hmac.compare_digest(totp_now(secret, now + d * 30), code) for d in (-1, 0, 1))


# ---- tokens ----
def _sign(data: bytes) -> str:
    return hmac.new(settings.secret_key.encode(), data, hashlib.sha256).hexdigest()


def make_token(user: User) -> str:
    body = base64.urlsafe_b64encode(json.dumps(
        {"uid": user.id, "role": user.role, "exp": time.time() + settings.token_ttl_minutes * 60}
    ).encode()).decode()
    return f"{body}.{_sign(body.encode())}"


def parse_token(token: str) -> dict:
    try:
        body, sig = token.rsplit(".", 1)
        if not hmac.compare_digest(sig, _sign(body.encode())):
            raise ValueError
        data = json.loads(base64.urlsafe_b64decode(body))
        if data["exp"] < time.time():
            raise ValueError
        return data
    except Exception:
        raise HTTPException(401, "invalid or expired token")


def current_user(authorization: str = Header(default=""), db: Session = Depends(get_db)) -> User:
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "missing bearer token")
    data = parse_token(authorization[7:])
    user = db.get(User, data["uid"])
    if not user or not user.active:
        raise HTTPException(401, "unknown or disabled user")
    return user


def require(*roles: Role):
    allowed = {r.value for r in roles} | {Role.ADMIN.value}

    def dep(user: User = Depends(current_user)) -> User:
        if user.role not in allowed:
            raise HTTPException(403, f"role '{user.role}' not permitted")
        return user

    return dep


def is_super(user: User) -> bool:
    return user.role == Role.ADMIN.value and user.username.strip().lower() == settings.super_admin.strip().lower()


def require_super(user: User = Depends(current_user)) -> User:
    """Only the super admin may change content. Other admins can still look, but not edit."""
    if not is_super(user):
        raise HTTPException(403, "only the super admin can change content")
    return user


def create_user(db: Session, username: str, password: str, role: Role, with_totp=False) -> User:
    u = User(
        username=username, password_hash=hash_password(password), role=role.value,
        totp_secret=new_totp_secret() if with_totp else None,
    )
    db.add(u)
    db.flush()
    return u

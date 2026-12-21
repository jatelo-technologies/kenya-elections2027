from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import User
from ..schemas import LoginIn
from ..services import audit
from ..services.auth import is_super, make_token, verify_password, verify_totp

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login")
def login(body: LoginIn, db: Session = Depends(get_db)):
    user = db.scalars(select(User).where(User.username == body.username)).first()
    if not user or not user.active or not verify_password(body.password, user.password_hash):
        audit.log(db, body.username, "auth.failed", "login")
        db.commit()
        raise HTTPException(401, "invalid credentials")
    if user.totp_secret and not (body.totp and verify_totp(user.totp_secret, body.totp)):
        audit.log(db, user.username, "auth.totp_failed", "login")
        db.commit()
        raise HTTPException(401, "two-factor code required or invalid")
    audit.log(db, user.username, "auth.login", "login")
    db.commit()
    return {"token": make_token(user), "role": user.role, "username": user.username,
            "super_admin": is_super(user)}

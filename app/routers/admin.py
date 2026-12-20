"""Admin-only setup endpoints so a deployment can be configured from the browser."""
from __future__ import annotations

import csv
import io

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models import Candidate, CandidatePhoto, EvidenceItem, PollingStation, Role, User
from ..services import audit, registry, tally
from ..services.auth import create_user, require

router = APIRouter(prefix="/api/admin", tags=["admin"])
admin = require()  # require() always allows admin; no other role is added


class UserIn(BaseModel):
    username: str = Field(min_length=3, max_length=80)
    password: str = Field(min_length=10)
    role: Role
    totp: bool = False


@router.get("/users")
def users(db: Session = Depends(get_db), _: User = Depends(admin)):
    return [{"id": u.id, "username": u.username, "role": u.role, "active": u.active, "totp": bool(u.totp_secret)}
            for u in db.scalars(select(User).order_by(User.id))]


@router.post("/users")
def add_user(body: UserIn, db: Session = Depends(get_db), me: User = Depends(admin)):
    if db.scalar(select(User.id).where(User.username == body.username)):
        raise HTTPException(409, "username taken")
    u = create_user(db, body.username, body.password, body.role, with_totp=body.totp)
    audit.log(db, me.username, "user.created", u.username, {"role": body.role.value})
    db.commit()
    # the TOTP secret is shown once, here, so it can go into an authenticator app
    return {"id": u.id, "username": u.username, "role": u.role, "totp_secret": u.totp_secret}


@router.post("/users/{user_id}/disable")
def disable_user(user_id: int, db: Session = Depends(get_db), me: User = Depends(admin)):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404)
    if u.id == me.id:
        raise HTTPException(400, "you cannot disable yourself")
    u.active = False
    audit.log(db, me.username, "user.disabled", u.username)
    db.commit()
    return {"ok": True}


def _rows(upload: bytes, required: set[str]) -> list[dict]:
    try:
        reader = csv.DictReader(io.StringIO(upload.decode("utf-8-sig")))
    except UnicodeDecodeError:
        raise HTTPException(400, "CSV must be UTF-8")
    missing = required - set(reader.fieldnames or [])
    if missing:
        raise HTTPException(400, f"CSV is missing columns: {sorted(missing)}")
    return list(reader)


@router.post("/registry")
async def import_registry(file: UploadFile = File(...), replace: bool = False, label: str = "",
                          db: Session = Depends(get_db), me: User = Depends(admin)):
    """CSV columns: code,name,ward,constituency,county,registered_voters. Safe to re-run (upsert).
    replace=true swaps out the whole register, but only before any form or result exists."""
    try:
        reader = csv.DictReader(io.StringIO((await file.read()).decode("utf-8-sig")))
    except UnicodeDecodeError:
        raise HTTPException(400, "CSV must be UTF-8")
    try:
        n = registry.load_rows(db, registry.parse_rows(reader), replace=replace)
    except registry.RegistryError as e:
        db.rollback()
        raise HTTPException(409 if "replaced" in str(e) else 400, str(e))
    registry.set_source(db, label or f"Imported from {file.filename or 'upload'}")
    audit.log(db, me.username, "registry.imported", file.filename or "upload", {"stations": n, "replace": replace})
    db.commit()
    return {"imported": n, "total_stations": db.scalar(select(func.count(PollingStation.code)))}


@router.post("/candidates")
async def import_candidates(file: UploadFile = File(...), db: Session = Depends(get_db), me: User = Depends(admin)):
    """CSV columns: name,party,ballot_order. Replaces the list, but only before any form is received."""
    if db.scalar(select(func.count(EvidenceItem.id))):
        raise HTTPException(409, "forms already received; the candidate list is locked")
    rows = _rows(await file.read(), {"name", "ballot_order"})
    db.query(Candidate).filter(Candidate.race == settings.race).delete()
    db.query(CandidatePhoto).delete()  # portraits were for the old list; never carry a face onto a new name
    for r in rows:
        db.add(Candidate(race=settings.race, name=r["name"].strip(), party=(r.get("party") or "").strip(),
                         ballot_order=int(r["ballot_order"])))
    audit.log(db, me.username, "candidates.imported", file.filename or "upload", {"candidates": len(rows)})
    db.commit()
    tally.live.reset()
    return {"imported": len(rows)}


MAX_PHOTO = 8 * 1024 * 1024


@router.post("/candidates/photo/{slot}")
async def upload_candidate_photo(slot: int, file: UploadFile = File(...), db: Session = Depends(get_db),
                                 me: User = Depends(admin)):
    """Portrait for ballot slot `slot` (1-20). Re-encoded as a 480x600 JPEG so nothing odd is ever served."""
    if not 1 <= slot <= 20:
        raise HTTPException(400, "slot must be between 1 and 20")
    raw = await file.read()
    if len(raw) > MAX_PHOTO:
        raise HTTPException(413, "photo must be under 8 MB")
    from PIL import Image, ImageOps, UnidentifiedImageError
    try:
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError):
        raise HTTPException(400, "that file is not a readable image (use JPG, PNG or WebP)")
    img = ImageOps.fit(img, (480, 600), method=Image.LANCZOS, centering=(0.5, 0.35))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88, optimize=True)
    row = db.get(CandidatePhoto, slot)
    if row:
        row.data, row.content_type = buf.getvalue(), "image/jpeg"
        from ..models import utcnow
        row.updated_at = utcnow()
    else:
        db.add(CandidatePhoto(slot=slot, data=buf.getvalue(), content_type="image/jpeg"))
    audit.log(db, me.username, "candidate.photo_set", str(slot), {"bytes": len(buf.getvalue())})
    db.commit()
    return {"slot": slot, "ok": True}


@router.delete("/candidates/photo/{slot}")
def delete_candidate_photo(slot: int, db: Session = Depends(get_db), me: User = Depends(admin)):
    row = db.get(CandidatePhoto, slot)
    if not row:
        raise HTTPException(404)
    db.delete(row)
    audit.log(db, me.username, "candidate.photo_removed", str(slot))
    db.commit()
    return {"ok": True}


@router.get("/status")
def status(db: Session = Depends(get_db), _: User = Depends(admin)):
    return {"stations": db.scalar(select(func.count(PollingStation.code))),
            "candidates": db.scalar(select(func.count(Candidate.id))),
            "users": db.scalar(select(func.count(User.id))),
            "evidence": db.scalar(select(func.count(EvidenceItem.id))),
            "snapshot_interval_s": settings.snapshot_interval}

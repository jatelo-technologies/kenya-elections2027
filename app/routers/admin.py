"""Admin-only setup endpoints so a deployment can be configured from the browser."""
from __future__ import annotations

import csv
import io

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models import Candidate, EvidenceItem, PollingStation, Role, User
from ..services import audit, registry, tally
from ..services import candidates as cand_svc
from ..services.auth import create_user, require, require_super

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
def add_user(body: UserIn, db: Session = Depends(get_db), me: User = Depends(require_super)):
    if db.scalar(select(User.id).where(User.username == body.username)):
        raise HTTPException(409, "username taken")
    u = create_user(db, body.username, body.password, body.role, with_totp=body.totp)
    audit.log(db, me.username, "user.created", u.username, {"role": body.role.value})
    db.commit()
    # the TOTP secret is shown once, here, so it can go into an authenticator app
    return {"id": u.id, "username": u.username, "role": u.role, "totp_secret": u.totp_secret}


@router.post("/users/{user_id}/disable")
def disable_user(user_id: int, db: Session = Depends(get_db), me: User = Depends(require_super)):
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
                          db: Session = Depends(get_db), me: User = Depends(require_super)):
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
async def import_candidates(file: UploadFile = File(...), db: Session = Depends(get_db), me: User = Depends(require_super)):
    """CSV columns: name,ballot_order and optionally party,running_mate,coalition. Replaces the list, but only before any form is received."""
    if db.scalar(select(func.count(EvidenceItem.id))):
        raise HTTPException(409, "forms already received; the candidate list is locked")
    rows = _rows(await file.read(), {"name", "ballot_order"})
    db.query(Candidate).filter(Candidate.race == settings.race).delete()
    cand_svc.clear_images(db)  # images were for the old list; never carry a face onto a new name
    for r in rows:
        db.add(Candidate(race=settings.race, name=r["name"].strip(), party=(r.get("party") or "").strip(),
                         ballot_order=int(r["ballot_order"]), running_mate=(r.get("running_mate") or "").strip(),
                         coalition=(r.get("coalition") or "").strip()))
    audit.log(db, me.username, "candidates.imported", file.filename or "upload", {"candidates": len(rows)})
    db.commit()
    tally.live.reset()
    return {"imported": len(rows)}


def _locked(db: Session) -> bool:
    """Once forms arrive the ballot is fixed: no adding, removing or renumbering candidates."""
    return bool(db.scalar(select(func.count(EvidenceItem.id))))


def _slot(n: int) -> int:
    if not 1 <= n <= cand_svc.MAX_SLOT:
        raise HTTPException(400, f"ballot number must be between 1 and {cand_svc.MAX_SLOT}")
    return n


async def _read_image(upload: UploadFile | None, kind: str):
    if upload is None or not upload.filename:
        return None
    try:
        return cand_svc.prepare_image(await upload.read(), kind)
    except cand_svc.ImageError as e:
        raise HTTPException(400, f"{kind}: {e}")


@router.get("/candidates")
def list_candidates(db: Session = Depends(get_db), _: User = Depends(admin)):
    return {"locked": _locked(db), "candidates": cand_svc.listing(db)}


@router.post("/candidate")
async def save_candidate(
    ballot_order: int = Form(...),
    name: str = Form(..., min_length=2, max_length=200),
    running_mate: str = Form("", max_length=200),
    party: str = Form("", max_length=120),
    coalition: str = Form("", max_length=200),
    photo: UploadFile | None = File(None),
    deputy_photo: UploadFile | None = File(None),
    symbol: UploadFile | None = File(None),
    db: Session = Depends(get_db),
    me: User = Depends(require_super),
):
    """Add a presidential ticket, or update the one on that ballot number. Images are optional and a
    missing image leaves the existing one alone. Adding a new ballot number is locked once forms arrive."""
    slot = _slot(ballot_order)
    imgs = {k: await _read_image(f, k) for k, f in (("photo", photo), ("deputy", deputy_photo), ("symbol", symbol))}
    row = db.scalars(select(Candidate).where(Candidate.race == settings.race, Candidate.ballot_order == slot)).first()
    if row is None and _locked(db):
        raise HTTPException(409, "forms already received; candidates can no longer be added")
    created = row is None
    if created:
        row = Candidate(race=settings.race, ballot_order=slot, name="")
        db.add(row)
    row.name, row.running_mate = name.strip(), running_mate.strip()
    row.party, row.coalition = party.strip(), coalition.strip()
    for kind, got in imgs.items():
        if got:
            cand_svc.set_image(db, slot, kind, *got)
    audit.log(db, me.username, "candidate.created" if created else "candidate.updated", str(slot),
              {"name": row.name, "running_mate": row.running_mate, "party": row.party, "coalition": row.coalition,
               "images": [k for k, v in imgs.items() if v]})
    db.commit()
    tally.live.reset()
    return {"ok": True, "created": created, "ballot_order": slot}


@router.delete("/candidate/{slot}")
def delete_candidate(slot: int, db: Session = Depends(get_db), me: User = Depends(require_super)):
    if _locked(db):
        raise HTTPException(409, "forms already received; candidates can no longer be removed")
    row = db.scalars(select(Candidate).where(Candidate.race == settings.race, Candidate.ballot_order == slot)).first()
    if not row:
        raise HTTPException(404)
    db.delete(row)
    for kind in cand_svc.KINDS:
        cand_svc.delete_image(db, slot, kind)
    audit.log(db, me.username, "candidate.deleted", str(slot), {"name": row.name})
    db.commit()
    tally.live.reset()
    return {"ok": True}


@router.post("/candidates/{kind}/{slot}")
async def upload_candidate_image(kind: str, slot: int, file: UploadFile = File(...), db: Session = Depends(get_db),
                                 me: User = Depends(require_super)):
    """kind is photo (candidate portrait), deputy (running mate portrait) or symbol (party symbol)."""
    if kind not in cand_svc.KINDS:
        raise HTTPException(404)
    got = await _read_image(file, kind)
    cand_svc.set_image(db, _slot(slot), kind, *got)
    audit.log(db, me.username, f"candidate.{kind}_set", str(slot), {"bytes": len(got[0])})
    db.commit()
    return {"slot": slot, "kind": kind, "ok": True}


@router.delete("/candidates/{kind}/{slot}")
def delete_candidate_image(kind: str, slot: int, db: Session = Depends(get_db), me: User = Depends(require_super)):
    if kind not in cand_svc.KINDS or not cand_svc.delete_image(db, slot, kind):
        raise HTTPException(404)
    audit.log(db, me.username, f"candidate.{kind}_removed", str(slot))
    db.commit()
    return {"ok": True}


@router.get("/status")
def status(db: Session = Depends(get_db), _: User = Depends(admin)):
    return {"stations": db.scalar(select(func.count(PollingStation.code))),
            "candidates": db.scalar(select(func.count(Candidate.id))),
            "users": db.scalar(select(func.count(User.id))),
            "evidence": db.scalar(select(func.count(EvidenceItem.id))),
            "snapshot_interval_s": settings.snapshot_interval}

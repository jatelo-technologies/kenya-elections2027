"""Staff API: clerks, adjudicators, QA, admin, auditors. Kept separate from the public API."""
from __future__ import annotations

import csv
import io

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import (
    AuditEvent, Candidate, Entry, EvidenceItem, Flag, Role, StationResult, Status, User,
)
from ..schemas import AdjudicateIn, AggregateIn, CorrectIn, EntryIn, ResolveIn
from ..services import audit, evidence, reconcile, tally, workflow
from ..services.auth import current_user, require
from ..services.ocr import get_engine

router = APIRouter(prefix="/api/staff", tags=["staff"])

clerk = require(Role.CLERK, Role.ADJUDICATOR, Role.QA_LEAD)
adjudicator = require(Role.ADJUDICATOR)
qa = require(Role.QA_LEAD, Role.ADJUDICATOR)
auditor = require(Role.AUDITOR, Role.QA_LEAD)
# Publishing and editing results is reserved for the super admin only.
super_admin = require()


def _err(e: Exception):
    raise HTTPException(400, str(e))


@router.get("/ballot")
def ballot(db: Session = Depends(get_db), _: User = Depends(current_user)):
    from ..config import settings
    return [{"id": str(c.id), "name": c.name, "party": c.party}
            for c in db.scalars(select(Candidate).where(Candidate.race == settings.race).order_by(Candidate.ballot_order))]


@router.get("/next")
def next_form(db: Session = Depends(get_db), user: User = Depends(clerk)):
    ev = workflow.next_assignment(db, user)
    if not ev:
        return {"evidence": None}
    # OCR pre-fill is a hint only and is never counted as an entry
    hint = None
    if ev.ocr_values is None:
        vals, conf = get_engine().read(evidence.read_evidence(ev))
        if vals:
            ev.ocr_values, ev.ocr_confidence = vals, conf
            db.commit()
    if ev.ocr_values:
        hint = {"values": ev.ocr_values, "confidence": ev.ocr_confidence}
    # blind: no other clerk's entry is ever returned here
    return {"evidence": {"id": ev.id, "station_code": ev.station_code, "image_url": f"/api/staff/evidence/{ev.id}/image"},
            "ocr_hint": hint}


@router.get("/evidence/{evidence_id}/image")
def evidence_image(evidence_id: int, db: Session = Depends(get_db), _: User = Depends(current_user)):
    ev = db.get(EvidenceItem, evidence_id)
    if not ev:
        raise HTTPException(404)
    return Response(evidence.read_evidence(ev), media_type="image/png")


@router.post("/entries")
def submit_entry(body: EntryIn, db: Session = Depends(get_db), user: User = Depends(clerk)):
    try:
        e = workflow.submit_entry(db, user, body.evidence_id, body.values.model_dump(), body.checklist.model_dump())
        res = db.get(StationResult, e.station_code)
        tally.incremental_update(db, e.station_code)
        db.commit()
    except workflow.WorkflowError as ex:
        db.rollback()
        _err(ex)
    # clerk learns only that the entry was recorded, never the other clerk's values
    return {"recorded": True, "station_code": e.station_code}


@router.get("/disputes")
def disputes(db: Session = Depends(get_db), _: User = Depends(adjudicator)):
    rows = db.scalars(select(StationResult).where(StationResult.status == Status.DISPUTED.value))
    return [{"station_code": r.station_code, "evidence_id": r.evidence_id} for r in rows]


@router.get("/disputes/{code}")
def dispute_detail(code: str, db: Session = Depends(get_db), user: User = Depends(adjudicator)):
    try:
        entries = workflow.entries_for_adjudication(db, code)
    except workflow.WorkflowError as ex:
        _err(ex)
    res = db.get(StationResult, code)
    return {"station_code": code, "image_url": f"/api/staff/evidence/{res.evidence_id}/image",
            "entries": [{"entry_id": e.id, "values": e.values, "checklist": e.checklist} for e in entries]}


@router.post("/adjudicate")
def adjudicate(body: AdjudicateIn, db: Session = Depends(get_db), user: User = Depends(super_admin)):
    try:
        workflow.adjudicate(db, user, body.station_code, body.values.model_dump(), body.checklist.model_dump(), body.reason)
        tally.incremental_update(db, body.station_code)
        db.commit()
    except workflow.WorkflowError as ex:
        db.rollback()
        _err(ex)
    return {"ok": True}


@router.get("/flags")
def flags(db: Session = Depends(get_db), _: User = Depends(qa)):
    rows = db.scalars(select(Flag).where(Flag.resolved_at.is_(None)).order_by(Flag.opened_at))
    return [{"id": f.id, "station_code": f.station_code, "type": f.type, "details": f.details} for f in rows]


@router.post("/flags/{flag_id}/resolve")
def resolve(flag_id: int, body: ResolveIn, db: Session = Depends(get_db), user: User = Depends(super_admin)):
    try:
        f = workflow.resolve_flag(db, user, flag_id, body.resolution)
        tally.incremental_update(db, f.station_code)
        db.commit()
    except workflow.WorkflowError as ex:
        db.rollback()
        _err(ex)
    return {"ok": True}


@router.post("/correct")
def correct(body: CorrectIn, db: Session = Depends(get_db), user: User = Depends(super_admin)):
    try:
        workflow.correct_verified(db, user, body.station_code, body.values.model_dump(), body.reason)
        tally.incremental_update(db, body.station_code)
        db.commit()
    except workflow.WorkflowError as ex:
        db.rollback()
        _err(ex)
    return {"ok": True}


@router.get("/clerk-stats")
def clerk_stats(db: Session = Depends(get_db), _: User = Depends(qa)):
    """Per-clerk accuracy: share of their entries that matched the partner entry or the
    adjudicated value."""
    out = {}
    for u in db.scalars(select(User).where(User.role == Role.CLERK.value)):
        mine = db.scalars(select(Entry).where(Entry.clerk_id == u.id, Entry.kind == "clerk")).all()
        ok = 0
        judged = 0
        for e in mine:
            res = db.get(StationResult, e.station_code)
            if res.status in (Status.MATCHED.value, Status.VERIFIED.value, Status.ADJUDICATED.value) and res.verified_values:
                judged += 1
                ok += int(e.values == res.verified_values)
        out[u.username] = {"entries": len(mine), "judged": judged, "agreeing": ok,
                           "accuracy_pct": round(100 * ok / judged, 1) if judged else None}
    return out


@router.get("/spot-check")
def spot_check(n: int = 20, db: Session = Depends(get_db), _: User = Depends(qa)):
    """Random sample of matched/verified records for QA re-review."""
    rows = db.scalars(select(StationResult).where(StationResult.status == Status.VERIFIED.value).order_by(func.random()).limit(n))
    return [{"station_code": r.station_code, "evidence_id": r.evidence_id} for r in rows]


@router.get("/audit/verify")
def audit_verify(db: Session = Depends(get_db), _: User = Depends(auditor)):
    return {"chain": audit.verify_chain(db), "evidence": evidence.verify_evidence_integrity(db)}


@router.get("/audit/events")
def audit_events(limit: int = 100, db: Session = Depends(get_db), _: User = Depends(auditor)):
    rows = db.scalars(select(AuditEvent).order_by(AuditEvent.id.desc()).limit(min(limit, 1000)))
    return [{"id": e.id, "at": e.at, "actor": e.actor, "action": e.action, "subject": e.subject,
             "payload": e.payload, "hash": e.hash} for e in rows]


@router.post("/audit/digest")
def digest(db: Session = Depends(get_db), _: User = Depends(auditor)):
    return audit.publish_daily_digest(db)


@router.post("/recompute-check")
def recompute(db: Session = Depends(get_db), _: User = Depends(auditor)):
    return tally.check_recompute(db)


@router.post("/snapshot")
def snapshot(db: Session = Depends(get_db), user: User = Depends(super_admin)):
    snap = tally.build_snapshot(db)
    audit.log(db, user.username, "snapshot.published", str(snap["snapshot_id"]),
              {"stations": snap["stations_included"], "sha256": snap["sha256"]})
    db.commit()
    return {"snapshot_id": snap["snapshot_id"], "stations_included": snap["stations_included"]}


@router.post("/reconcile/aggregate")
def reconcile_aggregate(body: AggregateIn, db: Session = Depends(get_db), user: User = Depends(super_admin)):
    try:
        res = reconcile.station_vs_aggregate(db, body.level, body.name, body.official, actor=user.username)
    except ValueError as ex:
        _err(ex)
    db.commit()
    return res

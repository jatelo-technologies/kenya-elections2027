"""Verification workflow (sections 5.4, 5.5, 6).

RECEIVED -> PROCESSED -> IN_ENTRY -> MATCHED | DISPUTED -> ADJUDICATED
MATCHED / ADJUDICATED + validation -> VERIFIED
Side flags: FAILED_VALIDATION, SOURCE_CONFLICT, ILLEGIBLE, DUPLICATE, SUPERSEDED.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import (
    Entry, EvidenceItem, Flag, FlagType, Status, StationResult, StationResultVersion, User,
)
from . import audit
from .validation import validate_values


class WorkflowError(Exception):
    pass


def open_flags(db: Session, station_code: str) -> list[Flag]:
    return list(db.scalars(select(Flag).where(Flag.station_code == station_code, Flag.resolved_at.is_(None))))


def _norm(values: dict) -> dict:
    return {
        "candidates": {str(k): v for k, v in sorted(values["candidates"].items(), key=lambda kv: int(kv[0]))},
        "total_valid": values["total_valid"], "rejected": values["rejected"], "total_cast": values["total_cast"],
    }


def next_assignment(db: Session, clerk: User) -> EvidenceItem | None:
    """Give a clerk an evidence item they have not entered, prioritising risk:
    illegible-free items with flags/low OCR confidence first, then oldest."""
    entered = select(Entry.evidence_id).where(Entry.clerk_id == clerk.id)
    q = (
        select(EvidenceItem)
        .join(StationResult, StationResult.evidence_id == EvidenceItem.id)
        .where(
            EvidenceItem.quality_ok.is_(True),
            EvidenceItem.duplicate_of.is_(None),
            StationResult.status.in_([Status.PROCESSED.value, Status.IN_ENTRY.value]),
            EvidenceItem.id.not_in(entered),
        )
        .order_by(
            # items that already have one entry get finished first
            select(func.count(Entry.id)).where(
                Entry.evidence_id == EvidenceItem.id, Entry.kind == "clerk"
            ).correlate(EvidenceItem).scalar_subquery().desc(),
            EvidenceItem.ocr_confidence.asc().nulls_last(),
            EvidenceItem.id.asc(),
        )
    )
    for ev in db.scalars(q):
        n = db.scalar(select(func.count(Entry.id)).where(Entry.evidence_id == ev.id, Entry.kind == "clerk"))
        if n < 2:
            return ev
    return None


def submit_entry(db: Session, clerk: User, evidence_id: int, values: dict, checklist: dict) -> Entry:
    ev = db.get(EvidenceItem, evidence_id)
    if not ev:
        raise WorkflowError("evidence not found")
    res = db.get(StationResult, ev.station_code)
    if res.evidence_id != ev.id:
        raise WorkflowError("this evidence item is not the primary image for the station")
    if res.status not in (Status.PROCESSED.value, Status.IN_ENTRY.value):
        raise WorkflowError(f"station is {res.status}; entry not open")
    if db.scalar(select(Entry.id).where(Entry.evidence_id == ev.id, Entry.clerk_id == clerk.id, Entry.kind == "clerk")):
        raise WorkflowError("you already entered this form")
    count = db.scalar(select(func.count(Entry.id)).where(Entry.evidence_id == ev.id, Entry.kind == "clerk"))
    if count >= 2:
        raise WorkflowError("two entries already recorded")

    try:
        values = _norm(values)
    except Exception:
        raise WorkflowError("malformed values")

    entry = Entry(evidence_id=ev.id, station_code=ev.station_code, clerk_id=clerk.id,
                  values=values, checklist=checklist or {}, kind="clerk")
    db.add(entry)
    db.flush()
    audit.log(db, clerk.username, "entry.submitted", ev.station_code, {"entry_id": entry.id, "evidence_id": ev.id})
    res.status = Status.IN_ENTRY.value

    if count == 1:
        first = db.scalars(select(Entry).where(Entry.evidence_id == ev.id, Entry.kind == "clerk", Entry.id != entry.id)).first()
        if first.values == entry.values and _cl(first.checklist) == _cl(entry.checklist):
            res.status = Status.MATCHED.value
            audit.log(db, "system", "entry.matched", ev.station_code, {"entries": [first.id, entry.id]})
            _finalise(db, ev.station_code, entry.values, entry.checklist, author=clerk, reason="two matching entries", actor="system")
        else:
            res.status = Status.DISPUTED.value
            audit.log(db, "system", "entry.disputed", ev.station_code, {"entries": [first.id, entry.id]})
    return entry


def _cl(c: dict) -> tuple:
    return (bool(c.get("signature_present")), bool(c.get("stamp_present")))


def entries_for_adjudication(db: Session, station_code: str) -> list[Entry]:
    res = db.get(StationResult, station_code)
    if not res or res.status != Status.DISPUTED.value:
        raise WorkflowError("station is not disputed")
    return list(db.scalars(select(Entry).where(Entry.evidence_id == res.evidence_id, Entry.kind == "clerk")))


def adjudicate(db: Session, adjudicator: User, station_code: str, values: dict, checklist: dict, reason: str) -> None:
    if not reason or not reason.strip():
        raise WorkflowError("a reason is required")
    res = db.get(StationResult, station_code)
    if not res or res.status != Status.DISPUTED.value:
        raise WorkflowError("station is not disputed")
    clerk_ids = set(db.scalars(select(Entry.clerk_id).where(Entry.evidence_id == res.evidence_id, Entry.kind == "clerk")))
    if adjudicator.id in clerk_ids:
        raise WorkflowError("adjudicator cannot be one of the entering clerks")
    values = _norm(values)
    entry = Entry(evidence_id=res.evidence_id, station_code=station_code, clerk_id=adjudicator.id,
                  values=values, checklist=checklist or {}, kind="adjudication", reason=reason)
    db.add(entry)
    db.flush()
    res.status = Status.ADJUDICATED.value
    audit.log(db, adjudicator.username, "entry.adjudicated", station_code, {"entry_id": entry.id, "reason": reason})
    _finalise(db, station_code, values, checklist, author=adjudicator, reason=reason, actor=adjudicator.username)


def _finalise(db: Session, station_code: str, values: dict, checklist: dict, author: User, reason: str, actor: str) -> None:
    """Run validation. Pass -> VERIFIED. Fail -> FAILED_VALIDATION flag, status stays MATCHED/ADJUDICATED.
    Both facts are recorded: 'matches the form' (we reached here) and 'form is consistent'."""
    res = db.get(StationResult, station_code)
    fails = validate_values(db, station_code, values, checklist)
    res.internally_consistent = not fails
    res.verified_values = values  # transcription that matches the form; only counted when VERIFIED
    if fails:
        db.add(Flag(station_code=station_code, type=FlagType.FAILED_VALIDATION.value, details={"failures": fails}))
        audit.log(db, actor, "validation.failed", station_code, {"failures": fails})
        return
    _promote(db, res, author, reason, actor)


def _promote(db: Session, res: StationResult, author: User, reason: str, actor: str) -> None:
    res.version += 1
    res.status = Status.VERIFIED.value
    res.verified_at = datetime.now(timezone.utc)
    db.add(StationResultVersion(station_code=res.station_code, version=res.version,
                                values=res.verified_values, reason=reason, author_id=author.id))
    audit.log(db, actor, "result.verified", res.station_code, {"version": res.version})


def resolve_flag(db: Session, user: User, flag_id: int, resolution: str) -> Flag:
    """Resolve a flag. For FAILED_VALIDATION the form itself is inconsistent, so resolving it
    is an explicit, audited human decision (e.g. the form is genuinely inconsistent but the
    transcription is correct and the inconsistency is on the paper)."""
    if not resolution.strip():
        raise WorkflowError("a resolution reason is required")
    flag = db.get(Flag, flag_id)
    if not flag or flag.resolved_at:
        raise WorkflowError("flag not found or already resolved")
    flag.resolved_at = datetime.now(timezone.utc)
    flag.resolved_by = user.id
    flag.resolution = resolution
    audit.log(db, user.username, "flag.resolved", flag.station_code, {"flag_id": flag.id, "type": flag.type, "resolution": resolution})
    db.flush()
    # A form that is inconsistent on paper but correctly transcribed becomes VERIFIED once a
    # human has explicitly resolved the validation flag and nothing else is open.
    res = db.get(StationResult, flag.station_code)
    if (
        flag.type == FlagType.FAILED_VALIDATION.value
        and res.status in (Status.MATCHED.value, Status.ADJUDICATED.value)
        and res.verified_values
        and not open_flags(db, flag.station_code)
    ):
        _promote(db, res, user, f"validation flag resolved: {resolution}", user.username)
    return flag


def correct_verified(db: Session, user: User, station_code: str, values: dict, reason: str) -> None:
    """Corrections create a new version with a reason and author. Nothing is overwritten."""
    if not reason.strip():
        raise WorkflowError("a reason is required")
    res = db.get(StationResult, station_code)
    if not res or res.status != Status.VERIFIED.value:
        raise WorkflowError("station is not verified")
    values = _norm(values)
    fails = validate_values(db, station_code, values, {"signature_present": True, "stamp_present": True})
    if fails:
        raise WorkflowError(f"corrected values fail validation: {fails}")
    res.verified_values = values
    _promote(db, res, user, reason, user.username)

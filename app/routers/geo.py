"""Public, read-only geography: counties, constituencies, wards and polling stations."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models import Flag, PollingStation as PS, StationResult
from ..services import reference2026 as ref2026, registry

router = APIRouter(prefix="/api/public", tags=["public"])


def _special() -> set[str]:
    return {x.strip().lower() for x in settings.special_areas.split(",") if x.strip()}


@router.get("/config")
def public_config(db: Session = Depends(get_db)):
    """Everything the public page needs that is not a result: election time, labels, register source."""
    return {
        "label": settings.public_label,
        "election_name": settings.election_name,
        "election_opens_at": settings.election_opens_at,
        "election_closes_at": settings.election_closes_at,
        "race": settings.race,
        "form_name": settings.form_name,
        "registry_source": registry.get_source(db),
        "server_time": datetime.now(timezone.utc).isoformat(),
    }


def _county_rows(db: Session) -> list[dict]:
    """One row per county in IEBC code order, with constituency, ward, station and voter counts."""
    base = db.execute(select(PS.county, func.min(PS.code), func.count(), func.sum(PS.registered_voters))
                      .group_by(PS.county)).all()
    cons = {}
    for county, constituency in db.execute(select(PS.county, PS.constituency).distinct()):
        cons.setdefault(county, set()).add(constituency)
    wards = {}
    for county, constituency, ward in db.execute(select(PS.county, PS.constituency, PS.ward).distinct()):
        wards.setdefault(county, set()).add((constituency, ward))
    special = _special()
    cur = ref2026.counties()
    rows = []
    for c, code, n, v in base:
        r = {"name": c, "code": code[:3], "constituencies": len(cons.get(c, ())), "wards": len(wards.get(c, ())),
             "stations": n, "registered_voters": int(v or 0), "special": c.lower() in special}
        o = cur.get(ref2026.key(c))
        if o and not r["special"]:  # current IEBC figures replace the 2017 county totals
            r.update(registered_voters=o["registered_voters"], constituencies=o["constituencies"],
                     stations=o["stations"], as_at=ref2026.AS_AT)
        rows.append(r)
    return sorted(rows, key=lambda r: r["code"])


@router.get("/geo/summary")
def geo_summary(db: Session = Depends(get_db)):
    rows = _county_rows(db)
    main = [r for r in rows if not r["special"]]
    current = bool(ref2026.counties()) and all("as_at" in r for r in main) and len(main) == 47
    voters = ref2026.NATIONAL_REGISTERED if current else sum(r["registered_voters"] for r in rows)
    return {
        "counties": len(main),
        "constituencies": sum(r["constituencies"] for r in main),
        "wards": sum(r["wards"] for r in main),
        "stations": sum(r["stations"] for r in (main if current else rows)),
        "registered_voters": voters,
        "registered_as_at": ref2026.AS_AT if current else None,
        "special_areas": [r for r in rows if r["special"]],
        "registry_source": ref2026.SOURCE if current else registry.get_source(db),
    }


@router.get("/geo/counties")
def geo_counties(db: Session = Depends(get_db)):
    return _county_rows(db)


@router.get("/geo/constituencies")
def geo_constituencies(county: str, db: Session = Depends(get_db)):
    q = (select(PS.constituency, func.min(PS.code), func.count(), func.sum(PS.registered_voters))
         .where(PS.county == county).group_by(PS.constituency))
    rows = db.execute(q).all()
    if not rows:
        raise HTTPException(404, "unknown county")
    wards = {}
    for constituency, ward in db.execute(select(PS.constituency, PS.ward).where(PS.county == county).distinct()):
        wards.setdefault(constituency, set()).add(ward)
    out = [{"name": c, "code": code[3:6], "wards": len(wards.get(c, ())), "stations": n, "registered_voters": int(v or 0)}
           for c, code, n, v in rows]
    return sorted(out, key=lambda r: r["code"])


@router.get("/geo/wards")
def geo_wards(constituency: str, county: str = "", db: Session = Depends(get_db)):
    q = (select(PS.ward, func.min(PS.code), func.count(), func.sum(PS.registered_voters))
         .where(PS.constituency == constituency).group_by(PS.ward))
    if county:
        q = q.where(PS.county == county)
    rows = db.execute(q).all()
    if not rows:
        raise HTTPException(404, "unknown constituency")
    out = [{"name": w, "code": code[6:10], "stations": n, "registered_voters": int(v or 0)} for w, code, n, v in rows]
    return sorted(out, key=lambda r: r["code"])


@router.get("/geo/stations")
def geo_stations(county: str = "", constituency: str = "", ward: str = "", q: str = "",
                 limit: int = 50, offset: int = 0, db: Session = Depends(get_db)):
    """Polling stations under a ward / constituency / county, paged. Includes verification status."""
    limit = max(1, min(limit, 200))
    offset = max(0, offset)
    cond = []
    if county:
        cond.append(PS.county == county)
    if constituency:
        cond.append(PS.constituency == constituency)
    if ward:
        cond.append(PS.ward == ward)
    if q:
        like = f"%{q}%"
        cond.append(or_(PS.code.like(like), PS.name.ilike(like)))
    total = db.scalar(select(func.count()).select_from(PS).where(*cond))
    rows = db.execute(select(PS, StationResult.status).outerjoin(StationResult, StationResult.station_code == PS.code)
                      .where(*cond).order_by(PS.code).limit(limit).offset(offset)).all()
    flagged = set(db.scalars(select(Flag.station_code).where(
        Flag.resolved_at.is_(None), Flag.station_code.in_([s.code for s, _ in rows])))) if rows else set()
    return {"total": total, "limit": limit, "offset": offset,
            "items": [{"code": s.code, "name": s.name, "ward": s.ward, "constituency": s.constituency,
                       "county": s.county, "registered_voters": s.registered_voters,
                       "status": "FLAGGED" if s.code in flagged else (st or "MISSING")} for s, st in rows]}

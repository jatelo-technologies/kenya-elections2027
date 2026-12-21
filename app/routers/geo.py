"""Public, read-only geography: counties, constituencies, wards and polling stations."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models import Candidate, Flag, PollingStation as PS, StationResult
from ..services import areas, reference2026 as ref2026, registry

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
        elif r["special"] and c.lower() in ref2026.SPECIAL_REGISTERED:
            r.update(registered_voters=ref2026.SPECIAL_REGISTERED[c.lower()], as_at=ref2026.AS_AT)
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
        "constituency_figures": "iebc_2026" if ref2026.constituencies() else "2017",
        "wards_official": sum(len(v) for v in ref2026.wards().values()),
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
    out = []
    for c, code, n, v in rows:
        rv, basis = areas.constituency_voters(code[:6], int(v or 0))
        out.append({"name": c, "code": code[3:6], "wards": len(wards.get(c, ())), "stations": n, "registered_voters": rv,
                    "registered_voters_2017": int(v or 0), "basis": basis,
                    "as_at": ref2026.AS_AT if basis == ref2026.BASIS_OFFICIAL else None})
    return sorted(out, key=lambda r: r["code"])


@router.get("/geo/wards")
def geo_wards(constituency: str, county: str = "", db: Session = Depends(get_db)):
    rows = areas.ward_rows(db, county=county, constituency=constituency)
    if not rows:
        raise HTTPException(404, "unknown constituency")
    return [{"name": w["name"], "code": w["code"], "stations": w["stations"], "registered_voters": w["registered_voters"],
             "registered_voters_2017": w["registered_voters_2017"], "basis": w["basis"],
             "as_at": ref2026.AS_AT if w["basis"] != ref2026.BASIS_2017 else None} for w in rows]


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
                       "county": s.county,
                       "status": "FLAGGED" if s.code in flagged else (st or "MISSING")} for s, st in rows]}


def _terms(q: str) -> list[str]:
    return [t for t in q.replace(",", " ").split()[:6] if t]


def _match(cols, terms):
    """Every word must appear in at least one of the columns."""
    esc = [t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") for t in terms]  # % and _ are literal
    return [or_(*[c.ilike(f"%{t}%", escape="\\") for c in cols]) for t in esc]


@router.get("/search")
def search_everything(q: str = "", db: Session = Depends(get_db)):
    """One search over counties, constituencies, wards, polling stations and presidential candidates.
    Every word in the query has to match, so 'kajulu kisumu east' or 'ruto nairobi' both narrow down."""
    terms = _terms(q)
    out = {"q": q, "counties": [], "constituencies": [], "wards": [], "stations": [], "stations_total": 0,
           "candidates": [], "as_at": ref2026.AS_AT}
    if not terms:
        return out
    low = [t.lower() for t in terms]

    # counties: from the 47-row summary (2026 totals), plus special areas
    def county_hit(r):
        hay = f"{r['name']} {r['code']}".lower()
        return all(t in hay for t in low)
    counties = [r for r in _county_rows(db) if county_hit(r)]
    counties.sort(key=lambda r: (r["name"].lower() != " ".join(low), not r["name"].lower().startswith(low[0]), r["code"]))
    out["counties"] = counties[:10]

    # constituencies
    cq = (select(PS.county, PS.constituency, func.min(PS.code), func.count(), func.sum(PS.registered_voters))
          .group_by(PS.county, PS.constituency).where(*_match([PS.constituency, PS.county], terms))
          .order_by(func.min(PS.code)).limit(15))
    wards_by_c = {}
    for cty, cons, w in db.execute(select(PS.county, PS.constituency, PS.ward).where(
            *_match([PS.constituency, PS.county], terms)).distinct()):
        wards_by_c.setdefault((cty, cons), set()).add(w)
    for cty, cons, code, n, v in db.execute(cq):
        rv, basis = areas.constituency_voters(code[:6], int(v or 0))
        out["constituencies"].append({"name": cons, "county": cty, "code": code[3:6], "stations": n,
                                      "wards": len(wards_by_c.get((cty, cons), ())), "registered_voters": rv,
                                      "basis": basis})

    # wards
    wq = (select(PS.county, PS.constituency, PS.ward, func.min(PS.code))
          .group_by(PS.county, PS.constituency, PS.ward).where(*_match([PS.ward, PS.constituency, PS.county], terms))
          .order_by(func.min(PS.code)).limit(40))
    hits = db.execute(wq).all()
    if hits:
        figs = {(w["county"], w["constituency"], w["name"]): w
                for w in areas.ward_rows(db, code6s=sorted({c[3][:6] for c in hits}))}
        for cty, cons, ward, _ in hits:
            w = figs.get((cty, cons, ward))
            if w:
                out["wards"].append({k: w[k] for k in ("name", "constituency", "county", "stations", "registered_voters", "basis")})
        # a ward whose own name matches comes first
        out["wards"].sort(key=lambda r: not any(t in r["name"].lower() for t in low))
        out["wards"] = out["wards"][:20]

    # polling stations
    cond = _match([PS.code, PS.name, PS.ward, PS.constituency, PS.county], terms)
    out["stations_total"] = db.scalar(select(func.count()).select_from(PS).where(*cond)) or 0
    for s_, st in db.execute(select(PS, StationResult.status).outerjoin(StationResult, StationResult.station_code == PS.code)
                             .where(*cond).order_by(PS.code).limit(25)):
        out["stations"].append({"code": s_.code, "name": s_.name, "ward": s_.ward, "constituency": s_.constituency,
                                "county": s_.county, "status": st or "MISSING"})

    # presidential candidates (name or party)
    for c in db.scalars(select(Candidate).where(Candidate.race == settings.race,
                                                *_match([Candidate.name, Candidate.party, Candidate.running_mate, Candidate.coalition], terms))
                        .order_by(Candidate.ballot_order).limit(10)):
        out["candidates"].append({"id": c.id, "name": c.name, "party": c.party, "ballot_order": c.ballot_order,
                                  "running_mate": c.running_mate or "", "coalition": c.coalition or ""})
    return out

"""Public, read-only API. Never writes. Mirrors what the CDN-served static JSON holds."""
from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException, Response, UploadFile, File, Form
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models import Candidate, CandidatePhoto, EvidenceItem, Flag, PollingStation, StationResult
from ..services import candidates as cand_svc
from ..services import evidence, tally

router = APIRouter(prefix="/api/public", tags=["public"])


@router.get("/snapshot")
def latest_snapshot():
    p = Path(settings.snapshot_dir) / "latest.json"
    if not p.exists():
        raise HTTPException(404, "no snapshot published yet")
    return Response(p.read_text(), media_type="application/json")


@router.get("/candidates")
def candidates(db: Session = Depends(get_db)):
    """Presidential tickets in ballot order (candidate, running mate, party, coalition) with a version
    stamp for each image that exists. Available before any results exist."""
    return cand_svc.listing(db)


@router.get("/candidate-photos")
def candidate_photos(db: Session = Depends(get_db)):
    """Slots that have a candidate portrait, with a version stamp for cache-busting."""
    return {str(p.slot): int(p.updated_at.timestamp()) for p in db.scalars(select(CandidatePhoto))}


@router.get("/candidates/{kind}/{slot}")
def candidate_image(kind: str, slot: int, db: Session = Depends(get_db)):
    """kind: photo (candidate portrait), deputy (running mate portrait) or symbol (party symbol)."""
    row = cand_svc.get_image(db, slot, kind) if kind in cand_svc.KINDS else None
    if not row:
        raise HTTPException(404)
    return Response(row.data, media_type=row.content_type,
                    headers={"Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff"})


@router.get("/coverage")
def coverage(db: Session = Depends(get_db)):
    return {"label": settings.public_label, **tally.coverage(db)}


@router.get("/stations")
def search(q: str = "", limit: int = 25, db: Session = Depends(get_db)):
    stmt = select(PollingStation)
    # every word must match the code, station name, ward, constituency or county ("kajulu kisumu east" works)
    for term in q.split()[:6]:
        like = f"%{term}%"
        stmt = stmt.where(or_(PollingStation.code.like(like), PollingStation.name.ilike(like),
                              PollingStation.ward.ilike(like), PollingStation.constituency.ilike(like),
                              PollingStation.county.ilike(like)))
    rows = db.scalars(stmt.order_by(PollingStation.code).limit(min(limit, 100)))
    return [{"code": s.code, "name": s.name, "ward": s.ward, "constituency": s.constituency, "county": s.county}
            for s in rows]


@router.get("/stations/{code}")
def station(code: str, db: Session = Depends(get_db)):
    st = db.get(PollingStation, code)
    if not st:
        raise HTTPException(404)
    res = db.get(StationResult, code)
    flags = db.scalars(select(Flag).where(Flag.station_code == code, Flag.resolved_at.is_(None))).all()
    status = res.status if res else "MISSING"
    if flags:
        status = "FLAGGED"
    counted = bool(res and res.status == "VERIFIED" and not flags)
    return {
        "label": settings.public_label,
        "station": {"code": st.code, "name": st.name, "ward": st.ward, "constituency": st.constituency,
                    "county": st.county},
        "status": status,
        "counted_in_tally": counted,
        "form_internally_consistent": res.internally_consistent if res else None,
        "values": res.verified_values if counted else None,  # pending values are never shown as results
        "version": res.version if res else 0,
        "verified_at": res.verified_at.isoformat() if res and res.verified_at else None,
        "image_url": f"/api/public/evidence/{res.evidence_id}" if res and res.evidence_id else None,
    }


@router.get("/evidence/{evidence_id}")
def evidence_image(evidence_id: int, db: Session = Depends(get_db)):
    ev = db.get(EvidenceItem, evidence_id)
    if not ev:
        raise HTTPException(404)
    return Response(evidence.read_evidence(ev), media_type="image/png",
                    headers={"X-Content-SHA256": ev.sha256})


@router.get("/export.json")
def export_json(db: Session = Depends(get_db)):
    return {"label": settings.public_label, "rows": tally.export_station_rows(db)}


@router.get("/export.csv")
def export_csv(db: Session = Depends(get_db)):
    rows = tally.export_station_rows(db)
    buf = io.StringIO()
    if rows:
        w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    return Response(buf.getvalue(), media_type="text/csv")


# ---- agent PWA upload (separate from staff apps) ----
agent_router = APIRouter(prefix="/api/agent", tags=["agent"])


@agent_router.get("/stations")
def agent_stations(q: str = "", db: Session = Depends(get_db)):
    return search(q=q, limit=25, db=db)


@agent_router.post("/upload")
async def upload(
    station_code: str = Form(...),
    captured_at: str = Form(""),
    lat: str = Form(""),
    lng: str = Form(""),
    file: UploadFile = File(...),
    x_agent_key: str = Header(default=""),
    db: Session = Depends(get_db),
):
    keys = {k.strip() for k in settings.agent_keys.split(",") if k.strip()}
    if not keys or x_agent_key not in keys:
        raise HTTPException(401, "valid X-Agent-Key required")
    data = await file.read()
    if len(data) > 12 * 1024 * 1024:
        raise HTTPException(413, "image too large")
    try:
        ev, created = evidence.ingest(
            db, station_code, data, "agent", actor=f"agent:{x_agent_key[:4]}",
            meta={"captured_at": captured_at, "lat": lat, "lng": lng},
        )
        db.commit()
    except evidence.IngestError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    return {"evidence_id": ev.id, "duplicate": not created}

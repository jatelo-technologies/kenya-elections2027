"""Evidence store and ingestion (sections 5.1 to 5.3).

Originals are written once and never modified. Exact duplicates are caught by SHA-256,
near-duplicates by a perceptual hash. Several images per station are kept as separate
evidence items.
"""
from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import EvidenceItem, Flag, FlagType, PollingStation, Status, StationResult
from . import audit

try:  # Pillow + imagehash are optional at runtime; hashing falls back gracefully
    import imagehash
    from PIL import Image

    HAVE_IMG = True
except Exception:  # pragma: no cover
    HAVE_IMG = False


class IngestError(Exception):
    pass


def _phash(data: bytes) -> str | None:
    if not HAVE_IMG:
        return None
    try:
        return str(imagehash.phash(Image.open(io.BytesIO(data))))
    except Exception:
        return None


def quality_gate(data: bytes) -> tuple[bool, str]:
    """Unreadable or tiny images are flagged, never guessed at."""
    if not HAVE_IMG:
        return True, "no image library; gate skipped"
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception:
        return False, "not a decodable image"
    w, h = img.size
    if w < 600 or h < 600:
        return False, f"resolution too low ({w}x{h})"
    return True, "ok"


def _hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def ingest(
    db: Session, station_code: str, data: bytes, source: str,
    actor: str = "system", source_url: str | None = None, meta: dict | None = None,
) -> tuple[EvidenceItem, bool]:
    """Returns (evidence, created). Exact duplicates return the existing item."""
    if source not in {"portal", "agent", "bulk"}:
        raise IngestError("source must be portal, agent or bulk")
    station = db.get(PollingStation, station_code)
    if not station:
        raise IngestError(f"unknown station code {station_code}")

    sha = hashlib.sha256(data).hexdigest()
    existing = db.scalars(
        select(EvidenceItem).where(
            EvidenceItem.station_code == station_code, EvidenceItem.sha256 == sha
        )
    ).first()
    if existing:
        audit.log(db, actor, "evidence.duplicate_exact", station_code, {"sha256": sha, "of": existing.id})
        return existing, False

    ph = _phash(data)
    dup_of = None
    if ph:
        for other in db.scalars(
            select(EvidenceItem).where(EvidenceItem.station_code == station_code, EvidenceItem.phash.is_not(None))
        ):
            if _hamming(ph, other.phash) <= settings.phash_distance_threshold:
                dup_of = other.id
                break

    ok, reason = quality_gate(data)

    # write-once storage, sharded by hash prefix
    key = f"{sha[:2]}/{sha}"
    path = Path(settings.evidence_dir) / key
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o444)
        with os.fdopen(fd, "wb") as f:
            f.write(data)

    ev = EvidenceItem(
        station_code=station_code, source=source, sha256=sha, phash=ph, storage_key=key,
        source_url=source_url, meta=meta or {}, quality_ok=ok, duplicate_of=dup_of,
    )
    db.add(ev)
    db.flush()

    res = db.get(StationResult, station_code)
    if not res:
        res = StationResult(station_code=station_code, status=Status.RECEIVED.value)
        db.add(res)
        db.flush()
    if res.evidence_id is None:
        res.evidence_id = ev.id

    if not ok:
        db.add(Flag(station_code=station_code, type=FlagType.ILLEGIBLE.value,
                    details={"evidence_id": ev.id, "reason": reason}))
    elif res.status == Status.RECEIVED.value:
        res.status = Status.PROCESSED.value
    if dup_of:
        db.add(Flag(station_code=station_code, type=FlagType.DUPLICATE.value,
                    details={"evidence_id": ev.id, "near_duplicate_of": dup_of}))

    audit.log(db, actor, "evidence.ingested", station_code,
              {"evidence_id": ev.id, "sha256": sha, "source": source, "quality": reason})
    return ev, True


def read_evidence(ev: EvidenceItem) -> bytes:
    return (Path(settings.evidence_dir) / ev.storage_key).read_bytes()


def verify_evidence_integrity(db: Session) -> dict:
    """Re-hash every stored object. Any mismatch means tampering or corruption."""
    bad = []
    n = 0
    for ev in db.scalars(select(EvidenceItem)):
        n += 1
        try:
            if hashlib.sha256(read_evidence(ev)).hexdigest() != ev.sha256:
                bad.append(ev.id)
        except FileNotFoundError:
            bad.append(ev.id)
    return {"checked": n, "bad": bad, "ok": not bad}

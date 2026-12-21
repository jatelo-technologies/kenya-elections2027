"""Presidential tickets as they appear on the ballot paper: candidate, running mate (deputy),
party or coalition, party symbol and portraits. Images are always re-encoded here, so whatever is
uploaded, only a clean JPEG or PNG is ever stored or served (no SVG, no metadata, no scripts)."""
from __future__ import annotations

import io

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import Candidate, CandidateAsset, CandidatePhoto, utcnow

MAX_IMAGE = 8 * 1024 * 1024
KINDS = ("photo", "deputy", "symbol")
MAX_SLOT = 20


class ImageError(ValueError):
    pass


def prepare_image(raw: bytes, kind: str) -> tuple[bytes, str]:
    """Validate and re-encode an upload. Portraits become 480x600 JPEG; a symbol keeps its shape and
    transparency as PNG (max 400px)."""
    from PIL import Image, ImageOps, UnidentifiedImageError

    if kind not in KINDS:
        raise ImageError("unknown image kind")
    if not raw:
        raise ImageError("the file is empty")
    if len(raw) > MAX_IMAGE:
        raise ImageError("image must be under 8 MB")
    try:
        probe = Image.open(io.BytesIO(raw))
        if probe.format not in ("JPEG", "PNG", "WEBP"):
            raise ImageError("use a JPG, PNG or WebP image")
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(raw)))
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise ImageError("that file is not a readable image (use JPG, PNG or WebP)")
    buf = io.BytesIO()
    if kind == "symbol":
        img = img.convert("RGBA")
        img.thumbnail((400, 400), Image.LANCZOS)
        img.save(buf, "PNG", optimize=True)
        return buf.getvalue(), "image/png"
    img = ImageOps.fit(img.convert("RGB"), (480, 600), method=Image.LANCZOS, centering=(0.5, 0.35))
    img.save(buf, "JPEG", quality=88, optimize=True)
    return buf.getvalue(), "image/jpeg"


def set_image(db: Session, slot: int, kind: str, data: bytes, content_type: str) -> None:
    if kind == "photo":
        row = db.get(CandidatePhoto, slot)
        if row:
            row.data, row.content_type, row.updated_at = data, content_type, utcnow()
        else:
            db.add(CandidatePhoto(slot=slot, data=data, content_type=content_type))
        return
    row = db.get(CandidateAsset, (slot, kind))
    if row:
        row.data, row.content_type, row.updated_at = data, content_type, utcnow()
    else:
        db.add(CandidateAsset(slot=slot, kind=kind, data=data, content_type=content_type))


def get_image(db: Session, slot: int, kind: str):
    return db.get(CandidatePhoto, slot) if kind == "photo" else db.get(CandidateAsset, (slot, kind))


def delete_image(db: Session, slot: int, kind: str) -> bool:
    row = get_image(db, slot, kind)
    if row:
        db.delete(row)
    return bool(row)


def clear_images(db: Session) -> None:
    db.query(CandidatePhoto).delete()
    db.query(CandidateAsset).delete()


def listing(db: Session) -> list[dict]:
    """Candidates in ballot order with a version stamp for each image that exists (None when absent)."""
    ph = {p.slot: int(p.updated_at.timestamp()) for p in db.scalars(select(CandidatePhoto))}
    assets = {(a.slot, a.kind): int(a.updated_at.timestamp()) for a in db.scalars(select(CandidateAsset))}
    rows = db.scalars(select(Candidate).where(Candidate.race == settings.race).order_by(Candidate.ballot_order))
    return [{
        "id": c.id, "ballot_order": c.ballot_order, "name": c.name,
        "running_mate": c.running_mate or "", "party": c.party or "", "coalition": c.coalition or "",
        "photo_v": ph.get(c.ballot_order), "deputy_v": assets.get((c.ballot_order, "deputy")),
        "symbol_v": assets.get((c.ballot_order, "symbol")), "placeholder": False,
    } for c in rows]


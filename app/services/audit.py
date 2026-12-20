"""Append-only, hash-chained audit log (section 5.9)."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import AuditEvent

GENESIS = "0" * 64


def _canonical(actor: str, action: str, subject: str, payload: dict, prev_hash: str, at: str) -> str:
    return json.dumps(
        {"actor": actor, "action": action, "subject": subject, "payload": payload,
         "prev_hash": prev_hash, "at": at},
        sort_keys=True, separators=(",", ":"), default=str,
    )


def compute_hash(actor, action, subject, payload, prev_hash, at) -> str:
    return hashlib.sha256(_canonical(actor, action, subject, payload, prev_hash, at).encode()).hexdigest()


def log(db: Session, actor: str, action: str, subject: str, payload: dict | None = None) -> AuditEvent:
    payload = payload or {}
    last = db.scalars(select(AuditEvent).order_by(AuditEvent.id.desc()).limit(1)).first()
    prev = last.hash if last else GENESIS
    at = datetime.now(timezone.utc).isoformat()
    ev = AuditEvent(
        actor=actor, action=action, subject=subject, payload=payload,
        prev_hash=prev, hash=compute_hash(actor, action, subject, payload, prev, at), at=at,
    )
    db.add(ev)
    db.flush()
    return ev


def verify_chain(db: Session) -> dict:
    prev = GENESIS
    n = 0
    for ev in db.scalars(select(AuditEvent).order_by(AuditEvent.id)):
        expected = compute_hash(ev.actor, ev.action, ev.subject, ev.payload, ev.prev_hash, ev.at)
        if ev.prev_hash != prev or ev.hash != expected:
            return {"ok": False, "broken_at": ev.id, "checked": n}
        prev = ev.hash
        n += 1
    return {"ok": True, "checked": n, "head": prev}


def publish_daily_digest(db: Session, day: str | None = None) -> dict:
    """Write the chain head hash for the day to a file that can be published."""
    day = day or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    res = verify_chain(db)
    digest = {"day": day, "chain_ok": res["ok"], "events": res["checked"], "head": res.get("head")}
    digest["digest_sha256"] = hashlib.sha256(
        json.dumps(digest, sort_keys=True).encode()
    ).hexdigest()
    out = Path(settings.digest_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"digest-{day}.json").write_text(json.dumps(digest, indent=2))
    return digest

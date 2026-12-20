"""Portal poller (section 5.1). Polite by design: sequential requests with a delay,
identifies itself, and only discovers images from an index page you configure.

Confirm the portal's access terms before running this against it. The index format is
not assumed: this expects a page or JSON listing of entries with a station code and an
image URL, and `parse_index` is the one function to adapt once the real format is known.
"""
from __future__ import annotations

import re
import time

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import EvidenceItem
from . import evidence

UA = "ke-tally-verifier/0.1 (unofficial results verification; contact: set-your-contact)"


def parse_index(text: str) -> list[tuple[str, str]]:
    """Return [(station_code, image_url)]. Default: JSON list of {"station_code","url"},
    else any href whose filename starts with the station code (e.g. .../047012003401_34A.pdf|png)."""
    try:
        import json
        data = json.loads(text)
        return [(d["station_code"], d["url"]) for d in data]
    except Exception:
        pass
    out = []
    for m in re.finditer(r'href="([^"]+?/(\d{6,16})[^"/]*\.(?:png|jpe?g))"', text, re.I):
        out.append((m.group(2), m.group(1)))
    return out


def poll_once(db: Session, index_url: str, delay: float = 2.0, client: httpx.Client | None = None) -> dict:
    own = client is None
    client = client or httpx.Client(headers={"User-Agent": UA}, timeout=30, follow_redirects=True)
    seen = {u for (u,) in db.execute(select(EvidenceItem.source_url).where(EvidenceItem.source == "portal")) if u}
    fetched = skipped = failed = 0
    try:
        idx = client.get(index_url)
        idx.raise_for_status()
        for code, url in parse_index(idx.text):
            if url in seen:
                skipped += 1
                continue
            time.sleep(delay)
            try:
                r = client.get(url)
                r.raise_for_status()
                evidence.ingest(db, code, r.content, "portal", actor="poller", source_url=url,
                                meta={"fetched_at": time.time()})
                db.commit()
                fetched += 1
            except Exception:
                db.rollback()
                failed += 1
    finally:
        if own:
            client.close()
    return {"fetched": fetched, "already_seen": skipped, "failed": failed}

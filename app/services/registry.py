"""Polling-station register loading (bulk, safe to re-run) and register provenance."""
from __future__ import annotations

import csv
from pathlib import Path

from sqlalchemy import func, insert, select, update
from sqlalchemy.orm import Session

from ..models import EvidenceItem, Meta, PollingStation, StationResult

BUNDLED = Path(__file__).resolve().parent.parent / "reference" / "iebc_registry_2017.csv"
BUNDLED_LABEL = "IEBC 2017 register of voters per polling station (reference data until the 2027 register is imported)"
REQUIRED = {"code", "name", "ward", "constituency", "county", "registered_voters"}
CHUNK = 2000


class RegistryError(ValueError):
    pass


def read_csv(path: str | Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        return parse_rows(csv.DictReader(f))


def parse_rows(reader) -> list[dict]:
    missing = REQUIRED - set(reader.fieldnames or [])
    if missing:
        raise RegistryError(f"CSV is missing columns: {sorted(missing)}")
    out = []
    for r in reader:
        try:
            rv = int(r["registered_voters"])
        except (TypeError, ValueError):
            raise RegistryError(f"bad registered_voters for station {r.get('code')}")
        out.append({"code": r["code"].strip(), "name": r["name"].strip(), "ward": r["ward"].strip(),
                    "constituency": r["constituency"].strip(), "county": r["county"].strip(), "registered_voters": rv})
    return out


def set_source(db: Session, label: str) -> None:
    row = db.get(Meta, "registry_source")
    if row:
        row.value = label
    else:
        db.add(Meta(key="registry_source", value=label))


def get_source(db: Session) -> str:
    row = db.get(Meta, "registry_source")
    return row.value if row else ""


def load_rows(db: Session, rows: list[dict], replace: bool = False) -> int:
    """Upsert stations in bulk. `replace` first deletes the old register, but only while no form
    images or results exist, because deleting stations under live data would corrupt the tally."""
    if replace:
        if db.scalar(select(func.count(EvidenceItem.id))) or db.scalar(select(func.count(StationResult.station_code))):
            raise RegistryError("forms or results already exist; the register can no longer be replaced")
        db.query(PollingStation).delete()
        db.flush()
    existing = set(db.scalars(select(PollingStation.code)))
    new = [r for r in rows if r["code"] not in existing]
    old = [r for r in rows if r["code"] in existing]
    for i in range(0, len(new), CHUNK):
        db.execute(insert(PollingStation), new[i:i + CHUNK])
    for r in old:
        db.execute(update(PollingStation).where(PollingStation.code == r["code"]).values(
            **{k: v for k, v in r.items() if k != "code"}))
    return len(rows)


def autoload_bundled(db: Session) -> int:
    """Load the bundled IEBC register when there are no stations yet. Returns stations loaded (0 = skipped)."""
    if db.scalar(select(func.count(PollingStation.code))) or not BUNDLED.exists():
        return 0
    n = load_rows(db, read_csv(BUNDLED))
    set_source(db, BUNDLED_LABEL)
    db.commit()
    return n

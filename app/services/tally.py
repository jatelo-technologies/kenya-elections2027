"""Tally engine (section 5.7).

Input: VERIFIED station records with no open flag.
Output: per-candidate totals at ward / constituency / county / national level, turnout,
and counts of verified, pending, flagged and missing stations.

`compute_tally` is the from-scratch recompute. `LiveTally` is the incremental rollup
that is updated as records verify. `check_recompute` proves the two agree.
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import Candidate, Flag, PollingStation, Snapshot, Status, StationResult

LEVELS = ("ward", "constituency", "county")


def geo_key(st: PollingStation, lvl: str) -> str:
    """Grouping key for a level. Ward names repeat across constituencies (33 do in the IEBC register),
    so a ward is keyed "Ward (Constituency)" to stop different wards being merged."""
    return f"{st.ward} ({st.constituency})" if lvl == "ward" else getattr(st, lvl)


def _empty(cands: list[str]) -> dict:
    return {"candidates": {c: 0 for c in cands}, "total_valid": 0, "rejected": 0, "total_cast": 0,
            "registered": 0, "stations_verified": 0}


def _add(acc: dict, v: dict) -> None:
    for k, n in v["candidates"].items():
        acc["candidates"][k] = acc["candidates"].get(k, 0) + n
    for f in ("total_valid", "rejected", "total_cast"):
        acc[f] += v[f]
    acc["stations_verified"] += 1


def _countable(db: Session) -> list[tuple[PollingStation, StationResult]]:
    flagged = set(db.scalars(select(Flag.station_code).where(Flag.resolved_at.is_(None))))
    rows = db.execute(
        select(PollingStation, StationResult)
        .join(StationResult, StationResult.station_code == PollingStation.code)
        .where(StationResult.status == Status.VERIFIED.value)
    ).all()
    return [(s, r) for s, r in rows if s.code not in flagged and r.verified_values]


def coverage(db: Session) -> dict:
    total = db.query(PollingStation).count()
    flagged = set(db.scalars(select(Flag.station_code).where(Flag.resolved_at.is_(None))))
    verified = 0
    pending = 0
    for code, status in db.execute(select(StationResult.station_code, StationResult.status)):
        if code in flagged:
            continue
        if status == Status.VERIFIED.value:
            verified += 1
        else:
            pending += 1
    with_result = db.query(StationResult).count()
    missing = total - with_result
    return {"total_stations": total, "verified": verified, "pending": pending,
            "flagged": len(flagged), "missing": missing,
            "verified_pct": round(100 * verified / total, 2) if total else 0.0}


def compute_tally(db: Session) -> dict:
    """Full, deterministic rebuild from verified station records."""
    cands = [str(c.id) for c in db.scalars(select(Candidate).where(Candidate.race == settings.race).order_by(Candidate.ballot_order))]
    national = _empty(cands)
    groups = {lvl: defaultdict(lambda: _empty(cands)) for lvl in LEVELS}
    hierarchy = {"county": {}, "constituency": {}, "ward": {}}
    for st, r in _countable(db):
        v = r.verified_values
        _add(national, v)
        for lvl in LEVELS:
            _add(groups[lvl][geo_key(st, lvl)], v)
        hierarchy["ward"][geo_key(st, "ward")] = st.constituency
        hierarchy["constituency"][st.constituency] = st.county
    # registered voters for verified stations (turnout denominator)
    for st, r in _countable(db):
        national["registered"] += st.registered_voters
        for lvl in LEVELS:
            groups[lvl][geo_key(st, lvl)]["registered"] += st.registered_voters

    def fin(a: dict) -> dict:
        a["turnout_pct"] = round(100 * a["total_cast"] / a["registered"], 2) if a["registered"] else None
        return a

    return {
        "national": fin(national),
        "county": {k: fin(v) for k, v in sorted(groups["county"].items())},
        "constituency": {k: fin(v) for k, v in sorted(groups["constituency"].items())},
        "ward": {k: fin(v) for k, v in sorted(groups["ward"].items())},
        "hierarchy": hierarchy,
    }


class LiveTally:
    """Incremental rollup. Keeps each station's current contribution so a station can be
    added, replaced (correction) or removed (flag opened) without a full rebuild."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.contrib: dict[str, tuple[dict, dict, int]] = {}  # code -> (values, geo, registered)
        self.cands: list[str] = []
        self.national: dict = {}
        self.groups: dict[str, dict] = {lvl: {} for lvl in LEVELS}
        self.ready = False

    def _apply(self, values: dict, geo: dict, registered: int, sign: int) -> None:
        targets = [self.national] + [
            self.groups[lvl].setdefault(geo[lvl], _empty(self.cands)) for lvl in LEVELS
        ]
        for t in targets:
            for k, n in values["candidates"].items():
                t["candidates"][k] = t["candidates"].get(k, 0) + sign * n
            for f in ("total_valid", "rejected", "total_cast"):
                t[f] += sign * values[f]
            t["registered"] += sign * registered
            t["stations_verified"] += sign

    def rebuild(self, db: Session) -> dict:
        self.reset()
        self.cands = [str(c.id) for c in db.scalars(
            select(Candidate).where(Candidate.race == settings.race).order_by(Candidate.ballot_order))]
        self.national = _empty(self.cands)
        for st, r in _countable(db):
            self._add_station(st, r.verified_values)
        self.ready = True
        return self.data

    def _add_station(self, st: PollingStation, values: dict) -> None:
        geo = {lvl: geo_key(st, lvl) for lvl in LEVELS}
        self.contrib[st.code] = (values, geo, st.registered_voters)
        self._apply(values, geo, st.registered_voters, +1)

    def _remove_station(self, code: str) -> None:
        old = self.contrib.pop(code, None)
        if old:
            self._apply(old[0], old[1], old[2], -1)
            for lvl in LEVELS:  # drop groups that fell to zero stations
                if self.groups[lvl][old[1][lvl]]["stations_verified"] == 0:
                    del self.groups[lvl][old[1][lvl]]

    def update_station(self, db: Session, code: str) -> None:
        """O(1) per station: remove the old contribution, add the current one if countable."""
        if not self.ready:
            self.rebuild(db)
            return
        self._remove_station(code)
        st = db.get(PollingStation, code)
        r = db.get(StationResult, code)
        has_open_flag = db.scalar(select(Flag.id).where(Flag.station_code == code, Flag.resolved_at.is_(None)))
        if st and r and r.status == Status.VERIFIED.value and r.verified_values and not has_open_flag:
            self._add_station(st, r.verified_values)

    @property
    def data(self) -> dict:
        def fin(a: dict) -> dict:
            a = json.loads(json.dumps(a))
            a["turnout_pct"] = round(100 * a["total_cast"] / a["registered"], 2) if a["registered"] else None
            return a

        hier = {"county": {}, "constituency": {}, "ward": {}}
        for _, geo, _ in self.contrib.values():
            hier["ward"][geo["ward"]] = geo["constituency"]
            hier["constituency"][geo["constituency"]] = geo["county"]
        return {
            "national": fin(self.national),
            "county": {k: fin(v) for k, v in sorted(self.groups["county"].items())},
            "constituency": {k: fin(v) for k, v in sorted(self.groups["constituency"].items())},
            "ward": {k: fin(v) for k, v in sorted(self.groups["ward"].items())},
            "hierarchy": hier,
        }


live = LiveTally()


def incremental_update(db: Session, station_code: str) -> None:
    live.update_station(db, station_code)


def check_recompute(db: Session) -> dict:
    """Prove the live figures equal a from-scratch rebuild."""
    fresh = compute_tally(db)
    if not live.ready:
        live.rebuild(db)
    live_data = live.data
    same = _canon(fresh) == _canon(live_data)
    return {"ok": same, "national_fresh": fresh["national"], "national_live": live_data["national"]}


def _canon(d: dict) -> str:
    return json.dumps(d, sort_keys=True, default=str)


def build_snapshot(db: Session, write: bool = True) -> dict:
    tally = compute_tally(db)  # snapshots are always built from a fresh from-scratch rebuild
    cov = coverage(db)
    candidates = [
        {"id": str(c.id), "name": c.name, "party": c.party, "ballot_order": c.ballot_order,
         "running_mate": c.running_mate or "", "coalition": c.coalition or ""}
        for c in db.scalars(select(Candidate).where(Candidate.race == settings.race).order_by(Candidate.ballot_order))
    ]
    snap = {
        "label": settings.public_label,
        "race": settings.race,
        "form": settings.form_name,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "stations_included": tally["national"]["stations_verified"],
        "coverage": cov,
        "candidates": candidates,
        "tally": tally,
    }
    body = json.dumps(snap, sort_keys=True, default=str)
    sha = hashlib.sha256(body.encode()).hexdigest()
    row = Snapshot(stations_included=snap["stations_included"], sha256=sha)
    db.add(row)
    db.flush()
    snap["snapshot_id"] = row.id
    snap["sha256"] = sha
    if write:
        out = Path(settings.snapshot_dir)
        out.mkdir(parents=True, exist_ok=True)
        text = json.dumps(snap, indent=1, default=str)
        (out / "latest.json").write_text(text)
        (out / f"snapshot-{row.id:06d}.json").write_text(text)
    return snap


def export_station_rows(db: Session) -> list[dict]:
    """Open export of verified station results so anyone can recompute."""
    cands = [str(c.id) for c in db.scalars(select(Candidate).where(Candidate.race == settings.race).order_by(Candidate.ballot_order))]
    rows = []
    for st, r in sorted(_countable(db), key=lambda x: x[0].code):
        v = r.verified_values
        row = {"station_code": st.code, "station_name": st.name, "ward": st.ward,
               "constituency": st.constituency, "county": st.county,
               "registered_voters": st.registered_voters}
        for c in cands:
            row[f"candidate_{c}"] = v["candidates"].get(c, 0)
        row.update(total_valid=v["total_valid"], rejected=v["rejected"], total_cast=v["total_cast"],
                   version=r.version, verified_at=r.verified_at.isoformat() if r.verified_at else None)
        rows.append(row)
    return rows

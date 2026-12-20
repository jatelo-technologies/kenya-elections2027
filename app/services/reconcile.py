"""Reconciliation (section 5.6). Report only: never feeds the tally."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Flag, FlagType, PollingStation, Reconciliation, StationResult, Status
from . import audit
from .tally import compute_tally


def source_vs_source(db: Session, station_code: str, portal_values: dict, agent_values: dict, actor="system") -> bool:
    """Compare transcribed values of a portal image and an agent photo of the same station.
    Conflict opens a SOURCE_CONFLICT flag for review. Returns True when they agree."""
    if portal_values == agent_values:
        return True
    diff = {"portal": portal_values, "agent": agent_values}
    db.add(Flag(station_code=station_code, type=FlagType.SOURCE_CONFLICT.value, details=diff))
    db.add(Reconciliation(station_code=station_code, compared_with="agent_vs_portal", difference=diff))
    audit.log(db, actor, "reconcile.source_conflict", station_code, diff)
    return False


def station_vs_aggregate(db: Session, level: str, name: str, official: dict, actor="system") -> dict:
    """Compare our computed total for one constituency / county / national unit with an
    official aggregate (e.g. 34B / 34C). Lists the stations in that unit that are not yet
    counted, which is the usual explanation for a gap. Report only."""
    if level not in {"constituency", "county", "national"}:
        raise ValueError("level must be constituency, county or national")
    t = compute_tally(db)
    ours = t["national"] if level == "national" else t[level].get(name)
    if ours is None:
        ours = {"candidates": {}, "total_valid": 0, "rejected": 0, "total_cast": 0}
    diff = {"total_valid": official.get("total_valid", 0) - ours["total_valid"]}
    cand_diff = {}
    for cid, n in (official.get("candidates") or {}).items():
        cand_diff[str(cid)] = n - ours["candidates"].get(str(cid), 0)
    diff["candidates"] = cand_diff

    stmt = select(PollingStation.code)
    if level != "national":
        stmt = stmt.where(getattr(PollingStation, level) == name)
    codes = list(db.scalars(stmt))
    counted = {
        c for c in db.scalars(
            select(StationResult.station_code).where(
                StationResult.status == Status.VERIFIED.value, StationResult.station_code.in_(codes)
            )
        )
    }
    explain = {"stations_in_unit": len(codes), "stations_counted": len(counted),
               "not_counted": sorted(set(codes) - counted)[:200]}
    matched = diff["total_valid"] == 0 and all(v == 0 for v in cand_diff.values())
    row = Reconciliation(level=level, compared_with=f"official:{name}",
                         difference={"diff": diff, "explanation": explain},
                         status="match" if matched else "open")
    db.add(row)
    audit.log(db, actor, "reconcile.aggregate", f"{level}:{name}", {"matched": matched})
    return {"matched": matched, "difference": diff, "explanation": explain}

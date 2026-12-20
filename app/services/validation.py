"""Validation rules (section 5.5). Failures flag the record; they never silently fix it.

Values schema (matches the entry form):
{
  "candidates": {"<candidate_id>": int, ...},
  "total_valid": int,
  "rejected": int,
  "total_cast": int
}
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import Candidate, PollingStation


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def validate_values(db: Session, station_code: str, values: dict, checklist: dict | None = None) -> list[dict]:
    """Return a list of failures; empty list means internally consistent."""
    fails: list[dict] = []
    station = db.get(PollingStation, station_code)
    if not station:
        return [{"rule": "station_exists", "msg": f"unknown station {station_code}"}]

    cands = db.scalars(select(Candidate).where(Candidate.race == settings.race)).all()
    cand_ids = {str(c.id) for c in cands}
    cv = values.get("candidates", {})

    if set(cv.keys()) != cand_ids:
        fails.append({"rule": "candidate_set", "msg": "candidate list does not match the race ballot"})

    nums = list(cv.values()) + [values.get(k) for k in ("total_valid", "rejected", "total_cast")]
    if any(not _is_int(n) for n in nums):
        fails.append({"rule": "numeric", "msg": "non-numeric value present"})
        return fails
    if any(n < 0 for n in nums):
        fails.append({"rule": "non_negative", "msg": "negative value present"})
    if any(n > settings.max_plausible_votes_per_station for n in nums):
        fails.append({"rule": "plausible_bounds", "msg": "value exceeds plausible per-station bound"})

    if sum(cv.values()) != values["total_valid"]:
        fails.append({"rule": "sum_candidates", "msg": "candidate votes do not sum to total valid",
                      "sum": sum(cv.values()), "total_valid": values["total_valid"]})
    if values["total_valid"] + values["rejected"] != values["total_cast"]:
        fails.append({"rule": "valid_plus_rejected", "msg": "valid + rejected != total cast"})
    if values["total_cast"] > station.registered_voters:
        fails.append({"rule": "turnout_cap", "msg": "total cast exceeds registered voters",
                      "cast": values["total_cast"], "registered": station.registered_voters})

    cl = checklist or {}
    if not cl.get("signature_present") or not cl.get("stamp_present"):
        fails.append({"rule": "signature_stamp", "msg": "signature and/or stamp not confirmed on form"})
    return fails

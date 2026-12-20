"""Current IEBC headline figures (interim register of voters) used for the public totals.

The per-station register in the database is the 2017 IEBC file until IEBC publishes a 2027
station list. County totals (voters, constituencies, polling stations) come from the IEBC
interim register as at 8 December 2026 so the public figures are current.
"""
from __future__ import annotations

import csv
import re
from functools import lru_cache
from pathlib import Path

REF = Path(__file__).resolve().parent.parent / "reference" / "iebc_counties_2026.csv"
AS_AT = "8 December 2026"
NATIONAL_REGISTERED = 25_442_749  # IEBC national total (press release of 15 December 2026)
SPECIAL_REGISTERED = {"diaspora": 9_943, "prisons": 6_831}  # IEBC clarification of 17 December 2026
SOURCE = ("IEBC interim register of voters as at 8 December 2026 (county totals, constituencies and polling "
          "stations). Constituency, ward and station detail is from the IEBC 2017 station register until the "
          "2027 station list is published.")


def key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


@lru_cache(maxsize=1)
def counties() -> dict[str, dict]:
    if not REF.exists():
        return {}
    with open(REF, newline="", encoding="utf-8") as f:
        return {key(r["county"]): {"registered_voters": int(r["registered_voters"]),
                                   "constituencies": int(r["constituencies"]),
                                   "stations": int(r["polling_stations"])} for r in csv.DictReader(f)}


# ---------------------------------------------------------------------------------------------
# Constituency and ward figures, IEBC register of voters as at 8 December 2026
# ---------------------------------------------------------------------------------------------
CONST_REF = Path(__file__).resolve().parent.parent / "reference" / "iebc_constituencies_2026.csv"
WARD_REF = Path(__file__).resolve().parent.parent / "reference" / "iebc_wards_2026.csv"
BASIS_OFFICIAL = "iebc_2026"      # published by IEBC for this exact area
BASIS_ESTIMATE = "estimated"      # share of the IEBC constituency total, split by the 2017 ward shares
BASIS_2017 = "2017"               # no 2026 figure available for this area


@lru_cache(maxsize=1)
def constituencies() -> dict[str, dict]:
    """IEBC constituency totals keyed by the six-digit code (3 county + 3 constituency)."""
    if not CONST_REF.exists():
        return {}
    with open(CONST_REF, newline="", encoding="utf-8") as f:
        return {r["county_code"] + r["constituency_code"]: {
            "name": r["constituency"], "county_code": r["county_code"],
            "registered_voters": int(r["registered_voters"])} for r in csv.DictReader(f)}


@lru_cache(maxsize=1)
def wards() -> dict[str, dict[str, dict]]:
    """Official IEBC ward totals: {code6: {ward key: {name, registered_voters}}}. Wards are added to
    iebc_wards_2026.csv as they are loaded from IEBC's ward file (see tools/import_wards_2026.py)."""
    if not WARD_REF.exists():
        return {}
    cons = constituencies()
    by3 = {v_code[3:]: v_code for v_code in cons}
    out: dict[str, dict] = {}
    with open(WARD_REF, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            code6 = by3.get(r["constituency_code"])
            if code6:
                out.setdefault(code6, {})[key(r["ward"])] = {"name": r["ward"],
                                                              "registered_voters": int(r["registered_voters"])}
    return out


def split_ward_figures(code6: str, ward_2017: dict[str, int]) -> dict[str, tuple[int, str]]:
    """Registered voters per ward for one constituency.

    `ward_2017` maps ward name -> voters in the 2017 station register. Wards IEBC has published for
    8 Dec 2026 use that figure. Any other ward gets a share of what is left of the IEBC constituency
    total, in proportion to its 2017 size (largest-remainder rounding, so the wards always add up to
    the official constituency figure). Without a 2026 constituency figure the 2017 number is kept."""
    c = constituencies().get(code6)
    if not c:
        return {n: (v, BASIS_2017) for n, v in ward_2017.items()}
    official = wards().get(code6, {})
    out: dict[str, tuple[int, str]] = {}
    fixed = 0
    for n in ward_2017:
        o = official.get(key(n))
        if o:
            out[n] = (o["registered_voters"], BASIS_OFFICIAL)
            fixed += o["registered_voters"]
    rest = [n for n in ward_2017 if n not in out]
    if not rest:
        return out
    pool = max(0, c["registered_voters"] - fixed)
    weights = {n: max(ward_2017[n], 0) for n in rest}
    wsum = sum(weights.values())
    if wsum == 0:
        weights = {n: 1 for n in rest}
        wsum = len(rest)
    raw = {n: pool * weights[n] / wsum for n in rest}
    floor = {n: int(raw[n]) for n in rest}
    left = pool - sum(floor.values())
    for n in sorted(rest, key=lambda n: raw[n] - floor[n], reverse=True)[:left]:
        floor[n] += 1
    for n in rest:
        out[n] = (floor[n], BASIS_ESTIMATE)
    return out

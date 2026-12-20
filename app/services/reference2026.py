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

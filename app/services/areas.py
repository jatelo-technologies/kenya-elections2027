"""Area figures that combine the station register (2017 structure) with IEBC's 8 Dec 2026 totals."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import PollingStation as PS
from . import reference2026 as ref


def constituency_voters(code6: str, fallback: int) -> tuple[int, str]:
    c = ref.constituencies().get(code6)
    return (c["registered_voters"], ref.BASIS_OFFICIAL) if c else (fallback, ref.BASIS_2017)


def ward_rows(db: Session, *, county: str = "", constituency: str = "", code6s: list[str] | None = None) -> list[dict]:
    """One row per ward with 2026 voter figures, station counts and parent names."""
    q = (select(PS.county, PS.constituency, PS.ward, func.min(PS.code), func.count(), func.sum(PS.registered_voters))
         .group_by(PS.county, PS.constituency, PS.ward))
    if county:
        q = q.where(PS.county == county)
    if constituency:
        q = q.where(PS.constituency == constituency)
    if code6s:
        q = q.where(func.substr(PS.code, 1, 6).in_(code6s))
    raw = db.execute(q).all()
    groups: dict[str, dict[str, int]] = {}
    meta = []
    for cty, cons, ward, code, n, v in raw:
        c6 = code[:6]
        groups.setdefault(c6, {})[ward] = int(v or 0)
        meta.append((cty, cons, ward, code, int(n), int(v or 0), c6))
    figs = {c6: ref.split_ward_figures(c6, w) for c6, w in groups.items()}
    out = []
    for cty, cons, ward, code, n, v17, c6 in meta:
        rv, basis = figs[c6][ward]
        if basis == ref.BASIS_ESTIMATE:  # IEBC has not published this ward: show nothing, not an estimate
            rv, basis = None, "pending_iebc"
        out.append({"name": ward, "code": code[6:10], "constituency": cons, "county": cty, "stations": n,
                    "registered_voters": rv, "registered_voters_2017": v17, "basis": basis})
    return sorted(out, key=lambda r: (r["county"], r["constituency"], r["code"]))

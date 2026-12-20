"""Mock election night on synthetic data. Nothing here resembles real results:
candidate names are placeholders and all numbers are random.

Exercises the whole pipeline: ingest -> double-blind entry -> adjudication -> validation
-> tally -> snapshot -> recompute check -> audit chain check.
"""
from __future__ import annotations

import io
import random
import time

from PIL import Image, ImageDraw
from sqlalchemy import select

from .config import settings
from .db import SessionLocal, init_db
from .models import Candidate, Flag, PollingStation, Role, StationResult, Status, User
from .services import audit, evidence, tally, workflow
from .services.auth import create_user

COUNTIES = {
    "Alpha County": {"Alpha North": ["Ward A1", "Ward A2"], "Alpha South": ["Ward A3", "Ward A4"]},
    "Bravo County": {"Bravo East": ["Ward B1", "Ward B2"], "Bravo West": ["Ward B3"]},
    "Charlie County": {"Charlie Central": ["Ward C1", "Ward C2", "Ward C3"]},
}
CAND_NAMES = ["Candidate One", "Candidate Two", "Candidate Three", "Candidate Four"]


def make_form_image(code: str, truth: dict, rng: random.Random) -> bytes:
    img = Image.new("RGB", (800, 1000), "white")
    d = ImageDraw.Draw(img)
    d.text((30, 30), f"SYNTHETIC FORM  station {code}", fill="black")
    y = 80
    for k, v in truth["candidates"].items():
        d.text((30, y), f"candidate {k}: {v}", fill="black")
        y += 30
    d.text((30, y + 10), f"valid {truth['total_valid']} rejected {truth['rejected']} cast {truth['total_cast']}", fill="black")
    for _ in range(400):  # noise makes every image unique and phash-distinct
        x, yy = rng.randrange(800), rng.randrange(400, 1000)
        d.point((x, yy), fill=(rng.randrange(256),) * 3)
    for _ in range(6):
        x0, y0 = rng.randrange(700), rng.randrange(500, 900)
        d.rectangle((x0, y0, x0 + rng.randrange(20, 90), y0 + rng.randrange(20, 90)), outline="black")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def seed_geography(db, n_stations: int, rng: random.Random) -> list[PollingStation]:
    wards = [(c, k, w) for c, ks in COUNTIES.items() for k, ws in ks.items() for w in ws]
    stations = []
    for i in range(n_stations):
        county, const, ward = wards[i % len(wards)]
        st = PollingStation(code=f"{900000 + i:06d}", name=f"Synthetic Primary {i}", ward=ward,
                            constituency=const, county=county, registered_voters=rng.randrange(200, 700))
        db.add(st)
        stations.append(st)
    for n, name in enumerate(CAND_NAMES, 1):
        db.add(Candidate(race=settings.race, name=name, party=f"Party {n}", ballot_order=n))
    db.flush()
    return stations


def truth_for(st: PollingStation, cand_ids: list[str], rng: random.Random, inconsistent: bool) -> dict:
    cast = int(st.registered_voters * rng.uniform(0.4, 0.9))
    rejected = rng.randrange(0, max(2, cast // 40))
    valid = cast - rejected
    weights = [rng.random() for _ in cand_ids]
    s = sum(weights)
    parts = [int(valid * w / s) for w in weights]
    parts[0] += valid - sum(parts)
    cands = dict(zip(cand_ids, parts))
    t = {"candidates": cands, "total_valid": valid, "rejected": rejected, "total_cast": cast}
    if inconsistent:  # the paper form itself does not add up
        t["total_valid"] += rng.randrange(1, 5)
    return t


def mistype(values: dict, rng: random.Random) -> dict:
    v = {"candidates": dict(values["candidates"]), "total_valid": values["total_valid"],
         "rejected": values["rejected"], "total_cast": values["total_cast"]}
    key = rng.choice(list(v["candidates"].keys()) + ["rejected"])
    if key == "rejected":
        v["rejected"] += rng.choice([-1, 1, 10])
    else:
        v["candidates"][key] += rng.choice([-10, -1, 1, 10])
    v["candidates"] = {k: max(0, n) for k, n in v["candidates"].items()}
    v["rejected"] = max(0, v["rejected"])
    return v


def run(stations: int = 300, seed: int = 7, error_rate: float = 0.03, missing_rate: float = 0.05,
        inconsistent_rate: float = 0.02, illegible_rate: float = 0.01, quiet: bool = False,
        reset: bool = False) -> dict:
    rng = random.Random(seed)
    if reset:
        from .db import Base, engine
        from . import models  # noqa: F401
        Base.metadata.drop_all(engine)
        tally.live.reset()
    init_db()
    t0 = time.time()
    with SessionLocal() as db:
        sts = seed_geography(db, stations, rng)
        cand_ids = [str(c.id) for c in db.scalars(select(Candidate).order_by(Candidate.ballot_order))]
        clerks = [create_user(db, f"clerk{i}", "pw-" + str(i), Role.CLERK) for i in range(1, 5)]
        adj = create_user(db, "adjudicator1", "pw-adj", Role.ADJUDICATOR)
        qa = create_user(db, "qa1", "pw-qa", Role.QA_LEAD)
        db.commit()

        truth: dict[str, dict] = {}
        kinds: dict[str, str] = {}
        for st in sts:
            r = rng.random()
            if r < missing_rate:
                kinds[st.code] = "missing"
                continue
            if r < missing_rate + illegible_rate:
                kinds[st.code] = "illegible"
                tiny = Image.new("RGB", (100, 100), "gray")
                buf = io.BytesIO(); tiny.save(buf, "PNG")
                evidence.ingest(db, st.code, buf.getvalue(), "agent", actor="sim")
                continue
            bad_paper = rng.random() < inconsistent_rate
            kinds[st.code] = "inconsistent" if bad_paper else "normal"
            t = truth_for(st, cand_ids, rng, bad_paper)
            truth[st.code] = t
            evidence.ingest(db, st.code, make_form_image(st.code, t, rng), rng.choice(["portal", "agent"]), actor="sim")
        db.commit()

        entries = disputes = 0
        for code, t in truth.items():
            pair = rng.sample(clerks, 2)
            for c in pair:
                ev = workflow.next_assignment(db, c)
                # next_assignment may hand out any open form; enter the form it gave us
                ev_code = ev.station_code
                tv = truth[ev_code]
                vals = mistype(tv, rng) if rng.random() < error_rate else tv
                workflow.submit_entry(db, c, ev.id, vals, {"signature_present": True, "stamp_present": True})
                tally.incremental_update(db, ev_code)
                entries += 1
        db.commit()

        # drain any remaining unfinished forms
        guard = 0
        while guard < stations * 3:
            guard += 1
            progressed = False
            for c in clerks:
                ev = workflow.next_assignment(db, c)
                if ev:
                    workflow.submit_entry(db, c, ev.id, truth[ev.station_code],
                                          {"signature_present": True, "stamp_present": True})
                    tally.incremental_update(db, ev.station_code)
                    progressed = True
                    entries += 1
            if not progressed:
                break
        db.commit()

        for res in db.scalars(select(StationResult).where(StationResult.status == Status.DISPUTED.value)).all():
            workflow.adjudicate(db, adj, res.station_code, truth[res.station_code],
                                {"signature_present": True, "stamp_present": True},
                                "re-read from image; clerk typing error")
            tally.incremental_update(db, res.station_code)
            disputes += 1
        db.commit()

        snap = tally.build_snapshot(db)
        rc = tally.check_recompute(db)
        chain = audit.verify_chain(db)
        ev_ok = evidence.verify_evidence_integrity(db)
        db.commit()

        # ground truth check: every counted station must equal the truth we generated
        counted = {s.code for s, r in tally._countable(db)}
        wrong = [c for c in counted if db.get(StationResult, c).verified_values != workflow._norm(truth[c])]
        cov = tally.coverage(db)
        out = {
            "stations": stations, "forms_generated": len(truth), "entries": entries, "disputes": disputes,
            "coverage": cov, "counted": len(counted), "wrong_among_counted": len(wrong),
            "recompute_matches_live": rc["ok"], "audit_chain_ok": chain["ok"], "audit_events": chain["checked"],
            "evidence_ok": ev_ok["ok"], "snapshot_id": snap["snapshot_id"], "seconds": round(time.time() - t0, 1),
            "national": snap["tally"]["national"],
        }
    if not quiet:
        import json
        print(json.dumps(out, indent=2))
    return out

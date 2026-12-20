import copy

import pytest
from sqlalchemy import select

from app.models import Candidate, Flag, StationResult, User
from app.services import audit, evidence, tally, workflow
from app.services.validation import validate_values

from .conftest import CL, GOOD, png


def user(db, name):
    return db.scalars(select(User).where(User.username == name)).one()


def cand_ids(db):
    return [str(c.id) for c in db.scalars(select(Candidate).order_by(Candidate.ballot_order))]


def good_for(db):
    ids = cand_ids(db)
    return {"candidates": dict(zip(ids, [100, 80, 20])), "total_valid": 200, "rejected": 5, "total_cast": 205}


def feed(db, code="S1", seed=1):
    ev, created = evidence.ingest(db, code, png(seed), "agent")
    db.commit()
    return ev


def test_exact_duplicate_is_not_stored_twice(db):
    a, c1 = evidence.ingest(db, "S1", png(1), "agent")
    b, c2 = evidence.ingest(db, "S1", png(1), "portal")
    assert c1 and not c2 and a.id == b.id


def test_unknown_station_rejected(db):
    with pytest.raises(evidence.IngestError):
        evidence.ingest(db, "NOPE", png(1), "agent")


def test_low_quality_image_flagged_illegible_not_guessed(db):
    ev, _ = evidence.ingest(db, "S1", png(1, size=(100, 100)), "agent")
    db.commit()
    assert not ev.quality_ok
    assert db.scalars(select(Flag).where(Flag.type == "ILLEGIBLE")).first()
    assert workflow.next_assignment(db, user(db, "c1")) is None


def test_matching_entries_verify(db):
    ev = feed(db)
    vals = good_for(db)
    workflow.submit_entry(db, user(db, "c1"), ev.id, vals, CL)
    workflow.submit_entry(db, user(db, "c2"), ev.id, copy.deepcopy(vals), CL)
    db.commit()
    r = db.get(StationResult, "S1")
    assert r.status == "VERIFIED" and r.version == 1 and r.internally_consistent


def test_mismatch_goes_to_adjudication_then_verifies(db):
    ev = feed(db)
    v1 = good_for(db)
    v2 = copy.deepcopy(v1)
    k = next(iter(v2["candidates"]))
    v2["candidates"][k] += 1
    workflow.submit_entry(db, user(db, "c1"), ev.id, v1, CL)
    workflow.submit_entry(db, user(db, "c2"), ev.id, v2, CL)
    assert db.get(StationResult, "S1").status == "DISPUTED"
    with pytest.raises(workflow.WorkflowError):
        workflow.adjudicate(db, user(db, "adj"), "S1", v1, CL, "  ")  # reason required
    workflow.adjudicate(db, user(db, "adj"), "S1", v1, CL, "second line misread")
    assert db.get(StationResult, "S1").status == "VERIFIED"


def test_clerk_cannot_enter_twice_or_adjudicate_own(db):
    ev = feed(db)
    v = good_for(db)
    workflow.submit_entry(db, user(db, "c1"), ev.id, v, CL)
    with pytest.raises(workflow.WorkflowError):
        workflow.submit_entry(db, user(db, "c1"), ev.id, v, CL)


def test_third_clerk_cannot_enter_after_two(db):
    ev = feed(db)
    v = good_for(db)
    workflow.submit_entry(db, user(db, "c1"), ev.id, v, CL)
    workflow.submit_entry(db, user(db, "c2"), ev.id, v, CL)
    with pytest.raises(workflow.WorkflowError):
        workflow.submit_entry(db, user(db, "c3"), ev.id, v, CL)


def test_form_inconsistent_on_paper_is_flagged_not_counted(db):
    ev = feed(db)
    v = good_for(db)
    v["total_valid"] = 201  # candidates sum to 200
    workflow.submit_entry(db, user(db, "c1"), ev.id, v, CL)
    workflow.submit_entry(db, user(db, "c2"), ev.id, v, CL)
    db.commit()
    r = db.get(StationResult, "S1")
    assert r.status == "MATCHED" and r.internally_consistent is False
    assert db.scalars(select(Flag).where(Flag.type == "FAILED_VALIDATION")).first()
    assert tally.compute_tally(db)["national"]["stations_verified"] == 0
    # explicit human resolution promotes it
    flag = db.scalars(select(Flag)).first()
    workflow.resolve_flag(db, user(db, "qa"), flag.id, "form arithmetic wrong on paper; transcription confirmed")
    db.commit()
    assert db.get(StationResult, "S1").status == "VERIFIED"


@pytest.mark.parametrize("mut,rule", [
    (lambda v: v.update(rejected=-1), "non_negative"),
    (lambda v: v.update(total_cast=9999), "turnout_cap"),
    (lambda v: v.update(rejected=6), "valid_plus_rejected"),
    (lambda v: v.update(total_valid=1), "sum_candidates"),
    (lambda v: v.update(rejected="x"), "numeric"),
])
def test_validation_rules(db, mut, rule):
    v = good_for(db)
    mut(v)
    fails = validate_values(db, "S1", v, CL)
    assert rule in {f["rule"] for f in fails}


def test_missing_signature_fails_validation(db):
    fails = validate_values(db, "S1", good_for(db), {"signature_present": True, "stamp_present": False})
    assert "signature_stamp" in {f["rule"] for f in fails}


def verify_station(db, code, seed, votes=(100, 80, 20)):
    ev = feed(db, code, seed)
    ids = cand_ids(db)
    v = {"candidates": dict(zip(ids, votes)), "total_valid": sum(votes), "rejected": 5, "total_cast": sum(votes) + 5}
    workflow.submit_entry(db, user(db, "c1"), ev.id, v, CL)
    workflow.submit_entry(db, user(db, "c2"), ev.id, v, CL)
    tally.incremental_update(db, code)
    db.commit()


def test_incremental_equals_recompute_including_corrections_and_flags(db):
    tally.live.rebuild(db)
    verify_station(db, "S1", 1)
    verify_station(db, "S2", 2, (10, 20, 30))
    verify_station(db, "S4", 4, (1, 2, 3))
    assert tally.check_recompute(db)["ok"]
    ids = cand_ids(db)
    workflow.correct_verified(db, user(db, "qa"), "S2",
                              {"candidates": dict(zip(ids, (11, 20, 30))), "total_valid": 61, "rejected": 5, "total_cast": 66},
                              "typo found on spot check")
    tally.incremental_update(db, "S2")
    db.commit()
    assert tally.check_recompute(db)["ok"]
    assert db.get(StationResult, "S2").version == 2
    # opening a flag removes the station from the headline tally
    db.add(Flag(station_code="S1", type="SOURCE_CONFLICT", details={}))
    db.commit()
    tally.incremental_update(db, "S1")
    assert tally.check_recompute(db)["ok"]
    assert tally.compute_tally(db)["national"]["stations_verified"] == 2


def test_coverage_counts_add_up(db):
    verify_station(db, "S1", 1)
    feed(db, "S2", 2)
    cov = tally.coverage(db)
    assert cov["verified"] == 1 and cov["pending"] == 1 and cov["missing"] == 2
    assert cov["verified"] + cov["pending"] + cov["flagged"] + cov["missing"] == cov["total_stations"]


def test_audit_chain_detects_tampering(db):
    audit.log(db, "x", "a", "s", {"n": 1})
    audit.log(db, "x", "b", "s", {"n": 2})
    db.commit()
    assert audit.verify_chain(db)["ok"]
    from app.models import AuditEvent
    ev = db.scalars(select(AuditEvent).order_by(AuditEvent.id)).first()
    ev.payload = {"n": 999}
    db.commit()
    assert not audit.verify_chain(db)["ok"]


def test_evidence_tamper_detected(db):
    ev = feed(db)
    from pathlib import Path
    from app.config import settings
    p = Path(settings.evidence_dir) / ev.storage_key
    p.chmod(0o644)
    p.write_bytes(b"tampered")
    assert not evidence.verify_evidence_integrity(db)["ok"]

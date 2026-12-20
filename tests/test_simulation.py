from app.simulate import run


def test_mock_election_night_end_to_end():
    out = run(stations=120, seed=3, error_rate=0.05, quiet=True, reset=True)
    assert out["wrong_among_counted"] == 0
    assert out["recompute_matches_live"]
    assert out["audit_chain_ok"] and out["evidence_ok"]
    c = out["coverage"]
    assert c["verified"] + c["pending"] + c["flagged"] + c["missing"] == c["total_stations"]
    assert out["disputes"] > 0

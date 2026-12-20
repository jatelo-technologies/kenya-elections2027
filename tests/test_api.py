import copy

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Candidate

from .conftest import CL, login, png


def ballot_ids():
    with SessionLocal() as db:
        return [str(c.id) for c in db.scalars(select(Candidate).order_by(Candidate.ballot_order))]


def vals(ids, a=100, b=80, c=20):
    return {"candidates": dict(zip(ids, [a, b, c])), "total_valid": a + b + c, "rejected": 5, "total_cast": a + b + c + 5}


def upload(client, code="S1", seed=1):
    return client.post("/api/agent/upload", data={"station_code": code},
                       files={"file": ("f.png", png(seed), "image/png")}, headers={"X-Agent-Key": "agentkey1"})


def test_agent_upload_requires_key(client):
    r = client.post("/api/agent/upload", data={"station_code": "S1"}, files={"file": ("f.png", png(1), "image/png")})
    assert r.status_code == 401
    assert upload(client).status_code == 200
    assert upload(client).json()["duplicate"] is True


def test_staff_endpoints_need_login_and_role(client):
    assert client.get("/api/staff/next").status_code == 401
    clerk = login(client, "c1")
    assert client.get("/api/staff/disputes", headers=clerk).status_code == 403
    assert client.get("/api/staff/audit/verify", headers=clerk).status_code == 403


def test_full_flow_double_blind_and_public_output(client):
    ids = ballot_ids()
    upload(client)
    c1, c2, adj, qa = (login(client, u) for u in ("c1", "c2", "adj", "qa"))
    nxt = client.get("/api/staff/next", headers=c1).json()
    ev = nxt["evidence"]["id"]
    r = client.post("/api/staff/entries", headers=c1, json={"evidence_id": ev, "values": vals(ids), "checklist": CL})
    assert r.status_code == 200 and set(r.json()) == {"recorded", "station_code"}  # no peer data leaked
    # a mismatching second entry -> dispute
    bad = vals(ids, 101)
    client.post("/api/staff/entries", headers=c2, json={"evidence_id": ev, "values": bad, "checklist": CL})
    d = client.get("/api/staff/disputes", headers=adj).json()
    assert d[0]["station_code"] == "S1"
    detail = client.get("/api/staff/disputes/S1", headers=adj).json()
    assert len(detail["entries"]) == 2
    assert client.post("/api/staff/adjudicate", headers=login(client, "superadmin"), json={
        "station_code": "S1", "values": vals(ids), "checklist": CL, "reason": "line 1 is 100"}).status_code == 200
    # nothing public until a snapshot is published; station page shows verified values
    assert client.get("/api/public/snapshot").status_code == 404
    assert client.post("/api/staff/snapshot", headers=qa).status_code == 403  # only the super admin publishes
    assert client.post("/api/staff/adjudicate", headers=adj, json={}).status_code == 403
    assert client.post("/api/staff/snapshot", headers=login(client, "superadmin")).status_code == 200
    snap = client.get("/api/public/snapshot").json()
    assert snap["stations_included"] == 1 and "UNOFFICIAL" not in snap["label"].upper()
    assert snap["tally"]["national"]["total_valid"] == 200
    st = client.get("/api/public/stations/S1").json()
    assert st["counted_in_tally"] and st["values"]["total_valid"] == 200
    assert client.get("/api/public/stations/S2").json()["status"] == "MISSING"
    assert "station_code" in client.get("/api/public/export.csv").text
    assert client.post("/api/staff/recompute-check", headers=login(client, "aud")).json()["ok"]
    v = client.get("/api/staff/audit/verify", headers=login(client, "aud")).json()
    assert v["chain"]["ok"] and v["evidence"]["ok"]


def test_pending_values_not_shown_publicly(client):
    ids = ballot_ids()
    upload(client)
    c1 = login(client, "c1")
    ev = client.get("/api/staff/next", headers=c1).json()["evidence"]["id"]
    client.post("/api/staff/entries", headers=c1, json={"evidence_id": ev, "values": vals(ids), "checklist": CL})
    st = client.get("/api/public/stations/S1").json()
    assert st["values"] is None and not st["counted_in_tally"]


def test_aggregate_reconciliation_reports_not_counted(client):
    ids = ballot_ids()
    upload(client)
    c1, c2, qa = (login(client, u) for u in ("c1", "c2", "qa"))
    ev = client.get("/api/staff/next", headers=c1).json()["evidence"]["id"]
    for h in (c1, c2):
        client.post("/api/staff/entries", headers=h, json={"evidence_id": ev, "values": vals(ids), "checklist": CL})
    r = client.post("/api/staff/reconcile/aggregate", headers=login(client, "superadmin"), json={
        "level": "constituency", "name": "C1", "official": {"total_valid": 400, "candidates": {ids[0]: 200}}}).json()
    assert not r["matched"] and r["difference"]["total_valid"] == 200
    assert "S2" in r["explanation"]["not_counted"]
    # reconciliation is report-only: the tally is unchanged
    assert client.get("/api/public/coverage").json()["verified"] == 1


def test_totp_login(client):
    from app.services.auth import create_user, totp_now
    from app.models import Role
    with SessionLocal() as db:
        u = create_user(db, "tfa", "pw", Role.CLERK, with_totp=True)
        secret = u.totp_secret
        db.commit()
    assert client.post("/api/auth/login", json={"username": "tfa", "password": "pw"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "tfa", "password": "pw", "totp": totp_now(secret)}).status_code == 200


def test_pages_serve(client):
    for p in ("/", "/admin", "/agent", "/healthz", "/sw.js"):
        assert client.get(p).status_code == 200


def test_candidate_photo_upload_is_admin_only_and_served_publicly(client):
    import io
    from PIL import Image
    from .conftest import login, png
    files = {"file": ("p.png", png(1, (300, 400)), "image/png")}
    assert client.post("/api/admin/candidates/photo/1", files=files).status_code == 401
    assert client.post("/api/admin/candidates/photo/1", files=files, headers=login(client, "c1")).status_code == 403
    admin = login(client, "superadmin")
    assert client.post("/api/admin/candidates/photo/1", files=files, headers=admin).status_code == 200
    assert client.post("/api/admin/candidates/photo/99", files=files, headers=admin).status_code == 400
    bad = {"file": ("x.png", b"not an image", "image/png")}
    assert client.post("/api/admin/candidates/photo/2", files=bad, headers=admin).status_code == 400
    assert "1" in client.get("/api/public/candidate-photos").json()
    r = client.get("/api/public/candidates/photo/1")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert Image.open(io.BytesIO(r.content)).size == (480, 600)
    assert client.delete("/api/admin/candidates/photo/1", headers=admin).status_code == 200
    assert client.get("/api/public/candidates/photo/1").status_code == 404


def test_replacing_candidate_list_clears_portraits(client):
    from .conftest import login, png
    admin = login(client, "superadmin")
    client.post("/api/admin/candidates/photo/1", files={"file": ("p.png", png(2), "image/png")}, headers=admin)
    csv_ = b"name,party,ballot_order\nA,PA,1\nB,PB,2\n"
    assert client.post("/api/admin/candidates", files={"file": ("c.csv", csv_, "text/csv")}, headers=admin).status_code == 200
    assert client.get("/api/public/candidate-photos").json() == {}

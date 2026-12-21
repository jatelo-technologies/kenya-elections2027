import io

from PIL import Image
from sqlalchemy import select

from app.config import Settings
from app.db import SessionLocal
from app.models import AuditEvent, Candidate

from .conftest import login, png
from .test_deploy import admin_headers, other_admin_headers


def img(size=(300, 400), fmt="PNG", color="red"):
    b = io.BytesIO()
    Image.new("RGB", size, color).save(b, fmt)
    return b.getvalue()


def save(client, h, no=1, name="Jane Doe", mate="John Roe", party="Unity", coal="Big Alliance", **files):
    f = {k: (f"{k}.png", v, "image/png") for k, v in files.items()}
    return client.post("/api/admin/candidate", headers=h, data={
        "ballot_order": no, "name": name, "running_mate": mate, "party": party, "coalition": coal}, files=f or None)


def test_default_super_admin_is_the_requested_email(monkeypatch):
    monkeypatch.delenv("KE_SUPER_ADMIN", raising=False)
    assert Settings().super_admin == "eokoth2019@gmail.com"


def test_only_super_admin_can_change_content(client):
    sup, boss = admin_headers(client), other_admin_headers(client)
    for h in (boss, login(client, "qa"), login(client, "c1")):
        assert save(client, h).status_code == 403
    assert client.post("/api/admin/users", headers=boss, json={"username": "x" * 4, "password": "long-enough-pw", "role": "clerk"}).status_code == 403
    assert client.post("/api/admin/registry", headers=boss, files={"file": ("r.csv", b"a\n", "text/csv")}).status_code == 403
    assert client.post("/api/admin/candidates", headers=boss, files={"file": ("c.csv", b"a\n", "text/csv")}).status_code == 403
    assert client.delete("/api/admin/candidate/1", headers=boss).status_code == 403
    assert client.post("/api/admin/candidates/photo/1", headers=boss, files={"file": ("p.png", png(1, (300, 400)), "image/png")}).status_code == 403
    assert client.post("/api/admin/candidate", data={"ballot_order": 1, "name": "No Auth"}).status_code == 401
    # ordinary admins may still look
    assert client.get("/api/admin/candidates", headers=boss).status_code == 200
    assert save(client, sup).status_code == 200


def test_login_reports_super_admin_flag(client):
    assert client.post("/api/auth/login", json={"username": "superadmin", "password": "pw"}).json()["super_admin"] is True
    other_admin_headers(client)
    assert client.post("/api/auth/login", json={"username": "boss", "password": "pw"}).json()["super_admin"] is False
    assert client.post("/api/auth/login", json={"username": "c1", "password": "pw"}).json()["super_admin"] is False


def test_ticket_with_running_mate_coalition_and_images_is_public(client):
    sup = admin_headers(client)
    with SessionLocal() as db:
        db.query(Candidate).delete(); db.commit()
    r = save(client, sup, photo=img(), deputy_photo=img(color="blue"), symbol=img((120, 120), "PNG", "green"))
    assert r.status_code == 200 and r.json()["created"] is True
    c = client.get("/api/public/candidates").json()[0]
    assert (c["name"], c["running_mate"], c["party"], c["coalition"]) == ("Jane Doe", "John Roe", "Unity", "Big Alliance")
    assert c["photo_v"] and c["deputy_v"] and c["symbol_v"] and c["placeholder"] is False
    for kind, ctype in (("photo", "image/jpeg"), ("deputy", "image/jpeg"), ("symbol", "image/png")):
        r = client.get(f"/api/public/candidates/{kind}/1")
        assert r.status_code == 200 and r.headers["content-type"] == ctype and r.headers["x-content-type-options"] == "nosniff"
    assert Image.open(io.BytesIO(client.get("/api/public/candidates/photo/1").content)).size == (480, 600)
    assert client.get("/api/public/candidates/photo/9").status_code == 404
    assert client.get("/api/public/candidates/bogus/1").status_code == 404
    # editing without re-uploading keeps the existing images
    assert save(client, sup, mate="New Mate").json()["created"] is False
    c = client.get("/api/public/candidates").json()[0]
    assert c["running_mate"] == "New Mate" and c["photo_v"] and c["symbol_v"]


def test_bad_uploads_are_rejected(client):
    sup = admin_headers(client)
    bad = client.post("/api/admin/candidate", headers=sup, data={"ballot_order": 7, "name": "Bad Image"},
                      files={"photo": ("x.png", b"not an image", "image/png")})
    assert bad.status_code == 400
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    assert client.post("/api/admin/candidate", headers=sup, data={"ballot_order": 7, "name": "Svg Image"},
                       files={"symbol": ("x.svg", svg, "image/svg+xml")}).status_code == 400
    assert client.post("/api/admin/candidate", headers=sup, data={"ballot_order": 0, "name": "Zero"}).status_code == 400
    assert client.post("/api/admin/candidate", headers=sup, data={"ballot_order": 21, "name": "TwentyOne"}).status_code == 400
    assert client.post("/api/admin/candidate", headers=sup, data={"ballot_order": 8, "name": "A"}).status_code == 422
    big = b"\x89PNG" + b"0" * (9 * 1024 * 1024)
    assert client.post("/api/admin/candidate", headers=sup, data={"ballot_order": 8, "name": "Too Big"},
                       files={"photo": ("x.png", big, "image/png")}).status_code == 400
    with SessionLocal() as db:  # nothing half-saved
        assert db.scalars(select(Candidate).where(Candidate.ballot_order.in_([7, 8, 0, 21]))).first() is None


def test_changes_are_audited_and_candidate_delete_clears_images(client):
    sup = admin_headers(client)
    save(client, sup, no=5, photo=img(), symbol=img((100, 100)))
    assert client.delete("/api/admin/candidate/5", headers=sup).status_code == 200
    assert client.get("/api/public/candidates/photo/5").status_code == 404
    assert client.get("/api/public/candidates/symbol/5").status_code == 404
    with SessionLocal() as db:
        actions = [e.action for e in db.scalars(select(AuditEvent))]
    assert "candidate.created" in actions and "candidate.deleted" in actions


def test_ballot_locks_after_forms_arrive_but_details_stay_editable(client):
    sup = admin_headers(client)
    save(client, sup, no=6)
    client.post("/api/agent/upload", data={"station_code": "S1"}, files={"file": ("f.png", png(1), "image/png")}, headers={"X-Agent-Key": "agentkey1"})
    assert save(client, sup, no=11, name="Late Entry").status_code == 409
    assert client.delete("/api/admin/candidate/6", headers=sup).status_code == 409
    assert save(client, sup, no=6, name="Corrected Name").status_code == 200  # typo fixes are allowed


def test_search_finds_running_mate_and_coalition(client):
    sup = admin_headers(client)
    save(client, sup, no=9, name="Searchable Person", mate="Zebediah Mate", coal="Rainbow Alliance")
    r = client.get("/api/public/search?q=Zebediah").json()
    assert r["candidates"] and r["candidates"][0]["running_mate"] == "Zebediah Mate"
    assert client.get("/api/public/search?q=Rainbow").json()["candidates"]


def test_existing_database_gets_new_columns(tmp_path, monkeypatch):
    """A database created before running_mate/coalition existed must upgrade itself on startup."""
    from sqlalchemy import create_engine, inspect, text
    import app.db as dbm
    eng = create_engine(f"sqlite:///{tmp_path}/old.db")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE candidate (id INTEGER PRIMARY KEY, race VARCHAR(40), name VARCHAR(200), party VARCHAR(120), ballot_order INTEGER)"))
        c.execute(text("INSERT INTO candidate VALUES (1,'presidential','Old Name','Old Party',1)"))
    monkeypatch.setattr(dbm, "engine", eng)
    dbm.ensure_columns()
    assert {"running_mate", "coalition"} <= {c["name"] for c in inspect(eng).get_columns("candidate")}
    with eng.connect() as c:
        assert c.execute(text("SELECT name, running_mate FROM candidate")).one() == ("Old Name", None)
    dbm.ensure_columns()  # idempotent


def test_csv_import_with_running_mates_and_pages_render(client):
    sup = admin_headers(client)
    csvb = b"name,ballot_order,party,running_mate,coalition\nAlpha One,1,PA,Deputy Aye,Coalition X\nBeta Two,2,PB,Deputy Bee,\n"
    assert client.post("/api/admin/candidates", headers=sup, files={"file": ("c.csv", csvb, "text/csv")}).json()["imported"] == 2
    pub = client.get("/api/public/candidates").json()
    assert [(c["name"], c["running_mate"], c["coalition"]) for c in pub] == [("Alpha One", "Deputy Aye", "Coalition X"), ("Beta Two", "Deputy Bee", "")]
    snap = client.post("/api/staff/snapshot", headers=sup).status_code
    assert snap == 200
    cands = client.get("/api/public/snapshot").json()["candidates"]
    assert cands[0]["running_mate"] == "Deputy Aye" and cands[0]["coalition"] == "Coalition X"
    assert 'id="tickets"' in client.get("/").text and 'id="cf"' in client.get("/admin").text

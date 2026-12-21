import io

from sqlalchemy import select

from app.config import Settings
from app.db import SessionLocal
from app.models import Candidate, PollingStation, Role, User
from app.services.auth import create_user

from .conftest import login, png


def admin_headers(client):
    return login(client, "superadmin")


def other_admin_headers(client):
    with SessionLocal() as db:
        create_user(db, "boss", "pw", Role.ADMIN)
        db.commit()
    return login(client, "boss")


def test_railway_database_urls_are_normalised(monkeypatch):
    monkeypatch.delenv("KE_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@host:5432/railway")
    assert Settings().database_url == "postgresql+psycopg://u:p@host:5432/railway"
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@host/db")
    assert Settings().database_url == "postgresql+psycopg://u:p@host/db"


def test_bootstrap_admin_only_when_no_users(monkeypatch):
    from app import main
    from app.config import settings
    monkeypatch.setattr(settings, "bootstrap_admin_user", "root")
    monkeypatch.setattr(settings, "bootstrap_admin_password", "a-long-password")
    main._bootstrap_admin()  # users exist from the fixture, so nothing is created
    with SessionLocal() as db:
        assert db.scalar(select(User.id).where(User.username == "root")) is None
        db.query(User).delete()
        db.commit()
    main._bootstrap_admin()
    with SessionLocal() as db:
        assert db.scalars(select(User).where(User.username == "root")).one().role == "admin"


def test_admin_endpoints_are_admin_only(client):
    clerk = login(client, "c1")
    qa = login(client, "qa")
    for h in (clerk, qa):
        assert client.get("/api/admin/users", headers=h).status_code == 403
    assert client.get("/api/admin/users").status_code == 401


def test_admin_can_import_registry_and_create_users(client):
    h = admin_headers(client)
    csv_bytes = b"code,name,ward,constituency,county,registered_voters\nZ1,Zed School,ZW,ZC,ZK,321\n"
    r = client.post("/api/admin/registry", headers=h, files={"file": ("r.csv", csv_bytes, "text/csv")})
    assert r.status_code == 200 and r.json()["imported"] == 1
    with SessionLocal() as db:
        assert db.get(PollingStation, "Z1").registered_voters == 321
    bad = client.post("/api/admin/registry", headers=h, files={"file": ("r.csv", b"a,b\n1,2\n", "text/csv")})
    assert bad.status_code == 400
    r = client.post("/api/admin/users", headers=h, json={"username": "newclerk", "password": "long-enough-pw", "role": "clerk", "totp": True})
    assert r.status_code == 200 and r.json()["totp_secret"]
    assert client.post("/api/admin/users", headers=h, json={"username": "newclerk", "password": "long-enough-pw", "role": "clerk"}).status_code == 409
    assert client.post("/api/admin/users", headers=h, json={"username": "weak", "password": "short", "role": "clerk"}).status_code == 422


def test_candidates_locked_after_forms_arrive(client):
    h = admin_headers(client)
    ok = client.post("/api/admin/candidates", headers=h, files={"file": ("c.csv", b"name,party,ballot_order\nA,P,1\nB,P,2\n", "text/csv")})
    assert ok.status_code == 200
    client.post("/api/agent/upload", data={"station_code": "S1"}, files={"file": ("f.png", png(1), "image/png")}, headers={"X-Agent-Key": "agentkey1"})
    locked = client.post("/api/admin/candidates", headers=h, files={"file": ("c.csv", b"name,party,ballot_order\nC,P,1\n", "text/csv")})
    assert locked.status_code == 409


def test_installable_app_manifests_and_icons(client):
    for name in ("public", "staff", "agent"):
        m = client.get(f"/manifest/{name}.webmanifest").json()
        assert m["display"] == "standalone" and any(i["purpose"] == "maskable" for i in m["icons"])
        for i in m["icons"]:
            assert client.get(i["src"]).status_code == 200
    assert client.get("/manifest/nope.webmanifest").status_code == 404
    for page, name in (("/", "public"), ("/admin", "staff"), ("/agent", "agent")):
        assert f"/manifest/{name}.webmanifest" in client.get(page).text


def test_snapshot_loop_helper_publishes(client):
    from app import main
    main._publish_snapshot_once()
    assert client.get("/api/public/snapshot").status_code == 200


def test_public_candidate_list_and_no_top_banner(client):
    assert client.get("/api/public/candidates").json()[0]["ballot_order"] == 1
    page = client.get("/").text
    assert 'class="banner"' not in page and 'id="results"' in page


def test_dashboard_footer_and_no_disclaimer(client):
    page = client.get("/").text
    assert "Free, fair, credible and transparent elections 2027" in page
    low = page.lower()
    for gone in ("unofficial", "interim register", "2017 station register", "not the iebc declaration", "est.</span>"):
        assert gone not in low, gone


def test_app_name_is_kenya_elections_2027(client):
    m = client.get("/manifest/public.webmanifest").json()
    assert m["name"] == "Kenya Elections 2027" and m["short_name"] == "Kenya Elections 2027"
    assert "tally" not in client.get("/manifest/public.webmanifest").text.lower()
    assert "<b>Kenya Elections 2027</b>" in client.get("/").text


def test_admin_url_serves_workbench_and_staff_redirects(client):
    r = client.get("/admin")
    assert r.status_code == 200 and "Workbench" in r.text
    old = client.get("/staff", follow_redirects=False)
    assert old.status_code in (302, 307) and old.headers["location"] == "/admin"
    assert client.get("/manifest/staff.webmanifest").json()["start_url"] == "/admin"

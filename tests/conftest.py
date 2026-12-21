import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="ke-test-")
os.environ.setdefault("KE_DATABASE_URL", f"sqlite:///{_tmp}/t.db")
os.environ["KE_EVIDENCE_DIR"] = f"{_tmp}/evidence"
os.environ["KE_SNAPSHOT_DIR"] = f"{_tmp}/snapshots"
os.environ["KE_DIGEST_DIR"] = f"{_tmp}/digests"
os.environ["KE_AGENT_KEYS"] = "agentkey1"
os.environ["KE_SECRET_KEY"] = "test-secret"
os.environ["KE_SUPER_ADMIN"] = "superadmin"  # the fixture account that may edit content
os.environ["KE_AUTOLOAD_REGISTRY"] = "0"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.db import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Candidate, PollingStation, Role  # noqa: E402
from app.services import tally  # noqa: E402
from app.services.auth import create_user  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_db():
    from app import models  # noqa: F401
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    tally.live.reset()
    with SessionLocal() as db:
        for i, (ward, const, county) in enumerate(
            [("W1", "C1", "K1"), ("W1", "C1", "K1"), ("W2", "C2", "K1"), ("W3", "C3", "K2")], 1
        ):
            db.add(PollingStation(code=f"S{i}", name=f"Station {i}", ward=ward, constituency=const,
                                  county=county, registered_voters=500))
        for n in (1, 2, 3):
            db.add(Candidate(race="presidential", name=f"Cand {n}", party="P", ballot_order=n))
        db.flush()
        for name, role in [("c1", Role.CLERK), ("c2", Role.CLERK), ("c3", Role.CLERK),
                           ("adj", Role.ADJUDICATOR), ("qa", Role.QA_LEAD), ("aud", Role.AUDITOR), ("superadmin", Role.ADMIN)]:
            create_user(db, name, "pw", role)
        db.commit()
    yield


@pytest.fixture
def db():
    with SessionLocal() as s:
        yield s


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def png(seed: int = 0, size=(800, 900)) -> bytes:
    import io, random
    from PIL import Image, ImageDraw
    r = random.Random(seed)
    img = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(img)
    for _ in range(40):
        x, y = r.randrange(size[0]), r.randrange(size[1])
        d.rectangle((x, y, x + r.randrange(10, 200), y + r.randrange(10, 200)), fill=(r.randrange(256),) * 3)
    b = io.BytesIO()
    img.save(b, "PNG")
    return b.getvalue()


def login(client, user):
    r = client.post("/api/auth/login", json={"username": user, "password": "pw"})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}


GOOD = {"candidates": {"1": 100, "2": 80, "3": 20}, "total_valid": 200, "rejected": 5, "total_cast": 205}
CL = {"signature_present": True, "stamp_present": True}

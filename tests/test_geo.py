from sqlalchemy import select

from app.db import SessionLocal
from app.models import PollingStation, StationResult
from app.services import registry, tally

from .conftest import GOOD


def test_public_config_has_election_time_and_no_unofficial_label(client):
    c = client.get("/api/public/config").json()
    assert c["election_opens_at"].startswith("2027-08-10T06:00") and c["election_closes_at"].startswith("2027-08-10T17:00")
    assert "unofficial" not in c["label"].lower()
    page = client.get("/").text
    assert "unofficial" not in page.lower().replace("verified · unofficial", "")
    assert 'id="countdown"' in page and 'id="results"' in page and 'id="areas"' in page


def test_geo_hierarchy_endpoints(client):
    s = client.get("/api/public/geo/summary").json()
    assert (s["counties"], s["constituencies"], s["wards"], s["stations"]) == (2, 3, 3, 4)
    counties = client.get("/api/public/geo/counties").json()
    assert [c["name"] for c in counties] == ["K1", "K2"] and counties[0]["stations"] == 3
    assert [c["name"] for c in client.get("/api/public/geo/constituencies?county=K1").json()] == ["C1", "C2"]
    w = client.get("/api/public/geo/wards?constituency=C1&county=K1").json()
    assert w[0]["name"] == "W1" and w[0]["stations"] == 2
    st = client.get("/api/public/geo/stations?ward=W1&constituency=C1&limit=1").json()
    assert st["total"] == 2 and len(st["items"]) == 1 and st["items"][0]["status"] == "MISSING"
    assert client.get("/api/public/geo/constituencies?county=nope").status_code == 404


def test_special_areas_are_not_counted_as_counties(client):
    with SessionLocal() as db:
        db.add(PollingStation(code="D1", name="Embassy", ward="Dw", constituency="Dc", county="Diaspora", registered_voters=10))
        db.commit()
    s = client.get("/api/public/geo/summary").json()
    assert s["counties"] == 2 and s["stations"] == 5 and s["special_areas"][0]["name"] == "Diaspora"


def test_same_ward_name_in_two_constituencies_is_not_merged(db):
    for code, const in (("X1", "CX"), ("X2", "CY")):
        db.add(PollingStation(code=code, name=code, ward="Township", constituency=const, county="KX", registered_voters=100))
        db.add(StationResult(station_code=code, status="VERIFIED", version=1, verified_values=GOOD))
    db.commit()
    wards = tally.compute_tally(db)["ward"]
    assert "Township (CX)" in wards and "Township (CY)" in wards
    assert tally.live.rebuild(db)["ward"].keys() >= {"Township (CX)", "Township (CY)"}


def test_bundled_iebc_register_autoloads_into_empty_db(client):
    with SessionLocal() as db:
        db.query(PollingStation).delete()
        db.commit()
        assert registry.autoload_bundled(db) > 40000
        assert registry.autoload_bundled(db) == 0  # second run does nothing
    s = client.get("/api/public/geo/summary").json()
    assert (s["counties"], s["constituencies"], s["wards"]) == (47, 290, 1450)
    assert "2017" in s["registry_source"]


def test_replace_register_only_before_results_exist(db):
    rows = [{"code": "N1", "name": "n", "ward": "w", "constituency": "c", "county": "k", "registered_voters": 5}]
    assert registry.load_rows(db, rows, replace=True) == 1
    assert db.scalar(select(PollingStation.code)) == "N1" and db.query(PollingStation).count() == 1
    db.add(StationResult(station_code="N1", status="RECEIVED"))
    db.commit()
    try:
        registry.load_rows(db, rows, replace=True)
        assert False, "should refuse"
    except registry.RegistryError:
        pass


def test_open_data_card_removed_from_public_page(client):
    assert "Open data" not in client.get("/").text


def test_search_matches_county_and_multiple_words(client):
    assert len(client.get("/api/public/stations?q=K1").json()) == 3          # county name
    assert [r["code"] for r in client.get("/api/public/stations?q=station 3 W2").json()] == ["S3"]
    assert client.get("/api/public/stations?q=nothing-here").json() == []


def test_current_iebc_headline_figures_and_county_totals(client):
    """Once the 47 counties are present, headline numbers come from the IEBC 8 Dec 2026 register."""
    from app.services import reference2026 as r
    rows = []
    for i, (key, o) in enumerate(r.counties().items()):
        rows.append(PollingStation(code=f"{i + 1:03d}0000000000", name="s", ward=f"w{i}", constituency=f"c{i}",
                                   county=key, registered_voters=1))
    with SessionLocal() as db:
        db.query(PollingStation).delete()
        db.add_all(rows)
        db.commit()
    s = client.get("/api/public/geo/summary").json()
    assert s["registered_voters"] == 25_442_749 and s["registered_as_at"] == "8 December 2026"
    assert s["counties"] == 47 and s["constituencies"] == 290 and s["stations"] == 46_096
    nairobi = [c for c in client.get("/api/public/geo/counties").json() if c["name"] == "nairobicity"][0]
    assert nairobi["registered_voters"] == 2_690_221 and nairobi["stations"] == 3_643


def test_reference_file_matches_published_totals():
    from app.services import reference2026 as r
    c = r.counties()
    assert len(c) == 47
    assert sum(x["constituencies"] for x in c.values()) == 290
    assert sum(x["stations"] for x in c.values()) == 46_096
    assert sum(x["registered_voters"] for x in c.values()) == 25_425_975


def test_landing_page_order_and_removed_items(client):
    page = client.get("/").text
    assert page.index('id="countdown"') < page.index('id="results"') and 'id="candidates"' not in page
    assert page.index('id="countdown"') < page.index('<main') and 'href="#countdown"' not in page
    low = page.lower()
    assert "add to calendar" not in low and "candidate names are placeholders" not in low and "resnote" not in low
    assert "counting has not started" not in low and 'class="tag ph"' not in low

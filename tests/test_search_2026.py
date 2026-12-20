"""December 2026 constituency/ward figures and the site-wide search."""
import pytest
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.models import Candidate, PollingStation
from app.services import reference2026 as r, registry


@pytest.fixture()
def full(client):
    """The complete bundled register (47 counties, 290 constituencies, 1,450 wards)."""
    with SessionLocal() as db:
        db.query(PollingStation).delete()
        db.query(Candidate).delete()
        db.add_all([Candidate(race=settings.race, name="Jane Wanjiku Mwangi", party="Alpha Party", ballot_order=1),
                    Candidate(race=settings.race, name="John Otieno Odhiambo", party="Beta Alliance", ballot_order=2)])
        db.commit()
        registry.autoload_bundled(db)
    return client


def test_reference_constituencies_match_iebc_totals():
    c = r.constituencies()
    assert len(c) == 290
    assert sum(x["registered_voters"] for x in c.values()) == 25_425_975   # IEBC county totals added up
    assert c["047290"]["name"] == "MATHARE" and c["047290"]["registered_voters"] == 135_830
    assert c["001001"]["registered_voters"] == 108_677


def test_official_wards_add_up_to_their_constituency_totals():
    for code6, ws in r.wards().items():
        assert sum(w["registered_voters"] for w in ws.values()) == r.constituencies()[code6]["registered_voters"], code6


def test_constituency_and_ward_numbers_are_2026_not_2017(full):
    cons = full.get("/api/public/geo/constituencies?county=Mombasa").json()
    changamwe = [c for c in cons if c["name"] == "Changamwe"][0]
    assert changamwe["registered_voters"] == 108_677 and changamwe["basis"] == "iebc_2026"
    assert changamwe["registered_voters_2017"] != 108_677
    # every constituency in a county adds up to the IEBC county total
    assert sum(c["registered_voters"] for c in cons) == 725_361
    # wards: only IEBC's published 8 Dec 2026 figures are shown. A ward IEBC has not published has no
    # number at all (never an estimate), so nothing public is invented or labelled "est."
    lw = {x["name"]: x for x in full.get("/api/public/geo/wards?constituency=Laikipia West&county=Laikipia").json()}
    assert lw["Marmanet"]["registered_voters"] == 29_132 and lw["Marmanet"]["basis"] == "iebc_2026"
    official = sum(x["registered_voters"] for x in lw.values() if x["registered_voters"] is not None)
    assert official <= 130_868  # published wards never exceed the IEBC constituency total
    ch = full.get("/api/public/geo/wards?constituency=Changamwe&county=Mombasa").json()
    assert {x["basis"] for x in ch} == {"pending_iebc"} and all(x["registered_voters"] is None for x in ch)
    assert not any(x["basis"] == "estimated" for x in lw.values())


def test_public_api_exposes_no_2017_station_voter_counts(full):
    st = full.get("/api/public/geo/stations?limit=1").json()["items"][0]
    assert "registered_voters" not in st


def test_all_47_county_totals_are_current(full):
    counties = [c for c in full.get("/api/public/geo/counties").json() if not c["special"]]
    assert sum(c["registered_voters"] for c in counties) == 25_425_975
    s = full.get("/api/public/geo/summary").json()
    assert s["registered_voters"] == 25_442_749 and s["wards_official"] == 40


def test_search_finds_every_kind_of_area(full):
    j = full.get("/api/public/search?q=Kisumu").json()
    assert [c["name"] for c in j["counties"]] == ["Kisumu"] and j["counties"][0]["registered_voters"] == 707_862
    assert len(j["constituencies"]) == 7 and j["stations_total"] > 100
    j = full.get("/api/public/search?q=Marmanet").json()
    assert j["wards"][0]["name"] == "Marmanet" and j["wards"][0]["registered_voters"] == 29_132
    j = full.get("/api/public/search?q=Mathare").json()
    assert any(c["name"] == "Mathare" and c["registered_voters"] == 135_830 for c in j["constituencies"])
    st = full.get("/api/public/search?q=Bomu Primary").json()["stations"]
    assert st and st[0]["code"] == "001001000100101"
    j = full.get("/api/public/search?q=001001000100101").json()
    assert [s["code"] for s in j["stations"]] == ["001001000100101"]


def test_search_finds_candidates_by_name_or_party_and_narrows_by_words(full):
    j = full.get("/api/public/search?q=wanjiku").json()
    assert [c["name"] for c in j["candidates"]] == ["Jane Wanjiku Mwangi"]
    assert [c["party"] for c in full.get("/api/public/search?q=beta").json()["candidates"]] == ["Beta Alliance"]
    wide = full.get("/api/public/search?q=Kisumu").json()["stations_total"]
    narrow = full.get("/api/public/search?q=Kisumu East").json()["stations_total"]
    assert 0 < narrow < wide
    empty = full.get("/api/public/search?q=").json()
    assert empty["stations"] == empty["counties"] == empty["wards"] == []
    assert full.get("/api/public/search?q=zzzzqqqq").json()["stations_total"] == 0


def test_search_is_not_breakable_by_odd_input(full):
    for q in ("'; drop table--", "%", "_", "Murang'a", "tharaka nithi", "Elgeyo Marakwet"):
        assert full.get("/api/public/search", params={"q": q}).status_code == 200
    assert full.get("/api/public/search", params={"q": "Tharaka Nithi"}).json()["counties"][0]["name"].startswith("Tharaka")
    assert full.get("/api/public/search", params={"q": "%"}).json()["stations_total"] == 0   # wildcards are literal


def test_page_has_search_and_hero_bar(client):
    page = client.get("/").text
    assert 'id="tq"' in page and "/api/public/search" in page
    head = page[:page.index('<main')]
    assert 'id="countdown"' in head and 'id="geoStats"' in head and ">Countdown<" not in head.split("</header>")[0]

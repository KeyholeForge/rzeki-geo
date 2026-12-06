"""Moduł lookup na małej syntetycznej bazie (patrz synthetic.py)."""
import json
import logging

import pytest

from rzeki_geo import encoding as enc
from synthetic import ll


def q(db, x, y, acc=10.0, **kw):
    lon, lat = ll(x, y)
    return db.nearby(lat, lon, acc, **kw)


def names(chain):
    return [c["display_name"] for c in chain]


def test_card_with_chain_to_sea(synthetic_db):
    r = q(synthetic_db, 1010, 2500)
    assert r["mode"] == "card"
    c = r["candidates"][0]
    assert c["name"] == "Mała" and c["distance_m"] == pytest.approx(10, abs=1.5)
    assert names(c["chain"]) == ["Wielka"] and c["sea"] == "baltic" and c["chain_complete"]
    assert c["underground"] is False


def test_culvert_underground_with_surface_distance(synthetic_db):
    c = q(synthetic_db, 1005, 500)["candidates"][0]
    assert c["name"] == "Mała" and c["underground"] is True
    assert c["surface_distance_m"] == pytest.approx(500, abs=5)


def test_unnamed_ditch_is_tributary(synthetic_db):
    c = q(synthetic_db, -500, 2010)["candidates"][0]
    assert c["name"] is None and c["display_name"] == "Rów bez nazwy"
    assert c["tributary_of"]["name"] == "Mała"
    assert names(c["chain"]) == ["Mała", "Wielka"]


def test_polygon_beats_closer_line(synthetic_db):
    r = q(synthetic_db, 3200, 40)
    assert r["mode"] == "card"
    c = r["candidates"][0]
    assert c["name"] == "Wielka" and c["distance_m"] == 0 and c["in_water_polygon"]
    assert r["candidates"][1]["display_name"] == "Rów bez nazwy"


def test_homonyms_and_lake_outflow(synthetic_db):
    c1 = q(synthetic_db, 3010, 2000)["candidates"][0]
    c2 = q(synthetic_db, -3010, -2000)["candidates"][0]
    assert c1["name"] == c2["name"] == "Rudawka" and c1["id"] != c2["id"]
    assert names(c1["chain"]) == ["Wielka"]
    assert names(c2["chain"]) == ["Odpływ", "Wielka"] and c2["sea"] == "baltic"


def test_weak_gps_always_list(synthetic_db):
    r = q(synthetic_db, 1010, 2500, acc=150)
    assert r["mode"] == "list" and r["radius_m"] == 300
    assert {c["display_name"] for c in r["candidates"]} >= {"Mała"}


def test_two_close_candidates_give_list(synthetic_db):
    # punkt między Małą (x=1000) a rowem (y=2000) przy ich styku
    r = q(synthetic_db, 1010, 2012)
    assert r["mode"] == "list" and len(r["candidates"]) >= 2


def test_pin_radius_and_none_with_nearest(synthetic_db):
    lon, lat = ll(-2000, 4500)
    r = synthetic_db.nearby(lat, lon)  # pinezka: bez dokładności → R = 150 m
    assert r["radius_m"] == 150 and r["mode"] == "none"
    n = r["nearest"]
    assert n and n["course"]["display_name"] == "Rów bez nazwy" and 2650 < n["distance_m"] < 2750
    assert n["direction"] in ("S", "SE", "SW")


def test_outside(synthetic_db):
    assert synthetic_db.nearby(50.0, 21.0, 10)["mode"] == "outside"
    assert q(synthetic_db, 6400, 0)["mode"] != "outside"   # bufor 500 m za granicą
    assert q(synthetic_db, 7000, 0)["mode"] == "outside"


def test_map_lines_decode_and_highlight(synthetic_db):
    r = q(synthetic_db, 1010, 2500, with_map=True)
    m = r["map"]
    assert m["radius_m"] == 2000 and m["lines"]
    hl = [c for c in m["courses"] if c["highlight"]]
    assert [c["display_name"] for c in hl] == ["Mała"]
    pts = enc.decode_polyline(m["lines"][0]["p"])
    assert all(20.9 < lon < 21.1 and 51.9 < lat < 52.1 for lon, lat in pts)
    json.dumps(r)


def test_course_by_key_and_invalid_input(synthetic_db):
    c = q(synthetic_db, 1010, 2500)["candidates"][0]
    card = synthetic_db.course(c["key"])
    assert card["name"] == "Mała" and names(card["chain"]) == ["Wielka"]
    with pytest.raises(ValueError) as e:
        synthetic_db.nearby(float("nan"), 21.0)
    assert "nan" not in str(e.value).lower()


def test_no_logging_of_coordinates(synthetic_db, caplog):
    with caplog.at_level(logging.DEBUG):
        q(synthetic_db, 1010, 2500, with_map=True)
        try:
            synthetic_db.nearby("52.123456", "x")
        except ValueError:
            pass
    assert not caplog.records

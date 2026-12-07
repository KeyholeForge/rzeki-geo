"""Schemat 2 na syntetycznej bazie: wody stojące, zapora, źródła i wodospady (synthetic.py)."""
import sqlite3

import pytest

from rzeki_geo import encoding as enc
from rzeki_geo.lookup import GeoDB
from synthetic import ll


def q(db, x, y, acc=10.0, **kw):
    lon, lat = ll(x, y)
    return db.nearby(lat, lon, acc, **kw)


def test_schema_version_and_tables(synthetic_db):
    assert synthetic_db.schema_version == 2
    assert synthetic_db._has_water and synthetic_db._has_point


def test_inside_lake_water_primary(synthetic_db):
    r = q(synthetic_db, -3000, -1000)
    assert r["primary"] == "water"
    w = r["waters"][0]
    assert w["name"] == "Zalew Testowy" and w["inside"] and w["distance_m"] == 0
    assert w["kind"] == "dam_reservoir" and w["kind_label"] == "zbiornik zaporowy"
    assert [c["display_name"] for c in w["inflows"]] == ["Rudawka"]
    assert w["outflow"]["display_name"] == "Odpływ"
    assert [c["display_name"] for c in w["chain"]] == ["Wielka"] and w["sea"] == "baltic"
    assert w["dam"]["river"]["display_name"] == "Odpływ" and w["dam"]["source"] == "geom"
    assert w["dam"]["name"] is None
    assert "id" not in w


def test_shore_distance_and_rule(synthetic_db):
    # 50 m od brzegu jeziora, Rudawka 2 (x=-3000) blisko → kandydat cieku bliżej o > 25 m
    r = q(synthetic_db, -3005, -1250)
    w = r["waters"][0]
    assert not w["inside"] and 45 < w["distance_m"] < 55
    assert r["primary"] == "course"
    # słaby GPS: zawsze lista, brak podpowiedzi
    r = q(synthetic_db, -3000, -1000, acc=300)
    assert r["primary"] is None and r["waters"]


def test_pond_threshold(synthetic_db):
    r = q(synthetic_db, -4480, 4520)
    assert r["waters"][0]["display_name"] == "Staw bez nazwy" and r["waters"][0]["key"] is None
    r = q(synthetic_db, -4290, 4510, acc=None)   # oczko 0,04 ha – poniżej progu, R = 150 m sięga stawu
    assert all(w["display_name"] == "Staw bez nazwy" and not w["inside"] for w in r["waters"])


def test_map_areas(synthetic_db):
    r = q(synthetic_db, -3000, -1000, with_map=True)
    areas = r["map"]["areas"]
    assert areas and areas[0]["w"] == 0
    pts = enc.decode_polyline(areas[0]["p"])
    assert len(pts) >= 8


def test_water_card_and_search(synthetic_db):
    r = q(synthetic_db, -3000, -1000)
    key = r["waters"][0]["key"]
    assert key.startswith("wa")
    card = synthetic_db.water(key)
    assert card["name"] == "Zalew Testowy" and card["attribution"]
    s = synthetic_db.search_waters("zalew test")
    assert s["items"][0]["key"] == key and s["items"][0]["outflow"]["display_name"] == "Odpływ"
    assert synthetic_db.search_waters("x")["items"] == []


def test_spring_source_and_course_card(synthetic_db):
    r = q(synthetic_db, 1003, 2995)
    p = r["points"][0]
    assert p["at"] and p["kind"] == "spring" and p["role"] == "source" and p["name"] == "Źródło Małej"
    assert p["course"]["display_name"] == "Mała"
    c = r["candidates"][0]
    assert c["name"] == "Mała" and c["source"]["display_name"] == "Źródło Małej"
    assert c["source"]["distance_m"] < 10


def test_waterfall_on_course_along(synthetic_db):
    r = q(synthetic_db, 1000, 15)
    p = r["points"][0]
    assert p["at"] and p["kind"] == "waterfall" and p["height_m"] == 5 and p["height_source"] == "osm"
    # 600 m w dół Wielkiej od wodospadu: wodospad „w górę”
    r = q(synthetic_db, 1600, 10)
    falls = [x for x in r["points"] if x["kind"] == "waterfall"]
    assert falls and not falls[0]["at"]
    assert falls[0]["along"] == {"direction": "upstream", "distance_m": pytest.approx(600, abs=15)}
    card = synthetic_db.course(r["candidates"][0]["key"])
    assert card["points_total"] == 1 and card["points"][0]["display_name"] == "Wodospad Testowy"


def test_technical_spring_rejected(synthetic_db):
    r = q(synthetic_db, -1000, 2003)
    assert not any(p["name"] == "Kapliczka" for p in r["points"])


def test_point_card_and_search(synthetic_db):
    s = synthetic_db.search_points("wodospad")
    assert s["items"][0]["name"] == "Wodospad Testowy" and s["items"][0]["course"]["display_name"] == "Wielka"
    card = synthetic_db.point(s["items"][0]["key"])
    assert card["chain"] == [] and card["sea"] == "baltic"


def test_schema1_db_still_works(synthetic_db, tmp_path):
    """Baza schematu 1 (bez tabel water*/point): odpowiedź bez nowych pól, jak dotąd."""
    path = tmp_path / "s1.db"
    src = sqlite3.connect(synthetic_db.path)
    dst = sqlite3.connect(path)
    src.backup(dst)
    src.close()
    for t in ("water", "water_poly2", "water_poly2_idx", "water_course", "water_mouth", "water_station", "water_dam",
              "water_summary", "water_image", "point", "point_idx", "point_summary", "point_image"):
        dst.execute(f"DROP TABLE {t}")
    dst.execute("UPDATE meta SET value='1' WHERE key='schema_version'")
    dst.commit()
    dst.close()
    db = GeoDB(str(path))
    r = q(db, 1010, 2500, with_map=True)
    assert "waters" not in r and "points" not in r and "primary" not in r and "areas" not in r["map"]
    assert r["candidates"][0]["name"] == "Mała" and "source" not in r["candidates"][0]
    assert db.water("x") is None and db.search_points("ab")["items"] == []


def test_bdot_names_rule():
    """Reguła 50/25 % nazw z BDOT10k OT_PTWP_A."""
    import numpy as np
    import shapely
    from rzeki_geo.waters import bdot_names
    box = shapely.box
    osm = np.array([box(0, 0, 100, 100), box(200, 0, 300, 100), box(400, 0, 500, 100)], dtype=object)
    bd = np.array([box(0, 0, 100, 60),            # 60 % → „Staw A”
                   box(200, 0, 260, 100), box(260, 0, 300, 100),   # 60 % i 40 % – niejednoznaczne
                   box(400, 0, 440, 100)], dtype=object)           # 40 % – za mało
    got = bdot_names(osm, bd, ["Staw A", "Staw B", "Staw C", "Staw D"], ["1", "2", "3", "4"])
    assert got == {0: ("Staw A", "1")}

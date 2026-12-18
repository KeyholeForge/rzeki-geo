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


def test_bdot_name_shadowed_by_big_water():
    """Nazwa z BDOT należąca do dużej wody obok (Jezioro Zegrzyńskie → staw 1,5 ha) – odrzucona (#5)."""
    import numpy as np
    import shapely
    from rzeki_geo.waters import shadowed_names
    box = shapely.box
    g = np.array([box(0, 0, 100, 100),          # 0: staw z nazwą z BDOT „jezioro zegrzyńskie”
                  box(300, 0, 2300, 2000),      # 1: zalew, inna nazwa „jezioro zegrzyńskie”
                  box(5000, 0, 5100, 100),      # 2: staw z nazwą z BDOT „staw x”
                  box(5300, 0, 7300, 2000),     # 3: duża woda o innej nazwie
                  box(9000, 0, 9100, 100),      # 4: staw „jezioro zegrzyńskie”, duża woda za daleko
                  box(400, 3000, 450, 3050)], dtype=object)   # 5: woda o tej nazwie, ale mniejsza
    keys = [{"jezioro zegrzyńskie"}, {"zalew zegrzyński", "jezioro zegrzyńskie"}, {"staw x"}, {"jezioro y"},
            {"jezioro zegrzyńskie"}, {"jezioro zegrzyńskie"}]
    got = shadowed_names(g, {0: "jezioro zegrzyńskie", 2: "staw x", 4: "jezioro zegrzyńskie"}, keys)
    assert got == {0: 1}


def test_drop_shadowed_bdot_uses_wikidata_alias():
    """Inna nazwa dużej wody tylko w Wikidata (Zalew Zegrzyński – „Jezioro Zegrzyńskie”); staw < 0,1 ha wypada."""
    import shapely
    from rzeki_geo.waters import Water, drop_shadowed_bdot

    class WD:
        ok = True
        def item(self, q):
            return {"label": "Zalew Zegrzyński", "aliases": ["Jezioro Zegrzyńskie"]} if q == "Q184467" else {}

    def W(i, g, name, src=None, qid=None):
        return Water(id=i, members=[], geom=g, name=name, alt_names=[], tag_water=None, osm_type="w", osm_id=i,
                     tag_qid=qid, area_osm_ha=g.area / 1e4, name_source=src, qid=qid)
    ws = [W(1, shapely.box(0, 0, 130, 120), "Jezioro Zegrzyńskie", "bdot"),     # 1,56 ha – zostaje bez nazwy
          W(2, shapely.box(500, 0, 5500, 6000), "Zalew Zegrzyński", qid="Q184467"),
          W(3, shapely.box(0, 300, 20, 320), "Jezioro Zegrzyńskie", "bdot"),     # 0,04 ha – wypada
          W(4, shapely.box(0, -400, 100, -300), "Staw Mały", "bdot")]
    review = {}
    out = drop_shadowed_bdot(ws, WD(), review)
    assert [(w.id, w.name, w.osm_id) for w in out] == [(1, None, 1), (2, "Zalew Zegrzyński", 2), (3, "Staw Mały", 4)]
    assert len(review["bdot_names_dropped"]) == 2


def test_good_alt_filters_bilingual():
    from rzeki_geo.marine import bay_name
    from rzeki_geo.waters import _names, good_alt
    assert bay_name({"name": "Zatoka Gdańska - Гданьская бухта"}) == ("Zatoka Gdańska", [])
    assert _names({"name:pl": "Zalew Wiślany", "name": "Zalew Wiślany / Калининградский залив",
                   "old_name": "Frisches Haff"}) == ("Zalew Wiślany", ["Frisches Haff"])
    assert good_alt("Jezioro Zegrzyńskie", "Zalew Zegrzyński")
    assert not good_alt("Staw", "Staw - Teich")


# --- etap 1b: część morska ---------------------------------------------------------------------------
def test_sea_open_water(synthetic_db):
    r = q(synthetic_db, 5600, 1500)
    w = r["waters"][0]
    assert w["display_name"] == "Morze Bałtyckie" and w["kind"] == "sea" and w["marine"] and w["inside"]
    assert w["key"] == "Q545" and w["parents"] == [] and w["sea"] == "baltic"
    assert w["shore_distance_m"] == pytest.approx(600, abs=10)
    assert r["primary"] == "water" and r["mode"] == "none"
    assert sum(1 for x in r["waters"] if x.get("marine")) == 1


def test_bay_parents_and_mouths(synthetic_db):
    r = q(synthetic_db, 5600, 0)
    w = r["waters"][0]
    assert w["display_name"] == "Zatoka Testowa" and w["kind"] == "bay" and w["kind_label"] == "zatoka"
    assert [p["display_name"] for p in w["parents"]] == ["Morze Bałtyckie"]
    assert [m["display_name"] for m in w["mouths"]] == ["Wielka"]
    assert w["mouths"][0]["distance_m"] == pytest.approx(800, abs=10)


def test_bay_division_part_label(synthetic_db):
    r = q(synthetic_db, 5200, 0)
    w = r["waters"][0]
    assert w["display_name"] == "Zatoka Testowa" and w["part_label"] == "część wewnętrzna"
    assert w["key"] == "Q99999901" and w["part_key"].startswith("wa")
    assert [p["display_name"] for p in w["parents"]] == ["Morze Bałtyckie"]


def test_beach_within_300m(synthetic_db):
    r = q(synthetic_db, 4900, 1500)
    w = r["waters"][0]
    assert w["display_name"] == "Morze Bałtyckie" and not w["inside"] and w["distance_m"] == pytest.approx(100, abs=5)
    assert w["shore_distance_m"] is None and r["primary"] == "water"
    r = q(synthetic_db, 4600, 1500)            # 400 m od wody – bez akwenu morskiego
    assert not any(x.get("marine") for x in r["waters"])
    r = q(synthetic_db, 4600, 1500, acc=250)   # słaby GPS: max(300 m, R = 500 m)
    assert any(x.get("marine") for x in r["waters"]) and r["primary"] is None


def test_course_mouth_water(synthetic_db):
    r = q(synthetic_db, 1010, 2500)
    c = r["candidates"][0]
    assert c["name"] == "Mała"
    assert c["mouth_water"]["display_name"] == "Zatoka Testowa" and c["mouth_water"]["course_name"] == "Wielka"
    assert c["mouth_water"]["parents"] == []   # nad zatoką tylko morze
    assert c["chain"][-1]["name"] == "Wielka" and c["sea"] == "baltic"


def test_marine_search_and_card(synthetic_db):
    s = synthetic_db.search_waters("bałtyk")
    assert s["items"][0]["name"] == "Morze Bałtyckie"
    assert synthetic_db.search_waters("zatoka jeziorna")["items"] == []   # zatoka jeziora nie jest morska
    card = synthetic_db.water("Q99999901")
    assert card["marine"] and "distance_m" not in card and [m["display_name"] for m in card["mouths"]] == ["Wielka"]
    inner = synthetic_db.water(s["items"][0]["key"])
    assert inner["kind"] == "sea"


def test_outside_beyond_territorial_sea(synthetic_db):
    assert q(synthetic_db, 7000, 0)["mode"] == "outside"


def test_marine_outflow_parent(tmp_path):
    """Zalew poza zatokami dostaje zatokę, do której odpływa; geometria ma pierwszeństwo, bez cykli."""
    from types import SimpleNamespace as NS

    from rzeki_geo.marine import _apply_outflow
    sea = NS(id=1, name="Morze Bałtyckie", parent_id=None)
    pom = NS(id=2, name="Zatoka Pomorska", parent_id=1)
    zal = NS(id=3, name="Zalew Szczeciński", parent_id=1)
    rozt = NS(id=4, name="Roztoka Odrzańska", parent_id=3)
    wis = NS(id=5, name="Zalew Wiślany", parent_id=2)       # geometria dała już rodzica – zostaje
    csvp = tmp_path / "o.csv"
    csvp.write_text("# x\nname,parent,note\nZalew Szczeciński,Zatoka Pomorska,\"a, b\"\n"
                    "Zalew Wiślany,Zatoka Gdańska,\nZatoka Pomorska,Roztoka Odrzańska,\n", encoding="utf-8")
    res = NS(review={})
    _apply_outflow([pom, zal, rozt, wis], sea, csvp, res)
    assert zal.parent_id == 2 and wis.parent_id == 2 and pom.parent_id == 1   # Pomorska → Roztoka byłoby cyklem
    assert ("Zalew Wiślany", "Zatoka Gdańska") in res.review["marine_outflow_missing"]
    assert ("Zatoka Pomorska", "Roztoka Odrzańska") in res.review["marine_outflow_missing"]


def test_search_attribution_covers_shown_courses(synthetic_db, tmp_path):
    """#29: wynik wyszukiwania wód i punktów pokazuje ciek z nazwą z BDOT10k → podpis GUGiK."""
    def db_with_bdot(*names):
        path = tmp_path / f"{'-'.join(names) or 'osm'}.db"
        src, dst = sqlite3.connect(synthetic_db.path), sqlite3.connect(path)
        src.backup(dst)
        src.close()
        for n in names:
            assert dst.execute("UPDATE course SET name_source='bdot' WHERE name=?", (n,)).rowcount == 1
        dst.execute("UPDATE course SET name=NULL WHERE name='Odpływ' AND name_source<>'bdot'")
        dst.commit()
        dst.close()
        db = GeoDB(str(path))
        db.attribution_bdot = "Źródło: BDOT10k, PRNG – GUGiK"
        return ["GUGiK" in s["attribution"] for s in (db.search_waters("zalew test"), db.search_points("wodospad"))]

    assert db_with_bdot() == [False, False]
    assert db_with_bdot("Odpływ") == [True, False]        # odpływ wody
    assert db_with_bdot("Wielka") == [True, True]         # bezimienny odpływ do Wielkiej; ciek wodospadu

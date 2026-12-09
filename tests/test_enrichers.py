"""Wbudowane rozszerzenia (bdot, wikidata, wikipedia, imgw) na syntetycznym świecie, bez sieci."""
import datetime as dt
import json

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import shapely

import synthetic
from rzeki_geo import build, pipeline
from rzeki_geo.courses import Course, apply_hints, MouthHint
from rzeki_geo.enrichers import bdot, wikipedia
from rzeki_geo.lookup import GeoDB

SILENT = dict(log=lambda *a: None)


def _xy(points):
    fwd, _ = pipeline.transformers()
    ll = np.array([synthetic.ll(*p) for p in points])
    x, y = fwd.transform(ll[:, 0], ll[:, 1])
    return np.column_stack([x, y])


def _world():
    w = synthetic.world()
    # odosobniony nazwany potok bez ujścia (wypływa „za granicę”)
    w["ways"].append(synthetic._way(11, [70, 71], [(-5000, 4000), (-5000, 5500)], waterway="stream",
                                    name="Graniczna"))
    # bezimienny strumień do nazwania z BDOT i rów równoległy do Wielkiej (15 m)
    w["ways"].append(synthetic._way(12, [80, 2], [(1000, -2000), (1000, 0)], waterway="stream"))
    w["ways"].append(synthetic._way(13, [90, 91], [(100, 15), (1900, 15)], waterway="ditch"))
    return w


def _write_bdot(path):
    rows = [("Wielka", "100", [(0, 0), (2000, 0)]),        # pokrywa się z nazwaną Wielką (i rowem obok)
            ("Potok Leśny", "200", [(1003, -2000), (1003, -5)])]
    geoms = [shapely.to_wkb(shapely.linestrings(_xy(pts))) for _, _, pts in rows]
    pq.write_table(pa.table({"NAZWA": [r[0] for r in rows], "IDENTYFIKATORMPHP": [r[1] for r in rows],
                             "GEOM": geoms}), path)


def _write_wikidata(work):
    def item(label, coords, mouths=(), plwiki=None, classes=("Q4022",), countries=("Q36",), image=None):
        return {"label": label, "aliases": [], "coords": [[lat, lon] for lon, lat in coords], "mouths": list(mouths),
                "preferred_mouths": [], "plwiki": plwiki, "image": image, "classes": list(classes),
                "outflows": [], "countries": list(countries)}
    items = {
        "Q20": item("Wielka", [synthetic.ll(4800, 0)], ["Q545"], plwiki="Wielka (rzeka)", image="Wielka.jpg"),
        "Q10": item("Rudawka", [synthetic.ll(3000, 1500)], ["Q20"], plwiki="Rudawka (dopływ Wielkiej)"),
        "Q12": item("Rudawka", [synthetic.ll(3100, 2500)], ["Q99"]),   # homonim w pobliżu, inne ujście
        "Q11": item("Rudawka", [synthetic.ll(-3000, -2000)], []),
        "Q40": item("Graniczna", [synthetic.ll(-5000, 5000)], ["Q41"]),
        "Q41": item("Pisa", [], ["Q545"], countries=("Q159",)),
        "Q99": item("Jezioro Testowe", [], [], classes=("Q23397",)),
    }
    data = {"fetched_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "classes": ["Q4022", "Q355304"], "poland": ["Q20", "Q10", "Q12", "Q11", "Q40"], "items": items}
    (work / "wikidata").mkdir(parents=True)
    (work / "wikidata" / "wikidata.json").write_text(json.dumps(data), encoding="utf-8")
    now = dt.datetime.now().timestamp()
    (work / "wikipedia").mkdir()
    (work / "wikipedia" / "summaries.json").write_text(json.dumps({
        "Wielka (rzeka)": {"fetched_at": now, "text": "Wielka – rzeka testowa.", "title": "Wielka (rzeka)",
                           "revision": 42}}), encoding="utf-8")
    info = {"url": "https://upload.wikimedia.org/a.jpg", "thumburl": "https://upload.wikimedia.org/a-960.jpg?x=1",
            "descriptionurl": "https://commons.wikimedia.org/wiki/File:Wielka.jpg", "thumbwidth": 960,
            "thumbheight": 640, "extmetadata": {"License": {"value": "cc-by-sa-4.0"},
                                                "LicenseShortName": {"value": "CC BY-SA 4.0"},
                                                "Artist": {"value": "<a href='x'>Autor Testowy</a>"}}}
    (work / "wikipedia" / "images.json").write_text(json.dumps({"Wielka.jpg": {"fetched_at": now, "info": info}}),
                                                    encoding="utf-8")


def _write_stations(work):
    lon, lat = synthetic.ll(2000, 100)
    lon2, lat2 = synthetic.ll(1100, 2500)
    (work / "imgw_stations.csv").write_text(
        "station_id,name,river,lat,lon,wikidata_qid\n"
        f"150000001,Testowo,Wielka,{lat},{lon},Q20\n"
        f"150000002,Małe,Mała,{lat2},{lon2},\n"
        f"150000003,Daleko,Mała,{lat2 + 0.05},{lon2},\n", encoding="utf-8")


def test_builtin_enrichers_offline(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    _write_bdot(work / "OT_SWRS_L.parquet")
    _write_wikidata(work)
    _write_stations(work)
    mods = [f"rzeki_geo.enrichers.{m}" for m in ("bdot", "wikidata", "wikipedia", "imgw")]
    st = pipeline.run_data(_world(), tmp_path, mods, options={"work": work, "offline": True}, **SILENT)
    db = GeoDB(str(build.build(st, tmp_path / "out", "20260101", **SILENT)))

    # BDOT: bezimienny strumień dostaje nazwę, rów obok Wielkiej – nie (próbki trafiają do Wielkiej)
    lon, lat = synthetic.ll(1000, -1000)
    c = db.nearby(lat, lon, 10)["candidates"][0]
    assert c["name"] == "Potok Leśny" and c["name_source"] == "bdot" and c["mphp_id"] == "200"
    assert [x["name"] for x in c["chain"]] == ["Wielka"] and c["sea"] == "baltic"
    res = db.nearby(lat, lon, 10)
    assert "GUGiK" in res["attribution"]
    ditch = next(x for x in st.courses if x.ways == [int(np.flatnonzero(st.net.way_id == 13)[0])])
    assert ditch.name is None
    far = db.nearby(*reversed(synthetic.ll(-3000, -2500)), 10)
    assert "GUGiK" not in far["attribution"]

    # Wikidata: QID z nazwy i P625, homonim rozstrzygnięty przez P403, P403 → ciek zagraniczny
    wielka = db.course("Q20")
    assert wielka["name"] == "Wielka" and wielka["plwiki_title"] == "Wielka (rzeka)"
    assert wielka["summary"]["revision"] == 42 and wielka["summary"]["license"] == "CC BY-SA 4.0"
    assert wielka["image"]["author"] == "Autor Testowy" and wielka["image"]["url"].endswith("a-960.jpg")
    assert db.course("Q10")["name"] == "Rudawka"
    assert db.course("Q12") is None
    assert db.course("Q11")["name"] == "Rudawka"
    gr = db.course("Q40")
    assert [x["name"] for x in gr["chain"]] == ["Pisa"] and gr["sea"] == "baltic" and gr["mouth_source"] == "p403"

    # IMGW: przez QID i przez nazwę (≤ 300 m); stacja daleko – bez powiązania
    assert [s["station_id"] for s in wielka["stations"]] == ["150000001"]
    mala = next(x for x in st.courses if x.name == "Mała")
    assert [s["station_id"] for s in db.describe(mala.id)["stations"]] == ["150000002"]
    sources = json.loads(db.meta["sources"])
    assert {"osm", "bdot", "wikidata", "wikipedia", "commons"} <= set(sources)


def test_p403_hint_creating_cycle_is_skipped():
    a = Course(0, [], "A", "river", mouth_id=1, mouth_source="osm", length_m=10)
    b = Course(1, [], "B", "river", length_m=20, hints=[MouthHint(0, "p403", "fallback")])
    stats = apply_hints([a, b])
    assert b.mouth_id is None and stats == {"p403_cycle_skipped": 1}


def test_bdot_assign_ambiguous_names():
    way = shapely.linestrings([(0, 0), (100, 0)])
    bd = np.array([shapely.linestrings([(0, 2), (100, 2)]), shapely.linestrings([(0, -2), (100, -2)])])
    out = bdot.assign(np.array([way]), np.array([100.0]), np.array([True]), bd, ["A", "B"])
    assert out == {}
    out = bdot.assign(np.array([way]), np.array([100.0]), np.array([True]), bd[:1], ["A"])
    assert out == {0: "A"}


def test_image_credit_rejects_unattributable():
    base = {"url": "u", "descriptionurl": "d"}
    ok, _ = wikipedia.image_credit({**base, "extmetadata": {"License": {"value": "pd"}}})
    assert ok and ok["license"] == "domena publiczna"
    no, why = wikipedia.image_credit({**base, "extmetadata": {"License": {"value": "cc-by-4.0"}}})
    assert no is None and why == "brak autora"
    no, why = wikipedia.image_credit({**base, "extmetadata": {"License": {"value": "gfdl"},
                                                               "Artist": {"value": "X"}}})
    assert no is None and why.startswith("licencja")
    ok, _ = wikipedia.image_credit({**base, "extmetadata": {"License": {"value": "cc-by-sa-3.0"},
                                                            "Attribution": {"value": "I, Jan"}}})
    assert ok["author"] == "Jan"


def test_ksngfix_needs_second_source(tmp_path):
    """Literówka z OSM poprawiona tylko z potwierdzeniem BDOT10k albo Wikidata; sam wykaz KSNG nie wystarcza."""
    work = tmp_path / "work"
    work.mkdir()
    w = _world()
    for way in w["ways"]:
        if way["id"] in (3, 4):
            way["tags"]["name"] = "Miała"                       # KSNG + BDOT: Mała
        elif way["id"] == 7:
            way["tags"].update(name="Rudawko", wikidata="Q10")   # KSNG + Wikidata: Rudawka
        elif way["id"] == 9:
            way["tags"]["name"] = "Odpływ"                      # KSNG: Odpływy – bez potwierdzenia
    rows = [("Mała", "Wielka", 1000, 25), ("Rudawka", "Wielka", 3000, 0), ("Odpływy", "Wielka", 0, 0),
            ("Wielka", "Bałtyk", 4800, 0)]
    (tmp_path / "ksng").mkdir()
    with open(tmp_path / "ksng" / "wody_plynace.csv", "w", encoding="utf-8") as f:
        f.write("nazwa,nazwa_wykaz,koncowka,dopelniacz,rodzaj,recypient,lat,lon,uwagi\n")
        for n, rec, x, y in rows:
            lon, lat = synthetic.ll(x, y)
            f.write(f"{n},{n},,,rzeka,{rec},{lat},{lon},\n")
    rows_b = [("Wielka", "100", [(0, 0), (2000, 0)]), ("Mała", "300", [(1003, 3000), (1003, 30)])]
    pq.write_table(pa.table({"NAZWA": [r[0] for r in rows_b], "IDENTYFIKATORMPHP": [r[1] for r in rows_b],
                             "GEOM": [shapely.to_wkb(shapely.linestrings(_xy(p))) for _, _, p in rows_b]}),
                   work / "OT_SWRS_L.parquet")
    _write_wikidata(work)
    mods = [f"rzeki_geo.enrichers.{m}" for m in ("bdot", "wikidata", "ksngfix")]
    st = pipeline.run_data(w, tmp_path, mods, options={"work": work, "offline": True}, **SILENT)
    by = {c.name: c for c in st.courses if c.name}
    assert by["Mała"].name_source == "bdot" and "Miała" in by["Mała"].alt_names
    rud = next(c for c in st.courses if "Rudawko" in c.alt_names)    # druga Rudawka (way 8) bez zmian
    assert rud.name == "Rudawka" and rud.name_source == "wikidata"
    assert "Odpływ" in by and "Odpływy" not in by
    fixed = {(f["old"], f["new"], f["source"]) for f in st.ctx.stats["ksngfix"]["fixed"]}
    assert fixed == {("Miała", "Mała", "bdot"), ("Rudawko", "Rudawka", "wikidata")}

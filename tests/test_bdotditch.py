"""Rowy BDOT10k OT_SWRM_L jako drugie źródło geometrii (#7)."""
import numpy as np
import shapely
from shapely import STRtree

from rzeki_geo import bdotditch as B
from rzeki_geo.network import BDOT_SOURCE, Network
from rzeki_geo.topology import patch_gaps, topo_successors

L = shapely.linestrings


def test_missing_mask_skips_duplicates():
    osm = STRtree(np.array([L([(0, 0), (1000, 0)])], dtype=object))
    g = np.array([L([(0, 5), (1000, 5)]),          # dubel 5 m obok
                  L([(0, 100), (1000, 100)]),      # brak w OSM
                  L([(800, 10), (1600, 10)])],     # 25 % przy OSM – brak
                 dtype=object)
    assert B.missing_mask(g, osm).tolist() == [False, True, True]


def test_orient_towards_osm_contact_and_upstream():
    osm = STRtree(np.array([L([(0, -500), (0, 500)])], dtype=object))
    g = np.array([L([(200, 0), (5, 0)]),            # 0: rysowany ku OSM – bez zmian
                  L([(3, 50), (200, 50)]),          # 1: rysowany od OSM – odwrócić
                  L([(100, 1), (100, 200)]),        # 2: początkiem dotyka rowu 0 – odwrócić
                  L([(150, 400), (100, 201)]),      # 3: końcem dotyka rowu 2 – bez zmian
                  L([(5000, 0), (5100, 0)])],       # 4: wyspa – kierunek rysunku
                 dtype=object)
    rev, st = B.orient(g, osm)
    assert rev.tolist() == [False, True, True, False, False]
    assert st["roots"] == 2 and st["bfs"] == 2 and st["island_km"] == 0.1


def W(wid, nodes, pts, **tags):
    return {"id": wid, "nodes": nodes, "xy": pts, "tags": tags}


def test_network_flags_and_gap_limit():
    for gap, linked in ((5, True), (15, False)):
        net = Network.build([
            W(1, [1, 2], [(0, -100), (0, 100)], waterway="ditch"),
            W(-1, [-1, -2], [(200, 0), (gap, 0)], waterway="ditch", source=BDOT_SOURCE, name="Rów A"),
        ])
        assert net.bdot.tolist() == [False, True] and net.name_src[1] == "bdot"
        links = topo_successors(net)
        st = patch_gaps(net, links, log=lambda *a: None)
        assert bool(links.succ[1] == 0) == linked
        assert st["gap_bdot"] == (1 if linked else 0)


def test_prepare_ways(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq
    from rzeki_geo.pipeline import transformers
    fwd, inv = transformers()
    x0, y0 = 600000.0, 500000.0
    lines = [L([(x0 + 200, y0), (x0 + 5, y0)]), L([(x0 + 3, y0 + 300), (x0 + 200, y0 + 300)]),
             L([(x0 + 2, y0 - 400), (x0 + 2, y0 - 300)])]     # trzeci – dubel linii OSM
    p = tmp_path / "OT_SWRM_L.parquet"
    pq.write_table(pa.table({"GEOM": pa.array([shapely.to_wkb(g) for g in lines], pa.binary()),
                             "NAZWA": ["Rów Tobolicki", None, None], "IDENTYFIKATORPRNG": ["123", None, None],
                             "PODZIEMNY": [False, True, False]}), p)
    lon, lat = inv.transform([x0, x0], [y0 - 500, y0 + 500])
    net = Network.build([{"id": 7, "nodes": [1, 2], "lonlat": list(zip(lon, lat)), "tags": {"waterway": "ditch"}}],
                        fwd.transform)
    ways, st = B.prepare(p, net, inv, log=lambda *a: None)
    assert st["added"] == 2 and st["roots"] == 2 and st["reversed"] == 1
    assert [w["id"] for w in ways] == [-1, -2]
    assert ways[0]["tags"] == {"waterway": "ditch", "source": BDOT_SOURCE, "name": "Rów Tobolicki", "bdot:prng": "123"}
    assert ways[1]["tags"]["tunnel"] == "culvert"
    assert all(n < 0 for w in ways for n in w["nodes"])
    assert len({n for w in ways for n in w["nodes"]}) == sum(len(w["nodes"]) for w in ways)
    # kierunek: drugi rów odwrócony – kończy się przy linii OSM (x0)
    x, _ = fwd.transform(*ways[1]["lonlat"][-1])
    assert abs(x - x0) < 5


def test_attribution_for_bdot_geometry():
    from rzeki_geo.lookup import GeoDB
    db = GeoDB.__new__(GeoDB)
    db.attribution, db.attribution_bdot = "© OSM", "Źródło: BDOT10k, PRNG – GUGiK"
    rows = {1: {"name_source": None, "geom_source": None}, 2: {"name_source": None, "geom_source": "osm+bdot"},
            3: {"name_source": "wikidata", "geom_source": None, "gugik": True},    # dawna nazwa z BDOT10k albo NMT (#17)
            4: {"name_source": "wikidata", "geom_source": None, "gugik": False}}
    db._course_row = rows.get
    assert db.attribution_for([1]) == "© OSM"
    assert db.attribution_for([1, 2]) == "© OSM Źródło: BDOT10k, PRNG – GUGiK."
    assert db.attribution_for([3]) == "© OSM Źródło: BDOT10k, PRNG – GUGiK."
    assert db.attribution_for([1, 4]) == "© OSM"
    rows[5] = {"name_source": None, "geom_source": None, "mphp_id": "13698"}    # atrybut z BDOT10k
    assert db.attribution_for([5]) == "© OSM Źródło: BDOT10k, PRNG – GUGiK."


def test_gugik_attribution_names_nmt():
    from rzeki_geo.build import gugik_attribution
    bdot, nmt = {"attribution": "Źródło: BDOT10k, PRNG – GUGiK"}, {"attribution": "Źródło: NMT – GUGiK"}
    assert gugik_attribution({"osm": {}}) == ""
    assert gugik_attribution({"bdot_ditches": bdot}) == "Źródło: BDOT10k, PRNG – GUGiK"
    assert gugik_attribution({"bdot": bdot, "nmt": nmt}) == "Źródło: BDOT10k, PRNG, NMT – GUGiK"
    assert gugik_attribution({"nmt": nmt}) == "Źródło: NMT – GUGiK"


def test_lookup_reads_database_without_gugik_column(tmp_path):
    import sqlite3

    import synthetic
    from rzeki_geo import build, pipeline
    from rzeki_geo.lookup import GeoDB
    st = pipeline.run_data(synthetic.world(), tmp_path, [], log=lambda *a: None)
    path = build.build(st, tmp_path / "out", "20260101", log=lambda *a: None)
    con = sqlite3.connect(path)
    con.execute("ALTER TABLE course DROP COLUMN gugik")
    con.commit()
    con.close()
    row = GeoDB(str(path))._course_row(1)
    assert row["name"] and row["gugik"] is False


def test_keys_ignore_bdot_way_ids():
    """Ciek z odcinków OSM i rowów BDOT ma klucz z najmniejszego id OSM; sam BDOT – z PRNG, z LOKALNYID albo bez klucza."""
    from rzeki_geo.courses import Course, assign_keys
    net = Network.build([
        W(7, [1, 2], [(0, 0), (0, 100)], waterway="stream", name="Struga"),
        W(-3, [2, 3], [(0, 100), (0, 200)], waterway="ditch", source=BDOT_SOURCE, name="Struga"),
        W(-4, [4, 5], [(500, 0), (500, 100)], waterway="ditch", source=BDOT_SOURCE, name="Rów P",
          **{"bdot:prng": "123"}),
        W(-5, [6, 7], [(900, 0), (900, 100)], waterway="ditch", source=BDOT_SOURCE, name="Rów X",
          **{"bdot:id": "272D6AB2-0CEA-9B0E-E053-CC2BA8C0B5EA"}),
        W(-6, [7, 8], [(900, 100), (900, 200)], waterway="ditch", source=BDOT_SOURCE, name="Rów X",
          **{"bdot:id": "272D6AB2-0CE9-9B0E-E053-CC2BA8C0B5EA"}),
        W(-7, [9, 10], [(1300, 0), (1300, 100)], waterway="ditch", source=BDOT_SOURCE, name="Rów Y"),
    ])
    cs = [Course(0, [0, 1], "Struga", "stream", length_m=200), Course(1, [2], "Rów P", "ditch", length_m=100),
          Course(2, [3, 4], "Rów X", "ditch", length_m=90), Course(3, [5], "Rów Y", "ditch", length_m=80)]
    assign_keys(cs, net)
    assert [c.key for c in cs] == ["w7", "p123", "b272d6ab20ce99b0ee053cc2ba8c0b5ea", None]

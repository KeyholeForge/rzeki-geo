"""Topologia i cieki na małych grafach syntetycznych (współrzędne w metrach)."""
import numpy as np
import shapely

from rzeki_geo import courses as C
from rzeki_geo.network import Network
from rzeki_geo.topology import (LINK_COAST, LINK_GAP_LINE, LINK_GAP_POLY, LINK_LAKE, SEA_BALTIC, patch_gaps,
                                topo_successors)


def W(wid, nodes, pts, **tags):
    return {"id": wid, "nodes": nodes, "xy": pts, "tags": tags}


def net_of(*ways):
    return Network.build(list(ways))


def idx(net, wid):
    return int(np.flatnonzero(net.way_id == wid)[0])


def quiet(*a):
    pass


def test_successor_prefers_same_name_then_named_then_class():
    net = net_of(
        W(1, [1, 2], [(0, 0), (100, 0)], waterway="stream", name="A"),
        W(2, [2, 3], [(100, 0), (200, 0)], waterway="river"),               # wyższa klasa, bez nazwy
        W(3, [2, 4], [(100, 0), (100, 100)], waterway="ditch", name="B"),   # nazwany rów
        W(4, [2, 5], [(100, 0), (200, -50)], waterway="stream", name="A"),  # ta sama nazwa
    )
    links = topo_successors(net)
    assert links.succ[idx(net, 1)] == idx(net, 4)
    net2 = net_of(*[w for w in [
        W(1, [1, 2], [(0, 0), (100, 0)], waterway="stream", name="A"),
        W(2, [2, 3], [(100, 0), (200, 0)], waterway="river"),
        W(3, [2, 4], [(100, 0), (100, 100)], waterway="ditch", name="B")]])
    assert topo_successors(net2).succ[idx(net2, 1)] == idx(net2, 3)  # nazwany przed wyższą klasą


def test_successor_joins_middle_of_main_river_but_not_its_end():
    net = net_of(
        W(1, [1, 2, 3], [(0, 0), (500, 0), (1000, 0)], waterway="river", name="R"),
        W(2, [9, 2], [(500, 300), (500, 0)], waterway="stream"),
        W(3, [8, 3], [(1000, 300), (1000, 0)], waterway="stream"),  # kończy się na końcu rzeki → brak
    )
    links = topo_successors(net)
    assert links.succ[idx(net, 2)] == idx(net, 1)
    assert links.succ[idx(net, 3)] == -1


def test_gap_a_line_and_polygon_and_lower_class_rejected():
    net = net_of(
        W(1, [1, 2], [(0, 0), (1000, 0)], waterway="river", name="R"),
        W(2, [3, 4], [(200, 300), (200, 25)], waterway="stream", name="S"),     # 25 m od rzeki → łata
        W(3, [5, 6], [(400, 300), (400, 45)], waterway="stream", name="T"),     # 45 m, ale 15 m od poligonu
        W(4, [7, 8], [(600, 300), (600, 60)], waterway="stream"),               # 60 m – za daleko
        W(5, [9, 10], [(800, -300), (800, -20)], waterway="river", name="Q"),   # rzeka → rów? nie
        W(6, [11, 12], [(700, -10), (900, -10)], waterway="ditch"),
    )
    pieces = np.array([shapely.box(300, -30, 500, 30)], dtype=object)
    links = topo_successors(net)
    patch_gaps(net, links, river_pieces=pieces, piece_main=np.array([idx(net, 1)]), log=quiet)
    assert links.succ[idx(net, 2)] == idx(net, 1) and links.src[idx(net, 2)] == LINK_GAP_LINE
    assert links.succ[idx(net, 3)] == idx(net, 1) and links.src[idx(net, 3)] == LINK_GAP_POLY
    assert links.succ[idx(net, 4)] == -1
    # rzeka Q kończy się 10 m od rowu (niższa klasa), ale 20 m od rzeki R (wyższa/równa) → R
    assert links.succ[idx(net, 5)] == idx(net, 1)


def test_gap_patch_never_creates_cycle():
    # dwa odcinki o tej samej nazwie, końce blisko siebie: drugi łata się do pierwszego, pierwszy do drugiego
    # utworzyłby cykl → odrzucony
    net = net_of(
        W(1, [1, 2], [(0, 0), (100, 0)], waterway="stream", name="A"),
        W(2, [3, 4], [(110, 0), (110, 200)], waterway="stream", name="A"),
        W(3, [4, 5], [(110, 200), (5, 10)], waterway="stream", name="A"),
    )
    links = topo_successors(net)
    stats = patch_gaps(net, links, log=quiet)
    from rzeki_geo.topology import find_cycles
    assert not find_cycles(links.succ)
    assert stats["rejected_cycle"] >= 1


def test_coast_and_lake_outflow():
    lake = shapely.Point(0, 0).buffer(200)
    net = net_of(
        W(1, [1, 2], [(-2000, 0), (0, 0)], waterway="stream", name="Do jeziora"),
        W(2, [3, 4], [(0, 230), (0, 2000)], waterway="stream", name="Odpływ"),  # 30 m od brzegu (za tamą)
        W(3, [5, 6], [(300, 2000), (300, 4000)], waterway="stream"),            # zaczyna się daleko → nie
        W(4, [7, 8], [(0, 2000), (0, 4800)], waterway="river", name="R"),
    )
    coast = np.array([shapely.LineString([(-5000, 5000), (5000, 5000)])], dtype=object)
    links = topo_successors(net)
    patch_gaps(net, links, lakes=np.array([lake], dtype=object), coast=coast, log=quiet)
    assert links.succ[idx(net, 1)] == idx(net, 2) and links.src[idx(net, 1)] == LINK_LAKE
    assert links.sea[idx(net, 4)] == SEA_BALTIC and links.src[idx(net, 4)] == LINK_COAST


def _courses(net, relations=()):
    links = topo_successors(net)
    patch_gaps(net, links, log=quiet)
    cs, course_of = C.build_courses(net, links, list(relations), log=quiet)
    C.compute_mouths(net, links, cs, course_of)
    return links, cs, course_of


def test_homonyms_split_and_unnamed_tree():
    net = net_of(
        W(1, [1, 2], [(0, 0), (5000, 0)], waterway="river", name="R"),
        W(2, [10, 11], [(1000, 1000), (1000, 500)], waterway="stream", name="Rudawka"),
        W(3, [11, 12], [(1000, 500), (1000, 25)], waterway="stream", name="Rudawka"),
        W(4, [20, 21], [(4000, -1000), (4000, -25)], waterway="stream", name="Rudawka"),  # homonim
        W(5, [30, 31], [(0, 800), (500, 800)], waterway="ditch"),
        W(6, [31, 10], [(500, 800), (1000, 1000)], waterway="ditch"),
        W(7, [32, 31], [(500, 1200), (500, 800)], waterway="ditch"),
    )
    links, cs, course_of = _courses(net)
    rud = {course_of[idx(net, 2)], course_of[idx(net, 3)]}
    assert len(rud) == 1 and course_of[idx(net, 4)] not in rud
    ditch = {course_of[idx(net, w)] for w in (5, 6, 7)}
    assert len(ditch) == 1
    d = cs[ditch.pop()]
    assert d.name is None and cs[d.mouth_id].name == "Rudawka"
    chain, sea = C.chain(cs, d.id)
    assert [cs[c].name for c in chain] == [None, "Rudawka", "R"] and sea is None  # R bez ujścia


def test_relation_and_foreign_wikidata_member_excluded():
    net = net_of(
        W(1, [1, 2], [(0, 0), (1000, 0)], waterway="stream", name="Potok"),
        W(2, [2, 3], [(1000, 0), (2000, 0)], waterway="stream", name="Kanał", wikidata="Q2"),
        W(3, [3, 4], [(2000, 0), (3000, 0)], waterway="river", name="Rzeka"),
    )
    rel = {"id": 77, "tags": {"type": "waterway", "name": "Potok", "wikidata": "Q1"},
           "members": [("w", 1, ""), ("w", 2, "")]}
    links, cs, course_of = _courses(net, [rel])
    potok = cs[course_of[idx(net, 1)]]
    assert potok.rel_id == 77 and course_of[idx(net, 2)] != potok.id
    chain, _ = C.chain(cs, potok.id)
    assert [cs[c].name for c in chain] == ["Potok", "Kanał", "Rzeka"]


def test_detour_through_lock_is_internal():
    # Kanał → Śluza (inna nazwa) → Kanał → Rzeka: ujściem kanału jest rzeka, nie śluza
    net = net_of(
        W(1, [1, 2], [(0, 0), (1000, 0)], waterway="canal", name="Kanał"),
        W(2, [2, 3], [(1000, 0), (1100, 0)], waterway="canal", name="Śluza"),
        W(3, [3, 4], [(1100, 0), (2000, 0)], waterway="canal", name="Kanał"),
        W(4, [4, 5], [(2000, 0), (3000, 0)], waterway="river", name="Rzeka"),
    )
    links, cs, course_of = _courses(net)
    kanal = cs[course_of[idx(net, 1)]]
    assert course_of[idx(net, 3)] == kanal.id
    assert cs[kanal.mouth_id].name == "Rzeka"
    assert C.break_course_cycles(cs) == 0


def test_unnamed_culvert_inside_named_course_is_part_of_it():
    # #18: Kanał → przepust bez nazwy → Kanał → Rzeka; rów wpada do przepustu, śluza z nazwą zostaje osobno
    net = net_of(
        W(1, [1, 2], [(0, 0), (1000, 0)], waterway="drain", name="Kanał"),
        W(2, [2, 3], [(1000, 0), (1030, 0)], waterway="ditch", tunnel="culvert"),
        W(3, [3, 4], [(1030, 0), (2000, 0)], waterway="drain", name="Kanał"),
        W(4, [4, 5], [(2000, 0), (2100, 0)], waterway="drain", name="Śluza"),
        W(5, [5, 6], [(2100, 0), (3000, 0)], waterway="drain", name="Kanał"),
        W(6, [6, 7], [(3000, 0), (4000, 0)], waterway="river", name="Rzeka"),
        W(7, [20, 3], [(1030, 500), (1030, 0)], waterway="ditch"),
        W(8, [21, 20], [(1030, 900), (1030, 500)], waterway="ditch"),
    )
    links, cs, course_of = _courses(net)
    kanal = cs[course_of[idx(net, 1)]]
    assert {course_of[idx(net, w)] for w in (2, 3, 5)} == {kanal.id}
    assert kanal.kind == "drain" and kanal.gap_ways == {idx(net, 2)}
    assert course_of[idx(net, 4)] != kanal.id          # śluza z własną nazwą – osobny ciek
    row = cs[course_of[idx(net, 7)]]
    assert row.id != kanal.id and course_of[idx(net, 8)] == row.id and row.name is None
    assert row.mouth_id == kanal.id and cs[kanal.mouth_id].name == "Rzeka"
    C.assign_keys(cs, net)
    assert kanal.key == "w1"


def test_culvert_with_smaller_osm_id_does_not_change_key():
    net = net_of(
        W(50, [1, 2], [(0, 0), (1000, 0)], waterway="stream", name="Potok"),
        W(10, [2, 3], [(1000, 0), (1300, 0)], waterway="stream", tunnel="culvert", wikidata="Q99",
          loc_name="Rura"),
        W(60, [3, 4], [(1300, 0), (2000, 0)], waterway="stream", name="Potok"),
    )
    links, cs, course_of = _courses(net)
    potok = cs[course_of[idx(net, 50)]]
    assert course_of[idx(net, 10)] == potok.id
    # tagi przepustu nie zmieniają tożsamości cieku
    assert not potok.osm_wikidata and "Rura" not in potok.alt_names
    C.assign_keys(cs, net)
    assert potok.key == "w50"


def test_hints_overrides_polder_and_cycles():
    net = net_of(
        W(1, [1, 2], [(0, 0), (1000, 0)], waterway="ditch"),
        W(2, [2, 3], [(1000, 0), (2000, 0)], waterway="river", name="R"),
        W(3, [10, 11], [(0, 500), (1000, 500)], waterway="river", name="Bez ujścia"),
    )
    links, cs, course_of = _courses(net)
    r = cs[course_of[idx(net, 2)]]
    b = cs[course_of[idx(net, 3)]]
    r.hints.append(C.MouthHint(-2, "manual", "override"))
    b.qid = None
    b.hints.append(C.MouthHint("Q5", "p403", "fallback"))
    r.qid = "Q5"
    C.apply_hints(cs)
    assert r.mouth_id == -2 and r.mouth_source == "manual"
    assert b.mouth_id == r.id and b.mouth_source == "p403"
    # reguła Żuław: rów bez nazwy w strefie → nieustalony
    net.lonlat = [np.array([(19.0, 54.2), (19.01, 54.2)])] * len(net)
    ditch = cs[course_of[idx(net, 1)]]
    zone = shapely.box(18.9, 54.1, 19.2, 54.3)
    assert C.apply_polder_rule(net, cs, [zone], log=quiet) == 1
    assert ditch.mouth_id is None
    # cykl ujść
    b.mouth_id, r.mouth_id = r.id, b.id
    r.mouth_source = "gap"
    assert C.break_course_cycles(cs) == 1
    assert r.mouth_id is None


def test_reversed_rule_mouth_from_source_touching_sea_bound_river():
    """Kanał Bródnowski Dolny: dolny odcinek narysowany od rzeki w głąb lądu – ciek „zaczyna się” na rzece."""
    net = net_of(
        W(1, [1, 2, 3], [(0, 0), (1000, 0), (2000, 0)], waterway="river", name="R"),
        # K: górny bieg (10→11) i dolny pod prąd (2→11) – oba spływają do węzła 11, który nigdzie nie uchodzi
        W(2, [10, 11], [(1000, 2000), (1000, 1000)], waterway="canal", name="K"),
        W(3, [2, 11], [(1000, 0), (1000, 1000)], waterway="canal", name="K"),
        # L: kanał między dwiema rzekami (R i Q) – niejednoznaczny, zostaje nieustalony
        W(4, [20, 21], [(3000, 0), (3000, 1000)], waterway="river", name="Q"),
        W(5, [3, 30], [(2000, 0), (2500, 500)], waterway="canal", name="L"),
        W(6, [31, 30], [(3000, 500), (2500, 500)], waterway="canal", name="L"),
        # M: zaczyna się 15 m od rzeki (bez wspólnego węzła) – też łapany
        W(7, [40, 41], [(500, 15), (500, 800)], waterway="stream", name="M"),
        # rów bez nazwy uchodzący do R w węźle 2, w którym zaczyna się K – nie robi z K przypadku niejednoznacznego
        W(8, [50, 2], [(1000, -800), (1000, 0)], waterway="ditch"),
    )
    net.lonlat = [np.asarray(a, float) / 1e5 for a in net.xy]
    links, cs, course_of = _courses(net)
    r = cs[course_of[idx(net, 1)]]
    q = cs[course_of[idx(net, 4)]]
    r.mouth_id = q.mouth_id = SEA_BALTIC
    lines = np.array([shapely.linestrings(a) for a in net.xy], dtype=object)
    found = C.apply_reversed_rule(net, cs, course_of, lines, log=quiet)
    k, ll, m = (cs[course_of[idx(net, w)]] for w in (2, 5, 7))
    assert k.mouth_id == r.id and k.mouth_source == "reversed"
    assert ll.mouth_id is None
    assert m.mouth_id == r.id
    assert {f["name"] for f in found} == {"K", "M"} and all(f["target_name"] == "R" for f in found)
    # cel bez ujścia do morza – bez zmian (K znów nieustalony, R i Q odcięte od morza)
    r.mouth_id = q.mouth_id = None
    k.mouth_id, k.mouth_source = None, None
    assert C.apply_reversed_rule(net, cs, course_of, lines, log=quiet) == []


def test_alt_exit_when_main_exit_is_dead_end():
    """Sowina, Bzianka: górny bieg narysowany pod prąd kończy się „w polu” i ma większą długość niż dolny
    odcinek, który uchodzi do rzeki – ujściem jest wyjście, które dokądś prowadzi (tylko jako ostatnia reguła)."""
    net = net_of(
        W(1, [1, 2, 3], [(0, 0), (1000, 0), (2000, 0)], waterway="river", name="R"),
        # S: górny odcinek 10→11 długi i pod prąd (koniec 10 ślepy), dolny 11→2 krótki do R
        W(2, [11, 10], [(1000, 1000), (1000, 4000)], waterway="stream", name="S"),
        W(3, [11, 2], [(1000, 1000), (1000, 0)], waterway="stream", name="S"),
    )
    net.lonlat = [np.asarray(a, float) / 1e5 for a in net.xy]
    links, cs, course_of = _courses(net)
    r, s = cs[course_of[idx(net, 1)]], cs[course_of[idx(net, 2)]]
    assert s.mouth_id is None and s.alt_exit == idx(net, 3)
    # P403 ma pierwszeństwo: reguła nie rusza cieku z ujściem
    s.mouth_id, s.mouth_source = SEA_BALTIC, "p403"
    assert C.apply_alt_exit_rule(net, links, cs, course_of, log=quiet) == 0
    s.mouth_id, s.mouth_source = None, None
    # strefa Żuław nie dotyczy nazwanego strumienia
    zone = shapely.box(0, 0, 1, 1)
    assert C.apply_alt_exit_rule(net, links, cs, course_of, [zone], log=quiet) == 1
    assert s.mouth_id == r.id and s.mouth_source == "osm" and s.exit_way == idx(net, 3)
    # cykl: R uchodzi do S – zapasowe wyjście pominięte
    s.mouth_id = s.mouth_source = None
    r.mouth_id = s.id
    assert C.apply_alt_exit_rule(net, links, cs, course_of, log=quiet) == 0


def test_name_overrides(tmp_path):
    """Literówka w OSM poprawiona plikiem: odcinki łączą się w jeden ciek (Nareśl + Nereśl → Nereśl)."""
    from rzeki_geo.pipeline import apply_name_overrides
    net = net_of(
        W(10, [1, 2], [(0, 0), (100, 0)], waterway="river", name="Nareśl"),
        W(11, [2, 3], [(100, 0), (200, 0)], waterway="river", name="Nereśl"),
    )
    f = tmp_path / "name_overrides.csv"
    f.write_text("# komentarz\nosm,name,note\nway:10,Nereśl,literówka\nway:999,X,brak w wyciągu\n", encoding="utf-8")
    assert apply_name_overrides(net, f, quiet) == 1
    assert net.name[idx(net, 10)] == "Nereśl" and net.name_src[idx(net, 10)] == "osm"
    assert net.key[idx(net, 10)] == net.key[idx(net, 11)]
    assert apply_name_overrides(net, tmp_path / "brak.csv", quiet) == 0


def test_unnamed_tree_crosses_kind_change_along_main_stem():
    """#20: przepust `ditch` w rowie `drain` i rów, który niżej oznaczono jako `stream`, nie tną cieku;
    krótszy dopływ innego rodzaju zostaje osobno."""
    net = net_of(
        W(1, [1, 2], [(0, 0), (1000, 0)], waterway="drain"),
        W(2, [2, 3], [(1000, 0), (1010, 0)], waterway="ditch", tunnel="culvert"),
        W(3, [3, 4], [(1010, 0), (2000, 0)], waterway="drain"),
        W(4, [4, 5], [(2000, 0), (3000, 0)], waterway="ditch"),
        # dopływ `stream` do węzła 5 dłuższy niż cały rów – główną linią jest on, rów zostaje dopływem
        W(5, [10, 5], [(3000, 4000), (3000, 0)], waterway="stream"),
        W(6, [5, 6], [(3000, 0), (4000, 0)], waterway="stream"),
        # krótki potok do węzła 4 – dopływ innego rodzaju, osobny ciek
        W(7, [20, 4], [(2000, 100), (2000, 0)], waterway="stream"),
        W(8, [6, 7], [(4000, 0), (5000, 0)], waterway="river", name="Rzeka"),
    )
    links, cs, course_of = _courses(net)
    rows = course_of[idx(net, 1)]
    assert all(course_of[idx(net, w)] == rows for w in (2, 3, 4))
    assert course_of[idx(net, 7)] != rows
    s = course_of[idx(net, 5)]
    assert course_of[idx(net, 6)] == s and s != rows
    assert cs[rows].mouth_id == s


def test_reversed_rule_unnamed_only_with_shared_start_node():
    """#20 (Tobolice): bezimienny potok narysowany pod prąd – zaczyna się w węźle, z którego wychodzi
    potok płynący do rzeki, i kończy się ślepo w polu."""
    net = net_of(
        W(1, [1, 2, 3], [(0, 0), (1000, 0), (2000, 0)], waterway="river", name="R"),
        W(2, [10, 2], [(1000, 1000), (1000, 0)], waterway="stream"),            # potok do R
        W(3, [10, 11], [(1000, 1000), (2000, 2000)], waterway="stream"),        # pod prąd, ślepy koniec 11
        # rów zaczynający się 15 m od potoku (bez wspólnego węzła) – bez zmian, zostaje nieustalony
        W(4, [20, 21], [(1015, 1500), (1500, 2500)], waterway="ditch"),
    )
    net.lonlat = [np.asarray(a, float) / 1e5 for a in net.xy]
    links, cs, course_of = _courses(net)
    r = cs[course_of[idx(net, 1)]]
    r.mouth_id = SEA_BALTIC
    lines = np.array([shapely.linestrings(a) for a in net.xy], dtype=object)
    found = C.apply_reversed_rule(net, cs, course_of, lines, log=quiet)
    s, rev, d = (cs[course_of[idx(net, w)]] for w in (2, 3, 4))
    assert s.mouth_id == r.id
    assert rev.mouth_id == s.id and rev.mouth_source == "reversed"
    assert d.mouth_id is None
    assert [f["name"] for f in found] == [None]


def test_reversed_rule_unnamed_two_targets_stays_unresolved():
    """#20: węzeł, z którego wychodzą dwa różne cieki płynące do morza – niejednoznaczny, bez ujścia."""
    net = net_of(
        W(1, [1, 2, 3], [(0, 0), (1000, 0), (2000, 0)], waterway="river", name="R"),
        W(2, [20, 21], [(5000, 0), (6000, 0)], waterway="river", name="Q"),
        W(3, [10, 2], [(1000, 1000), (1000, 0)], waterway="stream"),            # do R
        W(4, [10, 21], [(1000, 1000), (6000, 0)], waterway="stream"),           # do Q
        W(5, [10, 11], [(1000, 1000), (2000, 2000)], waterway="stream"),        # ślepy koniec 11
    )
    net.lonlat = [np.asarray(a, float) / 1e5 for a in net.xy]
    links, cs, course_of = _courses(net)
    for w in (1, 2):
        cs[course_of[idx(net, w)]].mouth_id = SEA_BALTIC
    lines = np.array([shapely.linestrings(a) for a in net.xy], dtype=object)
    C.apply_reversed_rule(net, cs, course_of, lines, log=quiet)
    assert cs[course_of[idx(net, 5)]].mouth_id is None


def test_unnamed_river_piece_does_not_join_ditch():
    """#20: bezimienny odcinek rzeki nie łączy się z dłuższym rowem powyżej (rodzaj z długości dałby „rów”)."""
    net = net_of(
        W(1, [1, 2], [(0, 0), (5000, 0)], waterway="ditch"),
        W(2, [2, 3], [(5000, 0), (6000, 0)], waterway="river"),
        W(3, [3, 4], [(6000, 0), (7000, 0)], waterway="river", name="Rzeka"),
    )
    links, cs, course_of = _courses(net)
    assert course_of[idx(net, 1)] != course_of[idx(net, 2)]


def test_merge_reversed_unnamed_into_unnamed_target():
    """#22 (Tobolice): bezimienny potok pod prąd wchodzi do bezimiennego celu; ścieżka do ślepego końca
    zostaje odwrócona, dopływ potoku uchodzi do celu; cel z nazwą – bez scalania."""
    net = net_of(
        W(1, [1, 2, 3], [(0, 0), (1000, 0), (2000, 0)], waterway="river", name="R"),
        W(2, [10, 2], [(1000, 1000), (1000, 0)], waterway="stream"),            # potok do R
        W(3, [10, 11], [(1000, 1000), (1000, 2000)], waterway="stream"),        # pod prąd
        W(4, [11, 12], [(1000, 2000), (1000, 3000)], waterway="stream"),        # pod prąd, ślepy koniec 12
        W(5, [20, 11], [(1500, 2000), (1000, 2000)], waterway="ditch"),         # rów do potoku pod prąd
        # potok pod prąd zaczynający się na nazwanym strumieniu S – zostaje osobno
        W(6, [30, 3], [(2000, 1000), (2000, 0)], waterway="stream", name="S"),
        W(7, [30, 31], [(2000, 1000), (2500, 2000)], waterway="stream"),
    )
    net.lonlat = [np.asarray(a, float) / 1e5 for a in net.xy]
    links, cs, course_of = _courses(net)
    cs[course_of[idx(net, 1)]].mouth_id = SEA_BALTIC
    lines = np.array([shapely.linestrings(a) for a in net.xy], dtype=object)
    found = C.apply_reversed_rule(net, cs, course_of, lines, log=quiet)
    old = cs[course_of[idx(net, 3)]]
    ditch = cs[course_of[idx(net, 5)]]
    assert ditch.mouth_id == old.id
    assert C.merge_reversed_unnamed(net, links, cs, course_of, found, log=quiet) == 1
    t = cs[course_of[idx(net, 2)]]
    assert course_of[idx(net, 3)] == course_of[idx(net, 4)] == t.id
    assert old.merged_into == t.id and not old.ways
    assert ditch.mouth_id == t.id
    assert list(net.nodes[idx(net, 4)]) == [12, 11] and list(net.nodes[idx(net, 3)]) == [11, 10]
    assert links.succ[idx(net, 4)] == idx(net, 3) and links.succ[idx(net, 3)] == idx(net, 2)
    assert t.length_m == 3000
    assert links.succ[idx(net, 5)] == idx(net, 3)   # rów wpada w węźle 11, gdzie teraz zaczyna się W3
    # cel z nazwą
    s = cs[course_of[idx(net, 6)]]
    other = cs[course_of[idx(net, 7)]]
    assert other.mouth_id == s.id and other.merged_into is None


def _arm_net(arm_name="Rzeczka Perełka", arm_start=2, **arm_tags):
    """Perełka 1→2→3→4 i boczne koryto 2→5→3 (od ``arm_start``) z rowem 6→5."""
    return net_of(
        W(11, [1, 2], [(0, 0), (1000, 0)], waterway="stream", name="Perełka"),
        W(12, [2, 3], [(1000, 0), (2000, 0)], waterway="stream", name="Perełka"),
        W(13, [3, 4], [(2000, 0), (3000, 0)], waterway="stream", name="Perełka"),
        W(1, [arm_start, 5], [(1000, 0) if arm_start == 2 else (900, -500), (1500, -500)], waterway="drain",
          name=arm_name, **arm_tags),
        W(2, [5, 3], [(1500, -500), (2000, 0)], waterway="drain", name=arm_name, **arm_tags),
        W(3, [6, 5], [(1500, -900), (1500, -500)], waterway="ditch"),
    )


def _arms(net, edit=None):
    net.lonlat = [np.asarray(a, float) / 1e5 for a in net.xy]
    _, cs, course_of = _courses(net)
    t, arm = cs[course_of[idx(net, 11)]], cs[course_of[idx(net, 1)]]
    assert arm.id != t.id and arm.mouth_id == t.id
    if edit:
        edit(arm, t)
    merged, skipped = C.merge_side_arms(net, cs, course_of, log=quiet)
    C.assign_keys(cs, net)
    return cs, course_of, t, arm, merged, skipped


def test_side_arm_with_generic_word_joins_its_course():
    """#24: Rzeczka Perełka odchodzi od Perełki i do niej wraca – to jeden ciek."""
    def bdot(arm, t):
        arm.name_source, arm.mphp_id = "bdot", "25872"
    net = _arm_net()
    cs, course_of, t, arm, merged, skipped = _arms(net, bdot)
    assert len(merged) == 1 and not skipped
    assert course_of[idx(net, 1)] == course_of[idx(net, 2)] == t.id
    assert arm.merged_into == t.id and not arm.ways and arm.key is None and arm.name is None
    assert t.name == "Perełka" and t.alt_names == ["Rzeczka Perełka"] and t.kind == "stream"
    assert t.length_m == 3000                       # bez ramienia
    assert t.key == "w11"                           # nie w1 z ramienia
    assert t.name_source == "osm+bdot" and t.mphp_id == "25872"
    assert cs[course_of[idx(net, 3)]].mouth_id == t.id   # rów do ramienia uchodzi teraz do Perełki


def test_side_arm_keeps_gugik_attribution_when_target_renamed():
    """#17: cel ma już nazwę z Wikidata – nazwa ramienia z BDOT10k w ``alt_names`` dalej z podpisem GUGiK."""
    def wd(arm, t):
        arm.name_source, t.name_source = "bdot", "wikidata"
    _, _, t, _, merged, _ = _arms(_arm_net(), wd)
    assert len(merged) == 1 and t.name_source == "wikidata" and t.gugik
    _, _, t, _, _, _ = _arms(_arm_net(), lambda arm, t: None)
    assert not t.gugik


def test_side_arm_with_identical_name_joins_without_alt_name():
    def same(arm, t):
        arm.name = "Perełka"
    _, _, t, arm, merged, _ = _arms(_arm_net(), same)
    assert len(merged) == 1 and arm.merged_into == t.id and t.alt_names == [] and t.name_source == "osm"


def test_side_arm_not_merged():
    # własne źródło – dopływ o podobnej nazwie
    _, _, _, arm, merged, skipped = _arms(_arm_net(arm_start=7))
    assert not merged and not skipped and arm.merged_into is None
    # inna nazwa
    _, _, _, arm, merged, skipped = _arms(_arm_net("Młynówka"))
    assert not merged and not skipped and arm.name == "Młynówka"

    # różne QID
    def qids(arm, t):
        arm.qid, t.qid = "Q1", "Q2"
    _, _, _, arm, merged, _ = _arms(_arm_net(), qids)
    assert not merged and arm.key == "Q1"


def test_side_arm_with_extra_source_is_reported_not_merged():
    net = net_of(
        W(11, [1, 2], [(0, 0), (1000, 0)], waterway="stream", name="Czarna"),
        W(12, [2, 3], [(1000, 0), (2000, 0)], waterway="stream", name="Czarna"),
        W(13, [3, 4], [(2000, 0), (3000, 0)], waterway="stream", name="Czarna"),
        W(1, [2, 5], [(1000, 0), (1500, -500)], waterway="stream", name="Struga Czarna"),
        W(2, [5, 3], [(1500, -500), (2000, 0)], waterway="stream", name="Struga Czarna"),
        W(3, [6, 5], [(1500, -5000), (1500, -500)], waterway="stream", name="Struga Czarna"),   # własne źródło
    )
    _, _, _, arm, merged, skipped = _arms(net)
    assert not merged and [r["name"] for r in skipped] == ["Struga Czarna"] and arm.merged_into is None


def test_core_name():
    assert C.core_name("Potok Kamienny") == C.core_name("Kamienny Potok") == ("kamienny",)
    assert C.core_name("Potok Wilkowyjski;") == C.core_name("Potok Wilkowyjski")
    assert C.core_name("Struga") == ()
    assert C.core_name("Rów A") != C.core_name("Kanał A")


def test_side_arm_reversed_tributary_not_merged():
    """Dopływ narysowany pod prąd od węzła celu (ujście z reguły ``reversed``) nie wraca do celu – zostaje."""
    def rev(arm, t):
        arm.mouth_source = "reversed"
    _, _, t, arm, merged, skipped = _arms(_arm_net(), rev)
    assert not merged and not skipped and arm.merged_into is None and arm.mouth_id == t.id


def test_side_arm_qid_does_not_change_target_key():
    def qid(arm, t):
        arm.qid = "Q77"
    _, _, t, _, merged, _ = _arms(_arm_net(), qid)
    assert len(merged) == 1 and t.qid is None and t.key == "w11"


def test_side_arm_of_side_arm_merges_in_next_pass():
    """Krótkie C odchodzi od B i wpada do dłuższego ramienia A: spełnia warunek dopiero, gdy A wejdzie do B."""
    net = net_of(
        W(11, [1, 2], [(0, 0), (1000, 0)], waterway="stream", name="Perełka"),
        W(12, [2, 7], [(1000, 0), (1400, 0)], waterway="stream", name="Perełka"),
        W(13, [7, 3], [(1400, 0), (2000, 0)], waterway="stream", name="Perełka"),
        W(14, [3, 4], [(2000, 0), (3000, 0)], waterway="stream", name="Perełka"),
        W(1, [2, 5], [(1000, 0), (1500, -500)], waterway="drain", name="Rzeczka Perełka"),
        W(2, [5, 3], [(1500, -500), (2000, 0)], waterway="drain", name="Rzeczka Perełka"),
        W(3, [7, 5], [(1400, 0), (1500, -500)], waterway="drain", name="Potok Perełka"),
    )
    cs, course_of, t, arm, merged, skipped = _arms(net)
    assert [r["name"] for r in merged] == ["Rzeczka Perełka", "Potok Perełka"] and not skipped
    assert {int(course_of[idx(net, w)]) for w in (1, 2, 3)} == {t.id}
    assert t.alt_names == ["Rzeczka Perełka", "Potok Perełka"] and t.length_m == 3000


def _tee_net():
    net = net_of(
        W(1, [1, 2, 3], [(0, 0), (1000, 0), (2000, 0)], waterway="river", name="R"),
        W(2, [10, 11, 12, 2], [(1000, 1500), (1000, 1000), (1000, 500), (1000, 0)], waterway="ditch"),  # rów do R
        W(3, [11, 20, 21], [(1000, 1000), (1500, 1000), (2000, 1000)], waterway="ditch"),  # pod prąd, ślepy 21
    )
    net.lonlat = [np.asarray(a, float) / 1e5 for a in net.xy]
    links, cs, course_of = _courses(net)
    cs[course_of[idx(net, 1)]].mouth_id = SEA_BALTIC
    lines = np.array([shapely.linestrings(a) for a in net.xy], dtype=object)
    return net, links, cs, course_of, lines


def _terrain(slope_x: float):
    """Wysokość rosnąca z x o ``slope_x`` m/km (styk T w x=1000, ślepy koniec w x=2000)."""
    asked = []

    def heights(pts):
        asked.extend(pts)
        return [100.0 + slope_x * float(x) / 1000 for x, _ in pts]
    heights.asked = asked
    return heights


def test_reversed_rule_unnamed_start_on_inner_node_of_target():
    """#26 (Tarchomin): rów bez nazwy narysowany pod prąd zaczyna się w środkowym węźle linii rowu płynącego do
    rzeki (styk T) i kończy ślepo, a NMT pokazuje spadek do styku – ujściem jest ten rów, a po scaleniu (#22)
    bieg prowadzi przez węzeł styku."""
    net, links, cs, course_of, lines = _tee_net()
    h = _terrain(2.0)
    stats = {}
    found = C.apply_reversed_rule(net, cs, course_of, lines, heights=h, log=quiet, stats=stats)
    t, rev = (cs[course_of[idx(net, w)]] for w in (2, 3))
    assert rev.mouth_id == t.id and rev.mouth_source == "reversed"
    assert [(f["name"], f["tee"]) for f in found] == [(None, True)]
    assert sorted(map(tuple, np.round(h.asked))) == [(1000, 1000), (2000, 1000)]   # styk i ślepy koniec
    assert stats["reversed_nmt"]["confirmed"] == 1
    assert rev.gugik and not t.gugik
    assert C.merge_reversed_unnamed(net, links, cs, course_of, found, log=quiet) == 1
    w3 = idx(net, 3)
    assert course_of[w3] == t.id and list(net.nodes[w3]) == [21, 20, 11]
    assert links.succ[w3] == idx(net, 2)
    assert t.gugik      # kierunek z NMT przechodzi na scalony ciek – podpis GUGiK (#17)


def test_reversed_rule_tee_needs_nmt_confirmation():
    """#26: bez wysokości, przy terenie wznoszącym się ku stykowi albo płaskim rów ze stykiem T zostaje bez ujścia."""
    for heights, key in ((None, None), (_terrain(-2.0), "rejected"), (_terrain(0.2), "flat"),
                         (lambda pts: [None] * len(pts), "no_data")):
        net, links, cs, course_of, lines = _tee_net()
        stats = {}
        found = C.apply_reversed_rule(net, cs, course_of, lines, heights=heights, log=quiet, stats=stats)
        assert found == [] and cs[course_of[idx(net, 3)]].mouth_id is None
        if key:
            assert stats["reversed_nmt"][key] == 1


def test_reversed_rule_shared_start_node_wins_over_tee():
    """#26: gdy wspólny węzeł początkowy (#20) daje cel, styk T z NMT nie dokłada drugiego (rów nie traci ujścia)."""
    net = net_of(
        W(1, [1, 2, 3], [(0, 0), (1000, 0), (2000, 0)], waterway="river", name="R"),
        W(2, [10, 11, 12, 2], [(1000, 1500), (1000, 1000), (1000, 500), (1000, 0)], waterway="ditch"),  # przez 11
        W(4, [11, 30, 3], [(1000, 1000), (2000, 500), (2000, 0)], waterway="ditch"),  # z 11 do R
        W(3, [11, 20, 21], [(1000, 1000), (1500, 1000), (2000, 1000)], waterway="ditch"),  # pod prąd, ślepy 21
    )
    net.lonlat = [np.asarray(a, float) / 1e5 for a in net.xy]
    links, cs, course_of = _courses(net)
    cs[course_of[idx(net, 1)]].mouth_id = SEA_BALTIC
    lines = np.array([shapely.linestrings(a) for a in net.xy], dtype=object)
    found = C.apply_reversed_rule(net, cs, course_of, lines, heights=_terrain(2.0), log=quiet)
    rev = cs[course_of[idx(net, 3)]]
    assert rev.mouth_id == course_of[idx(net, 4)] and [f["tee"] for f in found] == [False]

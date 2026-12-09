"""Schemat 2, część 1: wody stojące śródlądowe i zapory (projekt jezior § 2, § 4.1–4.5, § 4.7, D1–D7, D13–D15).

Wejście: poligony ``natural=water`` z wyciągu (bez rzecznych; starorzecza od schematu 2 tutaj), zapory
``waterway=dam``, wynik topologii (sieć odcinków, następniki, łaty, cieki) i stacje IMGW na jeziorach.

Kroki (``build_waters``):

1. **Wybór** – pomijamy typy techniczne (``SKIP_WATER``: osadniki, fontanny, baseny, śluzy, baseny portowe)
   i poligony poza Polską (punkt wewnętrzny poza granicą).
2. **Łączenie** stykających się poligonów (jezioro bywa narysowane z kilku): ta sama nazwa – zawsze; bez nazwy
   z bez nazwy albo bez nazwy z nazwanym – gdy wspólna krawędź ma ≥ ``SHARED_EDGE_M`` (10 m). Dwie różne nazwy
   nigdy się nie łączą; bezimienny kawałek dołącza do największego nazwanego sąsiada.
3. **Nazwy z BDOT10k** (``OT_PTWP_A``, jeśli jest ``WORK/OT_PTWP_A.parquet``): bezimienna woda dostaje nazwę
   „wody stojącej” pokrywającej ≥ 50 % jej powierzchni, gdy inna nazwa pokrywa < 25 %. **Próg D1-B**: nazwane bez względu na wielkość, bezimienne ≥ ``MIN_UNNAMED_HA`` (0,1 ha).
4. **Rodzaj** z tagu ``water=*`` (§ 2.1), bez tagu – z nazwy; „zalane wyrobisko” tylko z tagu albo nazwy (D4).
   ``dam_reservoir`` – gdy zbiornik ma zaporę (krok 8) albo QID z ``P31 = Q131681``.
5. **Nazwy**: ``name:pl`` → ``name``; inne nazwy z ``name`` (gdy różni się od ``name:pl``), ``alt_name``,
   ``official_name``, ``old_name``.
6. **Wikidata**: QID z tagu OSM; bez tagu – etykieta lub alias = nazwa **i** punkt P625 w poligonie albo
   ≤ ``WD_MATCH_M`` (200 m) od brzegu, element klasy „woda stojąca”; przy wątpliwości (kilka kandydatów,
   jeden QID dla kilku wód) brak QID. Powierzchnia z P2046 (D5), gdy zgadza się z geometrią z dokładnością do
   rzędu wielkości; inaczej z geometrii.
7. **Cieki** (§ 2.5): odcinki kończące się w poligonie (≤ ``LAKE_M`` 15 m) – wpływające, zaczynające się przy
   nim i oddalające – wypływające, przecinające – przepływające; do tego odpływ wybrany przez łatę (b) topologii.
   Odpływ główny: odcinek wypływający o największej długości sieci w górę (jak „główne wyjście” cieku).
8. **Zapora** (§ 4.7): relacja Wikidata (P4792/P4661) albo reguła geometryczna – ``waterway=dam`` ≤ ``DAM_M``
   (50 m) od miejsca, w którym odpływ główny opuszcza poligon; reguła rodzaju D14; odrzucenia z § 4.7 c; rok
   i wysokość z kolejnych źródeł, przy rozbieżności pole puste (D13).
9. **Stacje IMGW** na jeziorach i zbiornikach: nazwa akwenu IMGW = nazwa wody (bez przedrostka „Jezioro”…)
   i stacja w poligonie albo ≤ ``STATION_M`` (1 km) od brzegu.
"""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import shapely
from shapely import STRtree

from .network import norm_name
from .topology import LINK_LAKE

SKIP_WATER = {"wastewater", "fountain", "reflecting_pool", "pool", "swimming_pool", "lock", "harbour",
              "sewage", "salt_pool", "settling_basin", "river", "canal", "stream", "ditch", "drain", "fish_pass"}
KIND_FROM_TAG = {"lake": "lake", "pond": "pond", "fishpond": "fishpond", "reservoir": "reservoir",
                 "basin": "basin", "lagoon": "lagoon", "oxbow": "oxbow", "moat": "moat",
                 "quarry_lake": "quarry", "flooded_quarry": "quarry"}
QUARRY_NAME = re.compile(r"glinian|żwirown|wyrobisk|piaskowni|kamieniołom", re.I)
MIN_UNNAMED_HA = 0.1
MIN_SHARE, MAX_OTHER = 0.5, 0.25         # reguła nazw z BDOT10k OT_PTWP_A (jak dla linii)
SHARED_EDGE_M = 10.0
TOUCH_M = 0.5
SHADOW_M, SHADOW_RATIO = 1000.0, 10.0    # nazwa z BDOT należąca do ≥ 10× większej wody ≤ 1 km – odrzucona (#5)
LAKE_M = 15.0
WD_MATCH_M = 200.0
DAM_M = 50.0
DAM_SHORE_M, DAM_SHORE_EXIT_M = 25.0, 300.0   # zapora przy brzegu, niedaleko wyjścia odpływu (Włocławek)
DAM_WD_MAX_M = 500.0
STATION_M = 1000.0
SIMPLIFY_M = 3.0
GRID_DEG = 0.02
DAM_NAME_OK = re.compile(r"^(zapora|tama|stopień wodny)", re.I)
DAM_NAME_BAD = re.compile(r"\b(ruiny|miniatura)", re.I)
NAME_PREFIX = re.compile(r"^(jezioro|jeziorko|zbiornik( wodny| retencyjny| zaporowy)?|zalew|staw)\s+", re.I)


@dataclass
class Water:
    id: int
    members: list[int]                   # indeksy w liście poligonów wejściowych
    geom: object                         # poligon (metry EPSG:2180, bez uproszczenia)
    name: str | None
    alt_names: list[str]
    tag_water: str | None
    osm_type: str
    osm_id: int
    tag_qid: str | None
    area_osm_ha: float
    kind: str = "water"
    key: str | None = None
    qid: str | None = None
    qid_how: str | None = None           # osm | name
    plwiki_title: str | None = None
    name_source: str | None = None
    area_ha: float = 0.0
    area_source: str = "osm"
    outflow_course_id: int | None = None
    exit_point: tuple | None = None      # (x, y) miejsce, w którym odpływ główny opuszcza poligon
    exit_way: int | None = None
    year: int | None = None
    prng_id: str | None = None
    marine: bool = False                 # etap 1b: akwen morski (zatoka, zalew, morze)
    parent_id: int | None = None
    part_label: str | None = None
    area_pl_ha: float | None = None


@dataclass
class WaterResult:
    waters: list[Water] = field(default_factory=list)
    courses: list[tuple] = field(default_factory=list)       # (water_id, course_id, role)
    dams: dict[int, dict] = field(default_factory=dict)      # water_id → wiersz water_dam
    stations: list[tuple] = field(default_factory=list)      # (water_id, station_id, distance_m, lon, lat)
    summaries: dict[int, tuple] = field(default_factory=dict)  # water_id → (text, title, revision)
    images: dict[int, dict] = field(default_factory=dict)
    pieces: list[tuple] = field(default_factory=list)        # (water_id, flags, rings lon/lat, bbox)
    marine: object | None = None                             # marine.MarineResult (etap 1b)
    stats: dict = field(default_factory=dict)
    review: dict = field(default_factory=dict)               # listy do raportu jakości


_LANG_SEP = re.compile(r" [-–/] ")


def _non_latin(s: str) -> bool:
    return any(c.isalpha() and "LATIN" not in unicodedata.name(c, "") for c in s)


def good_alt(name: str | None, alt: str) -> bool:
    """Inna nazwa do pokazania: bez sklejonych wersji językowych („Zatoka Gdańska - Гданьская бухта”) i bez
    nazw w alfabecie innym niż łaciński (#6)."""
    if _non_latin(alt):
        return False
    return not (name and name in alt and _LANG_SEP.search(alt))


def _names(tags: dict) -> tuple[str | None, list[str]]:
    name = (tags.get("name:pl") or tags.get("name") or "").strip() or None
    alts = []
    for k in ("name", "alt_name", "official_name", "old_name"):
        for v in (tags.get(k) or "").split(";"):
            v = " ".join(v.split())
            if v and v != name and v not in alts and good_alt(name, v):
                alts.append(v)
    return name, alts


def kind_of(tag_water: str | None, name: str | None) -> str:
    k = KIND_FROM_TAG.get(tag_water or "")
    if name and QUARRY_NAME.search(name) and k in (None, "lake", "pond", "reservoir", "basin", "fishpond"):
        return "quarry"
    if k:
        return k
    n = (name or "").lower()
    if n.startswith(("jezioro", "jeziorko")):
        return "lake"
    if n.startswith("staw"):
        return "pond"
    if n.startswith(("zalew", "zbiornik")):
        return "reservoir"
    return "water"


def name_keys(*names) -> set[str]:
    """Klucze porównania nazw: pełna nazwa i bez przedrostka „Jezioro”, „Zbiornik”, „Zalew”, „Staw”."""
    out = set()
    for n in names:
        k = norm_name(n)
        if not k:
            continue
        out.add(k)
        s = NAME_PREFIX.sub("", k)
        if s and s != k:
            out.add(s)
    return out


class _UF:
    def __init__(self, n, names, area):
        self.p = list(range(n))
        self.name = list(names)
        self.area = list(area)

    def find(self, a):
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a, b) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return True
        na, nb = self.name[ra], self.name[rb]
        if na and nb and na != nb:
            return False
        if self.area[rb] > self.area[ra]:
            ra, rb = rb, ra
        self.p[rb] = ra
        self.name[ra] = na or nb
        self.area[ra] += self.area[rb]
        return True


def upstream_length(succ: np.ndarray, length: np.ndarray) -> np.ndarray:
    """Długość sieci w górę od końca każdego odcinka (wraz z nim) – po następnikach (graf funkcyjny)."""
    n = len(succ)
    acc = length.astype(np.float64).copy()
    indeg = np.bincount(succ[succ >= 0], minlength=n)
    front = np.flatnonzero(indeg == 0)
    while len(front):
        s = succ[front]
        ok = s >= 0
        src, dst = front[ok], s[ok]
        np.add.at(acc, dst, acc[src])
        np.add.at(indeg, dst, -1)
        cand = np.unique(dst)
        front = cand[indeg[cand] == 0]
    return acc


# --------------------------------------------------------------------------------------------------
def read_bdot_water(path):
    """(poligony EPSG:2180, nazwy, identyfikatory PRNG) z ``OT_PTWP_A.parquet`` (``rzeki-geo bdot-water``)."""
    import pyarrow.parquet as pq
    t = pq.read_table(path, columns=["NAZWA", "IDENTYFIKATORPRNG", "GEOM"])
    geoms = shapely.make_valid(shapely.force_2d(shapely.from_wkb(np.array(t.column("GEOM").to_pylist(),
                                                                          dtype=object))))
    return geoms, t.column("NAZWA").to_pylist(), t.column("IDENTYFIKATORPRNG").to_pylist()


def bdot_names(geoms, b_geoms, b_names, b_prng) -> dict[int, tuple]:
    """Bezimienna woda OSM dostaje nazwę obiektu BDOT10k „woda stojąca”, którego poligony pokrywają ≥ 50 % jej
    powierzchni, jeśli żadna inna nazwa nie pokrywa ≥ 25 % (jak reguła 50/25 % dla linii)."""
    if not len(geoms) or not len(b_geoms):
        return {}
    tree = STRtree(b_geoms)
    a_i, b_i = tree.query(geoms, predicate="intersects")
    inter = shapely.area(shapely.intersection(geoms[a_i], b_geoms[b_i]))
    cover: dict[int, dict] = defaultdict(lambda: defaultdict(float))
    prng: dict[tuple, str] = {}
    for a, b, ar in zip(a_i, b_i, inter):
        n = (b_names[b] or "").strip()
        if n and ar > 0:
            cover[int(a)][n] += float(ar)
            prng.setdefault((int(a), n), b_prng[b])
    out = {}
    area = shapely.area(geoms)
    for a, by in cover.items():
        ranked = sorted(by.items(), key=lambda kv: -kv[1])
        if ranked[0][1] >= MIN_SHARE * area[a] and (len(ranked) < 2 or ranked[1][1] < MAX_OTHER * area[a]):
            out[a] = (ranked[0][0], prng[(a, ranked[0][0])])
    return out


def shadowed_names(geoms, own: dict[int, str], keys: list[set]) -> dict[int, int]:
    """Woda ``k`` z nazwą z BDOT (``own[k]``, klucz ``norm_name``) traci ją, gdy ≤ ``SHADOW_M`` leży inna woda
    co najmniej ``SHADOW_RATIO`` razy większa, której nazwa lub inna nazwa (``keys[j]``) jest taka sama – nazwa
    obiektu PRNG całego zbiornika trafiła na mały poligon obok (Jezioro Zegrzyńskie, #5). Wynik: k → j."""
    if not own:
        return {}
    ks = list(own)
    area = shapely.area(geoms)
    tree = STRtree(geoms)
    a_i, b_i = tree.query(geoms[ks], predicate="dwithin", distance=SHADOW_M)
    out: dict[int, int] = {}
    for a, j in zip(a_i, b_i):
        k = ks[int(a)]
        j = int(j)
        if j != k and own[k] in keys[j] and area[j] >= SHADOW_RATIO * area[k]:
            if k not in out or area[j] > area[out[k]]:
                out[k] = j
    return out


def drop_shadowed_bdot(waters: list[Water], wd, review: dict, log=print) -> list[Water]:
    """Reguła #5 po dopasowaniu Wikidata (inne nazwy dużej wody bywają tylko w Wikidata – „Jezioro Zegrzyńskie”
    dla Zalewu Zegrzyńskiego): woda z nazwą z BDOT traci ją (i QID dopasowany po tej nazwie); bezimienna poniżej
    progu D1-B wypada. Numeracja wód od nowa."""
    own = {i: norm_name(w.name) for i, w in enumerate(waters) if w.name_source == "bdot" and w.name}
    keys = []
    for w in waters:
        ks = {norm_name(n) for n in (w.name, *w.alt_names) if n}
        if w.qid and wd is not None and getattr(wd, "ok", False):
            e = wd.item(w.qid) or {}
            ks |= {norm_name(n) for n in (e.get("label"), *(e.get("aliases") or [])) if n}
        keys.append(ks)
    shadow = shadowed_names(np.array([w.geom for w in waters], dtype=object), own, keys) if own else {}
    rows = []
    for k, j in shadow.items():
        w, big = waters[k], waters[j]
        rows.append((w.name, round(w.area_osm_ha, 2), big.name, round(big.area_osm_ha, 1), w.osm_type + str(w.osm_id)))
        w.name, w.name_source, w.prng_id = None, None, None
        if w.qid_how == "name":
            w.qid, w.qid_how = None, None
    review["bdot_names_dropped"] = sorted(rows, key=lambda r: (r[0] or "", r[1]))
    out = [w for w in waters if w.name or w.qid or w.tag_qid or w.area_osm_ha >= MIN_UNNAMED_HA]
    for i, w in enumerate(out, start=1):
        w.id = i
    log(f"wody: nazwy z BDOT10k odrzucone (nazwa większej wody obok) {len(rows)}, usunięte poniżej progu D1-B "
        f"{len(waters) - len(out)}")
    return out


def select_and_merge(areas: list[dict], polys, boundary_ll, log=print, bdot=None) -> list[Water]:
    """Kroki 1–3: wybór, łączenie stykających się poligonów, nazwy z BDOT10k dla bezimiennych, próg D1-B."""
    idx = []
    for i, a in enumerate(areas):
        t = a["tags"]
        if t.get("natural") != "water" or t.get("water") in SKIP_WATER:
            continue
        g = polys[i]
        if g is None or g.is_empty or g.area < 1.0:
            continue
        idx.append(i)
    idx = np.array(idx, dtype=np.int64)
    geoms = np.array([polys[i] for i in idx], dtype=object)
    if boundary_ll is not None and len(idx):
        rp = shapely.point_on_surface(np.array([shapely.from_wkb(areas[i]["wkb"]) for i in idx], dtype=object))
        shapely.prepare(boundary_ll)
        inside = shapely.contains(boundary_ll, rp)
        idx, geoms = idx[inside], geoms[inside]
    names = []
    alts = []
    for i in idx:
        n, a = _names(areas[i]["tags"])
        names.append(n)
        alts.append(a)
    keys = [norm_name(n) for n in names]
    area = shapely.area(geoms)
    log(f"wody: {len(idx)} poligonów wód stojących w Polsce (z {len(areas)} poligonów wyciągu)")

    tree = STRtree(geoms)
    a_i, b_i = tree.query(geoms, predicate="dwithin", distance=TOUCH_M)
    m = a_i < b_i
    a_i, b_i = a_i[m], b_i[m]
    same = np.array([keys[x] is not None and keys[x] == keys[y] for x, y in zip(a_i, b_i)], dtype=bool)
    diff_named = np.array([keys[x] is not None and keys[y] is not None and keys[x] != keys[y]
                           for x, y in zip(a_i, b_i)], dtype=bool)
    rest = ~same & ~diff_named
    # wspólna krawędź (dla par z bezimiennym)
    ra, rb = a_i[rest], b_i[rest]
    shared = shapely.length(shapely.intersection(shapely.boundary(geoms[ra]), shapely.buffer(geoms[rb], 1.0))) \
        if len(ra) else np.zeros(0)
    uf = _UF(len(idx), keys, area)
    for x, y in zip(a_i[same], b_i[same]):
        uf.union(int(x), int(y))
    pairs = [(int(x), int(y)) for x, y, s in zip(ra, rb, shared) if s >= SHARED_EDGE_M]
    # najpierw bezimienne z bezimiennymi, potem z nazwanymi – największy nazwany sąsiad wygrywa
    pairs.sort(key=lambda p: (keys[p[0]] is not None or keys[p[1]] is not None,
                              -max(area[p[0]] if keys[p[0]] else 0, area[p[1]] if keys[p[1]] else 0)))
    for x, y in pairs:
        uf.union(x, y)
    groups: dict[int, list[int]] = defaultdict(list)
    for j in range(len(idx)):
        groups[uf.find(j)].append(j)

    n_merged = 0
    merged = []
    for root, js in groups.items():
        js.sort(key=lambda j: -area[j])
        if len(js) == 1:
            g = geoms[js[0]]
        else:
            g = shapely.union_all(geoms[js])
            n_merged += 1
        merged.append((js, g))
    bdot_name = {}
    if bdot is not None:
        unnamed = [k for k, (js, g) in enumerate(merged) if not any(names[j] for j in js)]
        got = bdot_names(np.array([merged[k][1] for k in unnamed], dtype=object), *bdot)
        bdot_name = {unnamed[i]: v for i, v in got.items()}
        log(f"wody: nazwy z BDOT10k OT_PTWP_A dla {len(bdot_name)} z {len(unnamed)} bezimiennych wód")
    out: list[Water] = []
    for k, (js, g) in enumerate(merged):
        named = [j for j in js if names[j]]
        name = names[named[0]] if named else None
        prng = None
        if k in bdot_name:
            name, prng = bdot_name[k]
        alt = []
        for j in (named or js):
            for a in alts[j]:
                if a != name and a not in alt:
                    alt.append(a)
        main = named[0] if named else js[0]
        tag_qid = None
        for j in js:
            q = (areas[idx[j]]["tags"].get("wikidata") or "").strip()
            if re.fullmatch(r"Q\d+", q):
                tag_qid = q
                break
        tw = areas[idx[main]]["tags"].get("water")
        a_ha = float(shapely.area(g)) / 1e4
        if name is None and tag_qid is None and a_ha < MIN_UNNAMED_HA:
            continue
        ar = areas[idx[main]]
        out.append(Water(id=len(out) + 1, members=[int(idx[j]) for j in js], geom=g, name=name, alt_names=alt,
                         tag_water=tw, osm_type="w" if ar["from_way"] else "r", osm_id=int(ar["id"]),
                         tag_qid=tag_qid, area_osm_ha=a_ha, prng_id=prng,
                         name_source="bdot" if k in bdot_name else None))
    log(f"wody: {len(groups)} wód po łączeniu ({n_merged} złożonych z kilku poligonów), po progu D1-B "
        f"{len(out)} (nazwanych {sum(1 for w in out if w.name)})")
    return out


def link_courses(waters: list[Water], net, links, course_of, courses, log=print) -> list[tuple]:
    """Krok 7: wpływające, wypływające, przepływające; odpływ główny i punkt wyjścia."""
    acc = upstream_length(links.succ.astype(np.int64), net.length)
    lines = np.array([shapely.linestrings(a) for a in net.xy], dtype=object)
    first = shapely.points(np.array([a[0] for a in net.xy]))
    last = shapely.points(np.array([a[-1] for a in net.xy]))
    tree = STRtree(lines)
    geoms = np.array([w.geom for w in waters], dtype=object)
    shapely.prepare(geoms)
    wi, li = tree.query(geoms, predicate="dwithin", distance=LAKE_M)
    d_first = shapely.distance(first[li], geoms[wi])
    d_last = shapely.distance(last[li], geoms[wi])
    cross = shapely.intersects(lines[li], geoms[wi])
    rows = []
    by_w: dict[int, list] = defaultdict(list)
    for k, l, a, b, c in zip(wi, li, d_first, d_last, cross):
        by_w[int(k)].append((int(l), float(a), float(b), bool(c)))
    n_out = 0
    for k, items in by_w.items():
        w = waters[k]
        ins, outs, out_ways = set(), set(), []
        for l, a, b, c in items:
            cid = int(course_of[l])
            if b <= LAKE_M < a:                       # kończy się w wodzie
                ins.add(cid)
                if links.src[l] == LINK_LAKE and links.succ[l] >= 0:   # odpływ z łaty (b)
                    s = int(links.succ[l])
                    out_ways.append(s)
                    outs.add(int(course_of[s]))
            elif a <= LAKE_M < b:                     # zaczyna się przy wodzie i oddala
                outs.add(cid)
                out_ways.append(l)
            elif a > LAKE_M and b > LAKE_M and c:     # przecina
                ins.add(cid)
                outs.add(cid)
                out_ways.append(l)
        if out_ways:
            best = max(out_ways, key=lambda l: (acc[l], net.key[l] is not None, int(net.cls[l])))
            w.outflow_course_id = int(course_of[best])
            w.exit_way = best
            w.exit_point = _exit_point(lines[best], w.geom)
            n_out += 1
        for cid in ins | outs:
            if courses[cid].foreign:
                continue
            role = "through" if (cid in ins and cid in outs) else ("in" if cid in ins else "out")
            rows.append((w.id, cid, role))
    log(f"wody: powiązania z ciekami {len(rows)}, z odpływem {n_out}")
    return rows


def _exit_point(line, poly) -> tuple:
    """Miejsce, w którym linia odpływu opuszcza poligon (metry)."""
    if shapely.intersects(line, poly):
        end = shapely.points(shapely.get_coordinates(line)[-1])
        rest = shapely.difference(line, poly)
        best = None
        for part in shapely.get_parts(rest):
            if part.geom_type != "LineString" or part.is_empty:
                continue
            if shapely.distance(part, end) < 1e-6:
                cs = shapely.get_coordinates(part)
                p0, p1 = shapely.points(cs[0]), shapely.points(cs[-1])
                start = cs[0] if shapely.line_locate_point(line, p0) <= shapely.line_locate_point(line, p1) else cs[-1]
                best = (float(start[0]), float(start[1]))
        if best:
            return best
    p = shapely.points(shapely.get_coordinates(line)[0])
    q = shapely.get_coordinates(shapely.shortest_line(shapely.boundary(poly), p))[0]
    return float(q[0]), float(q[1])


# --------------------------------------------------------------------------------------------------
def match_wikidata(waters: list[Water], wd, to_ll, log=print) -> dict:
    """Krok 6. ``to_ll(x, y) -> (lon, lat)`` (wektorowo)."""
    stats = {"qid_osm": 0, "qid_name": 0, "ambiguous": 0, "qid_collision": 0}
    if wd is None or not wd.ok:
        for w in waters:
            w.qid = w.tag_qid
            w.qid_how = "osm" if w.tag_qid else None
        return stats
    from .pipeline import transformers
    fwd, _ = transformers()
    cand_items = wd.poland("water")
    by_name: dict[str, set[str]] = defaultdict(set)
    for q in cand_items:
        e = wd.item(q)
        if not e.get("coords"):
            continue
        for k in name_keys(e.get("label"), *e.get("aliases", [])):
            by_name[k].add(q)
    pts: dict[str, object] = {}
    proposals: dict[int, set[str]] = defaultdict(set)
    for w in waters:
        if w.tag_qid:
            continue
        if not w.name:
            continue
        cands = set()
        for k in name_keys(w.name, *w.alt_names):
            cands |= by_name.get(k, set())
        for q in cands:
            if q not in pts:
                ll = np.array(wd.item(q)["coords"], dtype=float)
                x, y = fwd.transform(ll[:, 1], ll[:, 0])
                pts[q] = shapely.points(np.column_stack([x, y]))
            if float(shapely.distance(w.geom, pts[q]).min()) <= WD_MATCH_M:
                proposals[w.id].add(q)
    by_q: dict[str, list[int]] = defaultdict(list)
    for wid, qs in proposals.items():
        if len(qs) == 1:
            by_q[next(iter(qs))].append(wid)
        else:
            stats["ambiguous"] += 1
    wmap = {w.id: w for w in waters}
    for w in waters:
        if w.tag_qid:
            w.qid, w.qid_how = w.tag_qid, "osm"
    tagged = {w.qid for w in waters if w.qid}
    for q, wids in by_q.items():
        if len(wids) != 1 or q in tagged:
            stats["ambiguous"] += 1
            continue
        w = wmap[wids[0]]
        w.qid, w.qid_how = q, "name"
    # ten sam QID na kilku wodach → zostaje przy największej
    seen: dict[str, Water] = {}
    for w in sorted((w for w in waters if w.qid), key=lambda w: -w.area_osm_ha):
        if w.qid in seen:
            w.qid, w.qid_how = None, None
            stats["qid_collision"] += 1
        else:
            seen[w.qid] = w
    stats["qid_osm"] = sum(1 for w in waters if w.qid_how == "osm")
    stats["qid_name"] = sum(1 for w in waters if w.qid_how == "name")
    log(f"wody: QID z tagu OSM {stats['qid_osm']}, z nazwy i P625 {stats['qid_name']}, "
        f"niejednoznacznych {stats['ambiguous']}, kolizji {stats['qid_collision']}")
    return stats


def apply_attributes(waters: list[Water], wd, review: dict) -> None:
    """Rodzaj, klucz, nazwa z Wikidata dla bezimiennych z tagiem, powierzchnia (D5), tytuł plwiki."""
    review["area_conflicts"] = []
    review["water_qid_name"] = []
    for w in waters:
        e = wd.item(w.qid) if (wd is not None and w.qid) else {}
        if not w.name and e.get("label") and w.qid_how == "osm":
            w.name, w.name_source = e["label"], "wikidata"
        elif w.name and not w.name_source:
            w.name_source = "osm"
        w.kind = kind_of(w.tag_water, w.name)
        lab = (e.get("label") or "").strip()
        if lab and w.name and lab != w.name and lab not in w.alt_names:
            w.alt_names.append(lab)      # wyszukiwarka: „Jeziorko” (OSM) = „Jeziorko Kamionkowskie” (Wikidata)
        if e.get("plwiki"):
            w.plwiki_title = e["plwiki"]
        w.area_ha, w.area_source = w.area_osm_ha, "osm"
        if e.get("area_m2"):
            ha = e["area_m2"] / 1e4
            if 0.2 <= ha / max(w.area_osm_ha, 1e-6) <= 5:
                w.area_ha, w.area_source = ha, "wikidata"
            else:
                review["area_conflicts"].append((w.name, w.qid, round(w.area_osm_ha, 1), round(ha, 1)))
        if wd is not None and w.qid and wd.ok and "Q131681" in e.get("classes", []):
            w.kind = "dam_reservoir"
            w.year = e.get("service") or e.get("inception")
        if w.qid_how == "name":
            review["water_qid_name"].append((w.name, w.qid, e.get("label"), round(w.area_osm_ha, 1),
                                             round(e["area_m2"] / 1e4, 1) if e.get("area_m2") else None))
        if w.qid:
            w.key = w.qid
        elif w.name:
            w.key = ("wa" if w.osm_type == "w" else "ra") + str(w.osm_id)


# --------------------------------------------------------------------------------------------------
def _num(v) -> float | None:
    m = re.search(r"(\d+(?:[.,]\d+)?)", str(v or ""))
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", "."))
    except ValueError:
        return None


def _year(v) -> int | None:
    m = re.search(r"(?<!\d)(1[6-9]\d\d|20[0-4]\d)(?!\d)", str(v or ""))
    return int(m.group(1)) if m else None


def _dam_rejected(t: dict) -> str | None:
    if t.get("disused") not in (None, "no") or t.get("abandoned") not in (None, "no") or t.get("ruins") == "yes" \
            or t.get("disused:waterway") or t.get("abandoned:waterway"):
        return "nieczynna/ruiny"
    n = t.get("name:pl") or t.get("name") or ""
    if DAM_NAME_BAD.search(n):
        return "nazwa: ruiny/miniatura"
    return None


def assign_dams(waters: list[Water], dams: list[dict], fwd, net, course_of, courses, wd, work, offline,
                review: dict, log=print) -> dict[int, dict]:
    """Krok 8 (§ 4.7). Zwraca water_id → wiersz ``water_dam``; ustawia ``dam_reservoir`` i rok wody."""
    review.update({"dam_conflicts": [], "dam_year_conflicts": [], "dam_height_conflicts": [], "dam_qid_same": [],
                   "dam_p201": [], "dam_wd_far": [], "dam_rejected": []})
    if not dams:
        return {}
    geoms = []
    for d in dams:
        g = shapely.from_wkb(d["wkb"])
        geoms.append(shapely.transform(g, lambda c: np.column_stack(fwd.transform(c[:, 0], c[:, 1]))))
    geoms = np.array(geoms, dtype=object)
    rej = [_dam_rejected(d["tags"]) for d in dams]
    ok = np.array([r is None for r in rej])
    tree = STRtree(geoms)
    by_qid: dict[str, list[int]] = defaultdict(list)
    for i, d in enumerate(dams):
        q = (d["tags"].get("wikidata") or "").strip()
        if re.fullmatch(r"Q\d+", q) and ok[i]:
            by_qid[q].append(i)
    links_wd: dict[str, list[str]] = defaultdict(list)    # QID zbiornika → QID zapór
    if wd is not None and wd.ok:
        for dq, rq in wd.dam_links():
            links_wd[rq].append(dq)
        for w in waters:
            if w.qid:
                for dq in wd.item(w.qid).get("dams", []):
                    if dq not in links_wd[w.qid]:
                        links_wd[w.qid].append(dq)
    out: dict[int, dict] = {}
    chosen: dict[int, tuple] = {}     # water_id → (indeks zapory | None, qid zapory | None, link)
    for w in waters:
        dam_q = None
        idx = None
        link = None
        if w.qid and links_wd.get(w.qid):
            dqs = links_wd[w.qid]
            dam_q = dqs[0] if len(dqs) == 1 else None
            if dam_q:
                near = [i for i in by_qid.get(dam_q, []) if shapely.distance(geoms[i], w.geom) <= DAM_WD_MAX_M]
                if by_qid.get(dam_q) and not near:
                    review["dam_wd_far"].append((w.name, w.qid, dam_q))
                    continue
                idx = near[0] if near else None
                link = "wikidata"
        if link is None and w.exit_point is not None:
            ep = shapely.points(*w.exit_point)
            # ≤ 50 m od wyjścia odpływu albo przy brzegu (≤ 25 m od obrysu) i ≤ 300 m od wyjścia: odpływ wychodzi
            # jazem lub elektrownią obok zapory czołowej (Zapora Włocławek – 270 m od miejsca wyjścia Wisły)
            near = [int(i) for i in tree.query(ep, predicate="dwithin", distance=DAM_SHORE_EXIT_M)]
            near = [i for i in near if shapely.distance(geoms[i], ep) <= DAM_M
                    or shapely.distance(geoms[i], w.geom) <= DAM_SHORE_M]
            cand = [i for i in near if ok[i]]
            for i in near:
                if not ok[int(i)]:
                    review["dam_rejected"].append((w.name, dams[int(i)]["type"] + str(dams[int(i)]["id"]),
                                                   rej[int(i)]))
            if cand:
                oc = w.outflow_course_id
                near_lines = [net.xy[l] for l in courses[oc].ways] if oc is not None else []
                oline = shapely.multilinestrings([shapely.linestrings(a) for a in near_lines]) if near_lines else None

                def score(i):
                    t = dams[i]["tags"]
                    crossed = bool(oline is not None and shapely.intersects(geoms[i], oline))
                    named = bool(t.get("name") or t.get("name:pl") or t.get("wikidata"))
                    return (crossed, named, -float(shapely.distance(geoms[i], ep)), float(shapely.length(geoms[i])))
                best = max(cand, key=score)
                t = dams[best]["tags"]
                # D14: rygor dla wód innych niż reservoir/basin
                strict_ok = (w.tag_water in ("reservoir", "basin")
                             or w.kind == "dam_reservoir"
                             or bool(t.get("name") or t.get("name:pl") or t.get("wikidata"))
                             or bool(w.name and re.match(r"^(zalew|zbiornik)", w.name, re.I)))
                if strict_ok:
                    idx, link = best, "geom"
                    q = (t.get("wikidata") or "").strip()
                    dam_q = q if re.fullmatch(r"Q\d+", q) else None
        if link is None:
            continue
        if idx is not None and dam_q is None:
            q = (dams[idx]["tags"].get("wikidata") or "").strip()
            dam_q = q if re.fullmatch(r"Q\d+", q) else None
        if dam_q and dam_q == w.qid:
            review["dam_qid_same"].append((w.name, w.qid))
            dam_q = None
        chosen[w.id] = (idx, dam_q, link)
    # szczegóły Wikidata zapór i infoboksy plwiki zbiorników
    if wd is not None and wd.ok:
        wd.ensure([c[1] for c in chosen.values() if c[1]])
    from .enrichers.wdfeatures import infoboxes
    wmap = {w.id: w for w in waters}
    titles = [wmap[wid].plwiki_title for wid in chosen if wmap[wid].plwiki_title]
    titles += [w.plwiki_title for w in waters if w.kind == "dam_reservoir" and w.plwiki_title]
    ibox = infoboxes(sorted(set(titles)), work, offline, log) if titles else {}
    for wid, (idx, dam_q, link) in chosen.items():
        w = wmap[wid]
        t = dams[idx]["tags"] if idx is not None else {}
        de = wd.item(dam_q) if (wd is not None and dam_q) else {}
        we = wd.item(w.qid) if (wd is not None and w.qid) else {}
        ib = ibox.get(w.plwiki_title or "", {}) if w.plwiki_title else {}
        name = None
        for n in (t.get("name:pl") or t.get("name"), de.get("label")):
            if n and DAM_NAME_OK.match(n.strip()):
                name = n.strip()
                break
        # rok: zbiornik (Wikidata) → zapora (Wikidata) → OSM start_date → plwiki (D13)
        years = [("wd_res", we.get("service") or we.get("inception")),
                 ("wd_dam", de.get("service") or de.get("inception")),
                 ("osm", _year(t.get("start_date"))), ("plwiki", ib.get("year"))]
        year, year_src = next(((y, s) for s, y in years if y), (None, None))
        if year and ib.get("year") and abs(year - ib["year"]) > 1 and year_src in ("wd_res", "osm"):
            review["dam_year_conflicts"].append((w.name, year_src, year, "plwiki", ib["year"]))
            year, year_src = None, None
        heights = [("wd", de.get("height_m")), ("osm", _num(t.get("height"))), ("plwiki", ib.get("height_m"))]
        avail = [(s, h) for s, h in heights if h]
        height, height_src = (avail[0][1], avail[0][0]) if avail else (None, None)
        if len(avail) > 1:
            hs = [h for _, h in avail]
            if max(hs) > 1.1 * min(hs):
                review["dam_height_conflicts"].append((w.name, avail))
                height, height_src = None, None
        river_cid = w.outflow_course_id
        if we.get("outflows") and river_cid is not None:
            review["dam_p201"].append((w.name, w.qid, we.get("outflows"), courses[river_cid].qid,
                                       courses[river_cid].name))
        w.kind = "dam_reservoir"
        if w.year is None:
            w.year = we.get("service") or we.get("inception")
        out[wid] = {
            "name": name, "qid": dam_q, "osm_type": dams[idx]["type"] if idx is not None else None,
            "osm_id": int(dams[idx]["id"]) if idx is not None else None, "river_course_id": river_cid,
            "year": year, "year_src": year_src, "height_m": round(height, 1) if height else None,
            "height_src": height_src,
            "plwiki_title": w.plwiki_title if "plwiki" in (year_src, height_src) else None, "link": link,
        }
    for w in waters:   # rok zbiornika zaporowego bez zapory (Otmuchów)
        if w.kind == "dam_reservoir" and w.year is None and w.qid and wd is not None:
            e = wd.item(w.qid)
            w.year = e.get("service") or e.get("inception")
    log(f"wody: zapory {len(out)} (Wikidata {sum(1 for d in out.values() if d['link'] == 'wikidata')}, "
        f"z nazwą {sum(1 for d in out.values() if d['name'])}, z rokiem {sum(1 for d in out.values() if d['year'])}, "
        f"z wysokością {sum(1 for d in out.values() if d['height_m'])})")
    return out


def link_stations(waters: list[Water], stations: list[dict], fwd, log=print) -> list[tuple]:
    """Krok 9: stacje IMGW na jeziorach i zbiornikach (nazwa + położenie)."""
    rows = []
    lake_st = [s for s in stations if s.get("kind") in ("lake", "reservoir")]
    if not lake_st:
        return rows
    by_key: dict[str, list[Water]] = defaultdict(list)
    for w in waters:
        if w.name:
            for k in name_keys(w.name, *w.alt_names):
                by_key[k].append(w)
    n = 0
    for s in lake_st:
        parts = [p for p in re.split(r"\s*[;()]\s*", s.get("river") or "") if p]
        keys = name_keys(*parts)
        cands = {id(w): w for k in keys for w in by_key.get(k, [])}.values()
        x, y = fwd.transform(s["lon"], s["lat"])
        pt = shapely.points(x, y)
        best = min(((float(shapely.distance(w.geom, pt)), w.id) for w in cands), default=None)
        if best and best[0] <= STATION_M:
            rows.append((best[1], s["station_id"], round(best[0], 1), s["lon"], s["lat"]))
            n += 1
    log(f"wody: stacje IMGW na jeziorach i zbiornikach {n} z {len(lake_st)}")
    return rows


# --------------------------------------------------------------------------------------------------
def cut_pieces(waters: list[Water], to_ll) -> list[tuple]:
    """Poligony po uproszczeniu 3 m, w stopniach, pocięte siatką 0,02° (krawędzie cięcia leżą na liniach
    siatki – lookup pomija je przy odległości do brzegu). Zwraca (water_id, flags, rings, bbox)."""
    simp = shapely.simplify(np.array([w.geom for w in waters], dtype=object), SIMPLIFY_M, preserve_topology=True)
    ll = shapely.transform(simp, lambda c: np.column_stack(to_ll(c[:, 0], c[:, 1])))
    ll = shapely.make_valid(ll)
    out = []
    for w, g in zip(waters, ll):
        if g is None or g.is_empty:
            continue
        mflag = 2 if w.marine else 0      # bit 1: akwen morski (brzeg – tabela coast, nie krawędź kawałka)
        for p, cut in _grid_parts(g):
            for q in shapely.get_parts(p):
                if q.geom_type != "Polygon" or q.is_empty:
                    if q.geom_type in ("MultiPolygon", "GeometryCollection"):
                        for r in shapely.get_parts(q):
                            if r.geom_type == "Polygon" and not r.is_empty:
                                out.append(_piece(w.id, r, cut, mflag))
                    continue
                out.append(_piece(w.id, q, cut, mflag))
    return [p for p in out if p is not None]


def _grid_parts(g, step: float = GRID_DEG):
    """Kawałki ``g`` w komórkach siatki ``step`` (dla dużych obrysów – najpierw siatka 10 × rzadsza, której linie
    też są liniami siatki 0,02°). Zwraca [(kawałek, czy_cięty)]."""
    x0, y0, x1, y1 = g.bounds
    i0, j0 = int(np.floor(x0 / step)), int(np.floor(y0 / step))
    i1, j1 = int(np.floor(x1 / step)), int(np.floor(y1 / step))
    if i0 == i1 and j0 == j1:
        return [(g, False)]
    n = (i1 - i0 + 1) * (j1 - j0 + 1)
    if n > 400 and step == GRID_DEG:
        out = []
        for p, _ in _grid_parts(g, GRID_DEG * 10):
            if p.is_empty:
                continue
            out += [(q, True) for q, _ in _grid_parts(p, GRID_DEG)]
        return out
    boxes = np.array([shapely.box(i * step, j * step, (i + 1) * step, (j + 1) * step)
                      for i in range(i0, i1 + 1) for j in range(j0, j1 + 1)], dtype=object)
    sub = shapely.intersects(g, boxes)
    return [(q, True) for q in shapely.intersection(g, boxes[sub]) if not q.is_empty]


def _piece(wid, poly, cut, extra=0):
    rings = [list(poly.exterior.coords)] + [list(r.coords) for r in poly.interiors]
    x0, y0, x1, y1 = poly.bounds
    return (wid, (1 if cut else 0) | extra, rings, (x0, x1, y0, y1))


# --------------------------------------------------------------------------------------------------
def build_waters(st, data: dict, polys, log=print) -> WaterResult:
    """Cały krok wód (wywoływany z ``pipeline.run_data`` po łańcuchach cieków)."""
    import time
    from .pipeline import transformers
    t0 = time.monotonic()
    opts = st.ctx.options
    fwd, inv = transformers()
    res = WaterResult()
    work = opts.get("work", "work")
    bdot = None
    bpath = Path(opts.get("bdot_water") or Path(work) / "OT_PTWP_A.parquet")
    if not opts.get("no_bdot_water") and bpath.exists():
        bdot = read_bdot_water(bpath)
        log(f"wody: BDOT10k OT_PTWP_A – {len(bdot[0])} nazwanych poligonów wody stojącej")
        st.ctx.add_source("bdot_water", name="BDOT10k OT_PTWP_A, PRNG (GUGiK)",
                          license="bez licencji (art. 40c ust. 5 PGiK)", attribution="Źródło: BDOT10k, PRNG – GUGiK",
                          file=bpath.name)
    waters = select_and_merge(data["areas"], polys, st.boundary, log, bdot)
    to_ll = inv.transform
    wd = st.ctx.shared.get("wdfeatures")
    res.stats["wikidata"] = match_wikidata(waters, wd, to_ll, log)
    waters = drop_shadowed_bdot(waters, wd, res.review, log)
    res.stats["bdot_names"] = sum(1 for w in waters if w.name_source == "bdot")
    res.stats["bdot_names_dropped"] = len(res.review["bdot_names_dropped"])
    if wd is not None and wd.ok:
        wd.ensure([w.qid for w in waters if w.qid])
    apply_attributes(waters, wd, res.review)
    res.courses = link_courses(waters, st.net, st.links, st.course_of, st.courses, log)
    work = opts.get("work", "work")
    offline = bool(opts.get("offline"))
    res.dams = assign_dams(waters, data.get("dams") or [], fwd, st.net, st.course_of, st.courses, wd, work, offline,
                           res.review, log)
    # etap 1b: część morska (akwen „Morze”, zatoki i zalewy, ujścia, stacje morskie, linia brzegu)
    if not opts.get("no_marine"):
        from .marine import build_marine
        res.marine, removed = build_marine(st, data, waters, st.pieces, wd, fwd, log)
        if removed:
            res.courses = [r for r in res.courses if r[0] not in removed]
            res.dams = {k: v for k, v in res.dams.items() if k not in removed}
        res.courses += getattr(res.marine, "course_rows", [])
        res.review.update(res.marine.review)
    # stacje IMGW
    stations = st.ctx.shared.get("imgw_stations") or []
    if not opts.get("no_imgw"):
        res.stations = link_stations(waters, stations, fwd, log)
        if res.marine is not None:
            res.stations += getattr(res.marine, "station_rows", [])
    # wstępy i zdjęcia (te same filtry podpisu co cieki)
    if not opts.get("no_wikipedia") and wd is not None and wd.ok:
        from .enrichers.wdfeatures import summaries_and_images
        from .enrichers.wikipedia import image_overrides
        titled = [w for w in waters if w.key and w.plwiki_title]
        files = {} if opts.get("no_images") else \
            {w.id: wd.item(w.qid).get("image") for w in waters if w.key and w.qid and wd.item(w.qid).get("image")}
        sums, imgs = summaries_and_images([w.plwiki_title for w in titled], list(files.values()), work, offline,
                                          image_overrides(opts.get("image_overrides")), log)
        for w in titled:
            s = sums.get(w.plwiki_title) or {}
            if s.get("text"):
                res.summaries[w.id] = (s["text"], s.get("title") or w.plwiki_title, s.get("revision"))
        for wid, f in files.items():
            if f in imgs:
                res.images[wid] = imgs[f]
        log(f"wody: wstępy {len(res.summaries)}, zdjęcia {len(res.images)}")
    res.pieces = cut_pieces(waters, to_ll)
    res.waters = waters
    big = [w for w in waters if w.area_osm_ha > 100]
    res.stats.update({
        "waters": len(waters), "named": sum(1 for w in waters if w.name), "with_key": sum(1 for w in waters if w.key),
        "with_outflow": sum(1 for w in waters if w.outflow_course_id is not None), "pieces": len(res.pieces),
        "kinds": dict(sorted(defaultdict(int, {k: sum(1 for w in waters if w.kind == k)
                                               for k in {w.kind for w in waters}}).items())),
        "big": len(big), "big_named": sum(1 for w in big if w.name),
        "big_outflow": sum(1 for w in big if w.outflow_course_id is not None),
        "dams": len(res.dams), "stations": len(res.stations), "summaries": len(res.summaries),
        "images": len(res.images), "seconds": round(time.monotonic() - t0),
    })
    if res.marine is not None and res.marine.stats:
        res.stats["marine"] = res.marine.stats
    log(f"wody gotowe: {res.stats['waters']} wód, {res.stats['pieces']} kawałków ({res.stats['seconds']} s)")
    return res

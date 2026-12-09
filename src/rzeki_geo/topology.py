"""Krok 3 ETL (część odcinkowa): następniki odcinków i łatanie luk.

Kierunek odcinka = kierunek rysunku OSM (konwencja: z biegiem wody). Następnik odcinka ``w`` to odcinek
zawierający ostatni węzeł ``w`` (na początku albo w środku, nie na końcu), wybierany w kolejności:
ta sama nazwa → nazwany → wyższa klasa → zaczyna się w tym węźle → dłuższy.

Łatanie luk dla odcinków bez następnika:

(a) koniec ≤ ``gap_m`` (30 m) od linii tej samej nazwy, wyższej lub równej klasy (brak węzła na styku) albo
    poligonu rzecznego tej samej nazwy lub wyższej klasy;
    poligon rzeczny reprezentuje jego „główna” linia (najdłuższa w danym kawałku poligonu);
(s) koniec ≤ ``coast_m`` od linii brzegu morza → Bałtyk (wszystkie wybrzeża w wyciągu to Bałtyk);
(b) koniec w poligonie ``natural=water`` (jezioro, zbiornik) → odpływ z tego poligonu (odcinek zaczynający
    się przy poligonie – także za tamą – i oddalający się od niego);
(e) koniec odcinka nazwanego ≤ 1 km od początku odcinka o tej samej nazwie (przerwa w rysunku).

Rowy z BDOT10k (``net.bdot``, #7): łata (a), w której koniec albo cel jest rowem BDOT, tylko ≤ ``bdot_gap_m`` (10 m).

Łata, która utworzyłaby cykl, jest odrzucana (bierzemy kolejnego kandydata). Krok (c) – Wikidata P403 – i (d) –
ręczne ujścia – działają na poziomie cieków (``courses``, ``enrich``).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import shapely
from shapely import STRtree

from .network import Network

SEA_BALTIC, SEA_NORTH, SEA_BLACK = -1, -2, -3
SEA_CODES = {"baltic": SEA_BALTIC, "north": SEA_NORTH, "black": SEA_BLACK}
SEA_NAMES = {SEA_BALTIC: "Morze Bałtyckie", SEA_NORTH: "Morze Północne", SEA_BLACK: "Morze Czarne"}
SEA_KEYS = {v: k for k, v in SEA_CODES.items()}

LINK_NONE, LINK_OSM, LINK_GAP_LINE, LINK_GAP_POLY, LINK_LAKE, LINK_COAST = range(6)
GAP_LINKS = (LINK_GAP_LINE, LINK_GAP_POLY, LINK_LAKE)


@dataclass
class Links:
    succ: np.ndarray   # int32: indeks odcinka-następnika albo -1
    sea: np.ndarray    # int8: 0 albo kod morza (-1/-2/-3)
    src: np.ndarray    # int8: LINK_*

    @classmethod
    def empty(cls, n: int) -> "Links":
        return cls(np.full(n, -1, np.int32), np.zeros(n, np.int8), np.zeros(n, np.int8))

    def dead_ends(self) -> np.ndarray:
        return np.where((self.succ < 0) & (self.sea == 0))[0]


def topo_successors(net: Network) -> Links:
    ids, way, pos, last = net.node_index()
    n = len(net)
    links = Links.empty(n)
    ends = np.fromiter((a[-1] for a in net.nodes), dtype=np.int64, count=n)
    lo = np.searchsorted(ids, ends, "left")
    hi = np.searchsorted(ids, ends, "right")
    multi = np.where(hi - lo > 1)[0]
    keys, cls, length = net.key, net.cls, net.length
    for w in multi:
        best = None
        bscore = None
        kw = keys[w]
        for j in range(lo[w], hi[w]):
            c = int(way[j])
            if c == w or last[j]:
                continue
            kc = keys[c]
            score = (kw is not None and kc == kw, kc is not None, int(cls[c]), pos[j] == 0, float(length[c]))
            if bscore is None or score > bscore:
                best, bscore = c, score
        if best is not None:
            links.succ[w] = best
            links.src[w] = 1
    return links


class _Roots:
    """Union-find, w którym korzeń zbioru to ujście (koniec bez następnika) każdej ścieżki spływu.

    Łatę ``w → c`` (``w`` to koniec bez następnika, więc korzeń swojego drzewa) można dodać bez cyklu
    wtedy i tylko wtedy, gdy ``find(c) != w``.
    """

    def __init__(self, succ: np.ndarray):
        n = len(succ)
        self.p = np.arange(n, dtype=np.int64)
        for i in range(n):
            s = int(succ[i])
            if s >= 0:
                ri, rs = self.find(i), self.find(s)
                if ri != rs:
                    self.p[ri] = rs

    def find(self, a: int) -> int:
        p = self.p
        r = a
        while p[r] != r:
            r = p[r]
        while p[a] != r:
            p[a], a = r, p[a]
        return int(r)

    def link(self, w: int, c: int) -> bool:
        rc = self.find(c)
        if rc == w:
            return False
        self.p[w] = rc
        return True


# poziomy łat (mniejszy = pierwszeństwo)
TIER_GAP, TIER_COAST, TIER_LAKE, TIER_SAME_NAME = range(4)


def patch_gaps(net: Network, links: Links, *, river_pieces=None, piece_main=None, lakes=None, coast=None,
               gap_m: float = 30.0, coast_m: float = 500.0, lake_m: float = 15.0, same_name_m: float = 1000.0,
               bdot_gap_m: float = 10.0, log=print) -> dict:
    """Łata luki w miejscu (modyfikuje ``links``).

    ``river_pieces``: kawałki poligonów rzecznych (metry), ``piece_main``: indeks głównego odcinka kawałka
    albo -1; ``lakes``: poligony ``natural=water`` inne niż rzeczne (metry); ``coast``: linie brzegu (metry).

    Każdy koniec bez następnika dostaje listę kandydatów (poziom, odległość): (a) linia/poligon ≤ ``gap_m``
    tej samej nazwy lub wyższej klasy; brzeg morza ≤ ``coast_m``; (b) odpływ z jeziora, w którym leży koniec;
    (e) początek odcinka tej samej nazwy ≤ ``same_name_m`` (przerwy w rysunku, np. przez nieopisane
    rozlewisko). Końce obsługujemy od najpewniejszych (poziom, odległość); kandydat tworzący cykl jest
    odrzucany i bierzemy następnego.
    """
    stats = {"dead_ends": 0, "gap_line": 0, "gap_poly": 0, "coast": 0, "lake": 0, "same_name": 0,
             "rejected_cycle": 0, "gap_bdot": 0}
    bdot = net.bdot
    lines = np.array([shapely.linestrings(a) for a in net.xy], dtype=object)
    tree = STRtree(lines)
    dead = links.dead_ends()
    stats["dead_ends"] = len(dead)
    if not len(dead):
        return stats
    pts = shapely.points(np.array([net.xy[w][-1] for w in dead]))
    cands: dict[int, list[tuple]] = {}  # w -> [(tier, -same, -cls, dist, target, kind)]

    def add(w, tier, same, cls, dist, target, kind):
        cands.setdefault(w, []).append((tier, -int(same), -int(cls), float(dist), target, kind))

    def ok_class(w, c, equal_ok=False):
        same = net.key[w] is not None and net.key[c] == net.key[w]
        return same, (same or net.cls[c] > net.cls[w] or (equal_ok and net.cls[c] == net.cls[w]))

    # (a) linie
    pi, li = tree.query(pts, predicate="dwithin", distance=gap_m)
    d = shapely.distance(pts[pi], lines[li])
    for p, c, dist in zip(pi, li, d):
        w = int(dead[p]); c = int(c)
        if c == w:
            continue
        if (bdot[w] or bdot[c]) and dist > bdot_gap_m:   # rowy BDOT10k: styk ≤ 10 m (#7)
            continue
        same, ok = ok_class(w, c, equal_ok=True)  # ta sama klasa: brak węzła na styku (ranking woli wyższą)
        if ok:
            add(w, TIER_GAP, same, net.cls[c], dist, c, LINK_GAP_LINE)
    # (a) poligony rzeczne
    if river_pieces is not None and len(river_pieces):
        ptree = STRtree(river_pieces)
        pi, ki = ptree.query(pts, predicate="dwithin", distance=gap_m)
        d = shapely.distance(pts[pi], river_pieces[ki])
        for p, k, dist in zip(pi, ki, d):
            w = int(dead[p]); c = int(piece_main[k])
            if c < 0 or c == w:
                continue
            same, ok = ok_class(w, c)
            if ok:
                add(w, TIER_GAP, same, net.cls[c], dist, c, LINK_GAP_POLY)
    # brzeg morza
    if coast is not None and len(coast):
        ctree = STRtree(coast)
        pi, ki = ctree.query(pts, predicate="dwithin", distance=coast_m)
        d = shapely.distance(pts[pi], coast[ki])
        for p, dist in zip(pi, d):
            add(int(dead[p]), TIER_COAST, False, 0, dist, SEA_BALTIC, LINK_COAST)
    # (b) jeziora: odpływ = odcinek zaczynający się przy jeziorze i oddalający się od niego
    if lakes is not None and len(lakes):
        ltree = STRtree(lakes)
        pi, ki = ltree.query(pts, predicate="dwithin", distance=lake_m)
        by_lake: dict[int, list[int]] = {}
        for p, k in zip(pi, ki):
            by_lake.setdefault(int(k), []).append(int(dead[p]))
        for k, inflows in by_lake.items():
            lake = lakes[k]
            reach = min(300.0, max(gap_m, 0.1 * float(np.sqrt(lake.area))))  # tama, jaz, przepust
            cand = tree.query(lake, predicate="dwithin", distance=reach)
            if not len(cand):
                continue
            df = shapely.distance(shapely.points(np.array([net.xy[c][0] for c in cand])), lake)
            dl = shapely.distance(shapely.points(np.array([net.xy[c][-1] for c in cand])), lake)
            outs = [(int(c), float(a)) for c, a, b in zip(cand, df, dl) if a <= reach and b > a + gap_m]
            for w in inflows:
                for c, a in outs:
                    if c == w:
                        continue
                    same = net.key[w] is not None and net.key[c] == net.key[w]
                    # ta sama nazwa → styk z jeziorem (≤ gap_m) → klasa → nazwany → bliżej
                    add(w, TIER_LAKE, same, net.cls[c] + (10 if a <= gap_m else 0) + (0.5 if net.key[c] else 0),
                        a, c, LINK_LAKE)
    # (e) ta sama nazwa: początek innego odcinka tej samej nazwy
    named_dead = [(p, int(w)) for p, w in enumerate(dead) if net.key[w] is not None]
    if named_dead:
        firsts = shapely.points(np.array([a[0] for a in net.xy]))
        ftree = STRtree(firsts)
        npts = pts[[p for p, _ in named_dead]]
        pi, fi = ftree.query(npts, predicate="dwithin", distance=same_name_m)
        d = shapely.distance(npts[pi], firsts[fi])
        for p, c, dist in zip(pi, fi, d):
            w = named_dead[p][1]; c = int(c)
            if c != w and net.key[c] == net.key[w]:
                add(w, TIER_SAME_NAME, True, net.cls[c], dist, c, LINK_GAP_LINE)

    roots = _Roots(links.succ)
    def first_key(w):
        best = min(cands[w])
        return best[0], best[3]

    order = sorted(cands, key=first_key)
    for w in order:
        for tier, _, _, dist, target, kind in sorted(cands[w]):
            if kind == LINK_COAST:
                links.sea[w] = target
                links.src[w] = LINK_COAST
                stats["coast"] += 1
                break
            if not roots.link(w, target):
                stats["rejected_cycle"] += 1
                continue
            links.succ[w] = target
            links.src[w] = kind
            key = {LINK_GAP_LINE: "gap_line", LINK_GAP_POLY: "gap_poly", LINK_LAKE: "lake"}[kind]
            if tier == TIER_SAME_NAME:
                key = "same_name"
            stats[key] += 1
            if bdot[w] or (target >= 0 and bdot[target]):
                stats["gap_bdot"] += 1
            break
    stats["dead_ends_left"] = len(links.dead_ends())
    log("topologia: " + ", ".join(f"{k}={v}" for k, v in stats.items()))
    return stats


def find_cycles(succ: np.ndarray) -> list[list[int]]:
    """Cykle w grafie funkcyjnym (każdy węzeł ma ≤ 1 następnika)."""
    n = len(succ)
    state = np.zeros(n, np.int8)  # 0 nieodwiedzony, 1 na ścieżce, 2 gotowy
    cycles = []
    for start in range(n):
        if state[start]:
            continue
        path = []
        cur = start
        while cur >= 0 and state[cur] == 0:
            state[cur] = 1
            path.append(cur)
            cur = int(succ[cur])
        if cur >= 0 and state[cur] == 1:
            i = path.index(cur)
            cycles.append(path[i:])
        for p in path:
            state[p] = 2
    return cycles

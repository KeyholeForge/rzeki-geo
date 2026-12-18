"""Kroki 2–3 ETL: cieki (encja ``course``) i ich ujścia.

Cieki powstają w kolejności:

1. relacja ``type=waterway`` (członkowie z rolą ``""``, ``main_stream``, ``side_stream``; bez ``tributary``);
2. spójne (wspólny węzeł) ciągi odcinków o tej samej nazwie – rozdziela homonimy; ciąg dotykający relacji
   o tej samej nazwie dołącza do niej; ciągi tej samej nazwy połączone łatą (a)/(b)/(e) albo krótkim
   wtrąceniem innego cieku (śluza, bezimienny kawałek; ≤ 30 odcinków i ≤ 3 km w dół) też się łączą;
   bezimienne odcinki takiego wtrącenia (przepust bez tagu ``name``) wchodzą do cieku (``gap_ways``, #18),
   nazwane (śluza z własną nazwą) zostają osobnym ciekiem;
3. odcinki bez nazwy: drzewa spływu – bezimienny odcinek łączy się ze swoim następnikiem, jeśli ten też
   jest bezimienny i tego samego rodzaju (bez odcinków wchłoniętych w kroku 2 – rów wpadający do przepustu
   jest dopływem cieku). Każdy taki ciek ma więc jedno wyjście.

Ujście cieku (``mouth``) wyznacza wyjście „główne”: to, do którego spływa największa długość cieku
(po następnikach wewnątrz cieku). Cel wyjścia to ciek następnika albo morze. Potem ``finalize`` stosuje
wskazówki z rozszerzeń (``enrich``), ręczne poprawki, regułę Żuław, regułę odcinków pod prąd i rozcina cykle.
"""
from __future__ import annotations

import csv
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .network import KINDS, Network, norm_name
from .topology import (GAP_LINKS, LINK_COAST, LINK_OSM, SEA_CODES, SEA_NAMES, Links, find_cycles)

MEMBER_ROLES = {"", "main_stream", "side_stream", "main", "stream"}
MOUTH_SOURCES = ("osm", "gap", "p403", "manual", "reversed")


@dataclass
class MouthHint:
    """Wskazówka ujścia od rozszerzenia albo z poprawek ręcznych.

    ``target``: id cieku (int), kod morza (-1/-2/-3), ``'Q…'`` (QID – rozwiązywany po nadaniu QID ciekom)
    albo ``None`` (= jawnie „dalszy bieg nieustalony”).
    ``mode``: ``'fallback'`` – tylko gdy ujście z OSM jest nieustalone; ``'override'`` – zastępuje ujście z OSM
    (np. Żuławy: kierunek rysunku przeczy P403).
    """
    target: int | str | None
    source: str = "p403"
    mode: str = "fallback"
    note: str = ""


@dataclass
class Course:
    id: int
    ways: list[int]
    name: str | None
    kind: str
    rel_id: int | None = None
    alt_names: list[str] = field(default_factory=list)
    name_source: str | None = None        # osm | osm+bdot | bdot | manual | wikidata
    gugik: bool = False                   # dane GUGiK poza bieżącą nazwą i geometrią (#17): dawna nazwa z BDOT10k, kierunek z NMT
    mphp_id: str | None = None            # IDENTYFIKATORMPHP z BDOT10k (najdłuższy wśród odcinków)
    qid: str | None = None
    plwiki_title: str | None = None
    osm_wikidata: Counter = field(default_factory=Counter)  # tagi wikidata z relacji/odcinków (waga: długość)
    length_m: float = 0.0
    exit_way: int | None = None           # odcinek głównego wyjścia
    alt_exit: int | None = None           # gdy główne wyjście to ślepy koniec: największe wyjście, które dokądś prowadzi
    mouth_id: int | None = None           # id cieku albo kod morza; None = nieustalony
    mouth_source: str | None = None
    hints: list[MouthHint] = field(default_factory=list)
    foreign: bool = False                 # ciek spoza danych OSM (np. Łaba) z data/foreign_courses.csv
    key: str | None = None
    gap_ways: set[int] = field(default_factory=set)  # bezimienne odcinki wtrąceń (przepusty) – bez wpływu na klucz i rodzaj
    merged_into: int | None = None        # ciek wchłonięty przez inny (bezimienny pod prąd, #22; boczne koryto, #24) – nie trafia do bazy


# --------------------------------------------------------------------------------------------------
class _UF:
    def __init__(self, n):
        self.p = np.arange(n, dtype=np.int64)
        self.rel = np.full(n, -1, dtype=np.int64)  # relacja korzenia (-1 brak)

    def find(self, a):
        p = self.p
        root = a
        while p[root] != root:
            root = p[root]
        while p[a] != root:
            p[a], a = root, p[a]
        return root

    def union(self, a, b) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return True
        if self.rel[ra] >= 0 and self.rel[rb] >= 0 and self.rel[ra] != self.rel[rb]:
            return False  # dwie różne relacje się nie łączą
        if self.rel[rb] >= 0:
            ra, rb = rb, ra
        self.p[rb] = ra
        return True


SMALL_KINDS = ("stream", "ditch", "drain")  # krok 3: łączenie ponad zmianą rodzaju tylko między nimi


def build_courses(net: Network, links: Links, relations: list[dict], log=print) -> tuple[list[Course], np.ndarray]:
    n = len(net)
    idx_of = {int(w): i for i, w in enumerate(net.way_id)}
    uf = _UF(n)
    in_rel = np.full(n, -1, dtype=np.int64)
    rel_info: dict[int, dict] = {}

    # 1. relacje: przydział odcinka do jednej relacji (nazwa odcinka = nazwa relacji → rola główna → mniejsza)
    choice: dict[int, tuple] = {}
    for rel in relations:
        t = rel["tags"]
        rname = t.get("name:pl") or t.get("name")
        rkey = norm_name(rname)
        members = [(idx_of.get(ref), role) for typ, ref, role in rel["members"]
                   if typ == "w" and role in MEMBER_ROLES]
        # odcinek z własnym tagiem wikidata innym niż relacji to inny ciek (np. Kanał Sobieskiego w relacji
        # Potoku Służewieckiego) – nie wchodzi do cieku relacji
        rwd = t.get("wikidata")
        members = [(i, role) for i, role in members if i is not None
                   and not (rwd and net.tags[i].get("wikidata") and net.tags[i]["wikidata"] != rwd
                            and net.key[i] != rkey)]
        if not members:
            continue
        rel_info[rel["id"]] = {"name": rname, "tags": t}
        for i, role in members:
            score = (rkey is not None and net.key[i] == rkey, role in ("", "main_stream", "main"), -len(members))
            if i not in choice or score > choice[i][0]:
                choice[i] = (score, rel["id"])
    by_rel = defaultdict(list)
    for i, (_, rid) in choice.items():
        in_rel[i] = rid
        by_rel[rid].append(i)
    for rid, ws in by_rel.items():
        r0 = uf.find(ws[0])
        uf.rel[r0] = rid
        for w in ws[1:]:
            uf.union(r0, w)
    rel_key = {rid: norm_name(info["name"]) for rid, info in rel_info.items()}

    def can_join_named(a, b):
        """Czy odcinki a i b (wspólny węzeł / łata, ta sama nazwa) mogą być jednym ciekiem."""
        ka = net.key[a]
        if ka is None or ka != net.key[b]:
            return False
        for x in (a, b):
            r = uf.rel[uf.find(x)]
            if r >= 0 and rel_key.get(int(r)) != ka:
                return False
        return True

    # 2. ciągi tej samej nazwy przez wspólne węzły
    ids, way, pos, last = net.node_index()
    brk = np.flatnonzero(np.diff(ids)) + 1
    starts = np.concatenate([[0], brk])
    ends = np.concatenate([brk, [len(ids)]])
    multi = np.flatnonzero(ends - starts > 1)
    for g in multi:
        members = way[starts[g]:ends[g]]
        byk = defaultdict(list)
        for m in members:
            k = net.key[m]
            if k is not None:
                byk[k].append(int(m))
        for k, ms in byk.items():
            for a, b in zip(ms, ms[1:]):
                if can_join_named(a, b):
                    uf.union(a, b)
    # ... i przez łaty (a)/(b)
    for w in np.flatnonzero(np.isin(links.src, GAP_LINKS)):
        s = int(links.succ[w])
        if s >= 0 and can_join_named(int(w), s):
            uf.union(int(w), s)

    # ... i przez krótkie wtrącenia (śluza o własnej nazwie, bezimienny kawałek): ≤ 30 odcinków i ≤ 3 km;
    # bezimienne odcinki spoza relacji ze ścieżki (przepusty bez nazwy) dołączają do cieku (#18)
    gap = np.zeros(n, dtype=bool)
    for w in range(n):
        k = net.key[w]
        s = int(links.succ[w])
        if k is None or s < 0 or net.key[s] == k:
            continue
        x, steps, dist, path = s, 0, 0.0, []
        while x >= 0 and steps < 30 and dist < 3000.0:
            if net.key[x] == k:
                if can_join_named(w, x):
                    uf.union(w, x)
                    for p in path:
                        if net.key[p] is None and in_rel[p] < 0 and not gap[p]:
                            gap[p] = True
                            uf.union(w, p)
                break
            path.append(x)
            dist += net.length[x]
            x = int(links.succ[x])
            steps += 1

    # 3. bezimienne: drzewa spływu (bez odcinków wtrąceń z kroku 2) – odcinek łączy się z następnikiem tego
    # samego rodzaju, a innego rodzaju tylko jako jego główny dopływ (najdłuższy bieg w górę): przepust `ditch`
    # w rowie `drain` albo rów, który niżej oznaczono jako `stream`, nie tną cieku (#20); rzeki i kanały bez nazwy
    # (np. odcinek rzeki, który dostanie nazwę później) nie łączą się z rowami – rodzaj z długości dałby „rów”
    un = np.fromiter((net.key[w] is None for w in range(n)), dtype=bool, count=n) & (in_rel < 0) & ~gap
    edge = []
    for w in np.flatnonzero(un):
        s = int(links.succ[w])
        if s >= 0 and un[s]:
            edge.append((int(w), s))
    up = _upstream_length(n, edge, net.length)
    best = np.full(n, -1, dtype=np.int64)
    for w, s in edge:
        b = best[s]
        if b < 0 or up[w] > up[b] or (up[w] == up[b] and w < b):
            best[s] = w
    for w, s in edge:
        if net.kind[s] == net.kind[w] or (best[s] == w and net.kind[w] in SMALL_KINDS
                                          and net.kind[s] in SMALL_KINDS):
            uf.union(w, s)

    roots = np.fromiter((uf.find(i) for i in range(n)), dtype=np.int64, count=n)
    uniq, course_of = np.unique(roots, return_inverse=True)
    course_of = course_of.astype(np.int32)
    groups = defaultdict(list)
    for i, c in enumerate(course_of):
        groups[int(c)].append(i)

    courses: list[Course] = []
    for cid in range(len(uniq)):
        ws = groups[cid]
        rid = int(uf.rel[uniq[cid]])
        c = _make_course(net, cid, ws, rid if rid >= 0 else None, rel_info.get(rid), gap)
        courses.append(c)
    log(f"cieki: {len(courses)} (z relacji {sum(c.rel_id is not None for c in courses)}, "
        f"nazwanych {sum(c.name is not None for c in courses)}); bezimienne odcinki wtrąceń w ciekach: "
        f"{int(gap.sum())} ({net.length[gap].sum() / 1000:.0f} km)")
    return courses, course_of


def _upstream_length(n: int, edge: list[tuple[int, int]], length: np.ndarray) -> np.ndarray:
    """Długość biegu w górę (odcinek + wszystkie jego dopływy) po krawędziach ``w → s`` (sortowanie
    topologiczne). Cykl (błąd rysunku) przerywa sumowanie: odcinki w nim i poniżej mają tylko to, co do nich
    dopłynęło spoza cyklu – wystarcza do wyboru głównego dopływu."""
    up = np.asarray(length, dtype=float).copy()
    indeg = np.zeros(n, dtype=np.int64)
    succ = np.full(n, -1, dtype=np.int64)
    for w, s in edge:
        succ[w] = s
        indeg[s] += 1
    q = [int(w) for w, _ in edge if indeg[w] == 0]
    while q:
        w = q.pop()
        s = int(succ[w])
        if s < 0:
            continue
        up[s] += up[w]
        indeg[s] -= 1
        if indeg[s] == 0:
            q.append(s)
    return up


ALT_MIN_SHARE = 0.1  # min. udział długości cieku dla nazwy alternatywnej z odcinków


def _split(v: str | None) -> list[str]:
    return [x.strip() for x in v.split(";")] if v else []


def _make_course(net: Network, cid: int, ws: list[int], rid: int | None, rinfo: dict | None,
                 gap: np.ndarray | None = None) -> Course:
    lens = net.length[ws]
    gap_ways = {int(w) for w in ws if gap is not None and gap[w]}
    kl = Counter()
    nl = Counter()
    wd = Counter()
    mp = Counter()
    name_srcs: dict[str, set] = defaultdict(set)
    alts: list[str] = []
    way_alts: Counter = Counter()  # nazwy alternatywne odcinków z długością
    for w, L in zip(ws, lens):
        if w in gap_ways:   # przepust bez nazwy (rów, odcinek podziemny) nie zmienia rodzaju ani tożsamości cieku
            continue
        kl[net.kind[w]] += L
        if net.name[w]:
            nl[net.name[w]] += L
            name_srcs[norm_name(net.name[w])].add(net.name_src[w])
        if net.mphp[w]:
            mp[net.mphp[w]] += L
        t = net.tags[w]
        if t.get("wikidata"):
            wd[t["wikidata"]] += L
        for k in ("alt_name", "old_name", "loc_name"):
            for a in _split(t.get(k)):
                way_alts[a] += L
    kind = max(kl, key=kl.get)
    name = None
    if rinfo is not None:
        rt = rinfo["tags"]
        name = rinfo["name"]
        if rt.get("waterway") in KINDS:
            kind = rt["waterway"]
        elif rt.get("waterway") == "tidal_channel":
            kind = "stream"
        if rt.get("wikidata"):
            wd[rt["wikidata"]] += 1e12  # tag relacji wygrywa
        for k in ("alt_name", "old_name"):
            alts = _split(rt.get(k)) + alts
    if name is None and nl:
        name = max(nl, key=nl.get)
    # nazwy alternatywne i inne nazwy odcinków (np. górny bieg pod inną nazwą), od najdłuższych –
    # tylko gdy obejmują istotną część cieku; lokalna nazwa krótkiego fragmentu (np. „Wisełka” na
    # kilkuset metrach Wisły) nie jest inną nazwą całej rzeki
    total = float(lens.sum()) or 1.0
    for nm, L in (way_alts + nl).most_common():
        if L / total >= ALT_MIN_SHARE:
            alts.append(nm)
    seen = {norm_name(name)}
    alt_names = []
    for a in alts:
        k = norm_name(a)
        if k and k not in seen:
            seen.add(k)
            alt_names.append(a)
    # źródło nazwy: 'bdot' – nazwa tylko z BDOT10k/PRNG; 'osm+bdot' – nazwa z OSM, ale część odcinków
    # (bezimiennych w OSM) dołączyła do cieku dzięki nazwie z BDOT10k (atrybucja GUGiK też potrzebna)
    src = None
    if name:
        s = name_srcs.get(norm_name(name), set())
        if rinfo is not None or "osm" in s or not s:
            src = "osm+bdot" if "bdot" in s or any("bdot" in v for v in name_srcs.values()) else "osm"
        else:
            src = "bdot"
    return Course(id=cid, ways=ws, name=name, kind=kind, rel_id=rid, alt_names=alt_names,
                  name_source=src, osm_wikidata=wd, length_m=float(lens.sum()),
                  mphp_id=max(mp, key=mp.get) if mp else None, gap_ways=gap_ways)


# --------------------------------------------------------------------------------------------------
def compute_mouths(net: Network, links: Links, courses: list[Course], course_of: np.ndarray,
                   detour_ways: int = 30, detour_m: float = 3000.0,
                   named_detour_ways: int = 600, named_detour_m: float = 60000.0) -> None:
    """Ujście z OSM i łat: główne wyjście cieku (największa spływająca do niego długość).

    Krótkie wtrącenia innego cieku (śluza o własnej nazwie, bezimienny kawałek, odnoga), po których woda
    wraca do tego samego cieku w ≤ ``detour_ways`` odcinkach i ≤ ``detour_m`` metrach, traktujemy jak bieg
    wewnętrzny – inaczej powstawałyby cykle „Kanał Gliwicki → Śluza Sławięcice → Kanał Gliwicki”. Dla cieków
    nazwanych zasięg jest większy (``named_*``: kanał elektrowni omijający kilka km rzeki).
    """
    named = np.array([c.name is not None for c in courses] + [False], dtype=bool)
    n = len(net)
    succ = links.succ
    length = net.length

    def next_internal(cur: int) -> int:
        s = int(succ[cur])
        if s < 0:
            return -1
        c = course_of[cur]
        if course_of[s] == c:
            return s
        x, steps, dist = s, 0, 0.0
        max_w, max_m = (named_detour_ways, named_detour_m) if named[c] else (detour_ways, detour_m)
        while x >= 0 and steps < max_w and dist < max_m:
            if course_of[x] == c:
                return x
            dist += length[x]
            x = int(succ[x])
            steps += 1
        return -1

    exit_of = np.full(n, -2, dtype=np.int64)  # -2 nieznane, -3 w toku, -1 brak wyjścia (cykl)
    for start in range(n):
        if exit_of[start] != -2:
            continue
        path = []
        cur = start
        while True:
            if exit_of[cur] != -2:
                res = exit_of[cur] if exit_of[cur] != -3 else -1
                break
            exit_of[cur] = -3
            path.append(cur)
            nxt = next_internal(cur)
            if nxt >= 0:
                cur = nxt
                continue
            res = cur
            break
        for p in path:
            exit_of[p] = res
    acc: dict[int, Counter] = defaultdict(Counter)
    for w in range(n):
        e = int(exit_of[w])
        acc[int(course_of[w])][e] += net.length[w]
    for c in courses:
        if c.foreign:
            continue
        cnt = acc.get(c.id)
        if not cnt:
            continue
        e = max(cnt, key=cnt.get)
        if e < 0:
            continue
        c.exit_way = e
        if succ[e] < 0 and not links.sea[e]:
            alt = [x for x in cnt if x >= 0 and (succ[x] >= 0 or links.sea[x])]
            if alt:
                c.alt_exit = max(alt, key=cnt.get)  # zapas dla apply_alt_exit_rule
        s = int(succ[e])
        if s >= 0:
            c.mouth_id = int(course_of[s])
        elif links.sea[e]:
            c.mouth_id = int(links.sea[e])
        else:
            continue
        c.mouth_source = "osm" if links.src[e] in (LINK_OSM, LINK_COAST) else "gap"


# --------------------------------------------------------------------------------------------------
def load_foreign(path: Path, courses: list[Course]) -> tuple[dict[str, int], dict[int, str]]:
    """Dodaje cieki spoza Polski (bez geometrii) z ``foreign_courses.csv``.

    Zwraca (klucz → id, id → nierozwiązane ujście ``nazwa@lat,lon`` do rozwiązania przez ``resolve_foreign``).
    """
    if not path.exists():
        return {}, {}
    rows = list(csv.DictReader(_strip_comments(path)))
    ids: dict[str, int] = {}
    for r in rows:
        c = Course(id=len(courses), ways=[], name=r["name"], kind=r.get("kind") or "river",
                   name_source="manual", qid=r.get("qid") or None, foreign=True, key=r["key"])
        courses.append(c)
        ids[r["key"]] = c.id
    pending: dict[int, str] = {}
    for r in rows:
        c = courses[ids[r["key"]]]
        if "@" in r["mouth"]:
            pending[c.id] = r["mouth"]
            continue
        c.mouth_id = _parse_target(r["mouth"], ids)
        c.mouth_source = "manual" if c.mouth_id is not None else None
    return ids, pending


def resolve_foreign(pending: dict[int, str], locator: "CourseLocator", log=print) -> None:
    for cid, spec in pending.items():
        name, ll = spec.split("@")
        lat, lon = (float(x) for x in ll.split(","))
        t = locator.find(name, lat, lon)
        if t is None:
            log(f"cieki zagraniczne: nie znaleziono ujścia {spec!r}")
            continue
        locator.courses[cid].mouth_id = t
        locator.courses[cid].mouth_source = "manual"


def _strip_comments(path: Path):
    with open(path, encoding="utf-8") as f:
        return [ln for ln in f if ln.strip() and not ln.lstrip().startswith("#")]


def _parse_target(s: str, foreign_ids: dict[str, int]):
    s = (s or "").strip()
    if s.startswith("sea:"):
        return SEA_CODES[s[4:]]
    if s.startswith("foreign:"):
        return foreign_ids[s[8:]]
    if s in ("", "none"):
        return None
    raise ValueError(s)


_NAME_SPLIT = re.compile(r"\s*[/;]\s*|\s+-\s+")


class CourseLocator:
    """Znajduje ciek po nazwie i punkcie (lat, lon) – do ręcznych poprawek odpornych na zmiany id OSM."""

    def __init__(self, net: Network, courses: list[Course], course_of: np.ndarray, transform):
        self.net, self.courses, self.course_of, self.transform = net, courses, course_of, transform
        self._by_name: dict[str, list[int]] | None = None

    def _index(self):
        if self._by_name is None:
            d = defaultdict(list)
            for c in self.courses:
                if c.foreign:
                    continue
                keys = set()
                for nm in [c.name] + c.alt_names:
                    for part in [nm] + _NAME_SPLIT.split(nm or ""):
                        k = norm_name(part)
                        if k:
                            keys.add(k)
                for k in keys:
                    d[k].append(c.id)
            self._by_name = d
        return self._by_name

    def find(self, spec: str, lat: float | None, lon: float | None, max_m: float = 5000) -> int | None:
        spec = spec.strip()
        if spec.startswith("way:"):
            hit = np.flatnonzero(self.net.way_id == int(spec[4:]))
            return int(self.course_of[hit[0]]) if len(hit) else None
        if spec.startswith("rel:"):
            rid = int(spec[4:])
            return next((c.id for c in self.courses if c.rel_id == rid), None)
        import shapely
        x, y = self.transform(np.array([lon]), np.array([lat]))
        pt = shapely.points(float(x[0]), float(y[0]))
        best, bd = None, max_m
        for cid in self._index().get(norm_name(spec), []):
            for w in self.courses[cid].ways:
                d = shapely.distance(pt, shapely.linestrings(self.net.xy[w]))
                if d < bd:
                    best, bd = cid, d
        return best


def load_overrides(path: Path, locator: CourseLocator, foreign_ids: dict[str, int], log=print) -> int:
    """``course_overrides.csv`` → wskazówki ``MouthHint(source='manual', mode='override')``."""
    if not path.exists():
        return 0
    n = 0
    for r in csv.DictReader(_strip_comments(path)):
        f = lambda k: float(r[k]) if r.get(k) else None  # noqa: E731
        cid = locator.find(r["course"], f("lat"), f("lon"))
        if cid is None:
            log(f"poprawki: nie znaleziono cieku {r['course']!r} przy {r.get('lat')},{r.get('lon')}")
            continue
        m = r["mouth"].strip()
        if m.startswith(("sea:", "foreign:")) or m in ("none", ""):
            target = _parse_target(m, foreign_ids)
        else:
            target = locator.find(m, f("mouth_lat"), f("mouth_lon"))
            if target is None:
                log(f"poprawki: nie znaleziono ujścia {m!r} dla {r['course']!r}")
                continue
        locator.courses[cid].hints.append(MouthHint(target, "manual", "override", r.get("note", "")))
        n += 1
    return n


# --------------------------------------------------------------------------------------------------
def apply_hints(courses: list[Course]) -> dict:
    """Wskazówki: ręczne (override) zawsze; P403 i inne – wg ``mode``. QID rozwiązywane przez ``course.qid``."""
    by_qid: dict[str, int] = {}
    for c in sorted(courses, key=lambda c: c.length_m):
        if c.qid:
            by_qid[c.qid] = c.id  # najdłuższy ciek z danym QID wygrywa
    stats = Counter()
    for c in courses:
        if not c.hints:
            continue
        hints = sorted(c.hints, key=lambda h: (h.source != "manual", h.mode != "override"))
        for h in hints:
            t = h.target
            if isinstance(t, str) and t.startswith("Q"):
                t = by_qid.get(t)
                if t is None:
                    stats["unresolved_qid"] += 1
                    continue
            if t == c.id:
                continue
            if h.mode == "override" or c.mouth_id is None:
                if h.source != "manual" and t is not None and _reaches(courses, t, c.id):
                    # P403 tworzący pętlę (np. Odra ↔ Zalew Szczeciński ↔ Skośnica) – pomijamy
                    stats[f"{h.source}_cycle_skipped"] += 1
                    continue
                c.mouth_id = t
                c.mouth_source = h.source if t is not None else None
                stats[f"{h.source}_{h.mode}"] += 1
                break
    return dict(stats)


def _reaches(courses: list[Course], start: int, target: int, limit: int = 500) -> bool:
    """Czy łańcuch ujść od ``start`` dochodzi do ``target``."""
    cur, seen = start, set()
    while cur is not None and cur >= 0 and cur not in seen and len(seen) < limit:
        if cur == target:
            return True
        seen.add(cur)
        cur = courses[cur].mouth_id
    return False


def apply_polder_rule(net: Network, courses: list[Course], zones, log=print) -> int:
    """Żuławy i poldery: kierunek rysunku bywa umowny (pompownie). Dla rowów, rowów odwadniających i cieków
    bez nazwy, których wyjście leży w strefie, ujście z OSM/łat zastępujemy „dalszy bieg nieustalony”.
    Ujścia z P403 i poprawek ręcznych zostają."""
    if not zones:
        return 0
    import shapely
    n = 0
    for c in courses:
        if c.foreign or c.exit_way is None or c.mouth_source not in ("osm", "gap"):
            continue
        if c.name is not None and c.kind not in ("ditch", "drain"):
            continue
        lon, lat = net.lonlat[c.exit_way][-1]
        pt = shapely.points(lon, lat)
        if any(z.contains(pt) for z in zones):
            c.mouth_id = None
            c.mouth_source = None
            n += 1
    log(f"reguła Żuław: {n} cieków bez ustalonego ujścia")
    return n


REVERSED_TOL_M = 20.0
REVERSED_MIN_DROP_M = 0.5   # styk T (#26): o tyle styk musi leżeć niżej niż ślepy koniec rowu (NMT)


def reaches_sea(courses: list[Course], cid: int, limit: int = 500) -> bool:
    cur, seen = cid, set()
    while cur is not None and cur >= 0 and cur not in seen and len(seen) < limit:
        seen.add(cur)
        cur = courses[cur].mouth_id
    return cur is not None and cur < 0


def apply_reversed_rule(net: Network, courses: list[Course], course_of: np.ndarray, lines, zones=(),
                        tol_m: float = REVERSED_TOL_M, heights=None, min_drop_m: float = REVERSED_MIN_DROP_M,
                        log=print, stats: dict | None = None) -> list[dict]:
    """Odcinek ujściowy narysowany w OSM pod prąd (np. Kanał Bródnowski Dolny, Jedwabianka): nazwany ciek bez
    ujścia, którego *początek* (odcinek bez poprzednika w cieku) leży ≤ ``tol_m`` od cieku płynącego do morza,
    dostaje ten ciek jako ujście (``mouth_source='reversed'``). Tylko gdy taki ciek jest dokładnie jeden (kanał
    łączący dwie rzeki zostaje nieustalony) i nie powstaje cykl; nie w strefach Żuław (kierunek umowny).
    Ciek bez nazwy – tylko gdy zaczyna się w tym samym węźle OSM co odcinek cieku płynącego do morza (#20)
    albo w węźle środkowym jego linii (styk w kształcie litery T, #26) – ten drugi przypadek tylko z potwierdzeniem
    z NMT: ``heights`` (lista punktów EPSG:2180 → wysokości lub ``None``) musi pokazać styk co najmniej
    ``min_drop_m`` niżej niż ślepy koniec rowu; bez ``heights`` styk T nie jest brany pod uwagę.
    Zwraca listę przypadków – raport do poprawy kierunku w OSM (wtedy reguła przestaje być potrzebna)."""
    import shapely
    from shapely import STRtree

    tree = STRtree(lines)
    sea = {}

    def to_sea(cid: int) -> bool:
        # zapamiętujemy tylko „płynie do morza” – ciek bez ujścia może je dostać w trakcie reguły
        if cid in sea:
            return True
        if reaches_sea(courses, cid):
            sea[cid] = True
            return True
        return False

    found = []
    for c in courses:
        if c.foreign or c.name is None or c.mouth_id is not None or not c.ways:
            continue
        last_nodes = {int(net.nodes[w][-1]) for w in c.ways}
        sources = [w for w in c.ways if int(net.nodes[w][0]) not in last_nodes]
        targets: dict[int, tuple] = {}
        for w in sources:
            x, y = net.xy[w][0]
            pt = shapely.points(x, y)
            if zones and any(z.contains(shapely.points(*net.lonlat[w][0])) for z in zones):
                continue
            for j in tree.query(pt, predicate="dwithin", distance=tol_m):
                t = int(course_of[j])
                if t == c.id or t < 0 or not to_sea(t) or _reaches(courses, t, c.id):
                    continue
                d = float(shapely.distance(lines[j], pt))
                if t not in targets or d < targets[t][0]:
                    targets[t] = (d, w)
        # w węźle zbiegu dopływ i rzeka, do której uchodzi, to jeden cel – zostaje ten niżej w biegu
        targets = {t: v for t, v in targets.items() if not any(u != t and _reaches(courses, t, u) for u in targets)}
        if len(targets) != 1:
            continue
        (t, (d, w)), = targets.items()
        c.mouth_id, c.mouth_source = t, "reversed"
        lon, lat = net.lonlat[w][0]
        found.append({"course": c.id, "name": c.name, "target": t, "target_name": courses[t].name,
                      "way_id": int(net.way_id[w]), "lat": round(float(lat), 5), "lon": round(float(lon), 5),
                      "distance_m": round(d, 1)})

    # cieki bezimienne – tylko wersja ścisła (#20): początek w węźle OSM, z którego wychodzi odcinek cieku
    # płynącego do morza (dwie linie z jednego węzła, jedna ślepa – rysunek pod prąd) albo przez który ten odcinek
    # przechodzi (#26); kierunek rowów BDOT10k
    # jest wyprowadzany z sieci, więc sam styk ≤ tol_m byłby za szeroki
    def sources_of(c):
        last_nodes = {int(net.nodes[w][-1]) for w in c.ways}
        return [w for w in c.ways if int(net.nodes[w][0]) not in last_nodes]

    unnamed = [c for c in courses if not c.foreign and c.name is None and c.mouth_id is None and c.ways]
    src_nodes = {int(net.nodes[w][0]) for c in unnamed for w in sources_of(c)}
    starts_at: dict[int, set] = defaultdict(set)
    for w in range(len(net)):
        nd = int(net.nodes[w][0])
        if nd in src_nodes:
            starts_at[nd].add(int(course_of[w]))
    # węzeł środkowy linii cieku płynącego do morza – rów narysowany pod prąd odchodzi od niej w bok (#26);
    # tylko gdy NMT potwierdza spadek od ślepego końca do styku (dwa źródła)
    inner_at: dict[int, set] = defaultdict(set)
    if src_nodes and heights is not None:
        inner = [nd[1:-1] for nd in net.nodes]
        way_of = np.repeat(np.arange(len(net)), [len(a) for a in inner])
        inner = np.concatenate(inner) if inner else np.empty(0, np.int64)
        hit = np.flatnonzero(np.isin(inner, np.fromiter(src_nodes, np.int64, len(src_nodes))))
        for i in hit:
            inner_at[int(inner[i])].add(int(course_of[way_of[i]]))
    nmt = {"candidates": 0, "confirmed": 0, "rejected": 0, "flat": 0, "no_data": 0}
    drop_ok: set[tuple[int, int]] = set()     # (ciek, węzeł styku) z potwierdzonym spadkiem
    if inner_at:
        pairs, pts = [], []
        for c in unnamed:
            firsts = {int(net.nodes[w][0]) for w in c.ways}
            ends = [net.xy[w][-1] for w in c.ways if int(net.nodes[w][-1]) not in firsts]
            for w in sources_of(c):
                nd = int(net.nodes[w][0])
                if (nd not in inner_at or not ends or not any(t != c.id and to_sea(t) for t in inner_at[nd])
                        or (zones and any(z.contains(shapely.points(*net.lonlat[w][0])) for z in zones))):
                    continue
                j = net.xy[w][0]
                e = max(ends, key=lambda p: (p[0] - j[0]) ** 2 + (p[1] - j[1]) ** 2)
                pairs.append((c.id, nd))
                pts += [j, e]
        hs = heights(pts) if pts else []
        nmt["candidates"] = len(pairs)
        for k, pair in enumerate(pairs):
            hj, he = hs[2 * k], hs[2 * k + 1]
            if hj is None or he is None:
                nmt["no_data"] += 1
            elif he - hj >= min_drop_m:
                drop_ok.add(pair)
            elif hj - he >= min_drop_m:
                nmt["rejected"] += 1
            else:
                nmt["flat"] += 1

    n_named = len(found)
    def targets_of(c, tee: bool) -> dict:
        targets = {}
        for w in sources_of(c):
            if zones and any(z.contains(shapely.points(*net.lonlat[w][0])) for z in zones):
                continue
            nd = int(net.nodes[w][0])
            if tee:
                cand = inner_at[nd] if (c.id, nd) in drop_ok else ()
            else:
                cand = starts_at.get(nd, ())
            for t in cand:
                if t != c.id and t not in targets and to_sea(t) and not _reaches(courses, t, c.id):
                    targets[t] = (0.0, w)
        return {t: v for t, v in targets.items() if not any(u != t and _reaches(courses, t, u) for u in targets)}

    for c in unnamed:
        # najpierw wspólny węzeł początkowy (#20); styk T z NMT (#26) tylko, gdy ten nie daje żadnego celu
        tee = False
        targets = targets_of(c, False)
        if not targets:
            tee = True
            targets = targets_of(c, True)
        if len(targets) != 1:
            continue
        (t, (d, w)), = targets.items()
        c.mouth_id, c.mouth_source = t, "reversed"
        lon, lat = net.lonlat[w][0]
        nmt["confirmed"] += tee
        c.gugik |= tee      # kierunek z NMT – podpis GUGiK także dla rowu z samego OSM (#17)
        found.append({"course": c.id, "name": None, "target": t, "target_name": courses[t].name,
                      "way_id": int(net.way_id[w]), "lat": round(float(lat), 5), "lon": round(float(lon), 5),
                      "distance_m": 0.0, "tee": tee})
    n_unnamed = len(found) - n_named
    log(f"odcinki pod prąd: {len(found) - n_unnamed} cieków z ujściem z reguły „początek przy cieku do morza”, "
        f"bezimiennych {n_unnamed} (w tym styk T z NMT: {nmt['confirmed']}; kandydaci {nmt['candidates']}, "
        f"NMT przeciw {nmt['rejected']}, płasko {nmt['flat']}, bez wysokości {nmt['no_data']})")
    if stats is not None:
        stats["reversed_nmt"] = nmt
    return found


def merge_reversed_unnamed(net: Network, links: Links, courses: list[Course], course_of: np.ndarray,
                           found: list[dict], log=print) -> int:
    """Bezimienny ciek pod prąd (z ``apply_reversed_rule``) z bezimiennym celem – oba strumienie/rowy – staje się
    częścią celu (#22): odcinki, ``course_of`` i ujścia wskazujące na niego przechodzą do celu, a ścieżka od
    węzła wspólnego z celem do ślepego końca zostaje odwrócona (węzły, geometria, następniki), żeby kolejne
    kroki i „w górę / w dół” liczyły się z biegiem wody. Odgałęzienia zostają bez zmian."""
    idx_of = {int(net.way_id[w]): w for c in courses if c.ways for w in c.ways} if found else {}

    def final(cid: int) -> int:
        while courses[cid].merged_into is not None:
            cid = courses[cid].merged_into
        return cid

    merged = 0
    for f in found:
        if f["name"] is not None:
            continue
        c = courses[final(f["course"])]
        t = courses[final(f["target"])]
        if (c.id == t.id or c.name is not None or t.name is not None or c.foreign or t.foreign
                or c.kind not in SMALL_KINDS or t.kind not in SMALL_KINDS):
            continue
        head = idx_of.get(f["way_id"])
        if head is None or course_of[head] != c.id:
            continue
        shared = int(net.nodes[head][0])
        # odcinek celu wychodzący z węzła wspólnego, a gdy go nie ma – przechodzący przez niego (styk T, #26)
        into = next((w for w in t.ways if int(net.nodes[w][0]) == shared), -1)
        if into < 0:
            into = next((w for w in t.ways if shared in net.nodes[w][1:-1]), -1)
        # ścieżka rysunku od węzła wspólnego do ślepego końca
        path, seen, x = [], set(), head
        while x >= 0 and course_of[x] == c.id and x not in seen:
            seen.add(x)
            path.append(x)
            x = int(links.succ[x])
        if x >= 0:      # ścieżka nie kończy się ślepo (wyjście do innego cieku, cykl) – bez scalania
            continue
        pset = set(path)
        feeders = [int(w) for w in np.flatnonzero(np.isin(links.succ, path)) if int(w) not in pset]
        for w in path:
            net.nodes[w] = net.nodes[w][::-1].copy()
            net.xy[w] = net.xy[w][::-1].copy()
            if net.lonlat is not None:
                net.lonlat[w] = net.lonlat[w][::-1].copy()
        for a, b in zip(path[1:], path[:-1]):
            links.succ[a] = b
        links.succ[path[0]] = into
        # odcinki wpadające do ścieżki: następnik to odcinek ścieżki, który teraz zawiera ich ostatni węzeł
        # (nie jako swój koniec); w węźle wspólnym – odcinek celu
        for w in feeders:
            nd = int(net.nodes[w][-1])
            cand = [p for p in path if nd in net.nodes[p][:-1]]
            if cand:
                links.succ[w] = next((p for p in cand if int(net.nodes[p][0]) == nd), cand[0])
            elif nd == shared:
                links.succ[w] = into
        for w in c.ways:
            course_of[w] = t.id
        t.ways = list(t.ways) + list(c.ways)
        t.gap_ways |= c.gap_ways
        t.length_m += c.length_m
        t.gugik |= c.gugik
        if t.rel_id is None:    # rodzaj relacji pochodzi z jej tagu `waterway`
            kl = Counter()
            for w in t.ways:
                if w not in t.gap_ways:
                    kl[net.kind[w]] += float(net.length[w])
            t.kind = max(kl, key=kl.get)
        for o in courses:
            if o.mouth_id == c.id:
                o.mouth_id = t.id
        c.ways, c.gap_ways, c.length_m = [], set(), 0.0
        c.mouth_id, c.mouth_source, c.exit_way, c.alt_exit, c.merged_into = None, None, None, None, t.id
        merged += 1
    if merged:
        net._nidx = None
    log(f"bezimienne cieki pod prąd wchłonięte przez bezimienny cel: {merged}")
    return merged


def apply_alt_exit_rule(net: Network, links: Links, courses: list[Course], course_of: np.ndarray, zones=(),
                        log=print) -> int:
    """Główne wyjście cieku to ślepy koniec (zwykle górny odcinek narysowany pod prąd albo nieułatana luka),
    a mniejsze wyjście prowadzi do innego cieku (Sowina → Barycz, Bzianka → Ścięgnica): ujściem jest największe
    takie wyjście. Ostatnia deska ratunku – tylko gdy P403, poprawki i reguła odcinków pod prąd nic nie dały
    (przy ujściu narysowanym pod prąd „wyjściami” są dopływy czytane wstecz), bez cykli i z regułą Żuław."""
    import shapely
    n = 0
    for c in courses:
        e = c.alt_exit
        if c.foreign or e is None or c.mouth_id is not None:
            continue
        if zones and (c.name is None or c.kind in ("ditch", "drain")):
            lon, lat = net.lonlat[e][-1]
            if any(z.contains(shapely.points(lon, lat)) for z in zones):
                continue
        s = int(links.succ[e])
        t = int(course_of[s]) if s >= 0 else int(links.sea[e])
        if t == c.id or (t >= 0 and _reaches(courses, t, c.id)):
            continue
        c.exit_way, c.mouth_id = e, t
        c.mouth_source = "osm" if links.src[e] in (LINK_OSM, LINK_COAST) else "gap"
        n += 1
    log(f"wyjście zapasowe (główne wyjście ślepe): {n} cieków")
    return n


def load_connectors(path: Path, locator: "CourseLocator", log=print) -> set[int]:
    """``chain_connectors.csv``: krótkie łączniki i cieśniny w ujściu (Kanał Piastowski, Świna…), które nie są
    ogniwami łańcucha (konwencja 3 listy testowej)."""
    if not path.exists():
        return set()
    out = set()
    for r in csv.DictReader(_strip_comments(path)):
        cid = locator.find(r["course"], float(r["lat"]), float(r["lon"]), max_m=float(r.get("max_m") or 2000))
        if cid is None:
            log(f"łączniki: nie znaleziono {r['course']!r}")
        else:
            out.add(cid)
    return out


def skip_connectors(courses: list[Course], connectors: set[int]) -> int:
    """Ciek nazwany, którego woda płynie przez łączniki (i ewentualnie bezimienne kawałki między nimi), dostaje
    ujście za łącznikami. Łączniki i cieki bez nazwy zachowują własne ujścia."""
    n = 0
    for c in courses:
        if c.name is None or c.id in connectors:
            continue
        cur, path, hit = c.mouth_id, set(), False
        while cur is not None and cur >= 0 and cur not in path and (cur in connectors or courses[cur].name is None):
            path.add(cur)
            hit |= cur in connectors
            cur = courses[cur].mouth_id
        if hit:
            c.mouth_id = cur
            n += 1
    return n


def break_course_cycles(courses: list[Course]) -> int:
    """Rozcina cykle ujść: zrywa najsłabsze ogniwo (łata → większy do mniejszego → dowolne)."""
    succ = np.array([c.mouth_id if (c.mouth_id is not None and c.mouth_id >= 0) else -1 for c in courses],
                    dtype=np.int64)
    rank = {"manual": 3, "p403": 2, "osm": 1, "gap": 0}
    n = 0
    for cyc in find_cycles(succ):
        def weakness(cid):
            c = courses[cid]
            t = courses[c.mouth_id]
            return (rank.get(c.mouth_source, 0), -(c.length_m > t.length_m))
        w = min(cyc, key=weakness)
        courses[w].mouth_id = None
        courses[w].mouth_source = None
        n += 1
    return n


GENERIC_WORDS = frozenset(("rzeka", "rzeczka", "potok", "struga", "strumień", "strumyk", "ciek"))
_WORD = re.compile(r"\w+")


def core_name(name: str | None) -> tuple[str, ...]:
    """Słowa nazwy bez słów rodzajowych i interpunkcji: „Rzeczka Perełka” i „Perełka”, „Potok Kamienny”
    i „Kamienny Potok” są równe. Pusta krotka – nazwa z samych słów rodzajowych („Struga”), nieporównywalna."""
    return tuple(w for w in _WORD.findall((name or "").lower()) if w not in GENERIC_WORDS)


def merge_side_arms(net: Network, courses: list[Course], course_of: np.ndarray,
                    log=print) -> tuple[list[dict], list[dict]]:
    """Boczne koryto jako osobny ciek wpadający do samego siebie (Rzeczka Perełka → Perełka, #24): nazwany ciek
    o nazwie zgodnej (``core_name``) z nazwą ujścia, którego **każdy** początek leży w węźle ujścia – woda od
    niego odchodzi i do niego wraca – staje się jego częścią. Cel zachowuje klucz, nazwę, rodzaj, ujście
    i długość (ramię się do niej nie liczy); inna nazwa ramienia trafia do ``alt_names``.

    Ciek, który ma też początek poza celem, może być prawdziwym dopływem o podobnej nazwie – zostaje. Ujście
    musi wynikać z biegu wody (``osm``/``gap``): przy ``reversed`` „początek” to ujście dopływu narysowanego pod
    prąd. Przebiegi powtarzamy do skutku – ramię ramienia spełnia warunek dopiero po wchłonięciu tego drugiego.
    Zwraca (wchłonięte, pominięte z powodu takiego początku) – listy do raportu."""
    merged: list[dict] = []
    while True:
        done, skipped = _merge_side_arms_pass(net, courses, course_of)
        merged += done
        if not done:
            break
    log(f"boczne koryta wchłonięte przez ciek o tej samej nazwie: {len(merged)} "
        f"({sum(r['km'] for r in merged):.1f} km), pominięte z własnym początkiem: {len(skipped)}")
    return merged, skipped


def _merge_side_arms_pass(net: Network, courses: list[Course],
                          course_of: np.ndarray) -> tuple[list[dict], list[dict]]:
    merged, skipped = [], []
    for c in sorted(courses, key=lambda c: (c.length_m, c.id)):
        if c.foreign or not c.ways or not c.name or c.mouth_id is None or c.mouth_id < 0:
            continue
        if c.mouth_source not in ("osm", "gap"):
            continue
        t = courses[c.mouth_id]
        core = core_name(c.name)
        if t.foreign or not t.ways or not core or core != core_name(t.name) or (c.qid and t.qid and c.qid != t.qid):
            continue
        last_nodes = {int(net.nodes[w][-1]) for w in c.ways}
        starts = {int(net.nodes[w][0]) for w in c.ways} - last_nodes
        on_target = starts & {int(x) for w in t.ways for x in net.nodes[w]}
        if not on_target:
            continue
        lon, lat = net.lonlat[c.ways[0]][0]
        row = {"course": c.id, "name": c.name, "target": t.id, "target_name": t.name,
               "way_id": int(net.way_id[c.ways].min()), "km": round(c.length_m / 1000, 3),
               "lat": round(float(lat), 5), "lon": round(float(lon), 5)}
        if on_target != starts:
            skipped.append(row)
            continue
        merged.append(row)
        for w in c.ways:
            course_of[w] = t.id
        t.ways = list(t.ways) + list(c.ways)
        t.gap_ways = t.gap_ways | set(c.ways)   # bez wpływu na klucz celu
        words = {tuple(_WORD.findall(n.lower())) for n in [t.name] + t.alt_names}
        for a in [c.name] + c.alt_names:
            k = tuple(_WORD.findall(a.lower()))
            if k not in words:
                words.add(k)
                t.alt_names.append(a)
        if "bdot" in (c.name_source or ""):   # podpis GUGiK
            if t.name_source == "osm":
                t.name_source = "osm+bdot"
            else:
                t.gugik = True
        t.gugik |= c.gugik
        t.mphp_id = t.mphp_id or c.mphp_id
        for o in courses:
            if o.mouth_id == c.id:
                o.mouth_id = t.id
        # puste pola, żeby kolejne kroki (stacje, klucze, ujścia do morza) nie trafiły na wchłonięty ciek
        c.ways, c.gap_ways, c.length_m, c.alt_names = [], set(), 0.0, []
        c.name = c.name_source = c.qid = c.mphp_id = c.rel_id = None
        c.mouth_id = c.mouth_source = c.exit_way = c.alt_exit = None
        c.merged_into = t.id
    return merged, skipped


def chain(courses: list[Course], cid: int, limit: int = 200) -> tuple[list[int], int | None]:
    """Łańcuch ujść od cieku ``cid``: (lista id cieków, kod morza albo None gdy urwany)."""
    out = [cid]
    cur = courses[cid].mouth_id
    seen = {cid}
    while cur is not None and len(out) < limit:
        if cur < 0:
            return out, cur
        if cur in seen:
            return out, None
        seen.add(cur)
        out.append(cur)
        cur = courses[cur].mouth_id
    return out, None


def assign_keys(courses: list[Course], net: Network) -> None:
    """Stabilny klucz: QID → ``r<relacja>`` → ``w<najmniejszy id odcinka OSM>`` (nazwane) → dla cieków z samych
    rowów BDOT10k ``p<PRNG>`` → ``b<najmniejszy LOKALNYID>`` → NULL (bezimienne)."""
    used: set[str] = set()
    order = sorted(courses, key=lambda c: -c.length_m)
    for c in order:
        cands = []
        if c.foreign and c.key:
            cands.append(c.key)
        if c.qid:
            cands.append(c.qid)
        if c.rel_id is not None:
            cands.append(f"r{c.rel_id}")
        own = [w for w in c.ways if w not in c.gap_ways]   # klucz bez przepustów dołączonych w #18
        if c.name and own:
            ids = net.way_id[own]
            if (ids > 0).any():   # najmniejszy id odcinka OSM – rowy z BDOT10k (ujemne id) pomijamy
                cands.append(f"w{int(ids[ids > 0].min())}")
            else:   # tylko rowy z BDOT10k (ujemne id): klucz z PRNG, inaczej z najmniejszego LOKALNYID (#7)
                prng = sorted({net.tags[w].get("bdot:prng") for w in own} - {None})
                if prng:
                    cands.append(f"p{prng[0]}")
                lids = sorted({net.tags[w].get("bdot:id") for w in own} - {None})
                if lids:
                    cands.append("b" + lids[0].replace("-", "").lower())
        c.key = next((k for k in cands if k not in used), None)
        if c.key:
            used.add(c.key)


def sea_name(code: int) -> str:
    return SEA_NAMES[code]

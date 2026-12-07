"""Schemat 2, część 2: źródła i wodospady (projekt źródeł § 2–3, D1–D6).

Wejście: lista ``points`` z wyciągu (węzły i drogi ``natural=spring`` / ``waterway=waterfall`` z tagami), sieć
odcinków z topologią i ciekami. Kroki (``build_points``):

1. tylko obiekty w granicy Polski (bez bufora);
2. **źródła** – klasy powiązania (§ 2.3): R1 – wspólny węzeł z początkiem cieku (pierwszy węzeł odcinka, do
   którego nie wpływa żaden inny odcinek), R2 – ≤ ``SOURCE_M`` (25 m) od początku cieku, R3 – ≤ 25 m od cieku
   poza początkiem, R4 – dalej. **Odsiew techniczny** (``amenity``, ``man_made`` poza ``spring_box``,
   ``tourism=artwork``, ``building``, ``religion``, ``historic`` kapliczka/krzyż/pomnik/``yes``, ``waterway``);
   ``drinking_water`` nie ma znaczenia. R1/R2 po odsiewie → ``role=source`` (także bezimienne – tylko „Jesteś
   przy”, ``key = NULL``); R3/R4 tylko z QID klasy „źródło” → ``role=near``; reszta nie trafia do bazy;
3. **wodospady** – wspólny węzeł z odcinkiem albo najbliższy odcinek ≤ 25 m (``role=on``); dalej – bez cieku
   (``role=none``). Odsiew nazw technicznych (zapora, jaz, stopień, próg, fontanna, młyn, ujście, elektrownia,
   kopalnia), chyba że nazwa zawiera „wodospad”, „kaskad”, „siklaw” albo „wodogrzmot”;
4. **scalanie**: ten sam QID albo ta sama nazwa ≤ ``MERGE_M`` (300 m) → jeden punkt (nazwa z etykiety Wikidata
   albo tytułu plwiki, nazwy węzłów w ``alt_names``, położenie – węzeł najbliżej środka);
5. **Wikidata**: tag ``wikidata`` tylko, gdy ``P31`` jest podklasą źródła (z wywierzyskiem) albo wodospadu;
   bez tagu – etykieta lub alias = nazwa i P625 ≤ ``WD_MATCH_M`` (150 m); przy wątpliwości brak QID. Wysokość:
   Wikidata P2048, potem OSM ``height`` (D4);
6. ``course_m`` – odległość wzdłuż cieku do jego wyjścia; ``main_source`` – źródło głównego początku cieku
   (największe ``course_m`` wśród źródeł cieku).
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np
import shapely
from shapely import STRtree

from .network import norm_name

SOURCE_M = 25.0
LINE_M = 25.0
NEAR_R4_M = 250.0
MERGE_M = 300.0
WD_MATCH_M = 150.0
TECH_NAME = re.compile(r"zapor|jaz\b|jazu|stopie|stopni|próg|progi|fontann|młyn|ujści|elektrown|kopalni", re.I)
FALL_NAME = re.compile(r"wodospad|kaskad|siklaw|wodogrzm", re.I)
HISTORIC_BAD = {"wayside_shrine", "wayside_cross", "memorial", "yes"}
CLASS_CODE = {"R1": 1, "R2": 2, "R3": 3, "R4": 4}


@dataclass
class Point:
    kind: str
    name: str | None
    alt_names: list[str]
    tags: dict
    osm_type: str
    osm_id: int
    osm_ids: list[str]
    x: float
    y: float
    lon: float
    lat: float
    nodes: list[int]
    qid: str | None = None
    qid_how: str | None = None
    key: str | None = None
    plwiki_title: str | None = None
    height_m: float | None = None
    height_source: str | None = None
    course_id: int | None = None
    role: str = "none"
    main_source: int = 0
    course_m: float | None = None
    link_m: float | None = None
    way: int | None = None
    cls: str | None = None
    id: int = 0
    members_ll: list = field(default_factory=list)   # (lon, lat) wszystkich węzłów scalonego punktu


@dataclass
class PointResult:
    points: list[Point] = field(default_factory=list)
    summaries: dict[int, tuple] = field(default_factory=dict)
    images: dict[int, dict] = field(default_factory=dict)
    stats: dict = field(default_factory=dict)
    review: dict = field(default_factory=dict)


def _tech_spring(t: dict) -> str | None:
    if t.get("amenity"):
        return f"amenity={t['amenity']}"
    if t.get("man_made") and t["man_made"] != "spring_box":
        return f"man_made={t['man_made']}"
    if t.get("tourism") == "artwork":
        return "tourism=artwork"
    if t.get("building"):
        return "building"
    if t.get("religion"):
        return "religion"
    if t.get("historic") in HISTORIC_BAD:
        return f"historic={t['historic']}"
    if t.get("waterway"):
        return f"waterway={t['waterway']}"
    return None


def _names(t: dict) -> tuple[str | None, list[str]]:
    name = " ".join((t.get("name:pl") or t.get("name") or "").split()) or None
    alts = []
    for k in ("name", "alt_name", "official_name"):
        for v in (t.get(k) or "").split(";"):
            v = " ".join(v.split())
            if v and v != name and v not in alts:
                alts.append(v)
    return name, alts


def _num(v) -> float | None:
    m = re.search(r"(\d+(?:[.,]\d+)?)", str(v or ""))
    return float(m.group(1).replace(",", ".")) if m else None


def downstream(net, links, course_of) -> np.ndarray:
    """Odległość od końca odcinka do wyjścia jego cieku (po następnikach w tym samym cieku)."""
    n = len(net)
    down = np.full(n, np.nan)
    succ, length = links.succ, net.length
    for w0 in range(n):
        if not np.isnan(down[w0]):
            continue
        path, onpath, w = [], set(), w0
        while True:
            path.append(w)
            onpath.add(w)
            s = int(succ[w])
            if s < 0 or course_of[s] != course_of[w] or s in onpath:
                down[w] = 0.0
                path.pop()
                break
            if not np.isnan(down[s]):
                break
            w = s
        for q in reversed(path):
            s = int(succ[q])
            down[q] = down[s] + length[s]
    return down


def _remaining(net, w: int, x: float, y: float, node: int | None) -> float:
    xy = net.xy[w]
    if node is not None:
        nodes = net.nodes[w]
        hit = np.flatnonzero(nodes == node)
        if len(hit):
            i = int(hit[0])
            seg = np.hypot(*np.diff(xy[i:], axis=0).T)
            return float(seg.sum())
    line = shapely.linestrings(xy)
    return float(net.length[w]) - float(shapely.line_locate_point(line, shapely.points(x, y)))


def build_points(st, data: dict, log=print) -> PointResult:
    import time
    from .pipeline import transformers
    t0 = time.monotonic()
    res = PointResult()
    raw = data.get("points") or []
    if not raw:
        return res
    fwd, _ = transformers()
    net, links, course_of, courses = st.net, st.links, st.course_of, st.courses
    lon = np.array([p["lon"] for p in raw])
    lat = np.array([p["lat"] for p in raw])
    inside = np.ones(len(raw), bool)
    if st.boundary is not None:
        shapely.prepare(st.boundary)
        inside = shapely.contains_xy(st.boundary, lon, lat)
    x, y = fwd.transform(lon, lat)
    pts: list[Point] = []
    for i, p in enumerate(raw):
        if not inside[i]:
            continue
        t = p["tags"]
        kind = "waterfall" if t.get("waterway") == "waterfall" else ("spring" if t.get("natural") == "spring" else None)
        if kind is None:
            continue
        name, alts = _names(t)
        pts.append(Point(kind, name, alts, t, p["type"], int(p["id"]), [p["type"] + str(p["id"])], float(x[i]),
                         float(y[i]), float(p["lon"]), float(p["lat"]), list(p["nodes"])))
    res.review.update({"spring_rejected": [], "waterfall_rejected": [], "qid_rejected": [], "qid_name": []})

    # indeks węzłów i początki cieków
    ids, way, pos, last = net.node_index()

    def ways_at(node):
        a = np.searchsorted(ids, node, "left")
        b = np.searchsorted(ids, node, "right")
        return [(int(way[k]), int(pos[k]), bool(last[k])) for k in range(a, b)]

    def is_start(node):
        at = ways_at(node)
        return bool(at) and all(p == 0 for _, p, _ in at), at
    firsts = np.array([a[0] for a in net.xy])
    start_ways = []
    for w in range(len(net)):
        ok, _ = is_start(int(net.nodes[w][0]))
        if ok:
            start_ways.append(w)
    start_ways = np.array(start_ways, dtype=np.int64)
    start_tree = STRtree(shapely.points(firsts[start_ways]))
    lines = np.array([shapely.linestrings(a) for a in net.xy], dtype=object)
    line_tree = STRtree(lines)
    down = downstream(net, links, course_of)

    def nearest_line(px, py, maxd):
        pt = shapely.points(px, py)
        cand = line_tree.query(pt, predicate="dwithin", distance=maxd)
        if not len(cand):
            return None, None
        d = shapely.distance(lines[cand], pt)
        k = int(np.argmin(d))
        return int(cand[k]), float(d[k])

    kept: list[Point] = []
    for p in pts:
        pt = shapely.points(p.x, p.y)
        if p.kind == "spring":
            cls, w, node, dist = None, None, None, None
            for nd in p.nodes:
                ok, at = is_start(nd)
                if ok:
                    cls, w, node, dist = "R1", at[0][0], nd, 0.0
                    break
            if cls is None:
                cand = start_tree.query(pt, predicate="dwithin", distance=SOURCE_M)
                if len(cand):
                    d = shapely.distance(shapely.points(firsts[start_ways[cand]]), pt)
                    k = int(np.argmin(d))
                    cls, w, dist = "R2", int(start_ways[cand[k]]), float(d[k])
                    node = int(net.nodes[w][0])
            if cls is None:
                w, dist = nearest_line(p.x, p.y, LINE_M)
                cls = "R3" if w is not None else "R4"
            p.cls = cls
            tech = _tech_spring(p.tags)
            if cls in ("R1", "R2"):
                if tech:
                    res.review["spring_rejected"].append((p.name, p.osm_ids[0], cls, tech))
                    continue
                p.role, p.way, p.link_m = "source", w, round(dist, 1)
                p.course_id = int(course_of[w])
                p.course_m = round(float(net.length[w]) + float(down[w]), 1)
            else:
                if cls == "R4":
                    w, dist = nearest_line(p.x, p.y, NEAR_R4_M)
                p.way, p.link_m = w, (round(dist, 1) if dist is not None else None)
                p.role = "candidate_near"     # rozstrzygane po Wikidata (QID klasy „źródło”)
            kept.append(p)
        else:
            if p.name and TECH_NAME.search(p.name) and not FALL_NAME.search(p.name):
                res.review["waterfall_rejected"].append((p.name, p.osm_ids[0]))
                continue
            w, node, dist = None, None, None
            for nd in p.nodes:
                at = ways_at(nd)
                if at:
                    w, node, dist = at[0][0], nd, 0.0
                    break
            if w is None:
                w, dist = nearest_line(p.x, p.y, LINE_M)
            if w is not None:
                p.role, p.way, p.link_m = "on", w, round(dist, 1)
                p.course_id = int(course_of[w])
                p.course_m = round(_remaining(net, w, p.x, p.y, node) + float(down[w]), 1)
            kept.append(p)

    # Wikidata
    wd = st.ctx.shared.get("wdfeatures")
    if wd is not None and wd.ok:
        tagq = [(p.tags.get("wikidata") or "").strip() for p in kept]
        wd.ensure([q for q in tagq if q])
        cls_kind = {"spring": wd.classes("spring"), "waterfall": wd.classes("waterfall")}
        by_name: dict[str, dict[str, set[str]]] = {"spring": defaultdict(set), "waterfall": defaultdict(set)}
        for kind in ("spring", "waterfall"):
            for q in wd.poland(kind):
                e = wd.item(q)
                if e.get("coords"):
                    for n in [e.get("label")] + list(e.get("aliases", [])):
                        k = norm_name(n)
                        if k:
                            by_name[kind][k].add(q)
        for p, q in zip(kept, tagq):
            if re.fullmatch(r"Q\d+", q or ""):
                if cls_kind[p.kind] & set(wd.item(q).get("classes", [])):
                    p.qid, p.qid_how = q, "osm"
                else:
                    res.review["qid_rejected"].append((p.name, p.osm_ids[0], q, wd.item(q).get("classes", [])))
            elif p.name:
                cands = set()
                for n in [p.name] + p.alt_names:
                    k = norm_name(n)
                    if k:
                        cands |= by_name[p.kind].get(k, set())
                near = []
                for c in cands:
                    ll = np.array(wd.item(c)["coords"], dtype=float)
                    cx, cy = fwd.transform(ll[:, 1], ll[:, 0])
                    if float(np.hypot(cx - p.x, cy - p.y).min()) <= WD_MATCH_M:
                        near.append(c)
                if len(near) == 1:
                    p.qid, p.qid_how = near[0], "name"
    # R3/R4 źródła: tylko z QID klasy „źródło” (D2)
    final: list[Point] = []
    for p in kept:
        if p.role == "candidate_near":
            if p.qid:
                p.role = "near" if p.way is not None else "none"
                p.course_id = int(course_of[p.way]) if p.way is not None else None
                if p.way is not None:
                    p.course_m = round(_remaining(net, p.way, p.x, p.y, None) + float(down[p.way]), 1)
            else:
                continue
        final.append(p)
    # scalanie: ten sam QID albo ta sama nazwa ≤ 300 m
    merged: list[Point] = []
    groups: list[list[Point]] = []
    by_q: dict[str, int] = {}
    for p in sorted(final, key=lambda p: (p.kind, p.osm_ids[0])):
        gi = None
        if p.qid and p.qid in by_q:
            gi = by_q[p.qid]
        elif p.name:
            for k, g in enumerate(groups):
                h = g[0]
                if h.kind == p.kind and any(norm_name(m.name) == norm_name(p.name) and
                                            np.hypot(m.x - p.x, m.y - p.y) <= MERGE_M for m in g):
                    gi = k
                    break
        if gi is None:
            groups.append([p])
            gi = len(groups) - 1
        else:
            groups[gi].append(p)
        if p.qid:
            by_q.setdefault(p.qid, gi)
    for g in groups:
        if len(g) == 1:
            merged.append(g[0])
            continue
        cx, cy = np.mean([m.x for m in g]), np.mean([m.y for m in g])
        main = min(g, key=lambda m: (m.role not in ("source", "on"), np.hypot(m.x - cx, m.y - cy)))
        qid = next((m.qid for m in g if m.qid), None)
        main.qid = qid
        main.qid_how = next((m.qid_how for m in g if m.qid), None)
        alts = []
        for m in g:
            for n in [m.name] + m.alt_names:
                if n and n not in alts:
                    alts.append(n)
        main.alt_names = alts
        main.osm_ids = [i for m in g for i in m.osm_ids]
        main.members_ll = [(m.lon, m.lat) for m in g]
        main.height_m = None
        hs = [_num(m.tags.get("height")) for m in g if _num(m.tags.get("height"))]
        if hs:
            main.tags = {**main.tags, "height": str(max(hs))}
        merged.append(main)
    # nazwa z Wikidata dla scalonych / tytuł plwiki; wysokość; klucz
    seen_q = set()
    for p in merged:
        e = wd.item(p.qid) if (wd is not None and p.qid) else {}
        if p.qid and len(p.osm_ids) > 1:
            n = e.get("label") or e.get("plwiki")
            if n:
                if p.name and p.name != n and p.name not in p.alt_names:
                    p.alt_names.insert(0, p.name)
                p.name = n
        p.alt_names = [a for a in p.alt_names if a != p.name]
        p.plwiki_title = e.get("plwiki")
        if e.get("height_m"):
            p.height_m, p.height_source = round(float(e["height_m"]), 1), "wikidata"
        elif _num(p.tags.get("height")):
            p.height_m, p.height_source = _num(p.tags.get("height")), "osm"
        if p.qid and p.qid not in seen_q:
            p.key = p.qid
            seen_q.add(p.qid)
        elif p.name:
            p.key = ("n" if p.osm_type == "n" else "wp") + str(p.osm_id)
        if p.qid_how == "name":
            res.review["qid_name"].append((p.name, p.osm_ids[0], p.qid, e.get("label")))
    # źródło głównego początku cieku
    best: dict[int, Point] = {}
    for p in merged:
        if p.kind == "spring" and p.role == "source" and p.course_id is not None:
            b = best.get(p.course_id)
            if b is None or (p.course_m or 0) > (b.course_m or 0):
                best[p.course_id] = p
    for p in best.values():
        p.main_source = 1
    for i, p in enumerate(merged, start=1):
        p.id = i
    res.points = merged
    # wstępy i zdjęcia
    opts = st.ctx.options
    if not opts.get("no_wikipedia") and wd is not None and wd.ok:
        from .enrichers.wdfeatures import summaries_and_images
        from .enrichers.wikipedia import image_overrides
        titled = [p for p in merged if p.key and p.plwiki_title]
        files = {} if opts.get("no_images") else \
            {p.id: wd.item(p.qid).get("image") for p in merged if p.key and p.qid and wd.item(p.qid).get("image")}
        sums, imgs = summaries_and_images([p.plwiki_title for p in titled], list(files.values()),
                                          opts.get("work", "work"), bool(opts.get("offline")),
                                          image_overrides(opts.get("image_overrides")), log)
        for p in titled:
            s = sums.get(p.plwiki_title) or {}
            if s.get("text"):
                res.summaries[p.id] = (s["text"], s.get("title") or p.plwiki_title, s.get("revision"))
        for pid, f in files.items():
            if f in imgs:
                res.images[pid] = imgs[f]
    named_falls = [p for p in merged if p.kind == "waterfall" and p.name]
    res.stats = {
        "points": len(merged),
        "springs": sum(1 for p in merged if p.kind == "spring"),
        "springs_named": sum(1 for p in merged if p.kind == "spring" and p.name),
        "springs_source": sum(1 for p in merged if p.kind == "spring" and p.role == "source"),
        "springs_near": sum(1 for p in merged if p.kind == "spring" and p.role == "near"),
        "springs_main": sum(p.main_source for p in merged),
        "spring_classes": {c: sum(1 for p in pts if p.kind == "spring" and p.cls == c) for c in CLASS_CODE},
        "waterfalls": sum(1 for p in merged if p.kind == "waterfall"),
        "waterfalls_named": len(named_falls),
        "waterfalls_named_on_course": sum(1 for p in named_falls if p.course_id is not None and (p.link_m or 0) <= LINE_M),
        "qid_osm": sum(1 for p in merged if p.qid_how == "osm"), "qid_name": sum(1 for p in merged if p.qid_how == "name"),
        "spring_rejected": len(res.review["spring_rejected"]),
        "waterfall_rejected": len(res.review["waterfall_rejected"]),
        "summaries": len(res.summaries), "images": len(res.images), "seconds": round(time.monotonic() - t0),
    }
    log("punkty: " + ", ".join(f"{k}={v}" for k, v in res.stats.items()))
    return res

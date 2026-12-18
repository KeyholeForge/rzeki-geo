"""Przebieg ETL od wyniku ``extract`` do gotowych cieków z ujściami (wejście dla ``build``)."""
from __future__ import annotations

import csv
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import shapely
from pyproj import Transformer
from shapely import STRtree

from . import courses as C
from . import enrich as E
from . import extract
from .network import Network
from .topology import Links, patch_gaps, topo_successors

PIECE_CELL_M = 2000.0   # siatka cięcia poligonów rzecznych (kawałki do R*Tree)
SIMPLIFY_M = 3.0


@dataclass
class State:
    net: Network
    links: Links
    courses: list[C.Course]
    course_of: np.ndarray
    pieces: np.ndarray            # kawałki poligonów rzecznych (metry)
    piece_course: np.ndarray      # id cieku albo -1
    boundary: object | None       # granica PL (lon/lat)
    osm_timestamp: str | None
    to_lonlat: Transformer
    ctx: E.EnrichContext
    inside: np.ndarray            # bool: środek odcinka w granicach Polski (do miar jakości i przycięcia bazy)
    stats: dict = field(default_factory=dict)
    waters: object | None = None  # waters.WaterResult (schemat 2)
    points: object | None = None  # points.PointResult (schemat 2)


def transformers():
    fwd = Transformer.from_crs("EPSG:4326", "EPSG:2180", always_xy=True)
    inv = Transformer.from_crs("EPSG:2180", "EPSG:4326", always_xy=True)
    return fwd, inv


def _to_xy(fwd):
    def f(coords):
        x, y = fwd.transform(coords[:, 0], coords[:, 1])
        return np.column_stack([x, y])
    return f


def river_pieces(areas, fwd, log=print):
    """Poligony rzeczne → kawałki w siatce ``PIECE_CELL_M`` (metry, uproszczone 3 m)."""
    polys = [shapely.from_wkb(a["wkb"]) for a in areas if a["river"]]
    polys = shapely.transform(np.array(polys, dtype=object), _to_xy(fwd))
    polys = shapely.make_valid(shapely.simplify(polys, SIMPLIFY_M, preserve_topology=True))
    out = []
    for g in polys:
        if g is None or g.is_empty:
            continue
        x0, y0, x1, y1 = g.bounds
        i0, j0 = int(x0 // PIECE_CELL_M), int(y0 // PIECE_CELL_M)
        i1, j1 = int(x1 // PIECE_CELL_M), int(y1 // PIECE_CELL_M)
        if i0 == i1 and j0 == j1:
            parts = [g]
        else:
            boxes = [shapely.box(i * PIECE_CELL_M, j * PIECE_CELL_M, (i + 1) * PIECE_CELL_M, (j + 1) * PIECE_CELL_M)
                     for i in range(i0, i1 + 1) for j in range(j0, j1 + 1)]
            parts = list(shapely.intersection(g, np.array(boxes, dtype=object)))
        for p in parts:
            for q in shapely.get_parts(p):
                if q.geom_type == "Polygon" and q.area > 1.0:
                    out.append(q)
                elif q.geom_type in ("MultiPolygon", "GeometryCollection"):
                    out += [r for r in shapely.get_parts(q) if r.geom_type == "Polygon" and r.area > 1.0]
    pieces = np.array(out, dtype=object)
    if not len(pieces):
        pieces = np.zeros(0, dtype=object)
    log(f"poligony rzeczne: {len(polys)} → {len(pieces)} kawałków")
    return pieces


def piece_main_way(net: Network, pieces, lines=None):
    """Dla każdego kawałka: odcinek o najdłuższym przebiegu w kawałku (–1, gdy brak)."""
    if lines is None:
        lines = np.array([shapely.linestrings(a) for a in net.xy], dtype=object)
    main = np.full(len(pieces), -1, dtype=np.int64)
    if not len(pieces):
        return main
    tree = STRtree(lines)
    pi, li = tree.query(pieces, predicate="intersects")
    L = shapely.length(shapely.intersection(lines[li], pieces[pi]))
    best = np.zeros(len(pieces))
    for p, w, l in zip(pi, li, L):
        if l > best[p]:
            best[p] = l
            main[p] = w
    return main


def merge_touching(polys, tol: float = 10.0, log=print):
    """Łączy stykające się poligony wód (≤ ``tol`` m) w zespoły – jezioro bywa narysowane jako kilka poligonów
    (zatoki, części), a rzeka wpływa do jednego, wypływa z innego."""
    polys = np.asarray(polys, dtype=object)
    tree = STRtree(polys)
    a, b = tree.query(polys, predicate="dwithin", distance=tol)
    parent = np.arange(len(polys))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i, j in zip(a, b):
        if i < j:
            ri, rj = find(i), find(j)
            if ri != rj:
                parent[rj] = ri
    roots = np.array([find(i) for i in range(len(polys))])
    groups: dict[int, list[int]] = {}
    for i, r in enumerate(roots):
        groups.setdefault(int(r), []).append(i)
    out = []
    for g in groups.values():
        if len(g) == 1:
            out.append(polys[g[0]])
        else:
            out.append(shapely.union_all(shapely.buffer(polys[g], tol / 2)))
    log(f"jeziora: {len(polys)} poligonów → {len(out)} zespołów")
    return np.array(out, dtype=object)


def load_zones(path: Path):
    if not path.exists():
        return []
    rows = csv.DictReader(C._strip_comments(path))
    return [shapely.from_wkt(r["wkt"]) for r in rows]



def apply_name_overrides(net: Network, path: Path, log=print) -> int:
    """``name_overrides.csv`` (``osm,name,note``; ``osm`` = ``way:<id>``) → poprawiona nazwa linii OSM.

    Źródło nazwy zostaje ``osm`` (to poprawka danych OSM, publiczna jak cały plik – ODbL 4.6). Wiersz bez linii
    w wyciągu tylko w logu (OSM mógł już poprawić nazwę albo usunąć linię)."""
    if not path.exists():
        return 0
    idx = {int(w): i for i, w in enumerate(net.way_id)}
    n = 0
    with path.open(encoding="utf-8") as f:
        for r in csv.DictReader(line for line in f if not line.startswith("#")):
            ref, name = (r.get("osm") or "").strip(), (r.get("name") or "").strip()
            if not ref.startswith("way:") or not name:
                log(f"name_overrides: pominięty wiersz {r}")
                continue
            i = idx.get(int(ref[4:]))
            if i is None:
                log(f"name_overrides: {ref} nie ma w wyciągu")
                continue
            if net.name[i] != name:
                net.set_name(i, name, "osm")
                n += 1
    log(f"name_overrides: poprawione nazwy {n}")
    return n

def run(work: Path, data_dir: Path, enrichers: list[str] = (), log=print, options: dict | None = None) -> State:
    return run_data(extract.load(work), data_dir, enrichers, log, options)


def run_data(data: dict, data_dir: Path, enrichers: list = (), log=print, options: dict | None = None) -> State:
    """``data`` w formacie wyniku ``extract`` (testy podają dane syntetyczne). ``enrichers``: nazwy modułów
    albo gotowe obiekty modułów/przestrzeni nazw z ``pre_topology``/``pre_chain``/``post_chain``.
    ``options`` trafiają do ``ctx.options`` (ścieżki wejść rozszerzeń, tryb offline)."""
    t0 = time.monotonic()
    fwd, inv = transformers()
    tf = lambda lon, lat: fwd.transform(lon, lat)  # noqa: E731
    net = Network.build(data["ways"], tf)
    bdot_ditch_stats = None
    o = options or {}
    bd_path = o.get("bdot_ditches") or (Path(o["work"]) / "OT_SWRM_L.parquet" if o.get("work") else None)
    if bd_path is not None and not o.get("no_bdot_ditches") and Path(bd_path).exists():
        bd_path = Path(bd_path)
        from . import bdotditch
        extra, bdot_ditch_stats = bdotditch.prepare(bd_path, net, inv, log)
        net = Network.build(data["ways"] + extra, tf)
    log(f"sieć: {len(net)} odcinków, {net.length.sum() / 1000:.0f} km ({time.monotonic() - t0:.0f} s)")
    n_names = apply_name_overrides(net, data_dir / "name_overrides.csv", log)
    ctx = E.EnrichContext(net=net, log=log, options={"data": data_dir, **(options or {})},
                          relations=data["relations"])
    mods = E.load_enrichers([e for e in enrichers if isinstance(e, str)]) + [e for e in enrichers if not isinstance(e, str)]
    if bdot_ditch_stats is not None:
        ctx.add_source("bdot_ditches", name="BDOT10k OT_SWRM_L (GUGiK)", license="bez licencji (art. 40c ust. 5 PGiK)",
                       attribution="Źródło: BDOT10k, PRNG – GUGiK", file=bd_path.name)
    E.run_phase(mods, ctx, "net")

    if options and options.get("oxbow_as_river"):   # awaryjnie: starorzecza jak przed schematem 2 (D7)
        for a in data["areas"]:
            if a["tags"].get("water") == "oxbow":
                a["river"] = True
    pieces = river_pieces(data["areas"], fwd, log)
    lines = np.array([shapely.linestrings(a) for a in net.xy], dtype=object)
    pmain = piece_main_way(net, pieces, lines)
    lake_idx = [i for i, a in enumerate(data["areas"]) if not a["river"]]
    lakes = [shapely.from_wkb(data["areas"][i]["wkb"]) for i in lake_idx]
    lakes = shapely.make_valid(shapely.transform(np.array(lakes, dtype=object), _to_xy(fwd))) if lakes else \
        np.zeros(0, dtype=object)
    polys = [None] * len(data["areas"])   # poligony wód stojących w metrach (krok wód, schemat 2)
    for i, g in zip(lake_idx, lakes):
        polys[i] = g
    lakes = merge_touching(lakes, log=log) if len(lakes) else lakes
    coast = shapely.transform(np.array([shapely.linestrings(c) for c in data["coast"] if len(c) >= 2],
                                       dtype=object), _to_xy(fwd))
    log(f"przygotowanie geometrii: {time.monotonic() - t0:.0f} s")

    links = topo_successors(net)
    log(f"następniki topologiczne: {(links.succ >= 0).sum()} ({time.monotonic() - t0:.0f} s)")
    stats = {"bdot_ditches": bdot_ditch_stats, "name_overrides": n_names, "topology": patch_gaps(net, links, river_pieces=pieces, piece_main=pmain, lakes=lakes,
                                    coast=coast, log=log)}
    log(f"łatanie luk: {time.monotonic() - t0:.0f} s")

    courses, course_of = C.build_courses(net, links, data["relations"], log)
    C.compute_mouths(net, links, courses, course_of)
    foreign, pending = C.load_foreign(data_dir / "foreign_courses.csv", courses)
    locator = C.CourseLocator(net, courses, course_of, tf)
    C.resolve_foreign(pending, locator, log)
    ctx.courses, ctx.course_of, ctx.locator = courses, course_of, locator
    E.run_phase(mods, ctx, "pre")
    n_over = C.load_overrides(data_dir / "course_overrides.csv", locator, foreign, log)
    stats["hints"] = C.apply_hints(courses)
    zones = load_zones(data_dir / "polder_zones.csv")
    stats["polder"] = C.apply_polder_rule(net, courses, zones, log)
    heights = None
    if o.get("work") and not o.get("no_nmt"):   # drugie źródło dla rowów pod prąd ze stykiem T (#26)
        from .nmt import Heights
        area = None
        if data.get("boundary"):
            area = shapely.transform(shapely.from_wkb(data["boundary"]), _to_xy(fwd))
        heights = Heights(o["work"], offline=bool(o.get("offline")), log=log, area=area)
    reversed_ = C.apply_reversed_rule(net, courses, course_of, lines, zones, heights=heights, log=log, stats=stats)
    if heights is not None and stats.get("reversed_nmt", {}).get("candidates"):
        ctx.add_source("nmt", name="NMT – numeryczny model terenu (GUGiK, usługa GetHByPointList)",
                       license="bez licencji (art. 40c ust. 5 PGiK)", attribution="Źródło: NMT – GUGiK")
    stats["reversed"] = sum(1 for r in reversed_ if r["name"])
    stats["reversed_unnamed"] = len(reversed_) - stats["reversed"]
    stats["reversed_list"] = [r for r in reversed_ if r["name"]]   # bezimiennych za dużo na listę w raporcie
    stats["reversed_merged"] = C.merge_reversed_unnamed(net, links, courses, course_of, reversed_, log)
    stats["alt_exits"] = C.apply_alt_exit_rule(net, links, courses, course_of, zones, log)
    stats["connectors_skipped"] = C.skip_connectors(
        courses, C.load_connectors(data_dir / "chain_connectors.csv", locator, log))
    stats["course_cycles"] = C.break_course_cycles(courses)
    stats["side_arms"], stats["side_arms_skipped"] = C.merge_side_arms(net, courses, course_of, log)
    C.assign_keys(courses, net)
    E.run_phase(mods, ctx, "post")
    log(f"cieki gotowe: poprawek {n_over}, wskazówki {stats['hints']}, cykle {stats['course_cycles']} "
        f"({time.monotonic() - t0:.0f} s)")

    piece_course = np.where(pmain >= 0, course_of[np.maximum(pmain, 0)], -1)
    boundary = shapely.from_wkb(data["boundary"]) if data.get("boundary") else None
    mid = np.array([a[len(a) // 2] for a in net.lonlat])
    if boundary is not None:
        shapely.prepare(boundary)
        inside = shapely.contains_xy(boundary, mid[:, 0], mid[:, 1])
    else:
        inside = np.ones(len(net), bool)
    st = State(net, links, courses, course_of, pieces, piece_course, boundary, data.get("osm_timestamp"),
               inv, ctx, inside, stats)
    opts = ctx.options
    if not (opts.get("no_waters") and opts.get("no_points")):
        use_wd = any(getattr(m, "__name__", "") == "rzeki_geo.enrichers.wikidata" for m in mods)
        if use_wd and not opts.get("no_wikidata") and "wdfeatures" not in ctx.shared:
            from .enrichers.wdfeatures import Features
            ctx.shared["wdfeatures"] = Features(opts.get("work", "work"), offline=bool(opts.get("offline")),
                                                refresh=bool(opts.get("refresh")), log=log)
        if not opts.get("no_waters"):
            from .waters import build_waters
            st.waters = build_waters(st, data, polys, log)
        if not opts.get("no_points"):
            from .points import build_points
            st.points = build_points(st, data, log)
        wdf = ctx.shared.get("wdfeatures")
        if wdf is not None and wdf.ok:
            ctx.add_source("wikidata", name="Wikidata", license="CC0 1.0", attribution="Wikidata (CC0)")
            stats["wdfeatures_queries"] = wdf.queries
        log(f"wody i punkty: {time.monotonic() - t0:.0f} s")
    return st

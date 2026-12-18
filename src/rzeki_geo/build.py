"""Krok 6 ETL: zapis bazy ``geo-RRRRMMDD.db`` (schemat § 4.1 architektury v4; schemat 2 – projekt jezior § 5.1
i projekt źródeł § 4.1, zmiana tylko dodająca).

Tabele::

    meta(key PK, value)
    course(id PK, key UNIQUE, name, alt_names /*JSON*/, kind, mouth_id, qid, plwiki_title, length_km,
           name_source, mouth_source, mphp_id)
    summary(course_id PK, text, plwiki_title, revision)
    image(course_id PK, url, width, height, page, title, author, license, license_url)
    frag(id PK, course_id, flags, geom BLOB)  + frag_idx USING rtree(id, min_lon, max_lon, min_lat, max_lat)
    water_poly(id PK, course_id, geom BLOB)   + water_poly_idx USING rtree(...)
    course_station(course_id, station_id, distance_m, on_course)

Schemat 2 (dodane tabele; etap 1b – część morska: ``marine``, ``parent_id``, ``part_label``, ``area_pl_ha``,
``water_mouth``, ``coast``)::

    water(id PK, key UNIQUE, name, alt_names, kind, area_ha, area_source, area_osm_ha, qid, plwiki_title,
          name_source, outflow_course_id, osm_type, osm_id, prng_id, marine, parent_id, part_label, area_pl_ha,
          year, bbox_min_lon, bbox_max_lon, bbox_min_lat, bbox_max_lat)
    water_poly2(id PK, water_id, flags, geom BLOB) + water_poly2_idx USING rtree
    water_course(water_id, course_id, role)          -- in | out | through | mouth
    water_mouth(course_id PK, water_id, lon, lat)    -- koniec cieku przy akwenie morskim („Uchodzą tu”, D11)
    water_station(water_id, station_id, distance_m, lon, lat)
    coast(id PK, geom BLOB) + coast_idx USING rtree  -- linia brzegu morza (odległość „od brzegu”)
    water_dam(water_id PK, name, qid, osm_type, osm_id, river_course_id, year, year_src, height_m, height_src,
              plwiki_title, link)
    water_summary(water_id PK, …) / water_image(water_id PK, …)   -- jak summary / image
    point(id PK, key UNIQUE, kind, name, alt_names, qid, plwiki_title, height_m, height_source, course_id, role,
          main_source, course_m, link_m, frag_id, lon, lat /*int 1e-5°*/, osm_type, osm_id, osm_ids, flags)
          + point_idx USING rtree
    point_summary(point_id PK, …) / point_image(point_id PK, …)

``water_poly2.flags``: bit 0 – kawałek ma krawędzie cięcia siatką 0,02° (leżą na liniach siatki; lookup pomija
je w odległości do brzegu); bit 1 – kawałek akwenu morskiego (odległość od brzegu liczona do linii brzegu z tabeli
``coast``, bo zewnętrzna krawędź akwenu „Morze” to granica morza terytorialnego). ``point.flags``: bity 0–2 – klasa powiązania
źródła (1 R1, 2 R2, 3 R3, 4 R4; 0 – wodospad).

``frag.flags``: bit 0 – odcinek podziemny (``tunnel=*``, ``covered=yes``, ``location=underground``);
bit 1 – środek fragmentu leży w poligonie rzecznym; bity 2–4 – rodzaj odcinka OSM (indeks w
``network.KINDS``: 0 river, 1 stream, 2 canal, 3 ditch, 4 drain); bit 5 – geometria z BDOT10k ``OT_SWRM_L`` (rów
bez odpowiednika w OSM, #7). ``course.geom_source``: ``bdot`` – cały ciek z rowów BDOT10k, ``osm+bdot`` – część,
``NULL`` – OSM. Kodowanie geometrii: ``encoding``.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import sqlite3
import subprocess
import time
from pathlib import Path

import numpy as np
import shapely
from shapely import STRtree

from . import encoding as enc
from .network import KIND_CODE

F_BDOT = 32   # frag.flags bit 5: geometria z BDOT10k OT_SWRM_L
from .pipeline import SIMPLIFY_M, State
from .quality import measure

SCHEMA_VERSION = 2
FRAG_MAX_M = 500.0
BORDER_KEEP_M = 3000.0      # odcinki do 3 km za granicą zostają (mapka przy granicy)
BOUNDARY_BUFFER_M = 500.0   # punkt ≤ 500 m za granicą nie jest jeszcze „poza Polską” (rzeki graniczne)
ATTRIBUTION = ("Zawiera informacje z OpenStreetMap (© współtwórcy OpenStreetMap) udostępniane na licencji ODbL 1.0 "
               "– https://www.openstreetmap.org/copyright. Metoda budowy bazy: publiczne repozytorium rzeki-geo.")

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE course(
    id INTEGER PRIMARY KEY,
    key TEXT UNIQUE,
    name TEXT,
    alt_names TEXT,
    kind TEXT NOT NULL,
    mouth_id INTEGER,
    qid TEXT,
    plwiki_title TEXT,
    length_km REAL,
    name_source TEXT,
    mouth_source TEXT,
    mphp_id TEXT,
    geom_source TEXT,
    gugik INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE summary(course_id INTEGER PRIMARY KEY, text TEXT NOT NULL, plwiki_title TEXT, revision INTEGER);
CREATE TABLE image(course_id INTEGER PRIMARY KEY, url TEXT NOT NULL, width INTEGER, height INTEGER, page TEXT NOT NULL,
                   title TEXT, author TEXT, license TEXT NOT NULL, license_url TEXT);
CREATE TABLE frag(id INTEGER PRIMARY KEY, course_id INTEGER NOT NULL, flags INTEGER NOT NULL, geom BLOB NOT NULL);
CREATE VIRTUAL TABLE frag_idx USING rtree(id, min_lon, max_lon, min_lat, max_lat);
CREATE TABLE water_poly(id INTEGER PRIMARY KEY, course_id INTEGER NOT NULL, geom BLOB NOT NULL);
CREATE VIRTUAL TABLE water_poly_idx USING rtree(id, min_lon, max_lon, min_lat, max_lat);
CREATE TABLE course_station(course_id INTEGER NOT NULL, station_id TEXT NOT NULL, distance_m REAL,
                            on_course INTEGER NOT NULL);
CREATE TABLE water(
    id INTEGER PRIMARY KEY,
    key TEXT UNIQUE,
    name TEXT,
    alt_names TEXT,
    kind TEXT NOT NULL,
    area_ha REAL,
    area_source TEXT,
    area_osm_ha REAL,
    qid TEXT,
    plwiki_title TEXT,
    name_source TEXT,
    outflow_course_id INTEGER,
    osm_type TEXT,
    osm_id INTEGER,
    prng_id TEXT,
    marine INTEGER NOT NULL DEFAULT 0,
    parent_id INTEGER,
    part_label TEXT,
    area_pl_ha REAL,
    year INTEGER,
    bbox_min_lon INTEGER, bbox_max_lon INTEGER, bbox_min_lat INTEGER, bbox_max_lat INTEGER  -- 1e-5° jak geometria
);
CREATE TABLE water_poly2(id INTEGER PRIMARY KEY, water_id INTEGER NOT NULL, flags INTEGER NOT NULL, geom BLOB NOT NULL);
CREATE VIRTUAL TABLE water_poly2_idx USING rtree(id, min_lon, max_lon, min_lat, max_lat);
CREATE TABLE water_course(water_id INTEGER NOT NULL, course_id INTEGER NOT NULL, role TEXT NOT NULL);
CREATE TABLE water_mouth(course_id INTEGER PRIMARY KEY, water_id INTEGER NOT NULL, lon REAL, lat REAL);
CREATE TABLE water_station(water_id INTEGER NOT NULL, station_id TEXT NOT NULL, distance_m REAL, lon REAL, lat REAL);
CREATE TABLE coast(id INTEGER PRIMARY KEY, geom BLOB NOT NULL);
CREATE VIRTUAL TABLE coast_idx USING rtree(id, min_lon, max_lon, min_lat, max_lat);
CREATE TABLE water_dam(water_id INTEGER PRIMARY KEY, name TEXT, qid TEXT, osm_type TEXT, osm_id INTEGER,
                       river_course_id INTEGER, year INTEGER, year_src TEXT, height_m REAL, height_src TEXT,
                       plwiki_title TEXT, link TEXT NOT NULL);
CREATE TABLE water_summary(water_id INTEGER PRIMARY KEY, text TEXT NOT NULL, plwiki_title TEXT, revision INTEGER);
CREATE TABLE water_image(water_id INTEGER PRIMARY KEY, url TEXT NOT NULL, width INTEGER, height INTEGER, page TEXT NOT NULL,
                         title TEXT, author TEXT, license TEXT NOT NULL, license_url TEXT);
CREATE TABLE point(
    id INTEGER PRIMARY KEY,
    key TEXT UNIQUE,
    kind TEXT NOT NULL,
    name TEXT,
    alt_names TEXT,
    qid TEXT,
    plwiki_title TEXT,
    height_m REAL,
    height_source TEXT,
    course_id INTEGER,
    role TEXT NOT NULL,
    main_source INTEGER NOT NULL DEFAULT 0,
    course_m REAL,
    link_m REAL,
    frag_id INTEGER,
    lon INTEGER NOT NULL,
    lat INTEGER NOT NULL,
    osm_type TEXT,
    osm_id INTEGER,
    osm_ids TEXT,
    flags INTEGER NOT NULL DEFAULT 0
);
CREATE VIRTUAL TABLE point_idx USING rtree(id, min_lon, max_lon, min_lat, max_lat);
CREATE TABLE point_node(point_id INTEGER NOT NULL, lon INTEGER NOT NULL, lat INTEGER NOT NULL);
CREATE TABLE point_summary(point_id INTEGER PRIMARY KEY, text TEXT NOT NULL, plwiki_title TEXT, revision INTEGER);
CREATE TABLE point_image(point_id INTEGER PRIMARY KEY, url TEXT NOT NULL, width INTEGER, height INTEGER, page TEXT NOT NULL,
                         title TEXT, author TEXT, license TEXT NOT NULL, license_url TEXT);
"""
INDEXES = """
CREATE INDEX course_qid ON course(qid);
CREATE INDEX course_station_course ON course_station(course_id);
CREATE INDEX frag_course ON frag(course_id);   -- karta cieku i kształt na mapę: fragmenty jednego cieku
CREATE INDEX water_qid ON water(qid);
CREATE INDEX water_course_water ON water_course(water_id);
CREATE INDEX water_course_course ON water_course(course_id);
CREATE INDEX water_station_water ON water_station(water_id);
CREATE INDEX water_poly2_water ON water_poly2(water_id);
CREATE INDEX water_mouth_water ON water_mouth(water_id);
CREATE INDEX point_course ON point(course_id);
"""


def _git_commit() -> str:
    here = Path(__file__).resolve().parent
    try:
        rev = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=here, capture_output=True, text=True,
                             check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=here, capture_output=True, text=True).stdout
        return rev + ("-dirty" if dirty.strip() else "")
    except Exception:
        return "unknown"


def make_frags(st: State, keep: np.ndarray):
    """Fragmenty ≤ ``FRAG_MAX_M`` po uproszczeniu ``SIMPLIFY_M``: lista (course_id, flags, blob, bbox)."""
    net = st.net
    idx = np.flatnonzero(keep)
    lines = shapely.simplify(np.array([shapely.linestrings(net.xy[i]) for i in idx], dtype=object), SIMPLIFY_M)
    coords, owner = shapely.get_coordinates(lines, return_index=True)
    lon, lat = st.to_lonlat.transform(coords[:, 0], coords[:, 1])
    ll = np.column_stack([lon, lat])
    bounds = np.flatnonzero(np.diff(owner)) + 1
    starts = np.concatenate([[0], bounds])
    ends = np.concatenate([bounds, [len(owner)]])
    out = []
    for k, (a, b) in enumerate(zip(starts, ends)):
        w = int(idx[owner[a]])
        xy = coords[a:b]
        seg = np.hypot(*np.diff(xy, axis=0).T)
        base_flags = (1 if net.underground[w] else 0) | (KIND_CODE[net.kind[w]] << 2) | (F_BDOT if net.bdot[w] else 0)
        cid = int(st.course_of[w])
        i0, acc = 0, 0.0
        for j, s in enumerate(seg):
            if acc + s > FRAG_MAX_M and j > i0:
                out.append((cid, base_flags, ll[a + i0:a + j + 1], xy[i0:j + 1]))
                i0, acc = j, 0.0
            acc += s
        out.append((cid, base_flags, ll[a + i0:b], xy[i0:]))
    return out


def _write_waters(con, wr) -> None:
    rows = []
    bbox: dict[int, list] = {}
    prow, pidx = [], []
    for pid, (wid, flags, rings, (x0, x1, y0, y1)) in enumerate(wr.pieces, start=1):
        blob = enc.encode_polygon(rings)
        if not blob:
            continue
        prow.append((pid, wid, flags, blob))
        pidx.append((pid, x0, x1, y0, y1))
        b = bbox.setdefault(wid, [x0, x1, y0, y1])
        b[0], b[1], b[2], b[3] = min(b[0], x0), max(b[1], x1), min(b[2], y0), max(b[3], y1)
    for w in wr.waters:
        if w.id not in bbox:
            continue
        b = bbox[w.id]
        rows.append((w.id, w.key, w.name, json.dumps(w.alt_names, ensure_ascii=False) if w.alt_names else None,
                     w.kind, round(w.area_ha, 3), w.area_source,
                     round(w.area_osm_ha, 3) if w.area_source != "osm" else None,   # = area_ha, gdy źródło OSM
                     w.qid, w.plwiki_title,
                     w.name_source, w.outflow_course_id, w.osm_type, w.osm_id, w.prng_id, int(w.marine), w.parent_id,
                     w.part_label, round(w.area_pl_ha, 1) if w.area_pl_ha is not None else None, w.year,
                     enc.quantize(b[0]), enc.quantize(b[1]), enc.quantize(b[2]), enc.quantize(b[3])))
    con.executemany(f"INSERT INTO water VALUES ({','.join('?' * 24)})", rows)
    con.executemany("INSERT INTO water_poly2 VALUES (?,?,?,?)", prow)
    con.executemany("INSERT INTO water_poly2_idx VALUES (?,?,?,?,?)", pidx)
    have = {r[0] for r in rows}
    con.executemany("INSERT INTO water_course VALUES (?,?,?)", [r for r in wr.courses if r[0] in have])
    con.executemany("INSERT INTO water_station VALUES (?,?,?,?,?)", [r for r in wr.stations if r[0] in have])
    mr = wr.marine
    if mr is not None:
        con.executemany("INSERT INTO water_mouth VALUES (?,?,?,?)", [r for r in mr.mouths if r[1] in have])
        crow, cidx = [], []
        for cid, ll in enumerate(mr.coast, start=1):
            crow.append((cid, enc.encode_line(ll)))
            cidx.append((cid, float(ll[:, 0].min()), float(ll[:, 0].max()), float(ll[:, 1].min()),
                         float(ll[:, 1].max())))
        con.executemany("INSERT INTO coast VALUES (?,?)", crow)
        con.executemany("INSERT INTO coast_idx VALUES (?,?,?,?,?)", cidx)
    con.executemany("INSERT INTO water_dam VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    [(wid, d["name"], d["qid"], d["osm_type"], d["osm_id"], d["river_course_id"], d["year"],
                      d["year_src"], d["height_m"], d["height_src"], d["plwiki_title"], d["link"])
                     for wid, d in wr.dams.items() if wid in have])
    con.executemany("INSERT INTO water_summary VALUES (?,?,?,?)",
                    [(wid, *v) for wid, v in wr.summaries.items() if wid in have])
    con.executemany("INSERT INTO water_image VALUES (?,?,?,?,?,?,?,?,?)",
                    [(wid, i["url"], i.get("width"), i.get("height"), i["page"], i.get("title"), i.get("author"),
                      i["license"], i.get("license_url")) for wid, i in wr.images.items() if wid in have])


def _write_points(con, pr, frags, order) -> None:
    """Tabela ``point`` (+ R*Tree); ``frag_id`` – najbliższy punktowi fragment jego cieku."""
    from .points import CLASS_CODE
    fid_of = np.empty(len(order), dtype=np.int64)
    fid_of[order] = np.arange(1, len(order) + 1)
    by_course: dict[int, list[int]] = {}
    want = {p.course_id for p in pr.points if p.course_id is not None}
    for k, f in enumerate(frags):
        if f[0] in want:
            by_course.setdefault(f[0], []).append(k)
    rows, idx, nodes = [], [], []
    for p in pr.points:
        frag_id = None
        if p.course_id is not None and p.course_id in by_course:
            ks = by_course[p.course_id]
            lines = [shapely.linestrings(frags[k][3]) if len(frags[k][3]) > 1
                     else shapely.points(frags[k][3][0]) for k in ks]
            d = shapely.distance(np.array(lines, dtype=object), shapely.points(p.x, p.y))
            frag_id = int(fid_of[ks[int(np.argmin(d))]])
        qlon, qlat = enc.quantize(p.lon), enc.quantize(p.lat)
        rows.append((p.id, p.key, p.kind, p.name, json.dumps(p.alt_names, ensure_ascii=False) if p.alt_names else None,
                     p.qid, p.plwiki_title, p.height_m, p.height_source, p.course_id, p.role, p.main_source,
                     p.course_m, p.link_m, frag_id, qlon, qlat, p.osm_type, p.osm_id,
                     json.dumps(p.osm_ids), CLASS_CODE.get(p.cls or "", 0)))
        if p.members_ll:
            lons, lats = [m[0] for m in p.members_ll], [m[1] for m in p.members_ll]
            idx.append((p.id, min(lons), max(lons), min(lats), max(lats)))
            nodes.extend((p.id, enc.quantize(a), enc.quantize(b)) for a, b in p.members_ll)
        else:
            idx.append((p.id, p.lon, p.lon, p.lat, p.lat))
    con.executemany(f"INSERT INTO point VALUES ({','.join('?' * 21)})", rows)
    con.executemany("INSERT INTO point_idx VALUES (?,?,?,?,?)", idx)
    con.executemany("INSERT INTO point_node VALUES (?,?,?)", nodes)
    con.execute("CREATE INDEX point_node_point ON point_node(point_id)")
    con.executemany("INSERT INTO point_summary VALUES (?,?,?,?)", [(pid, *v) for pid, v in pr.summaries.items()])
    con.executemany("INSERT INTO point_image VALUES (?,?,?,?,?,?,?,?,?)",
                    [(pid, i["url"], i.get("width"), i.get("height"), i["page"], i.get("title"), i.get("author"),
                      i["license"], i.get("license_url")) for pid, i in pr.images.items()])


def gugik_attribution(sources: dict) -> str:
    """Wspólny podpis GUGiK: zbiory BDOT10k/PRNG i NMT, o ile baza z nich korzystała; pusty bez danych GUGiK."""
    a = next((sources[k].get("attribution", "") for k in ("bdot", "bdot_water", "bdot_ditches") if sources.get(k)), "")
    nmt = (sources.get("nmt") or {}).get("attribution", "")
    if a and nmt and "NMT" not in a:
        return a.replace(" – GUGiK", ", NMT – GUGiK")
    return a or nmt


def build(st: State, out_dir: Path, version: str | None = None, log=print) -> Path:
    t0 = time.monotonic()
    version = version or dt.date.today().strftime("%Y%m%d")
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"geo-{version}.db"
    tmp = path.with_suffix(".db.tmp")
    if tmp.exists():
        tmp.unlink()
    net = st.net

    # zasięg: Polska + BORDER_KEEP_M
    keep = np.ones(len(net), bool)
    boundary_blobs = []
    if st.boundary is not None:
        from .pipeline import transformers, _to_xy
        fwd, _ = transformers()
        fwd_xy = _to_xy(fwd)
        bxy = shapely.transform(st.boundary, fwd_xy)
        zone = shapely.buffer(bxy, BORDER_KEEP_M)
        shapely.prepare(zone)
        lines = np.array([shapely.linestrings(a) for a in net.xy], dtype=object)
        keep = shapely.intersects(zone, lines)
        b = shapely.simplify(shapely.buffer(bxy, BOUNDARY_BUFFER_M), 100.0)
        b = shapely.transform(b, lambda c: np.column_stack(st.to_lonlat.transform(c[:, 0], c[:, 1])))
        for poly in shapely.get_parts(b):
            rings = [list(poly.exterior.coords)] + [list(r.coords) for r in poly.interiors]
            boundary_blobs.append(base64.b64encode(enc.encode_polygon(rings)).decode())
    log(f"build: odcinków w zasięgu {keep.sum()} z {len(net)}")

    frags = make_frags(st, keep)
    # bit 1: środek fragmentu w poligonie rzecznym
    mids = shapely.points(np.array([xy[len(xy) // 2] if len(xy) > 2 else xy.mean(axis=0) for _, _, _, xy in frags]))
    in_poly = np.zeros(len(frags), bool)
    if len(st.pieces):
        pi, _ = STRtree(st.pieces).query(mids, predicate="within")
        in_poly[np.unique(pi)] = True
    # porządek przestrzenny (lepsza lokalność stron bazy)
    centers = np.array([ll.mean(axis=0) for _, _, ll, _ in frags])
    cell = np.floor(centers / 0.05).astype(np.int64)
    order = np.lexsort((centers[:, 0], centers[:, 1], cell[:, 0], cell[:, 1]))
    log(f"build: {len(frags)} fragmentów ({time.monotonic() - t0:.0f} s)")

    con = sqlite3.connect(tmp)
    con.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA page_size=4096;")
    con.executescript(SCHEMA)
    rows, idx_rows = [], []
    for fid, k in enumerate(order, start=1):
        cid, flags, ll, _ = frags[k]
        flags |= 2 if in_poly[k] else 0
        rows.append((fid, cid, flags, enc.encode_line(ll)))
        idx_rows.append((fid, float(ll[:, 0].min()), float(ll[:, 0].max()), float(ll[:, 1].min()),
                         float(ll[:, 1].max())))
    con.executemany("INSERT INTO frag VALUES (?,?,?,?)", rows)
    con.executemany("INSERT INTO frag_idx VALUES (?,?,?,?,?)", idx_rows)
    used_courses = {r[1] for r in rows}

    # poligony rzeczne (kawałki z przypisanym ciekiem)
    prow, pidx = [], []
    sel = np.flatnonzero(st.piece_course >= 0)
    if len(sel):
        polys = shapely.transform(st.pieces[sel], lambda c: np.column_stack(st.to_lonlat.transform(c[:, 0], c[:, 1])))
        for pid, (k, poly) in enumerate(zip(sel, polys), start=1):
            rings = [list(poly.exterior.coords)] + [list(r.coords) for r in poly.interiors]
            blob = enc.encode_polygon(rings)
            if not blob:
                continue
            x0, y0, x1, y1 = poly.bounds
            prow.append((pid, int(st.piece_course[k]), blob))
            pidx.append((pid, x0, x1, y0, y1))
    con.executemany("INSERT INTO water_poly VALUES (?,?,?)", prow)
    con.executemany("INSERT INTO water_poly_idx VALUES (?,?,?,?,?)", pidx)

    crow = []
    for c in st.courses:
        if c.merged_into is not None:   # wchłonięty przez inny ciek (#22, #24)
            continue
        gs = None
        if c.ways is not None and len(c.ways):
            b = net.bdot[c.ways]
            gs = "bdot" if b.all() else ("osm+bdot" if b.any() else None)
        crow.append((c.id, c.key, c.name, json.dumps(c.alt_names, ensure_ascii=False) if c.alt_names else None,
                     c.kind, c.mouth_id, c.qid, c.plwiki_title, round(c.length_m / 1000, 3), c.name_source,
                     c.mouth_source, c.mphp_id, gs, int(c.gugik)))
    con.executemany("INSERT INTO course VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", crow)
    con.executemany("INSERT INTO summary VALUES (?,?,?,?)",
                    [(cid, s.text, s.plwiki_title, s.revision) for cid, s in st.ctx.summaries.items()])
    con.executemany("INSERT INTO image VALUES (?,?,?,?,?,?,?,?,?)",
                    [(cid, i["url"], i.get("width"), i.get("height"), i["page"], i.get("title"), i.get("author"),
                      i["license"], i.get("license_url")) for cid, i in st.ctx.images.items()])
    con.executemany("INSERT INTO course_station VALUES (?,?,?,?)",
                    [(cid, r.station_id, r.distance_m, r.on_course)
                     for cid, rs in st.ctx.stations.items() for r in rs])
    review = {}
    if st.waters is not None:
        _write_waters(con, st.waters)
        review.update(st.waters.review)
    if st.points is not None:
        _write_points(con, st.points, frags, order)
        review.update(st.points.review)
    con.executescript(INDEXES)

    quality = measure(net, st.courses, st.course_of, st.inside)
    if st.waters is not None:
        quality["waters"] = st.waters.stats
    if st.points is not None:
        quality["points"] = st.points.stats
    meta = {
        "schema_version": str(SCHEMA_VERSION),
        "version": version,
        "osm_timestamp": st.osm_timestamp or "",
        "built_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rzeki_geo_commit": _git_commit(),
        "attribution": ATTRIBUTION,
        # podpis GUGiK dokładany przez lookup do odpowiedzi, w których jest ciek z danymi GUGiK
        "attribution_bdot": gugik_attribution(st.ctx.sources),
        "sources": json.dumps({"osm": {"name": "OpenStreetMap", "license": "ODbL 1.0", "attribution": ATTRIBUTION},
                               **st.ctx.sources}, ensure_ascii=False),
        "boundary": json.dumps(boundary_blobs),
        "params": json.dumps({"simplify_m": SIMPLIFY_M, "frag_max_m": FRAG_MAX_M, "coord_scale": enc.SCALE,
                              "boundary_buffer_m": BOUNDARY_BUFFER_M}),
        "quality": json.dumps(quality, ensure_ascii=False),
        "etl_stats": json.dumps({**st.stats, "enrichers": st.ctx.stats}, ensure_ascii=False, default=str),
        "review": json.dumps(review, ensure_ascii=False, default=str),
    }
    mr = st.waters.marine if st.waters is not None else None
    if mr is not None and mr.relations:
        meta["marine_relations"] = json.dumps(mr.relations, ensure_ascii=False)
        src = json.loads(meta["sources"])
        src["osm_marine_relations"] = {
            "name": "OpenStreetMap – pełne relacje akwenów morskich z API OSM (relation/{id}/full)",
            "license": "ODbL 1.0", "attribution": ATTRIBUTION,
            "relations": [{"id": r["id"], "version": r["version"]} for r in mr.relations]}
        meta["sources"] = json.dumps(src, ensure_ascii=False)
    wdf = st.ctx.shared.get("wdfeatures")
    if wdf is not None and wdf.ok:
        src = json.loads(meta["sources"])
        src["wikidata_features"] = {"name": "Wikidata (wody, zapory, punkty)", "license": "CC0 1.0",
                                    "fetched_at": wdf.data.get("fetched_at")}
        src["plwiki_infobox"] = {"name": "Wikipedia (pl), szablon „Zbiornik infobox” – rok i wysokość zapory",
                                 "license": "CC BY-SA 4.0", "attribution": "wg Wikipedii (CC BY-SA 4.0)"}
        meta["sources"] = json.dumps(src, ensure_ascii=False)
    con.executemany("INSERT INTO meta VALUES (?,?)", list(meta.items()))
    con.commit()
    con.execute("ANALYZE")
    con.commit()
    con.execute("VACUUM")
    con.close()
    os.replace(tmp, path)
    log(f"build: {path} – {path.stat().st_size / 1e6:.1f} MB, fragmentów {len(rows)}, poligonów {len(prow)}, "
        f"cieków {len(crow)} (z geometrią {len(used_courses)}), wód {len(st.waters.waters) if st.waters else 0}, "
        f"punktów {len(st.points.points) if st.points else 0} w {time.monotonic() - t0:.0f} s")
    return path

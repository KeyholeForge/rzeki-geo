"""Rowy melioracyjne BDOT10k (``OT_SWRM_L``) jako drugie źródło geometrii (#7).

Pobranie (``rzeki-geo bdot-ditches``): z każdej paczki powiatowej GeoPackage GUGiK czytamy tylko plik
``*__OT_SWRM_L.gpkg`` (żądania HTTP Range, jak ``bdot-water``; ok. 220 MB dla całej Polski), trzymamy go w
``work/bdot_swrm/<kod>.gpkg`` (wznowienie po przerwie) i składamy ``work/OT_SWRM_L.parquet``: ``GEOM`` (WKB,
EPSG:2180, linia), ``NAZWA``, ``IDENTYFIKATORPRNG``, ``PODZIEMNY``, ``LOKALNYID`` (identyfikator obiektu BDOT10k,
stały między wersjami – klucz cieku z samych rowów bez PRNG).

Użycie w ``build`` (``prepare``, przed ``name_overrides`` i topologią):

1. **Wybór** – rów wchodzi do sieci, gdy ponad połowa jego próbek (co ``STEP_M``) leży dalej niż ``MATCH_M``
   od linii OSM ``waterway=*``. Rozkład odległości jest dwubiegunowy (analiza 2026-12-09), więc dubli jest mało.
2. **Kierunek** – rysunek BDOT zgadza się z kierunkiem OSM tylko w ~82 % (pomiar 2026-12-09 na 7 powiatach:
   68–89 %), więc kierunek ustalamy z sieci: rów, którego dokładnie jeden koniec leży ≤ ``TOUCH_M`` od linii OSM,
   płynie ku temu końcowi; dalej BFS w górę – rów, którego koniec dotyka (≤ ``SNAP_M``) rowu już skierowanego,
   płynie ku temu końcowi. Rowy bez kontaktu (wyspy) i stykające się z OSM obydwoma końcami zachowują kierunek
   rysunku BDOT.
3. **Odcinki** – ujemne id (``-1, -2, …``), węzły syntetyczne (ujemne, bez wspólnych z OSM), tagi
   ``waterway=ditch``, ``source=BDOT10k OT_SWRM_L``, nazwa z ``NAZWA``, ``tunnel=culvert`` dla rowów pod
   powierzchnią, ``bdot:prng`` i ``bdot:id`` (``LOKALNYID``) do kluczy cieków. Połączenie z siecią robi łata (a) topologii, dla odcinków BDOT ograniczona do ``TOUCH_M``.

Licencja: BDOT10k bez licencji (art. 40c ust. 5 PGiK), obowiązek podania źródła „Źródło: BDOT10k, PRNG – GUGiK”.
"""
from __future__ import annotations

import io
import json
import sqlite3
import time
import zipfile
from collections import deque
from pathlib import Path

import numpy as np
import shapely
from shapely import STRtree

DEFAULT_FILE = "OT_SWRM_L.parquet"
SOURCE_TAG = "BDOT10k OT_SWRM_L"
STEP_M = 20.0       # próbki co 20 m
MATCH_M = 25.0      # próbka „ma odpowiednik w OSM”, gdy linia OSM ≤ 25 m
TOUCH_M = 10.0      # styk rowu BDOT z linią OSM (kierunek, łata (a))
SNAP_M = 2.0        # styk dwóch rowów BDOT
NODE_BASE = 10 ** 12  # węzły syntetyczne: -(NODE_BASE + k)


# --- pobranie ---------------------------------------------------------------------------------------
def fetch(work: Path, log=print) -> Path:
    from .bdotwater import BASE, PAUSE_S, _RangeFile, _req, county_codes
    d = work / "bdot_swrm"
    d.mkdir(parents=True, exist_ok=True)
    codes_f = work / "bdot_ptwp" / "codes.json"
    if codes_f.exists():
        codes = json.loads(codes_f.read_text())
    else:
        codes = county_codes(log)
        codes_f.parent.mkdir(parents=True, exist_ok=True)
        codes_f.write_text(json.dumps(codes))
    total = 0
    for i, c in enumerate(codes):
        out = d / f"{c}.gpkg"
        if out.exists() or (d / f"{c}.none").exists():
            continue
        url = f"{BASE}/{c[:2]}/{c}_GPKG.zip"
        _, h, _ = _req(url, method="HEAD")
        f = _RangeFile(url, int(h["Content-Length"]))
        z = zipfile.ZipFile(io.BufferedReader(f, buffer_size=1 << 16))
        names = [n for n in z.namelist() if n.endswith("__OT_SWRM_L.gpkg")]
        if not names:
            (d / f"{c}.none").write_text("")
            continue
        tmp = out.with_suffix(".part")
        tmp.write_bytes(z.read(names[0]))
        tmp.rename(out)
        total += f.fetched
        if (i + 1) % 20 == 0:
            log(f"bdot-ditches: {i + 1}/{len(codes)} powiatów, pobrano {total / 1e6:.0f} MB")
        time.sleep(PAUSE_S)
    return to_parquet(work, codes, log)


def to_parquet(work: Path, codes: list[str], log=print) -> Path:
    import pyarrow as pa
    import pyarrow.parquet as pq
    from .bdotwater import gpkg_wkb
    geom, name, prng, under, lid = [], [], [], [], []
    for c in codes:
        p = work / "bdot_swrm" / f"{c}.gpkg"
        if not p.exists():
            continue
        con = sqlite3.connect(p)
        rows = con.execute("SELECT geometria, NAZWA, IDENTYFIKATORPRNG, POLOZENIE, LOKALNYID FROM OT_SWRM_L "
                           "WHERE geometria IS NOT NULL").fetchall()
        con.close()
        for g, n, pr, pol, li in rows:
            line = shapely.line_merge(shapely.force_2d(shapely.from_wkb(gpkg_wkb(g))))
            parts = shapely.get_parts(line) if line.geom_type == "MultiLineString" else [line]
            for part in parts:
                if part.geom_type == "LineString" and part.length > 0:
                    geom.append(shapely.to_wkb(part))
                    name.append((n or "").strip() or None)
                    prng.append(pr)
                    under.append(pol == "pod powierzchnią")
                    lid.append(li)
    path = work / DEFAULT_FILE
    pq.write_table(pa.table({"GEOM": pa.array(geom, pa.binary()), "NAZWA": name, "IDENTYFIKATORPRNG": prng,
                             "PODZIEMNY": under, "LOKALNYID": lid}), path)
    log(f"bdot-ditches: {len(geom)} linii rowów z {len(codes)} powiatów → {path}")
    return path


# --- wybór i kierunek ---------------------------------------------------------------------------------
def missing_mask(g: np.ndarray, osm_tree: STRtree, chunk: int = 200_000) -> np.ndarray:
    """True dla rowów, których ponad połowa próbek leży dalej niż ``MATCH_M`` od linii OSM."""
    out = np.zeros(len(g), bool)
    for s in range(0, len(g), chunk):
        gg = g[s:s + chunk]
        n = np.maximum(1, np.ceil(shapely.length(gg) / STEP_M).astype(int))
        owner = np.repeat(np.arange(len(gg)), n)
        frac = np.concatenate([(np.arange(k) + 0.5) / k for k in n])
        pts = shapely.line_interpolate_point(gg[owner], frac, normalized=True)
        idx = osm_tree.query(pts, predicate="dwithin", distance=MATCH_M)
        near = np.zeros(len(pts), bool)
        near[idx[0]] = True
        miss = np.bincount(owner, weights=~near, minlength=len(gg)) / n
        out[s:s + chunk] = miss > 0.5
    return out


def orient(g: np.ndarray, osm_tree: STRtree) -> tuple[np.ndarray, dict]:
    """Czy odwrócić rysunek BDOT (``True`` = odwrócić); kierunek ku stykowi z siecią OSM (BFS w górę)."""
    n = len(g)
    starts, ends = shapely.get_point(g, 0), shapely.get_point(g, -1)
    pts = np.concatenate([starts, ends])            # koniec e: linia e % n, e < n – początek
    t = osm_tree.query(pts, predicate="dwithin", distance=TOUCH_M)
    touch = np.zeros(2 * n, bool)
    touch[t[0]] = True
    ts, te = touch[:n], touch[n:]
    rev = np.zeros(n, bool)
    done = np.zeros(n, bool)
    q = deque()
    root = ts ^ te
    rev[root & ts] = True                           # styk na początku → woda płynie ku początkowi
    both = ts & te
    for i in np.flatnonzero(root | both):
        done[i] = True
        q.append(int(i))
    # rowy wyżej: koniec e linii a ≤ SNAP_M od linii b → a uchodzi do b
    btree = STRtree(g)
    pi, bi = btree.query(pts, predicate="dwithin", distance=SNAP_M)
    m = (pi % n) != bi
    pi, bi = pi[m], bi[m]
    order = np.argsort(bi, kind="stable")
    pi, bi = pi[order], bi[order]
    lo = np.searchsorted(bi, np.arange(n), "left")
    hi = np.searchsorted(bi, np.arange(n), "right")
    bfs = 0
    while q:
        b = q.popleft()
        for e in pi[lo[b]:hi[b]]:
            a = int(e % n)
            if done[a]:
                continue
            done[a] = True
            rev[a] = e < n                          # styk początkiem → odwrócić
            bfs += 1
            q.append(a)
    L = shapely.length(g)
    stats = {"roots": int(root.sum()), "both_ends": int(both.sum()), "bfs": bfs,
             "reversed": int(rev.sum()), "island_km": round(float(L[~done].sum()) / 1000, 1),
             "connected_km": round(float(L[done].sum()) / 1000, 1)}
    return rev, stats


def prepare(path: Path, net, inv, log=print) -> tuple[list[dict], dict]:
    """Odcinki z rowów BDOT bez odpowiednika w OSM (format ``extract``: ``id``, ``tags``, ``nodes``, ``lonlat``)."""
    import pyarrow.parquet as pq
    t0 = time.monotonic()
    t = pq.read_table(path)
    g = shapely.from_wkb(np.array(t.column("GEOM").to_pylist(), dtype=object))
    names, prng, under = (t.column(k).to_pylist() for k in ("NAZWA", "IDENTYFIKATORPRNG", "PODZIEMNY"))
    lids = t.column("LOKALNYID").to_pylist() if "LOKALNYID" in t.column_names else [None] * len(names)
    osm_tree = STRtree(np.array([shapely.linestrings(a) for a in net.xy], dtype=object))
    keep = missing_mask(g, osm_tree)
    L = shapely.length(g)
    stats = {"lines": len(g), "km": round(float(L.sum()) / 1000, 1), "added": int(keep.sum()),
             "added_km": round(float(L[keep].sum()) / 1000, 1)}
    idx = np.flatnonzero(keep)
    gk = g[idx]
    rev, ostats = orient(gk, osm_tree)
    stats.update(ostats)
    ways = []
    node = 0
    for k, (i, line) in enumerate(zip(idx, gk)):
        xy = shapely.get_coordinates(line)
        if rev[k]:
            xy = xy[::-1]
        lon, lat = inv.transform(xy[:, 0], xy[:, 1])
        tags = {"waterway": "ditch", "source": SOURCE_TAG}
        if names[i]:
            tags["name"] = names[i]
        if prng[i]:
            tags["bdot:prng"] = str(prng[i])
        if lids[i]:
            tags["bdot:id"] = str(lids[i])
        if under[i]:
            tags["tunnel"] = "culvert"
        nodes = -(NODE_BASE + node + np.arange(len(xy), dtype=np.int64))
        node += len(xy)
        ways.append({"id": -(k + 1), "tags": tags, "nodes": nodes, "lonlat": np.column_stack([lon, lat])})
    log(f"bdot-ditches: {stats['lines']} rowów ({stats['km']:.0f} km), dodane bez odpowiednika w OSM "
        f"{stats['added']} ({stats['added_km']:.0f} km); kierunek: styk z OSM {ostats['roots']}, w górę sieci "
        f"{ostats['bfs']}, odwrócone {ostats['reversed']}; połączone {ostats['connected_km']:.0f} km, wyspy "
        f"{ostats['island_km']:.0f} km ({time.monotonic() - t0:.0f} s)")
    return ways, stats

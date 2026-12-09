"""Krok 7 ETL: nazwy i ``IDENTYFIKATORMPHP`` z BDOT10k (klasa ``OT_SWRS_L`` – rzeki i strumienie, nazwy z PRNG)
dla bezimiennych odcinków OSM (``pre_topology``, przed topologią – nazwa wpływa na wybór następników i łączenie
odcinków w cieki).

Wejście: plik GeoParquet z warstwą ``OT_SWRS_L`` w EPSG:2180 (``--bdot``, domyślnie ``work/OT_SWRS_L.parquet``);
wymaga dodatku ``rzeki-geo[bdot]`` (pyarrow). Źródło: GUGiK, dane bezpłatne bez licencji (art. 40c ust. 5 PGiK),
obowiązek podania źródła „Źródło: BDOT10k, PRNG – GUGiK” (art. 40c ust. 3) – baza zapisuje go w ``meta``,
a ciek dostaje ``name_source`` = ``bdot`` albo ``osm+bdot``.

Metoda (odtwarzalna z danych publicznych):

1. linie BDOT z nazwą lub ID MPHP próbkujemy co ``STEP_M`` (20 m);
2. każdą próbkę przypisujemy do **najbliższego** odcinka OSM (dowolnego, także nazwanego) w promieniu
   ``BUFFER_M`` (25 m) – rów biegnący obok nazwanej rzeki nie przejmie jej nazwy, bo próbki trafią do rzeki;
3. odcinek OSM bez nazwy (i spoza nazwanej relacji ``type=waterway``) dostaje nazwę, której próbki pokrywają
   ≥ ``MIN_SHARE`` (50 %) jego długości (dłuższy wspólny odcinek), o ile druga nazwa pokrywa < ``MAX_OTHER``
   (25 %) – jednoznaczność; tak samo ID MPHP.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

import numpy as np
import shapely
from shapely import STRtree

from ..courses import MEMBER_ROLES

STEP_M = 20.0
BUFFER_M = 25.0
MIN_SHARE = 0.5
MAX_OTHER = 0.25
DEFAULT_FILE = "OT_SWRS_L.parquet"
ATTRIBUTION = "Źródło: BDOT10k, PRNG – GUGiK"


def read_bdot(path: Path):
    """(linie shapely w EPSG:2180, nazwy, ID MPHP) – tylko obiekty z nazwą albo ID MPHP."""
    import pyarrow.parquet as pq
    t = pq.read_table(path, columns=["NAZWA", "IDENTYFIKATORMPHP", "GEOM"])
    names = t.column("NAZWA").to_pylist()
    mphp = t.column("IDENTYFIKATORMPHP").to_pylist()
    keep = [i for i, (n, m) in enumerate(zip(names, mphp)) if n or m]
    geoms = shapely.from_wkb(np.array(t.column("GEOM").to_pylist(), dtype=object)[keep])
    geoms = shapely.force_2d(geoms)
    return geoms, [names[i] for i in keep], [mphp[i] for i in keep]


def sample(lines, step: float = STEP_M):
    """Próbki co ``step`` m: (punkty, indeks linii, długość reprezentowana przez próbkę)."""
    parts, owner = shapely.get_parts(lines, return_index=True)
    L = shapely.length(parts)
    n = np.maximum(1, np.ceil(L / step)).astype(np.int64)
    rep = np.repeat(np.arange(len(parts)), n)
    k = np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)
    pos = (k + 0.5) * (L / n)[rep]
    pts = shapely.line_interpolate_point(parts[rep], pos)
    return pts, owner[rep], (L / n)[rep]


def assign(way_lines, way_len: np.ndarray, eligible: np.ndarray, bdot_lines, labels: list,
           buffer_m: float = BUFFER_M) -> dict[int, str]:
    """Odcinek OSM (z ``eligible``) → etykieta (nazwa albo ID MPHP) wg reguł z opisu modułu."""
    lab = np.array([x is not None for x in labels])
    if not lab.any():
        return {}
    idx = np.flatnonzero(lab)
    pts, owner, w = sample(bdot_lines[idx])
    tree = STRtree(way_lines)
    pi, wi = tree.query_nearest(pts, max_distance=buffer_m, all_matches=False)
    ok = eligible[wi]
    pi, wi = pi[ok], wi[ok]
    lab_of_pt = np.array([labels[i] for i in idx[owner[pi]]], dtype=object)
    uniq, inv = np.unique(lab_of_pt.astype(str), return_inverse=True)
    key = wi.astype(np.int64) * len(uniq) + inv
    k, kinv = np.unique(key, return_inverse=True)
    sums = np.bincount(kinv, weights=w[pi], minlength=len(k))
    by_way: dict[int, list[tuple[float, str]]] = {}
    for kk, s in zip(k, sums):
        by_way.setdefault(int(kk // len(uniq)), []).append((float(s), str(uniq[kk % len(uniq)])))
    out = {}
    for wy, lst in by_way.items():
        lst.sort(reverse=True)
        L = max(float(way_len[wy]), 1.0)
        best = lst[0][0]
        second = lst[1][0] if len(lst) > 1 else 0.0
        if best >= MIN_SHARE * L and second < MAX_OTHER * L:
            out[wy] = lst[0][1]
    return out


def eligible_ways(net, relations: list[dict]) -> np.ndarray:
    """Odcinki bez nazwy, które nie należą do nazwanej relacji ``type=waterway``."""
    idx_of = {int(w): i for i, w in enumerate(net.way_id)}
    in_named_rel = np.zeros(len(net), bool)
    for rel in relations:
        t = rel["tags"]
        if not (t.get("name:pl") or t.get("name")):
            continue
        for typ, ref, role in rel["members"]:
            i = idx_of.get(ref) if typ == "w" and role in MEMBER_ROLES else None
            if i is not None:
                in_named_rel[i] = True
    unnamed = np.array([k is None for k in net.key], dtype=bool)
    return unnamed & ~in_named_rel


def pre_topology(ctx) -> None:
    opts = ctx.options
    if opts.get("no_bdot"):
        return
    path = Path(opts.get("bdot") or Path(opts.get("work", "work")) / DEFAULT_FILE)
    if not path.exists():
        ctx.log(f"bdot: brak pliku {path.name} – krok pominięty")
        return
    try:
        import pyarrow  # noqa: F401
    except ImportError:
        ctx.log("bdot: brak pyarrow (dodatek rzeki-geo[bdot]) – krok pominięty")
        return
    net = ctx.net
    lines, names, mphp = read_bdot(path)
    named = np.array([n is not None for n in names])
    ctx.shared["bdot_names"] = (lines[named], [n for n in names if n])   # potwierdzenia nazw (ksngfix)
    ctx.log(f"bdot: {len(lines)} linii z nazwą lub ID MPHP ({shapely.length(lines).sum() / 1000:,.0f} km)")
    way_lines = np.array([shapely.linestrings(a) for a in net.xy], dtype=object)
    elig = eligible_ways(net, ctx.relations)
    got_name = assign(way_lines, net.length, elig, lines, names)
    got_mphp = assign(way_lines, net.length, elig, lines, mphp)
    km = Counter()
    km_unnamed = Counter()
    for w in np.flatnonzero(elig):
        km_unnamed[net.kind[w]] += net.length[w] / 1000
    for w, n in got_name.items():
        ctx.set_way_name(w, n, "bdot")
        km[net.kind[w]] += net.length[w] / 1000
    for w, m in got_mphp.items():
        ctx.set_way_name(w, None, "bdot", mphp=m)
    stats = {"ways_named": len(got_name), "ways_mphp": len(got_mphp),
             "km_named": {k: round(float(v), 1) for k, v in km.items()},
             "pct_of_unnamed": {k: round(float(100 * km[k] / km_unnamed[k]), 1) for k in km_unnamed if km_unnamed[k]}}
    ctx.stats["bdot"] = stats
    ctx.log(f"bdot: nazwy dla {len(got_name)} odcinków ({sum(km.values()):,.0f} km; % długości bezimiennych "
            f"{stats['pct_of_unnamed']}), ID MPHP dla {len(got_mphp)}")
    if got_name or got_mphp:
        ctx.add_source("bdot", name="BDOT10k, PRNG (GUGiK)", license="bez licencji (art. 40c ust. 5 PGiK)",
                       attribution=ATTRIBUTION)

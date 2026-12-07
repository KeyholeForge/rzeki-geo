"""Krok 5 ETL: powiązanie cieków ze stacjami wodowskazowymi IMGW (``post_chain`` → tabela ``course_station``).

Wejście: CSV ``station_id,name,river,lat,lon,wikidata_qid[,kind]`` (``--stations``, domyślnie
``work/imgw_stations.csv``) – eksport z bazy serwera aplikacji (README, „Stacje IMGW”). ``river`` to nazwa cieku
(akwenu) z IMGW, ``wikidata_qid`` – QID rzeki, gdy serwer go zna, ``kind`` – ``water_body_kind`` IMGW
(``river|canal|lake|reservoir|lagoon|sea``). Cieki dostają stacje ``river``/``canal`` (albo bez ``kind``);
stacje ``lake``/``reservoir`` wiąże krok wód stojących (``waters.link_stations``, tabela ``water_station``).

Reguły: (1) QID stacji = QID cieku → najbliższy ciek z tym QID (≤ ``QID_MAX_M``, 2 km – wodowskaz bywa na
odnodze lub kanale obok); (2) inaczej nazwa rzeki z IMGW = nazwa cieku (albo inna nazwa z OSM) i wodowskaz
≤ ``NAME_MAX_M`` (300 m) od linii cieku; przy kilku takich ciekach – najbliższy, gdy drugi jest wyraźnie dalej.
Stacje na jeziorach i zbiornikach bez pasującego cieku zostają bez powiązania.
"""
from __future__ import annotations

import csv
import re
from pathlib import Path

import numpy as np
import shapely

from ..courses import _NAME_SPLIT
from ..network import norm_name

QID_MAX_M = 2000.0
NAME_MAX_M = 300.0
DEFAULT_FILE = "imgw_stations.csv"


def load_stations(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        rows = list(csv.DictReader(line for line in f if line.strip() and not line.startswith("#")))
    out = []
    for r in rows:
        try:
            lat, lon = float(r["lat"]), float(r["lon"])
        except (TypeError, ValueError):
            continue
        if (lat, lon) == (0.0, 0.0):
            continue
        out.append({"station_id": r["station_id"].strip(), "name": r.get("name", "").strip(),
                    "river": (r.get("river") or "").strip(), "lat": lat, "lon": lon,
                    "qid": (r.get("wikidata_qid") or "").strip() or None,
                    "kind": (r.get("kind") or "").strip() or None})
    return out


def _keys(name: str | None) -> set[str]:
    """Nazwa IMGW bywa z dopiskiem: „Ełk (Kanał Rudzki)”, „Jezioro Pierzchalskie; Pasłęka”."""
    out = set()
    for part in re.split(r"\s*[;()]\s*", name or "") + _NAME_SPLIT.split(name or ""):
        k = norm_name(part)
        if k:
            out.add(k)
    return out


def post_chain(ctx) -> None:
    opts = ctx.options
    if opts.get("no_imgw"):
        return
    path = Path(opts.get("stations") or Path(opts.get("work", "work")) / DEFAULT_FILE)
    if not path.exists():
        ctx.log(f"imgw: brak pliku {path.name} – krok pominięty")
        return
    from ..pipeline import transformers
    fwd, _ = transformers()
    all_stations = load_stations(path)
    ctx.shared["imgw_stations"] = all_stations   # jeziora i zbiorniki: krok wód (schemat 2)
    # cieki: stacje rzeczne i kanałowe (kolumna ``kind`` opcjonalna – stare pliki mają tylko takie stacje)
    stations = [s for s in all_stations if s["kind"] in (None, "river", "canal")]
    by_qid: dict[str, list[int]] = {}
    by_name: dict[str, list[int]] = {}
    for c in ctx.iter_courses(named_only=True):
        if c.qid:
            by_qid.setdefault(c.qid, []).append(c.id)
        for k in _keys(c.name) | {kk for a in c.alt_names for kk in _keys(a)}:
            by_name.setdefault(k, []).append(c.id)
    geoms: dict[int, object] = {}

    def dist(cid: int, pt) -> float:
        if cid not in geoms:
            geoms[cid] = shapely.multilinestrings([shapely.linestrings(a) for a in ctx.course_lines_xy(cid)])
        return float(shapely.distance(geoms[cid], pt))

    n_qid = n_name = 0
    for s in stations:
        x, y = fwd.transform(np.array([s["lon"]]), np.array([s["lat"]]))
        pt = shapely.points(float(x[0]), float(y[0]))
        best = None
        if s["qid"] and s["qid"] in by_qid:
            d, cid = min((dist(c, pt), c) for c in by_qid[s["qid"]])
            if d <= QID_MAX_M:
                best = (cid, d)
                n_qid += 1
        if best is None:
            cands = {c for k in _keys(s["river"]) for c in by_name.get(k, [])}
            near = sorted((dist(c, pt), c) for c in cands)
            near = [(d, c) for d, c in near if d <= NAME_MAX_M]
            if near and (len(near) == 1 or near[1][0] - near[0][0] > 50.0
                         or ctx.courses[near[0][1]].name == ctx.courses[near[1][1]].name):
                best = (near[0][1], near[0][0])
                n_name += 1
        if best:
            ctx.add_station(best[0], s["station_id"], round(best[1], 1), True)
    ctx.stats["imgw"] = {"stations": len(stations), "linked_qid": n_qid, "linked_name": n_name}
    ctx.log(f"imgw: {len(stations)} stacji, powiązane przez QID {n_qid}, przez nazwę {n_name}, "
            f"bez powiązania {len(stations) - n_qid - n_name}")

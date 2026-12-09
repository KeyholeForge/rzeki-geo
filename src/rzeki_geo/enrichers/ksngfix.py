"""Automatyczne poprawki literówek w nazwach cieków z OSM (``pre_chain``, po ``wikidata``).

Kandydaci jak w raporcie ``ksng-report`` (kategorie ``literowka`` i ``dopelniacz``, ``ksng.name_checks``): nazwa
spoza słownika wykazów KSNG (2006), różnica 1–2 znaki od nazwy z wykazu (albo dopełniacz), pozycja z wykazu
≤ 2 km od cieku, dowód w łańcuchu albo w dopływach. Wykaz bywa nieaktualny, więc nazwę zmieniamy tylko, gdy
potwierdza ją **drugie niezależne źródło**:

* Wikidata – etykieta elementu przypisanego do cieku (``name_source`` = ``wikidata``);
* BDOT10k/PRNG – linie ``OT_SWRS_L`` z tą nazwą pokrywają ≥ ``BDOT_SHARE`` długości cieku (próbki co 20 m,
  najbliższy odcinek OSM ≤ 25 m – jak krok ``bdot``); ``name_source`` = ``bdot`` (aplikacja pokazuje podpis
  „Nazwa: BDOT10k, PRNG – GUGiK”).

Nazwa z OSM zostaje w ``alt_names`` (wyszukiwanie). OSM nie jest edytowany. Lista poprawek: ``meta.etl_stats``
(``ksngfix.fixed``) i log.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

import numpy as np
import shapely
from shapely import STRtree

from .. import ksng
from .bdot import BUFFER_M, sample

BDOT_SHARE = 0.5


def bdot_support(ctx, cid: int, name: str, tree, way_owner) -> float:
    """Udział długości cieku pokryty próbkami linii BDOT o nazwie ``name`` (najbliższy odcinek OSM to ciek)."""
    lines, names = ctx.shared["bdot_names"]
    c = ctx.courses[cid]
    ways = set(c.ways)
    geom = shapely.union_all([shapely.linestrings(ctx.net.xy[w]) for w in c.ways])
    k = ksng.norm(name)
    near = tree.query(geom, predicate="dwithin", distance=BUFFER_M)
    near = [i for i in near if ksng.norm(names[i]) == k]
    if not near:
        return 0.0
    pts, _, w = sample(lines[near])
    pi, wi = way_owner.query_nearest(pts, max_distance=BUFFER_M, all_matches=False)
    hit = np.array([int(x) in ways for x in wi], dtype=bool)
    return float(w[pi[hit]].sum() / max(ctx.net.length[c.ways].sum(), 1.0))


def pre_chain(ctx) -> None:
    opts = ctx.options
    if opts.get("no_ksngfix"):
        return
    src = Path(opts.get("data", "data")) / "ksng"
    paths = [src / "wody_plynace.csv", src / "wody_stojace.csv"]
    if not paths[0].exists():
        ctx.log(f"ksngfix: brak {paths[0]} – krok pominięty")
        return
    flowing = ksng.read_csv(paths[0])
    names = ksng.NameDict(*(ksng.read_csv(p) for p in paths if p.exists()))
    from ..pipeline import transformers
    fwd, _ = transformers()
    info = {c.id: (c.key, c.name, c.mouth_id) for c in ctx.courses}

    def geom_of(cid):
        c = ctx.courses[cid]
        if not c.ways:
            return None
        return shapely.union_all([shapely.linestrings(ctx.net.xy[w]) for w in c.ways])

    cands = ksng.name_checks(info, flowing, names, geom_of, fwd)
    wd_items = (ctx.shared.get("wikidata") or {}).get("items", {})
    tree = way_owner = None
    if ctx.shared.get("bdot_names") is not None and len(ctx.shared["bdot_names"][0]):
        tree = STRtree(ctx.shared["bdot_names"][0])
        way_owner = STRtree(np.array([shapely.linestrings(a) for a in ctx.net.xy], dtype=object))
    fixed, cnt, done = [], Counter(), set()
    for r in cands:
        cid, new = r["cid"], r["nazwa"]
        c = ctx.courses[cid]
        if cid in done or c.foreign or c.name != r["nazwa_u_nas"]:
            continue
        how = None
        label = (wd_items.get(c.qid) or {}).get("label") if c.qid else None
        if label and ksng.norm(label) == ksng.norm(new):
            how = "wikidata"
        elif tree is not None and bdot_support(ctx, cid, new, tree, way_owner) >= BDOT_SHARE:
            how = "bdot"
        cnt[(r["wynik"], how or "brak_potwierdzenia")] += 1
        if how is None:
            continue
        done.add(cid)
        old = c.name
        ctx.set_name(cid, new, how)
        fixed.append({"old": old, "new": new, "source": how, "kind": r["wynik"], "evidence": r["dowod"],
                      "ways": len(c.ways)})
    ctx.stats["ksngfix"] = {"candidates": len(cands), "fixed": fixed,
                            "by_result": {f"{a}/{b}": n for (a, b), n in sorted(cnt.items())}}
    ctx.log(f"ksngfix: kandydatów {len(cands)}, poprawionych nazw {len(fixed)} "
            f"({dict(Counter(f['source'] for f in fixed))})")
    for f in fixed:
        ctx.log(f"ksngfix:   {f['old']} → {f['new']} ({f['source']}; {f['evidence']})")

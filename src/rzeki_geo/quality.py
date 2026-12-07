"""Miary jakości (§ 7.3): % długości z łańcuchem do morza i % bezimiennych z „dopływ X”."""
from __future__ import annotations

from collections import defaultdict

import numpy as np

from .courses import Course, chain
from .network import Network

THRESHOLDS = {"river": 97.0, "stream": 93.0, "unnamed_stream": 90.0}
# schemat 2 (projekt jezior § 7.2, projekt źródeł § 7.2)
WATER_THRESHOLDS = {"big_named_pct": 95.0, "big_outflow_pct": 75.0}
POINT_THRESHOLDS = {"waterfalls_named_on_course_pct": 95.0}
SIZE_LIMIT_MB = 220.0


def course_status(courses: list[Course]) -> tuple[np.ndarray, np.ndarray]:
    """(dochodzi_do_morza[bool], ma_nazwany_ciek_w_dół[bool]) dla każdego cieku."""
    n = len(courses)
    to_sea = np.zeros(n, bool)
    trib = np.zeros(n, bool)
    for c in courses:
        ch, sea = chain(courses, c.id)
        to_sea[c.id] = sea is not None
        trib[c.id] = any(courses[x].name for x in ch[1:])
    return to_sea, trib


def measure(net: Network, courses: list[Course], course_of: np.ndarray, inside: np.ndarray | None = None) -> dict:
    """Miary po długości odcinków; ``inside`` ogranicza je do odcinków w Polsce."""
    to_sea, trib = course_status(courses)
    if inside is None:
        inside = np.ones(len(net), bool)
    named = np.array([courses[int(c)].name is not None for c in course_of])
    sea_w = to_sea[course_of]
    trib_w = trib[course_of]
    res: dict = defaultdict(dict)
    for kind in ("river", "stream", "canal", "ditch", "drain"):
        m = np.array([k == kind for k in net.kind]) & inside
        for label, mask in (("named", m & named), ("unnamed", m & ~named)):
            tot = float(net.length[mask].sum())
            res[f"{label}_{kind}"] = {
                "km": round(tot / 1000, 1),
                "to_sea_pct": round(100 * float(net.length[mask & sea_w].sum()) / tot, 2) if tot else None,
                "tributary_pct": round(100 * float(net.length[mask & trib_w].sum()) / tot, 2) if tot else None,
            }
    return dict(res)


def format_quality(q: dict) -> list[str]:
    out = []
    checks = [("named_river", "to_sea_pct", THRESHOLDS["river"], "nazwane rzeki → morze"),
              ("named_stream", "to_sea_pct", THRESHOLDS["stream"], "nazwane strumienie → morze"),
              ("named_canal", "to_sea_pct", None, "nazwane kanały → morze"),
              ("unnamed_stream", "tributary_pct", THRESHOLDS["unnamed_stream"], "bezimienne strumienie z „dopływ X”"),
              ("unnamed_ditch", "tributary_pct", None, "rowy bez nazwy z „dopływ X”"),
              ("unnamed_drain", "tributary_pct", None, "rowy odwadniające bez nazwy z „dopływ X”"),
              ("unnamed_stream", "to_sea_pct", None, "bezimienne strumienie → morze")]
    for key, field, thr, label in checks:
        v = q.get(key, {}).get(field)
        km = q.get(key, {}).get("km")
        if v is None:
            continue
        mark = "" if thr is None else ("  OK" if v >= thr else f"  PONIŻEJ PROGU {thr:.0f} %")
        out.append(f"  {label:42s} {v:6.2f} %  ({km:,.0f} km){mark}".replace(",", " "))
    return out


def format_quality2(q: dict) -> list[str]:
    """Progi schematu 2: zbiorniki > 100 ha z nazwą i z odpływem, nazwane wodospady przy cieku."""
    out = []
    w = q.get("waters")
    if w:
        big = w.get("big") or 0
        for label, num, thr in (("zbiorniki > 100 ha z nazwą", w.get("big_named", 0), WATER_THRESHOLDS["big_named_pct"]),
                                ("zbiorniki > 100 ha z odpływem z topologii", w.get("big_outflow", 0),
                                 WATER_THRESHOLDS["big_outflow_pct"])):
            pct = 100.0 * num / big if big else 0.0
            mark = "  OK" if pct >= thr else f"  PONIŻEJ PROGU {thr:.0f} %"
            out.append(f"  {label:42s} {pct:6.2f} %  ({num} z {big}){mark}")
    pt = q.get("points")
    if pt:
        n = pt.get("waterfalls_named") or 0
        k = pt.get("waterfalls_named_on_course") or 0
        pct = 100.0 * k / n if n else 0.0
        thr = POINT_THRESHOLDS["waterfalls_named_on_course_pct"]
        out.append(f"  {'nazwane wodospady z ciekiem ≤ 25 m':42s} {pct:6.2f} %  ({k} z {n})"
                   + ("  OK" if pct >= thr else f"  PONIŻEJ PROGU {thr:.0f} %"))
    return out

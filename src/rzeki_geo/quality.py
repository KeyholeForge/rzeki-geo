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
SIZE_LIMIT_MB = 220.0          # cel wariantu B (projekt jezior § 7.2)
SIZE_HARD_LIMIT_MB = 250.0     # limit twardy: powyżej – oszczędności, nie podnoszenie limitu
# część morska (projekt jezior § 2.8.1, § 7.2): akweny z tabeli i oczekiwany rodzic (None = dowolny akwen morski);
# zalewy odpływające do zatok – wg data/marine_outflow.csv
SEA_NAME = "Morze Bałtyckie"
MARINE_EXPECTED = {
    "Zatoka Pomorska": SEA_NAME, "Zatoka Gdańska": SEA_NAME, "Zalew Wiślany": "Zatoka Gdańska",
    "Zatoka Pucka": "Zatoka Gdańska", "Zewnętrzna Zatoka Pucka": "Zatoka Pucka",
    "Zatoka Pucka Wewnętrzna": "Zatoka Pucka", "Zatoka Rewska": "Zatoka Pucka Wewnętrzna",
    "Zalew Szczeciński": "Zatoka Pomorska", "Roztoka Odrzańska": "Zalew Szczeciński",
    "Zalew Kamieński": "Zatoka Pomorska",
    **{n: None for n in ("Zatoka Cicha", "Zatoka Skoszewska", "Zatoka Wrzosowska", "Zatoka Świdna",
                         "Zatoka Nowowarpieńska", "Zatoka Stepnicka", "Zatoka Boleń", "Promna", "Zatoka Wódzka",
                         "Wielkomękowska Głębia", "Karpinka", "Gąsierzyńska Zatoka", 'Zatoczka "Dzikiej Róży"')},
}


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
    osm = ~net.bdot
    for kind in ("river", "stream", "canal", "ditch", "drain"):
        m = np.array([k == kind for k in net.kind]) & inside & osm
        for label, mask in (("named", m & named), ("unnamed", m & ~named)):
            tot = float(net.length[mask].sum())
            res[f"{label}_{kind}"] = {
                "km": round(tot / 1000, 1),
                "to_sea_pct": round(100 * float(net.length[mask & sea_w].sum()) / tot, 2) if tot else None,
                "tributary_pct": round(100 * float(net.length[mask & trib_w].sum()) / tot, 2) if tot else None,
            }
    m = net.bdot & inside   # rowy z BDOT10k osobno – nie zmieniają miar i progów OSM (#7)
    tot = float(net.length[m].sum())
    if tot:
        res["bdot_ditch"] = {
            "km": round(tot / 1000, 1),
            "to_sea_pct": round(100 * float(net.length[m & sea_w].sum()) / tot, 2),
            "tributary_pct": round(100 * float(net.length[m & trib_w].sum()) / tot, 2),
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
              ("unnamed_stream", "to_sea_pct", None, "bezimienne strumienie → morze"),
              ("bdot_ditch", "tributary_pct", None, "rowy z BDOT10k z „dopływ X”"),
              ("bdot_ditch", "to_sea_pct", None, "rowy z BDOT10k → morze")]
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
    m = (w or {}).get("marine")
    if m:
        out += format_marine(m)
    pt = q.get("points")
    if pt:
        n = pt.get("waterfalls_named") or 0
        k = pt.get("waterfalls_named_on_course") or 0
        pct = 100.0 * k / n if n else 0.0
        thr = POINT_THRESHOLDS["waterfalls_named_on_course_pct"]
        out.append(f"  {'nazwane wodospady z ciekiem ≤ 25 m':42s} {pct:6.2f} %  ({k} z {n})"
                   + ("  OK" if pct >= thr else f"  PONIŻEJ PROGU {thr:.0f} %"))
    return out


def marine_check(m: dict) -> dict:
    """Progi „morze” (§ 7.2): akweny z tabeli § 2.8.1 z poprawnym rodzicem, brak nieoczekiwanych zatok morskich
    (zatoki jezior), wszystkie stacje sea/lagoon przypisane."""
    lst = {a["name"]: a for a in m.get("list") or []}
    missing = [n for n in [SEA_NAME] + list(MARINE_EXPECTED) if n not in lst]
    bad_parent = [(n, lst[n].get("parent"), p) for n, p in MARINE_EXPECTED.items()
                  if n in lst and p is not None and lst[n].get("parent") != p]
    unexpected = [n for n in lst if n != SEA_NAME and n not in MARINE_EXPECTED]
    return {"missing": missing, "bad_parent": bad_parent, "unexpected": unexpected,
            "stations": m.get("stations", 0), "stations_total": m.get("stations_total", 0)}


def format_marine(m: dict) -> list[str]:
    c = marine_check(m)
    n_exp = len(MARINE_EXPECTED) + 1
    ok_akw = not c["missing"] and not c["bad_parent"]
    out = [f"  {'morze: akweny z § 2.8.1 z poprawnym rodzicem':42s} {n_exp - len(c['missing']) - len(c['bad_parent']):6d}"
           f" z {n_exp}" + ("  OK" if ok_akw else "  BŁĄD")]
    for n in c["missing"]:
        out.append(f"    brak: {n}")
    for n, got, want in c["bad_parent"]:
        out.append(f"    rodzic {n}: {got} (oczekiwany {want})")
    out.append(f"  {'morze: akweny spoza tabeli (zatoki jezior?)':42s} {len(c['unexpected']):6d}"
               + ("  OK" if not c["unexpected"] else "  DO PRZEGLĄDU: " + ", ".join(c["unexpected"])))
    st, tot = c["stations"], c["stations_total"]
    out.append(f"  {'morze: stacje IMGW sea/lagoon z akwenem':42s} {st:6d} z {tot}" + ("  OK" if st == tot else "  BŁĄD"))
    return out

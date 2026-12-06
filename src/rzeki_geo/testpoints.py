"""Lista testowa ``tests/geo_points.csv`` (§ 7.3) – sprawdzanie punktów na zbudowanej bazie.

Kolumny: ``id,lat,lon,accuracy_m,expected_mode,expected_names,expected_qid,expected_chain,tests,notes``;
nazwy i QID rozdzielone ``|`` (dowolny z nich), łańcuch ` → `. Konwencje opisuje ``tests/geo_points.md``. Sprawdzenie QID jest
pomijane, dopóki baza nie ma żadnego QID (krok Wikidata działa jako rozszerzenie).
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path

from .lookup import GeoDB

SEA_ALIASES = {"bałtyk": "baltic", "morze bałtyckie": "baltic", "morze północne": "north",
               "morze czarne": "black"}
_SPLIT = re.compile(r"\s*/\s*|\s+-\s+")


def _norm(s: str | None) -> str:
    return re.sub(r"\s+", " ", s or "").strip().lower()


def _names(entry: dict) -> set[str]:
    out = set()
    for n in [entry.get("name"), entry.get("display_name")] + list(entry.get("alt_names") or []):
        if n:
            out.add(_norm(n))
            out |= {_norm(p) for p in _SPLIT.split(n)}
    return out


@dataclass
class Result:
    id: str
    ok: bool
    problems: list[str]
    got: str


def load(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _matches(entry: dict, expected: str) -> bool:
    e = _norm(expected)
    if e.startswith("dopływ "):
        t = entry.get("tributary_of")
        return bool(t) and not entry.get("name") and _norm(e[7:]) in _names(t)
    return e in _names(entry)


def actual_chain(c: dict) -> tuple[list[dict], str | None]:
    """Łańcuch do porównania: od cieku z karty (dla bezimiennego – od X z „dopływ X”), tylko nazwane ogniwa,
    bez powtórzeń z rzędu; plus kod morza."""
    links = [c] + list(c.get("chain") or [])
    if not c.get("name"):
        links = list(c.get("chain") or [])
    out: list[dict] = []
    for l in links:
        if not l.get("name"):
            continue
        if out and _norm(out[-1]["name"]) == _norm(l["name"]):
            continue
        out.append(l)
    return out, c.get("sea")


def _align(expected: list[str], links: list[dict]) -> bool:
    """Każde ogniwo łańcucha musi odpowiadać kolejnym nazwom oczekiwanym; kilka kolejnych nazw może wskazywać
    ten sam ciek, gdy nosi on obie (np. „Odra Zachodnia → Odra” to jeden ciek Odra z odcinkiem Odra Zachodnia)."""
    i = 0
    for a in links:
        names = _names(a)
        if i >= len(expected) or _norm(expected[i]) not in names:
            return False
        while i < len(expected) and _norm(expected[i]) in names:
            i += 1
    return i == len(expected)


def check(db: GeoDB, row: dict, check_qid: bool | None = None) -> Result:
    if check_qid is None:
        check_qid = db._conn().execute("SELECT 1 FROM course WHERE qid IS NOT NULL LIMIT 1").fetchone() is not None
    acc = float(row["accuracy_m"]) if row.get("accuracy_m") else None
    res = db.nearby(float(row["lat"]), float(row["lon"]), acc, with_map=False)
    probs = []
    mode = res["mode"]
    exp_mode = row["expected_mode"].strip()
    cands = res["candidates"]
    got = f"{mode}: " + " | ".join(
        f"{c['display_name']}{' (dopływ ' + c['tributary_of']['name'] + ')' if c.get('tributary_of') else ''} "
        f"{c['distance_m']:.0f} m [{' → '.join(l['name'] for l in actual_chain(c)[0])}"
        f"{' → ' + c['sea'] if c.get('sea') else ' → ?'}]" for c in cands)
    if res.get("nearest"):
        n = res["nearest"]
        got += f" nearest={n['course']['display_name']} {n['distance_m']:.0f} m {n['direction']}"
    if mode != exp_mode:
        probs.append(f"tryb {mode} ≠ {exp_mode}")
    names = [n for n in (row.get("expected_names") or "").split("|") if n.strip()]
    main = None
    if exp_mode == "none":
        if names:
            n = res.get("nearest")
            if not n or not any(_matches(n["course"], x) for x in names):
                probs.append(f"najbliższy ≠ {names}")
        return Result(row["id"], not probs, probs, got)
    if exp_mode == "outside":
        return Result(row["id"], not probs, probs, got)
    if not cands:
        probs.append("brak kandydatów")
        return Result(row["id"], False, probs, got)
    if exp_mode == "list" and len(names) > 1:
        for x in names:
            if not any(_matches(c, x) for c in cands):
                probs.append(f"brak {x!r} na liście")
        main = cands[0] if _matches(cands[0], names[0]) else next((c for c in cands if _matches(c, names[0])), None)
        if not _matches(cands[0], names[0]):
            probs.append(f"pierwszy na liście nie {names[0]!r}")
    else:
        main = cands[0]
        if names and not any(_matches(main, x) for x in names):
            probs.append(f"kandydat {main['display_name']!r} ≠ {names}")
    if main is None:
        return Result(row["id"], False, probs, got)
    if check_qid and row.get("expected_qid") and main.get("qid") not in row["expected_qid"].split("|"):
        probs.append(f"QID {main.get('qid')} ≠ {row['expected_qid']}")
    exp_chain = [x for x in (row.get("expected_chain") or "").split("→") if x.strip()]
    if not exp_chain:
        if main.get("chain_complete"):
            probs.append("oczekiwany „dalszy bieg nieustalony”")
    else:
        sea_exp = SEA_ALIASES.get(_norm(exp_chain[-1]))
        exp_links = exp_chain[:-1] if sea_exp else exp_chain
        links, sea = actual_chain(main)
        ok = _align(exp_links, links)
        if sea_exp and sea != sea_exp:
            ok = False
        if not ok:
            probs.append("łańcuch " + " → ".join(a["name"] for a in links) + f" → {sea or '?'}"
                         + " ≠ " + " → ".join(x.strip() for x in exp_chain))
    return Result(row["id"], not probs, probs, got)


def run(db: GeoDB, path: Path) -> list[Result]:
    has_qid = db._conn().execute("SELECT 1 FROM course WHERE qid IS NOT NULL LIMIT 1").fetchone() is not None
    return [check(db, r, has_qid) for r in load(path)]

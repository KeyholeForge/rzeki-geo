"""Lista testowa ``tests/geo_points.csv`` (§ 7.3) – sprawdzanie punktów na zbudowanej bazie.

Kolumny: ``id,lat,lon,accuracy_m,expected_mode,expected_names,expected_qid,expected_chain,tests,notes``;
nazwy i QID rozdzielone ``|`` (dowolny z nich), łańcuch ` → `. Konwencje opisuje ``tests/geo_points.md``. Sprawdzenie QID jest
pomijane, dopóki baza nie ma żadnego QID (krok Wikidata działa jako rozszerzenie).

Schemat 2 – kolumny dodatkowe (puste = bez sprawdzenia):

* ``expected_primary`` – ``water`` | ``course`` | ``none`` (= ``primary`` puste);
* ``checks`` – asercje rozdzielone ``;`` na wyniku ``nearby``: ``ścieżka op wartość``, gdzie ścieżka zaczyna się
  od ``water`` (pierwsza woda), ``waters`` (lista), ``point`` (punkt „Jesteś przy”), ``points``, ``cand`` (pierwszy
  kandydat), ``cands`` (lista), ``course[KLUCZ]`` (karta cieku po kluczu), a op to ``=`` (nazwa, liczba, ``null``),
  ``!=``, ``~`` (lista zawiera element o tej nazwie / tekst zawiera), ``!~``, ``>=``, ``<=`` (liczby; dla list
  długość). Skróty: ``nowater``, ``nopoint`` (brak punktu „Jesteś przy”), ``nodam``.
* wiersz bez ``lat`` z ``expected_mode`` = ``search:waters`` / ``search:points`` – wyszukiwarka; zapytanie
  w ``expected_names``, asercje na ścieżkach ``items``, ``first`` (pierwszy wynik), ``total``.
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


def _get(obj, path: list[str]):
    for k in path:
        if obj is None:
            return None
        if isinstance(obj, list):
            if k.isdigit():
                obj = obj[int(k)] if int(k) < len(obj) else None
                continue
            obj = [o.get(k) if isinstance(o, dict) else None for o in obj]
            continue
        obj = obj.get(k) if isinstance(obj, dict) else None
    return obj


def _eq(v, want: str) -> bool:
    w = want.strip()
    if w.lower() in ("null", "none"):
        return v is None or v == [] or v == {}
    if isinstance(v, bool):
        return v == (w.lower() in ("1", "true", "tak"))
    if isinstance(v, (int, float)):
        try:
            return abs(float(v) - float(w.replace(",", "."))) <= max(0.051, 0.006 * abs(float(v)))
        except ValueError:
            return False
    if isinstance(v, dict):
        return _norm(w) in _names(v) or _norm(w) == _norm(v.get("key"))
    if isinstance(v, list):
        return False
    return _norm(str(v)) == _norm(w) if v is not None else False


def _contains(v, want: str) -> bool:
    if isinstance(v, list):
        return any(_eq(x, want) or (isinstance(x, str) and _norm(want) in _norm(x)) for x in v)
    if isinstance(v, str):
        return _norm(want) in _norm(v)
    if isinstance(v, dict):
        return _eq(v, want)
    return False


_OPS = re.compile(r"^(.+?)\s*(!=|>=|<=|!~|=|~)\s*(.*)$")


def eval_checks(db: GeoDB, res: dict, checks: str) -> list[str]:
    """Asercje kolumny ``checks`` na wyniku ``nearby`` (albo wyszukiwarki)."""
    probs = []
    pts = res.get("points") or []
    roots = {
        "water": (res.get("waters") or [None])[0], "waters": res.get("waters") or [],
        "point": pts[0] if pts and pts[0].get("at") else None, "points": pts,
        "cand": (res.get("candidates") or [None])[0], "cands": res.get("candidates") or [],
        "items": res.get("items") or [], "first": (res.get("items") or [None])[0], "total": res.get("total"),
        "primary": res.get("primary"),
    }
    for chk in [c.strip() for c in (checks or "").split(";") if c.strip()]:
        if chk == "nowater":
            if res.get("waters"):
                probs.append(f"oczekiwany brak wód, jest {res['waters'][0]['display_name']}")
            continue
        if chk == "nopoint":
            if roots["point"]:
                probs.append(f"oczekiwany brak punktu „Jesteś przy”, jest {roots['point']['display_name']}")
            continue
        if chk == "nodam":
            w = roots["water"]
            if w and w.get("dam"):
                probs.append(f"oczekiwany brak zapory, jest {w['dam']}")
            continue
        m = _OPS.match(chk)
        if not m:
            probs.append(f"nieczytelna asercja {chk!r}")
            continue
        path, op, want = m.group(1).strip(), m.group(2), m.group(3).strip()
        cm = re.match(r"^course\[([^\]]+)\](.*)$", path)
        if cm:
            obj = db.course(cm.group(1))
            parts = [x for x in cm.group(2).split(".") if x]
        else:
            parts = path.split(".")
            obj = roots.get(parts[0])
            parts = parts[1:]
        v = _get(obj, parts)
        if op in ("=", "!="):
            ok = _eq(v, want)
            ok = ok if op == "=" else not ok
        elif op in ("~", "!~"):
            ok = _contains(v, want)
            ok = ok if op == "~" else not ok
        else:
            n = len(v) if isinstance(v, (list, dict)) else v
            try:
                ok = n is not None and (float(n) >= float(want) if op == ">=" else float(n) <= float(want))
            except (TypeError, ValueError):
                ok = False
        if not ok:
            shown = v
            if isinstance(v, dict):
                shown = v.get("display_name") or v.get("name") or v
            elif isinstance(v, list):
                shown = [x.get("display_name") if isinstance(x, dict) else x for x in v][:8]
            probs.append(f"{path} {op} {want} (jest: {shown})")
    return probs


def _summary2(res: dict) -> str:
    out = ""
    if "primary" in res:
        ws = res.get("waters") or []
        out += f" primary={res.get('primary')} waters=[" + ", ".join(
            f"{w['display_name']} ({w['kind']}{', w środku' if w.get('inside') else ''} {w['distance_m']:.0f} m"
            f"{', zapora: ' + str(w['dam'].get('name')) if w.get('dam') else ''})" for w in ws) + "]"
    if res.get("points"):
        out += " points=[" + ", ".join(f"{p['display_name']} {p['kind']} {p['distance_m']:.0f} m"
                                       f"{' at' if p.get('at') else ''}" for p in res["points"]) + "]"
    return out


def check_search(db: GeoDB, row: dict) -> Result:
    kind = row["expected_mode"].split(":", 1)[1]
    q = row.get("expected_names") or ""
    res = db.search_waters(q) if kind == "waters" else db.search_points(q)
    got = f"{kind}({q}): " + " | ".join(
        f"{i['name']} ({i['kind']}{', odpływ ' + str((i.get('outflow') or {}).get('display_name')) if kind == 'waters' else ''}"
        f"{', na ' + str((i.get('course') or {}).get('display_name')) if kind == 'points' else ''})"
        for i in res["items"][:8])
    probs = eval_checks(db, res, row.get("checks") or "")
    return Result(row["id"], not probs, probs, got)


def check(db: GeoDB, row: dict, check_qid: bool | None = None) -> Result:
    if (row.get("expected_mode") or "").startswith("search:"):
        return check_search(db, row)
    if check_qid is None:
        check_qid = db._conn().execute("SELECT 1 FROM course WHERE qid IS NOT NULL LIMIT 1").fetchone() is not None
    acc = float(row["accuracy_m"]) if row.get("accuracy_m") else None
    res = db.nearby(float(row["lat"]), float(row["lon"]), acc, with_map=False)
    probs = []
    mode = res["mode"]
    exp_mode = (row.get("expected_mode") or "").strip()
    cands = res["candidates"]
    got = f"{mode}: " + " | ".join(
        f"{c['display_name']}{' (dopływ ' + c['tributary_of']['name'] + ')' if c.get('tributary_of') else ''} "
        f"{c['distance_m']:.0f} m [{' → '.join(l['name'] for l in actual_chain(c)[0])}"
        f"{' → ' + c['sea'] if c.get('sea') else ' → ?'}]" for c in cands)
    if res.get("nearest"):
        n = res["nearest"]
        got += f" nearest={n['course']['display_name']} {n['distance_m']:.0f} m {n['direction']}"
    got += _summary2(res)
    exp_primary = (row.get("expected_primary") or "").strip()
    if exp_primary:
        want = None if exp_primary == "none" else exp_primary
        if res.get("primary") != want:
            probs.append(f"primary {res.get('primary')} ≠ {exp_primary}")
    if row.get("checks"):
        probs += eval_checks(db, res, row["checks"])
    if not exp_mode:
        return Result(row["id"], not probs, probs, got)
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

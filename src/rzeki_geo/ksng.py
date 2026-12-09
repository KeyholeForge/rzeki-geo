"""Kontrola jakości z urzędowymi wykazami hydronimów KSNG (#8, #9).

Źródło: Komisja Standaryzacji Nazw Geograficznych, „Nazewnictwo geograficzne Polski. Tom I. Hydronimy” (2006),
część 1 – wody płynące, część 2 – wody stojące (PDF, CC BY-SA 4.0 / materiał urzędowy; podpis „KSNG, Nazewnictwo
geograficzne Polski, t. I Hydronimy, 2006”). Wykaz służy tylko do kontroli: wynik to listy do przejrzenia, nic nie
trafia do bazy ani do aplikacji. Przy konflikcie z PRNG wygrywa PRNG.

- ``rzeki-geo ksng-parse PDF…`` → ``data/ksng/wody_plynace.csv`` i/lub ``data/ksng/wody_stojace.csv``
  (``pdftotext -layout``; wiersze łamane na kilka linii sklejane po kolumnach; nazwa w zwykłym szyku:
  „Białoborski, Kanał” → „Kanał Białoborski”).
- ``rzeki-geo ksng-report geo-RRRRMMDD.db`` → ``out/ksng/wody_plynace-RRRRMMDD.csv`` (łańcuch kontra
  recypient, #8) i ``out/ksng/wody_stojace-RRRRMMDD.csv`` (nazwy i rodzaje wód stojących, #9) z podsumowaniem.
"""
from __future__ import annotations

import csv
import json
import re
import sqlite3
import subprocess
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

COORD = re.compile(r"(\d{1,2})°(\d{1,2})’(\d{1,2})”\s+(\d{1,2})°(\d{1,2})’(\d{1,2})”")
SEG = re.compile(r"\S+(?: \S+)*")
KINDS_FLOWING = ("ramię boczne", "stare koryto", "potok", "struga", "rzeka", "kanał", "rów", "strumień", "ramię",
                 "źródła", "źródło", "wodospady", "wodospad")
KINDS_STANDING = ("jeziora", "jezioro", "stawy", "staw", "zbiorniki", "zbiornik", "zatoka", "mielizna", "cieśnina",
                  "głębia", "zalew", "morze", "płycizna", "starorzecze", "glinianka", "toń", "przesmyk")
HEADER_WORDS = ("Nazwa obiektu", "Name of", "Rodzaj", "Współrzędne", "wodnego", "obiektu", "latitude", "genitive",
                "Końcówka", "hydronyms", "Kind of", "Geographic", "Remarks", "WYKAZ", "LIST OF", "Commune", "Voivodship",
                "Recipient", "w dopełniaczu", "nazwy w", "geograficzne", "szerokość")
SECTION = re.compile(r"\b(gb|śrb|db)\.\s*[−–-]\s*([^;(]+)")
FLOWING_COLS = ["nazwa", "nazwa_wykaz", "koncowka", "dopelniacz", "rodzaj", "recypient", "lat", "lon", "uwagi"]
STANDING_COLS = ["nazwa", "nazwa_wykaz", "koncowka", "dopelniacz", "rodzaj", "jednostka", "lat", "lon", "uwagi"]
MATCH_COURSE_M = 1000.0
MATCH_WATER_M = 200.0
GENERIC = {"jezioro", "jeziorko", "jeziora", "staw", "stawy", "stawek", "zbiornik", "zbiorniki", "wodny", "wodne",
           "zalew", "zatoka", "zatoczka", "glinianka", "żwirownia", "starorzecze", "oczko"}
KIND_MAP = {"jezioro": {"lake", "oxbow", "lagoon", "dam_reservoir", "reservoir", "quarry", "water"},
            "jeziora": {"lake", "water"},
            "staw": {"pond", "fishpond", "basin", "water", "quarry", "moat"},
            "stawy": {"pond", "fishpond", "basin", "water"},
            "zbiornik": {"reservoir", "dam_reservoir", "basin", "water", "quarry"},
            "zbiorniki": {"reservoir", "dam_reservoir", "basin", "water"},
            "zalew": {"lagoon", "reservoir", "dam_reservoir", "bay", "water"},
            "zatoka": {"bay", "lake", "lagoon", "water"}}


# --- parsowanie -------------------------------------------------------------------------------------
def natural_name(s: str) -> str:
    """„Białoborski, Kanał” → „Kanał Białoborski”; „Aniołowo, Potok” → „Potok Aniołowo”."""
    s = " ".join(s.split()).rstrip(",")
    if ", " in s:
        a, b = s.split(", ", 1)
        return f"{b} {a}"
    return s


VOWELS = set("aeiouyąęó")
POLISH = set("aąbcćdeęfghijklłmnńoóprsśtuwyzźżqvx")


def _gen_word(w: str, e: str) -> str:
    """Dopełniacz wyrazu z końcówki KSNG: „Białka” -i → „Białki”, „Ambrowski” -ego → „Ambrowskiego”,
    „Astrabiec” -bca → „Astrabca”, „Abramów” -owa → „Abramowa”, „Rów” -u → „Rowu”."""
    e = e.lstrip("-−")
    if not e or not w:
        return w
    fw, fe = fold(w), fold(e)
    # końcówka zastępuje ogon wyrazu (od litery, od której się zaczyna)
    if fe[0] not in VOWELS:
        p = fw.rfind(fe[0], max(1, len(fw) - 5))
        if p > 0:
            stem = re.sub(r"ó([^aeiouyąęó]*)$", r"o\1", w[:p])   # Bóbr -bru → Bobru
            return stem + e
    elif len(fe) >= 2:
        p = fw.rfind(fe[:2], max(1, len(fw) - 4))
        if p > 0:
            return w[:p] + e
    if w[-1].lower() in VOWELS:                      # samogłoska końcowa wymieniana
        stem = w[:-1]
        if stem[-2:].lower() == "ij" and fe.startswith("ii"):
            stem = stem[:-2]                          # Sołokija -ii → Sołokii
        if stem[-1:].lower() in ("k", "g") and fe[0] == "e":
            e = "i" + e                               # -kiego, -giej
        return stem + e
    m = re.search(r"ó([^aeiouyąęó]+)$", w)          # Rów → Rowu, Bór → Boru
    if m:
        w = w[:m.start()] + "o" + m.group(1)
    if w[-1:].lower() in ("k", "g") and fe[0] == "e":
        e = "i" + e
    return w + e


def genitive(name_wykaz: str, ending: str) -> str | None:
    """Pełny dopełniacz w zwykłym szyku: („Białoborski, Kanał”, „-ego, -u”) → „Kanału Białoborskiego”,
    („Babia Ława”, „-ej -y”) → „Babiej Ławy”, („Aniołowo, Potok”, „Aniołowo, -u”) → „Potoku Aniołowo”."""
    if not ending or not name_wykaz:
        return None
    a, b = (name_wykaz.split(", ", 1) + [""])[:2]
    words = a.split() + b.split()
    toks = ending.replace(",", " ").split()
    out = []
    for i, w in enumerate(words):
        t = toks[i] if i < len(toks) else None
        out.append(_gen_word(w, t) if t and t[0] in "-−" else (t or w))   # „-ego, Rowu” – pełna forma
    na = len(a.split())
    ga, gb = " ".join(out[:na]), " ".join(out[na:])
    return f"{gb} {ga}" if gb else ga


def polish_only(s: str) -> bool:
    return all(c.lower() in POLISH for c in s if c.isalpha())


def _dms(d, m, s) -> float:
    return round(int(d) + int(m) / 60 + int(s) / 3600, 5)


def _join(a: str, b: str) -> str:
    if not a:
        return b
    if a.endswith("-") and b.startswith("-"):
        return a + b[1:]
    if a.endswith("-") or a.endswith("−"):
        return a + b
    return f"{a} {b}"


def _is_header(line: str) -> bool:
    s = line.strip()
    return not s or s.isdigit() or any(w in line for w in HEADER_WORDS)


def _split_kind(segs, kind_re, kind_end):
    """(nazwa z wykazu, końcówka dopełniacza, rodzaj, reszta wiersza przed współrzędnymi, indeks segmentu
    z rodzajem)."""
    if not segs:
        return None, None, None, None, None
    for i, (t, _) in enumerate(segs):
        if i > 0 and kind_re.match(t):
            m = kind_re.match(t)
            return (segs[0][0], " ".join(x for x, _ in segs[1:i]), m.group(1),
                    " ".join([m.group(2) or ""] + [x for x, _ in segs[i + 1:]]).strip(), i)
    # rodzaj sklejony z końcówką dopełniacza („Kamińskiego, -a jezioro”) albo z nazwą („Chechło-Nakło, Jezioro
    # Chechło-Nakło, zbiornik”); albo rodzaj wielką literą jako osobna kolumna („Staw”)
    for i, (t, _) in enumerate(segs):
        m = kind_end.match(t)
        if m and m.group(2).islower():
            rest = " ".join(x for x, _ in segs[i + 1:])
            if i > 0:
                return segs[0][0], " ".join([x for x, _ in segs[1:i]] + [m.group(1)]), m.group(2), rest, i
            words = m.group(1).split()
            cut = next((j for j in range(2, len(words)) if words[j] == words[0] or words[j].startswith("-")), len(words))
            return " ".join(words[:cut]), " ".join(words[cut:]), m.group(2), rest, i
    for i, (t, _) in enumerate(segs):
        if i > 1 and kind_re.match(t.lower()):
            m = kind_re.match(t.lower())
            return segs[0][0], " ".join(x for x, _ in segs[1:i]), m.group(1), " ".join(x for x, _ in segs[i + 1:]), i
    return None, None, None, None, None


def parse_text(text: str, standing: bool) -> list[dict]:
    """Wiersze wykazu z tekstu ``pdftotext -layout`` (część 1 do „WYKAZ NAZW ŹRÓDEŁ”)."""
    kinds = KINDS_STANDING if standing else KINDS_FLOWING
    alt = "|".join(re.escape(k) for k in kinds)
    kind_re = re.compile(r"^(" + alt + r")(?:\s+(.*))?$")
    kind_end = re.compile(r"^(.*\S)\s+(" + alt + r")$", re.I)
    rows: list[dict] = []
    cur = None
    for line in text.splitlines():
        if not standing and "WYKAZ NAZW ŹRÓDEŁ" in line:
            break
        line = line.replace("\f", "")
        m = COORD.search(line)
        if m:
            left = line[:m.start()]
            segs = [(x.group(0), x.start()) for x in SEG.finditer(left)]
            name0, ending, kind, rest, k = _split_kind(segs, kind_re, kind_end)
            if k is None:
                cur = None
                continue
            lat, lon = _dms(*m.group(1, 2, 3)), _dms(*m.group(4, 5, 6))
            if lat < lon:          # zamienione kolumny w wykazie (Sierżant, Jezioro Syczyńskie)
                lat, lon = lon, lat
            km_end = segs[k][1] + len(segs[k][0]) if kind_end.match(segs[k][0]) and not kind_re.match(segs[k][0]) else segs[k][1] + len(kind)
            cur = {"nazwa_wykaz": name0, "koncowka": ending, "rodzaj": kind, "rest": rest, "lat": lat, "lon": lon,
                   "_kind": segs[k][1] if k > 0 else 10 ** 6,
                   "uwagi": line[m.end():].strip(),
                   "_end": segs[1][1] if k > 0 and len(segs) > 1 else segs[0][1] + len(name0) + 1, "_rest": km_end,
                   "_coord": m.start(), "_uw": m.end()}
            rows.append(cur)
            continue
        if cur is None or _is_header(line):
            if not line.strip():
                continue
            if _is_header(line):
                continue
        if cur is None:
            continue
        for t, x in ((x.group(0), x.start()) for x in SEG.finditer(line)):
            if x < cur["_end"] - 1:
                cur["nazwa_wykaz"] = _join(cur["nazwa_wykaz"], t)
            elif x < cur["_kind"] - 1:
                cur["koncowka"] = _join(cur["koncowka"], t)
            elif x >= cur["_uw"] - 2:
                cur["uwagi"] = _join(cur["uwagi"], t)
            elif x >= cur["_rest"] - 2 and x < cur["_coord"]:
                cur["rest"] = _join(cur["rest"], t)
    out = []
    for r in rows:
        parts = re.split(r" (?=-\w)", r["nazwa_wykaz"], maxsplit=1)   # końcówka po jednej spacji
        if len(parts) == 2:
            r["nazwa_wykaz"], r["koncowka"] = parts[0], f"{parts[1]} {r['koncowka']}".strip()
        name = natural_name(r["nazwa_wykaz"])
        kon = " ".join((r["koncowka"] or "").split())
        d = {"nazwa": name, "nazwa_wykaz": " ".join(r["nazwa_wykaz"].split()), "koncowka": kon,
             "dopelniacz": genitive(r["nazwa_wykaz"], kon) or "", "rodzaj": r["rodzaj"],
             "lat": r["lat"], "lon": r["lon"], "uwagi": " ".join(r["uwagi"].split())}
        d["jednostka" if standing else "recypient"] = " ".join(r["rest"].split())
        out.append(d)
    return out


def parse_pdf(pdf: Path, standing: bool) -> list[dict]:
    text = subprocess.run(["pdftotext", "-layout", str(pdf), "-"], check=True, capture_output=True,
                          text=True).stdout
    return parse_text(text, standing)


def write_csv(rows: list[dict], path: Path, cols: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def read_csv(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["lat"], r["lon"] = float(r["lat"]), float(r["lon"])
    return rows


def parse(pdfs: list[Path], data_dir: Path, log=print) -> None:
    """Rozpoznaje część wykazu po nagłówku tabeli (kolumna „Recypient” – wody płynące)."""
    for pdf in pdfs:
        text = subprocess.run(["pdftotext", "-layout", "-l", "3", str(pdf), "-"], check=True, capture_output=True,
                              text=True).stdout
        standing = "Recipient" not in text
        rows = parse_pdf(pdf, standing)
        name = "wody_stojace.csv" if standing else "wody_plynace.csv"
        write_csv(rows, data_dir / "ksng" / name, STANDING_COLS if standing else FLOWING_COLS)
        bad = sum(1 for r in rows if not (49.0 <= r["lat"] <= 55.0 and 14.0 <= r["lon"] <= 24.2))
        log(f"ksng: {pdf.name} → {name}: {len(rows)} pozycji, {Counter(r['rodzaj'] for r in rows).most_common(6)}, "
            f"współrzędne poza Polską: {bad}")


# --- porównanie nazw --------------------------------------------------------------------------------
def norm(s: str | None) -> str:
    return " ".join((s or "").lower().replace("–", "-").replace("−", "-").split())


def fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", norm(s).replace("ł", "l"))
    return "".join(c for c in s if not unicodedata.combining(c))


def strip_generic(s: str) -> str:
    return " ".join(w for w in norm(s).split() if w not in GENERIC)


def name_keys(*names) -> set[str]:
    out = set()
    for n in names:
        if n:
            out.add(norm(n))
            out.add(norm(natural_name(n)))
    return out - {""}


def lev(a: str, b: str, cap: int = 3) -> int:
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def recipient_main(r: str) -> tuple[str, bool]:
    """(nazwa recypienta bez dopisku w nawiasie, czy jezioro): „Odra (Jez. Goplany)” → („Odra”, False),
    „jez. Kocioł” → („Kocioł”, True), „cieśn. Dziwna” → („Dziwna”, False)."""
    r = re.sub(r"\s*\(.*$", "", r).strip()
    r = re.sub(r"(?i)^(cieśn|zat|zb|kan|str|rz)\.\s*", "", r)
    m = re.match(r"(?i)^jez\.\s*(.+)$", r)
    if m:
        return m.group(1).strip(), True
    return r, bool(re.match(r"(?i)^jezioro\b|^jeziora\b", r))


class NameDict:
    """Słownik nazw z obu wykazów: mianowniki (obie kolejności) i dopełniacze."""

    def __init__(self, *row_lists):
        self.nom: set[str] = set()
        self.gen: dict[str, str] = {}
        self.by_fold: dict[str, list[dict]] = defaultdict(list)   # tylko wody płynące – kandydaci na literówki
        for rows in row_lists:
            for r in rows:
                for n in (r.get("nazwa"), r.get("nazwa_wykaz")):
                    if n:
                        self.nom.add(norm(n))
                if r.get("dopelniacz"):
                    self.gen.setdefault(norm(r["dopelniacz"]), r["nazwa"])
        self._del: dict[str, set[str]] = defaultdict(set)

    def index_flowing(self, rows):
        if self.by_fold:
            return
        for r in rows:
            f = fold(r["nazwa"])
            if f not in self.by_fold:
                for v in _deletes(f):
                    self._del[v].add(f)
            self.by_fold[f].append(r)

    def flag(self, name: str | None) -> str:
        k = norm(name)
        if not k:
            return ""
        if k in self.nom:
            return "w_ksng_gdzie_indziej"
        if k in self.gen:
            return "dopelniacz"
        return ""

    def similar(self, name: str) -> list[tuple[str, int]]:
        """Nazwy z wykazu wód płynących różniące się o 1 znak (krótkie) albo 1–2 znaki (≥ 7 liter)."""
        f = fold(name)
        cap = 1 if len(f) < 7 else 2
        seen = set()
        for v in _deletes(f):
            seen |= self._del.get(v, set())
        out = []
        for k in seen:
            d = lev(k, f, cap + 1)
            if 0 < d <= cap:
                out.append((k, d))
        return sorted(out, key=lambda x: x[1])


def _deletes(s: str, n: int = 2) -> set[str]:
    out, cur = {s}, {s}
    for _ in range(n):
        cur = {w[:i] + w[i + 1:] for w in cur for i in range(len(w))}
        out |= cur
    return out


LITEROWKA_M = 2_000.0      # pozycja z wykazu ≤ 2 km od naszego cieku
SEA_WORDS = ("morze", "bałtyk", "zatoka", "zalew")


# --- raport -----------------------------------------------------------------------------------------
def _to_xy():
    from pyproj import Transformer
    return Transformer.from_crs(4326, 2180, always_xy=True)


def _osm(t, i) -> str:
    return f"https://www.openstreetmap.org/{ {'w': 'way', 'r': 'relation', 'n': 'node'}.get(t, 'way')}/{i}" if i else ""


def report_flowing(db_path: Path, rows: list[dict], log=print, ndict: NameDict | None = None
                   ) -> tuple[list[dict], Counter]:
    """#8: dopasowanie cieku (nazwa + linia ≤ 1 km od ujścia z wykazu) i porównanie recypienta z łańcuchem.
    Dodatkowo nazwy cieków spoza słownika KSNG: ``literowka`` i ``dopelniacz``."""
    ndict = ndict or NameDict(rows)
    import numpy as np
    import shapely
    from . import encoding as enc
    from .lookup import GeoDB
    db = GeoDB(str(db_path))
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    cand = {}
    for cid, name, alts in con.execute("SELECT id, name, alt_names FROM course WHERE name IS NOT NULL"):
        cand[cid] = (name, name_keys(name, *(json.loads(alts) if alts else [])))
    tf = _to_xy()
    geoms, owner = [], []
    ids = list(cand)
    for s in range(0, len(ids), 900):
        part = ids[s:s + 900]
        q = f"SELECT course_id, geom FROM frag WHERE course_id IN ({','.join('?' * len(part))})"
        for cid, blob in con.execute(q, part):
            ll = np.array(enc.decode_line(blob))
            if len(ll) < 2:
                continue
            x, y = tf.transform(ll[:, 0], ll[:, 1])
            geoms.append(shapely.linestrings(np.column_stack([x, y])))
            owner.append(cid)
    geoms = np.array(geoms, dtype=object)
    owner = np.array(owner)
    tree = shapely.STRtree(geoms)
    by_owner = defaultdict(list)
    for g, c in enumerate(owner):
        by_owner[int(c)].append(g)
    # wody, do których wpływa ciek (recypient „jez. X”) i akweny morskie przy ujściu
    water_in = defaultdict(set)
    if db._has_water:
        for cid, name, alts in con.execute(
                "SELECT wc.course_id, w.name, w.alt_names FROM water_course wc JOIN water w ON w.id = wc.water_id "
                "WHERE wc.role IN ('in', 'through', 'mouth')"):
            water_in[cid] |= name_keys(name, *(json.loads(alts) if alts else []))
        try:
            for cid, name in con.execute("SELECT m.course_id, w.name FROM water_mouth m JOIN water w "
                                         "ON w.id = m.water_id"):
                water_in[cid] |= name_keys(name)
        except sqlite3.OperationalError:
            pass
    px, py = tf.transform([r["lon"] for r in rows], [r["lat"] for r in rows])
    pts = shapely.points(np.column_stack([px, py]))
    pi, gi = tree.query(pts, predicate="dwithin", distance=MATCH_COURSE_M)
    dist = shapely.distance(pts[pi], geoms[gi])
    best: dict[int, tuple[float, int]] = {}
    nearest: dict[int, dict[int, float]] = defaultdict(dict)
    for p, g, d in zip(pi, gi, dist):
        p, cid, d = int(p), int(owner[g]), float(d)
        r = rows[p]
        nearest[p][cid] = min(d, nearest[p].get(cid, 1e9))
        if not (cand[cid][1] & name_keys(r["nazwa"], r["nazwa_wykaz"])):
            continue
        if p not in best or d < best[p][0]:
            best[p] = (d, cid)
    out, cnt = [], Counter()
    for i, r in enumerate(rows):
        rec, rec_lake = recipient_main(r["recypient"])
        res = {"nazwa": r["nazwa"], "rodzaj": r["rodzaj"], "recypient_ksng": r["recypient"], "lat": r["lat"],
               "lon": r["lon"], "uwagi": r["uwagi"]}
        if i not in best:
            near = sorted(nearest.get(i, {}).items(), key=lambda kv: kv[1])
            kf = fold(r["nazwa"])
            rk0 = norm(rec)          # recypient leży przy ujściu – nie jest kandydatem na literówkę
            fuzzy = next(((c, d) for c, d in near if rk0 not in cand[c][1] and lev(fold(cand[c][0]), kf) <= 2), None)
            if fuzzy:
                c, d = fuzzy
                res.update({"wynik": "nazwa_prawie", "nazwa_u_nas": cand[c][0], "klucz": db._course_row(c)["key"] or "",
                            "odleglosc_m": round(d), "znacznik": ndict.flag(cand[c][0])})
            else:
                res["wynik"] = "brak_dopasowania"
                if near:
                    res["nazwa_u_nas"] = f"najbliżej: {cand[near[0][0]][0]} ({near[0][1]:.0f} m)"
            cnt[res["wynik"]] += 1
            out.append(res)
            continue
        d, cid = best[i]
        row = db._course_row(cid)
        ch, sea = db.chain(cid)            # cieki w dół, bez ``cid``; sea: -1/-2/-3 albo None
        names = [row["name"]] + [c["name"] or "(bez nazwy)" for c in ch]
        res.update({"klucz": row["key"] or "", "nazwa_u_nas": row["name"], "odleglosc_m": round(d),
                    "lancuch": " → ".join(names + ([{-1: "Bałtyk", -2: "Morze Północne", -3: "Morze Czarne"}[sea]]
                                                    if sea else []))})
        named = [c for c in ch if c["name"]]
        nxt = named[0] if named else None
        rk, rf = norm(rec), fold(rec)
        nxt_keys = name_keys(nxt["name"], *(nxt.get("alt_names") or [])) if nxt else set()
        later = set()
        for c in named[1:]:
            later |= name_keys(c["name"], *(c.get("alt_names") or []))
        lakes = water_in.get(cid, set())
        lake_hit = rk in lakes or (strip_generic(rec) and strip_generic(rec) in {strip_generic(x) for x in lakes})
        if rk in nxt_keys or lake_hit:
            res["wynik"] = "zgodny"
        elif nxt is None and sea and any(w in rk for w in SEA_WORDS):
            res["wynik"] = "zgodny"
        elif nxt is None and sea is None and not lakes:
            res["wynik"] = "brak_ujscia_u_nas"
        elif any(lev(fold(k), rf) <= 2 for k in nxt_keys | lakes):
            res["wynik"] = "recypient_prawie"
        elif rk in later:
            res["wynik"] = "recypient_dalej"
        else:
            res["wynik"] = "inny_recypient"
        # odcinki z uwag (gb./śrb./db.) – nazwy nieobecne u nas w pobliżu ujścia z wykazu
        secs = [x.strip() for _, x in SECTION.findall(r["uwagi"])]
        miss = []
        if secs:
            gs = geoms[by_owner[cid]]
            x0, y0, x1, y1 = shapely.total_bounds(gs)
            near_keys = set()
            for g in tree.query(shapely.box(x0 - 1000, y0 - 1000, x1 + 1000, y1 + 1000)):
                near_keys |= cand[int(owner[g])][1]
            miss = [x for x in secs if norm(x) not in near_keys]
        if miss:
            res["odcinki_brak"] = "; ".join(miss)
        cnt[res["wynik"]] += 1
        out.append(res)
    info = {cid: (key, name, mouth) for cid, key, name, mouth in
            con.execute("SELECT id, key, name, mouth_id FROM course")}

    def geom_of(cid):
        gs = by_owner.get(cid)
        return shapely.union_all(geoms[gs]) if gs else None

    for res in name_checks(info, rows, ndict, geom_of, tf):
        cnt[res["wynik"]] += 1
        out.append(res)
    log(f"ksng (wody płynące): {len(rows)} pozycji – {dict(cnt.most_common())}")
    return out, cnt


def name_checks(info: dict, rows: list[dict], names: NameDict, geom_of, tf) -> list[dict]:
    """Nasze nazwy cieków spoza słownika KSNG:
    ``literowka`` – o 1–2 znaki od nazwy z wykazu, z dowodem w łańcuchu (recypient z wykazu = nasz następny
    nazwany ciek w dół) albo w dopływach (cieki z wykazu z tym recypientem wpływają u nas do tego cieku);
    ``dopelniacz`` – nazwa jest dopełniaczem nazwy z wykazu (pozycja ≤ 2 km).

    ``info``: id cieku → (klucz, nazwa, mouth_id); ``geom_of(id)`` → geometria w EPSG:2180 albo None (wspólne
    dla raportu z gotowej bazy i dla poprawek w ETL). Wynik: wiersze raportu z polem ``cid``."""
    import shapely
    names.index_flowing(rows)
    gcache: dict = {}
    memo: dict[int, int | None] = {}

    def next_named(cid):
        """Najbliższy nazwany ciek w dół (bez ``cid``)."""
        path, cur, seen = [], info[cid][2], {cid}
        res = None
        while cur is not None and cur >= 0 and cur not in seen and cur in info:
            if cur in memo:
                res = memo[cur] if info[cur][1] is None else cur
                break
            if info[cur][1]:
                res = cur
                break
            seen.add(cur)
            path.append(cur)
            cur = info[cur][2]
        for c in path:
            memo[c] = res
        return res

    tribs: dict[int, set[str]] = defaultdict(set)
    nxt: dict[int, int | None] = {}
    for cid, (key, name, mouth) in info.items():
        if name:
            n = next_named(cid)
            nxt[cid] = n
            if n is not None:
                tribs[n].add(norm(name))
    by_recipient: dict[str, list[dict]] = defaultdict(list)    # fold(recypient) → pozycje z wykazu
    for r in rows:
        rec, _ = recipient_main(r["recypient"])
        if rec:
            by_recipient[fold(rec)].append(r)

    def dist_to(cid, r):
        if cid not in gcache:
            gcache[cid] = geom_of(cid)
        g = gcache[cid]
        if g is None:
            return None
        x, y = tf.transform(r["lon"], r["lat"])
        return float(shapely.distance(shapely.points(x, y), g))

    out, done = [], set()
    for cid, (key, name, mouth) in info.items():
        if not name or norm(name) in names.nom or not polish_only(name):
            continue
        base = {"nazwa_u_nas": name, "klucz": key or "", "cid": cid}
        if norm(name) in names.gen:
            nom = names.gen[norm(name)]
            hits = [(d, r) for r in names.by_fold.get(fold(nom), []) if (d := dist_to(cid, r)) is not None
                    and d <= LITEROWKA_M]
            if hits:
                d, r = min(hits, key=lambda x: x[0])
                if (name, r["nazwa"], r["lat"]) in done:
                    continue
                done.add((name, r["nazwa"], r["lat"]))
                out.append({**base, "wynik": "dopelniacz", "nazwa": r["nazwa"], "rodzaj": r["rodzaj"],
                            "recypient_ksng": r["recypient"], "odleglosc_m": round(d), "lat": r["lat"],
                            "lon": r["lon"], "dowod": f"dopełniacz: {r['dopelniacz']}"})
            continue
        n = nxt.get(cid)
        down = name_keys(info[n][1]) if n is not None else set()
        my_tribs = tribs.get(cid, set())
        for kf, _ in names.similar(name):
            best = None
            for r in names.by_fold[kf]:
                rec, _ = recipient_main(r["recypient"])
                ev = None
                if down and norm(rec) in down:
                    ev = f"łańcuch: {info[n][1]}"
                else:
                    common = sorted({x["nazwa"] for x in by_recipient.get(kf, []) if norm(x["nazwa"]) in my_tribs})
                    if common:
                        ev = "dopływy: " + ", ".join(common[:5])
                if not ev:
                    continue
                d = dist_to(cid, r)
                if d is None or d > LITEROWKA_M:
                    continue
                if best is None or d < best[0]:
                    best = (d, r, ev)
            if best:
                d, r, ev = best
                if (name, r["nazwa"], r["lat"]) in done:
                    continue
                done.add((name, r["nazwa"], r["lat"]))
                out.append({**base, "wynik": "literowka", "nazwa": r["nazwa"], "rodzaj": r["rodzaj"],
                            "recypient_ksng": r["recypient"], "odleglosc_m": round(d), "lat": r["lat"],
                            "lon": r["lon"], "dowod": ev})
                break
    return out


def report_standing(db_path: Path, rows: list[dict], log=print, names: NameDict | None = None
                    ) -> tuple[list[dict], Counter]:
    """#9: woda zawierająca punkt z wykazu albo najbliższa ≤ 200 m; porównanie nazwy i rodzaju."""
    names = names or NameDict(rows)
    import numpy as np
    import shapely
    from . import encoding as enc
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    tf = _to_xy()
    info = {wid: (key, name, json.loads(alts) if alts else [], kind, ha, ot, oi)
            for wid, key, name, alts, kind, ha, ot, oi in con.execute(
                "SELECT id, key, name, alt_names, kind, COALESCE(area_osm_ha, area_ha), osm_type, osm_id FROM water")}
    geoms, owner = [], []
    for wid, blob in con.execute("SELECT water_id, geom FROM water_poly2"):
        rings = enc.decode_polygon(blob)
        if not rings or len(rings[0]) < 3:
            continue
        rr = []
        for ring in rings:
            a = np.array(ring)
            x, y = tf.transform(a[:, 0], a[:, 1])
            rr.append(np.column_stack([x, y]))
        g = shapely.Polygon(rr[0], rr[1:])
        geoms.append(shapely.make_valid(g))
        owner.append(wid)
    geoms = np.array(geoms, dtype=object)
    owner = np.array(owner)
    tree = shapely.STRtree(geoms)
    px, py = tf.transform([r["lon"] for r in rows], [r["lat"] for r in rows])
    pts = shapely.points(np.column_stack([px, py]))
    pi, gi = tree.query(pts, predicate="dwithin", distance=MATCH_WATER_M)
    dist = shapely.distance(pts[pi], geoms[gi])
    near: dict[int, dict[int, float]] = defaultdict(dict)
    for p, g, d in zip(pi, gi, dist):
        wid = int(owner[g])
        near[int(p)][wid] = min(float(d), near[int(p)].get(wid, 1e9))
    out, cnt = [], Counter()
    for i, r in enumerate(rows):
        res = {"nazwa_ksng": r["nazwa"], "rodzaj_ksng": r["rodzaj"], "jednostka": r["jednostka"], "lat": r["lat"],
               "lon": r["lon"]}
        cands = near.get(i) or {}
        if not cands:
            res["wynik"] = "brak_wody_u_nas"
            cnt[res["wynik"]] += 1
            out.append(res)
            continue
        kn, kg, kf = norm(r["nazwa"]), strip_generic(r["nazwa"]), fold(strip_generic(r["nazwa"]))

        def score(wid):
            key, name, alts, kind, ha, ot, oi = info[wid]
            names = [n for n in [name, *alts] if n]
            if any(norm(n) == kn for n in names):
                s = 0
            elif kg and any(strip_generic(n) == kg for n in names):
                s = 1
            elif kf and any(lev(fold(strip_generic(n)), kf) <= 2 for n in names):
                s = 2
            else:
                s = 3 if name else 4
            return (s, cands[wid])

        scored = {w: score(w) for w in cands}
        named_hit = [w for w, (s, _) in scored.items() if s <= 2]
        wid = min(named_hit, key=scored.get) if named_hit else min(cands, key=lambda w: cands[w])
        s, d = scored[wid]
        key, name, alts, kind, ha, ot, oi = info[wid]
        res.update({"klucz": key or "", "nazwa_u_nas": name or "", "inne_nazwy": "; ".join(alts),
                    "rodzaj_u_nas": kind, "ha": round(ha or 0, 1), "odleglosc_m": round(d), "osm": _osm(ot, oi)})
        res["wynik"] = {0: "zgodna", 1: "zgodna", 2: "prawie", 3: "inna_nazwa", 4: "u_nas_bez_nazwy"}[s]
        if s == 2:
            res["znacznik"] = names.flag(name)
        if s <= 1 and r["rodzaj"] in KIND_MAP and kind not in KIND_MAP[r["rodzaj"]]:
            res["wynik"] = "inny_rodzaj"
        cnt[res["wynik"]] += 1
        out.append(res)
    log(f"ksng (wody stojące): {len(rows)} pozycji – {dict(cnt.most_common())}")
    return out, cnt


FLOWING_OUT = ["wynik", "nazwa", "rodzaj", "recypient_ksng", "nazwa_u_nas", "znacznik", "dowod", "lancuch", "klucz",
               "odleglosc_m", "odcinki_brak",
               "uwagi", "lat", "lon"]
STANDING_OUT = ["wynik", "nazwa_ksng", "rodzaj_ksng", "nazwa_u_nas", "znacznik", "inne_nazwy", "rodzaj_u_nas", "ha", "klucz",
                "odleglosc_m", "jednostka", "osm", "lat", "lon"]


def report(db_path: Path, data_dir: Path, out_dir: Path, log=print) -> dict:
    ver = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True).execute(
        "SELECT value FROM meta WHERE key='version'").fetchone()[0]
    summary = {}
    srcs = {n: data_dir / "ksng" / f"{n}.csv" for n in ("wody_plynace", "wody_stojace")}
    names = NameDict(*(read_csv(p) for p in srcs.values() if p.exists()))
    for name, fn, cols in (("wody_plynace", report_flowing, FLOWING_OUT),
                           ("wody_stojace", report_standing, STANDING_OUT)):
        src = data_dir / "ksng" / f"{name}.csv"
        if not src.exists():
            log(f"ksng: brak {src} (rzeki-geo ksng-parse)")
            continue
        rows, cnt = fn(db_path, read_csv(src), log, names)
        order = {k: i for i, k in enumerate(["literowka", "dopelniacz", "nazwa_prawie", "recypient_prawie", "inny_recypient", "recypient_dalej", "brak_ujscia_u_nas", "brak_dopasowania",
                                             "prawie", "inna_nazwa", "inny_rodzaj", "u_nas_bez_nazwy", "brak_wody_u_nas",
                                             "zgodny", "zgodna"])}
        rows.sort(key=lambda r: (order.get(r["wynik"], 99), r.get("nazwa") or r.get("nazwa_ksng") or ""))
        path = out_dir / f"{name}-{ver}.csv"
        write_csv(rows, path, cols)
        log(f"ksng: → {path}")
        summary[name] = dict(cnt)
    return summary

"""Wyszukiwanie cieku przy punkcie – rdzeń ``POST /v1/nearby`` (tylko odczyt bazy ``geo-RRRRMMDD.db``).

Moduł nie ma zależności poza biblioteką standardową (``sqlite3``, ``math``) i **niczego nie zapisuje ani nie
loguje** – współrzędne żyją tylko w pamięci na czas wywołania; wyjątki nie zawierają współrzędnych.

Użycie::

    db = GeoDB("geo-current.db")
    res = db.nearby(52.2846, 20.9708, accuracy_m=12)   # dict gotowy do JSON
    card = db.course("Q9323686")                          # karta cieku bez pozycji (/v1/courses/{key})

Promienie (zgodnie z § 1.1 architektury v4):

* ``R = clamp(2 × accuracy_m, 150 m, 1000 m)``; bez ``accuracy_m`` (pinezka „Wskaż na mapie”) ``R = 150 m``;
* kandydaci: najbliższy fragment każdego cieku w ``R``; odległość do lustra wody – punkt w poligonie rzeki
  daje 0 m, poza nim liczy się min(odległość do linii, odległość do krawędzi poligonu); maks. 5 kandydatów;
* tryb ``card``: jeden kandydat albo ``d2 − d1 > max(25 m, accuracy_m)``, przy ``accuracy_m ≤ 100 m``;
  ``list``: pozostałe przypadki z kandydatami (przy ``accuracy_m > 100 m`` zawsze lista);
  ``none``: nic w ``R`` – wtedy ``nearest`` (najbliższy ciek do 5 km z kierunkiem) albo ``None``;
  ``outside``: poza Polską (granica z buforem 500 m – rzeki graniczne działają z obu brzegów);
* mapka: fragmenty ≤ 2 km od punktu; rowy i rowy odwadniające bez nazwy tylko ≤ 1 km (rozmiar odpowiedzi).

Schemat 2 (baza z tabelami ``water*`` i ``point`` – sprawdzane osobno, baza schematu 1 działa jak dotąd):

* ``waters`` – wody stojące ≤ ``R`` (maks. 3, rosnąco wg odległości do brzegu; 0 m i ``inside`` w poligonie),
  ``primary`` – ``water`` | ``course`` | ``None`` (projekt jezior § 4.2: w poligonie wody karta wody, chyba że punkt
  leży też w poligonie rzeki; na brzegu reguła karta/lista z marginesem ``max(25 m, accuracy_m)``; przy słabym GPS
  ``None``), ``map.areas`` – zarys wód z ``waters`` w oknie 2 km (uproszczony ok. 10 m);
* ``points`` – źródła i wodospady (maks. 5): punkt „Jesteś przy” (``at``, ≤ ``max(50 m, accuracy_m)``), punkty
  na cieku z ``candidates[0]`` w promieniu 3 km (z ``along``: w górę / w dół wzdłuż cieku), inne ≤ ``R``;
  kandydaci i karta cieku dostają ``source`` (źródło głównego początku) i ``points`` (wodospady na cieku);
* ``water(key)``, ``point(key)``, ``search_waters(q)``, ``search_points(q)`` – karty i wyszukiwarka bez pozycji.

Etap 1b – część morska (projekt jezior § 4.6, § 5.2, D8–D11; baza z ``water.marine`` i tabelami ``water_mouth``,
``coast``): akwen morski (zatoka, zalew, „Morze Bałtyckie”) jest w ``waters`` jak inne wody – na wodzie ``inside``
i ``shore_distance_m`` (do linii brzegu), na lądzie do ``max(300 m, R)`` od wody (D8) z ``distance_m``. W odpowiedzi
jest najwyżej jeden akwen morski: najmniejszy zawierający punkt, a na lądzie ten, w którym leży najbliższa woda
(remis do 50 m – mniejszy). Podział z tą samą nazwą bazową (Zatoka Pucka Wewnętrzna) występuje jako całość
(„Zatoka Pucka”) z ``part_label``. Pola: ``marine``, ``parents`` (łańcuch akwenów bez Oceanu), ``mouths`` (nazwane
cieki uchodzące ≤ 2 km), ``stations`` (najbliższe 2 do 30 km z akwenu, jego przodków i potomków), ``warnings``
(uzupełnia serwer). Pierwszeństwo (§ 4.6 b): poligon rzeki → ciek, chyba że punkt leży w nazwanej zatoce lub
zalewie, a poligon jest bezimienny (Zalew Kamieński przykryty poligonem Dziwny). Karta cieku dostaje
``mouth_water`` (D11), gdy łańcuch kończy się w zalewie lub zatoce. Za morzem terytorialnym ``outside`` (D10 = A).

Odpowiedź – patrz ``GeoDB.nearby``. Linie mapki w formacie „encoded polyline” (precyzja 5, ``encoding``).
"""
from __future__ import annotations

import base64
import json
import math
import re
import sqlite3
import threading
import unicodedata
from collections import OrderedDict

from . import encoding as enc

SCHEMA = 1
MIN_R, MAX_R, PIN_R = 150.0, 1000.0, 150.0
CARD_MARGIN_M = 25.0
WEAK_ACCURACY_M = 100.0
MAX_CANDIDATES = 5
MAP_R = 2000.0
MAP_R_MINOR = 1000.0
NEAREST_MAX_M = 5000.0
PL_BBOX = (48.8, 55.2, 13.8, 24.4)  # lat_min, lat_max, lon_min, lon_max (wstępne odsianie)

KINDS = ("river", "stream", "canal", "ditch", "drain")
SEAS = {-1: ("baltic", "Morze Bałtyckie"), -2: ("north", "Morze Północne"), -3: ("black", "Morze Czarne")}
UNNAMED = {"river": "Rzeka bez nazwy", "stream": "Bezimienny ciek", "canal": "Kanał bez nazwy",
           "ditch": "Rów bez nazwy", "drain": "Rów bez nazwy"}
COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
F_UNDERGROUND, F_IN_POLY = 1, 2
_COURSE_COLS = "id, key, name, alt_names, kind, mouth_id, qid, plwiki_title, length_km, name_source, mouth_source"
BDOT_SOURCES = ("bdot", "osm+bdot")
WIKI_LICENSE = ("CC BY-SA 4.0", "https://creativecommons.org/licenses/by-sa/4.0/deed.pl")

# --- schemat 2: wody stojące i punkty ---------------------------------------------------------------
MAX_WATERS = 3
MAX_POINTS = 5
AT_POINT_M = 50.0
POINTS_COURSE_R = 3000.0
AREA_SIMPLIFY_M = 10.0
MAX_INFLOWS = 10
COURSE_POINTS_MAX = 20
GRID_Q = 2000            # siatka cięcia water_poly2: 0,02° = 2000 × 1e-5°
F_CUT, F_MARINE = 1, 2   # water_poly2.flags
MARINE_LAND_M = 300.0    # D8: karta akwenu morskiego na lądzie do 300 m od wody (przy słabym GPS max(300 m, R))
BIG_WATER_HA = 50.0      # „duża woda” (2026-12-07): wody stojące od 50 ha w wyniku do max(300 m, R) od brzegu
BIG_WATER_LAND_M = 300.0
MARINE_TIE_M = 50.0
MOUTHS_R = 2000.0
MAX_MOUTHS = 3
MARINE_STATIONS_R = 30000.0
MAX_MARINE_STATIONS = 2
SHORE_STEPS = (2000.0, 8000.0, 32000.0, 64000.0)
MOUTH_WATER_KINDS = ("bay", "lagoon")
WATER_KINDS = {"lake": "jezioro", "pond": "staw", "fishpond": "staw rybny", "reservoir": "zbiornik",
               "dam_reservoir": "zbiornik zaporowy", "basin": "zbiornik retencyjny", "lagoon": "zalew",
               "oxbow": "starorzecze", "moat": "fosa", "quarry": "zalane wyrobisko", "water": "zbiornik wodny",
               "bay": "zatoka", "sea": "morze"}
WATER_UNNAMED = {"lake": "Jezioro bez nazwy", "pond": "Staw bez nazwy", "fishpond": "Staw rybny bez nazwy",
                 "reservoir": "Zbiornik bez nazwy", "dam_reservoir": "Zbiornik zaporowy bez nazwy",
                 "basin": "Zbiornik retencyjny bez nazwy", "lagoon": "Zalew bez nazwy",
                 "oxbow": "Starorzecze bez nazwy", "moat": "Fosa bez nazwy", "quarry": "Zalane wyrobisko bez nazwy",
                 "water": "Zbiornik wodny bez nazwy"}
POINT_KINDS = {"spring": "źródło", "waterfall": "wodospad"}
POINT_UNNAMED = {"spring": "Źródło bez nazwy", "waterfall": "Wodospad bez nazwy"}
FALL_QUERY = ("wodosp", "siklaw", "kaskad", "wodogrzm")
_WATER_COLS = ("id, key, name, alt_names, kind, area_ha, area_source, qid, plwiki_title, name_source, "
               "outflow_course_id, osm_type, osm_id, year, marine, parent_id, part_label, area_pl_ha")
_POINT_COLS = ("id, key, kind, name, alt_names, qid, plwiki_title, height_m, height_source, course_id, role, "
               "main_source, course_m, link_m, frag_id, lon, lat, osm_type, osm_id")


def slug(text: str) -> str:
    """Klucz wyszukiwarki (jak ``rivers.slug`` serwera): bez polskich znaków i wielkości liter."""
    text = unicodedata.normalize("NFKD", text.replace("ł", "l").replace("Ł", "L"))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return "-".join("".join(c if c.isalnum() else " " for c in text).split())


_GENERIC = re.compile(r"^(jezioro|jeziorko|zbiornik(-wodny|-retencyjny|-zaporowy)?|zalew|staw)-")


def _strip_generic(sl: str) -> str:
    """Slug bez członu rodzajowego („jeziorko-kamionkowskie” → „kamionkowskie”)."""
    return _GENERIC.sub("", sl)


def _rank(name: str, needle: str) -> int | None:
    if name == needle:
        return 0
    if name.startswith(needle):
        return 1
    if f"-{needle}" in name:
        return 2
    if needle in name:
        return 3
    return None


def _edge_dist2(xs, ys, skip=None):
    """Najmniejszy kwadrat odległości (0, 0) od krawędzi zamkniętego pierścienia (z pominięciem ``skip(i)``)."""
    best = math.inf
    n = len(xs)
    for i in range(n):
        if skip is not None and skip(i):
            continue
        ax, ay = xs[i], ys[i]
        bx, by = xs[(i + 1) % n], ys[(i + 1) % n]
        dx, dy = bx - ax, by - ay
        L = dx * dx + dy * dy
        if L > 0:
            t = -(ax * dx + ay * dy) / L
            t = 0.0 if t < 0 else (1.0 if t > 1 else t)
            px, py = ax + t * dx, ay + t * dy
        else:
            px, py = ax, ay
        d = px * px + py * py
        if d < best:
            best = d
    return best


def _dp(xs, ys, tol):
    """Douglas–Peucker dla łamanej w metrach lokalnych; zwraca indeksy zachowanych punktów."""
    n = len(xs)
    if n <= 2:
        return list(range(n))
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    t2 = tol * tol
    while stack:
        a, b = stack.pop()
        ax, ay, bx, by = xs[a], ys[a], xs[b], ys[b]
        dx, dy = bx - ax, by - ay
        L = dx * dx + dy * dy
        best, bi = -1.0, -1
        for i in range(a + 1, b):
            px, py = xs[i] - ax, ys[i] - ay
            if L > 0:
                t = (px * dx + py * dy) / L
                t = 0.0 if t < 0 else (1.0 if t > 1 else t)
                qx, qy = px - t * dx, py - t * dy
            else:
                qx, qy = px, py
            d = qx * qx + qy * qy
            if d > best:
                best, bi = d, i
        if best > t2:
            keep[bi] = True
            stack.append((a, bi))
            stack.append((bi, b))
    return [i for i in range(n) if keep[i]]


def _clip_ring(pts, x0, y0, x1, y1):
    """Sutherland–Hodgman: pierścień (lista (x, y)) przycięty do prostokąta."""
    def clip(points, inside, inter):
        out = []
        if not points:
            return out
        prev = points[-1]
        for cur in points:
            if inside(cur):
                if not inside(prev):
                    out.append(inter(prev, cur))
                out.append(cur)
            elif inside(prev):
                out.append(inter(prev, cur))
            prev = cur
        return out

    def ix(x):
        return lambda p, q: (x, p[1] + (q[1] - p[1]) * (x - p[0]) / (q[0] - p[0]))

    def iy(y):
        return lambda p, q: (p[0] + (q[0] - p[0]) * (y - p[1]) / (q[1] - p[1]), y)
    pts = clip(pts, lambda p: p[0] >= x0, ix(x0))
    pts = clip(pts, lambda p: p[0] <= x1, ix(x1))
    pts = clip(pts, lambda p: p[1] >= y0, iy(y0))
    pts = clip(pts, lambda p: p[1] <= y1, iy(y1))
    return pts


def radius_for(accuracy_m: float | None) -> float:
    if accuracy_m is None:
        return PIN_R
    return min(MAX_R, max(MIN_R, 2.0 * accuracy_m))


def _scales(lat: float) -> tuple[float, float]:
    """Metry na 1e-5° długości i szerokości geograficznej w okolicy ``lat``."""
    p = math.radians(lat)
    m_lat = 111132.92 - 559.82 * math.cos(2 * p) + 1.175 * math.cos(4 * p)
    m_lon = 111412.84 * math.cos(p) - 93.5 * math.cos(3 * p)
    return m_lon / enc.SCALE, m_lat / enc.SCALE


def _seg_dist2(xs, ys):
    """Najmniejszy kwadrat odległości punktu (0, 0) od łamanej; zwraca (d2, px, py)."""
    best = math.inf
    bx = by = 0.0
    ax, ay = xs[0], ys[0]
    if len(xs) == 1:
        return ax * ax + ay * ay, ax, ay
    for i in range(1, len(xs)):
        cx, cy = xs[i], ys[i]
        dx, dy = cx - ax, cy - ay
        L = dx * dx + dy * dy
        if L > 0:
            t = -(ax * dx + ay * dy) / L
            t = 0.0 if t < 0 else (1.0 if t > 1 else t)
            px, py = ax + t * dx, ay + t * dy
        else:
            px, py = ax, ay
        d = px * px + py * py
        if d < best:
            best, bx, by = d, px, py
        ax, ay = cx, cy
    return best, bx, by


def _ring_contains(xs, ys) -> bool:
    """Czy punkt (0, 0) leży w pierścieniu (ray casting)."""
    inside = False
    n = len(xs)
    j = n - 1
    for i in range(n):
        yi, yj = ys[i], ys[j]
        if (yi > 0) != (yj > 0):
            if xs[i] + (-yi) * (xs[j] - xs[i]) / (yj - yi) > 0:
                inside = not inside
        j = i
    return inside


class _Boundary:
    """Granica Polski (z buforem) jako krawędzie w pasach szerokości – szybki test punkt-w-poligonie."""
    BAND = 0.05

    def __init__(self, blobs: list[bytes]):
        self.bands: dict[int, list[tuple]] = {}
        for blob in blobs:
            for xs, ys in enc.decode_polygon_int(blob):
                n = len(xs)
                for i in range(n):
                    x1, y1 = xs[i] / enc.SCALE, ys[i] / enc.SCALE
                    x2, y2 = xs[(i + 1) % n] / enc.SCALE, ys[(i + 1) % n] / enc.SCALE
                    if y1 == y2:
                        continue
                    for b in range(int(math.floor(min(y1, y2) / self.BAND)), int(math.floor(max(y1, y2) / self.BAND)) + 1):
                        self.bands.setdefault(b, []).append((x1, y1, x2, y2))

    def contains(self, lat: float, lon: float) -> bool:
        inside = False
        for x1, y1, x2, y2 in self.bands.get(int(math.floor(lat / self.BAND)), ()):
            if (y1 > lat) != (y2 > lat):
                if x1 + (lat - y1) * (x2 - x1) / (y2 - y1) > lon:
                    inside = not inside
        return inside


def _ids(obj) -> set[int]:
    """Id wszystkich cieków wymienionych w odpowiedzi (kandydaci, łańcuchy, „dopływ X”, mapka)."""
    out: set[int] = set()
    stack = [obj]
    while stack:
        o = stack.pop()
        if isinstance(o, dict):
            if isinstance(o.get("id"), int) and "display_name" in o:
                out.add(o["id"])
            stack.extend(v for v in o.values() if isinstance(v, (dict, list)))
        elif isinstance(o, list):
            stack.extend(v for v in o if isinstance(v, (dict, list)))
    return out


def _has_bdot_name(obj) -> bool:
    """Czy w odpowiedzi jest woda z nazwą z BDOT10k (pole ``name_source``)."""
    stack = [obj]
    while stack:
        o = stack.pop()
        if isinstance(o, dict):
            if o.get("name_source") in BDOT_SOURCES and "kind_label" in o:
                return True
            stack.extend(v for v in o.values() if isinstance(v, (dict, list)))
        elif isinstance(o, list):
            stack.extend(v for v in o if isinstance(v, (dict, list)))
    return False


class GeoDB:
    def __init__(self, path: str, cache_mb: int = 32, course_cache: int = 20000):
        self.path = str(path)
        self.cache_mb = cache_mb
        self._local = threading.local()
        self._cache: OrderedDict = OrderedDict()
        self._cache_max = course_cache
        self._lock = threading.Lock()
        con = self._conn()
        self.meta = dict(con.execute("SELECT key, value FROM meta").fetchall())
        blobs = [base64.b64decode(b) for b in json.loads(self.meta.get("boundary") or "[]")]
        self.boundary = _Boundary(blobs) if blobs else None
        self.version = self.meta.get("version")
        self.attribution = self.meta.get("attribution")
        self.attribution_bdot = self.meta.get("attribution_bdot") or ""
        cols = {r[1] for r in con.execute("PRAGMA table_info(course)")}
        self._cols = _COURSE_COLS + (", mphp_id" if "mphp_id" in cols else ", NULL") + \
            (", geom_source" if "geom_source" in cols else ", NULL") + (", gugik" if "gugik" in cols else ", 0")
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}
        self._has_image = "image" in tables
        self.schema_version = int(self.meta.get("schema_version") or 1)
        # schemat 2: każda grupa tabel sprawdzana osobno (baza bez wód albo bez punktów działa jak dotąd)
        self._has_water = {"water", "water_poly2", "water_poly2_idx", "water_course"} <= tables
        self._has_water_extra = {t: t in tables for t in ("water_station", "water_dam", "water_summary", "water_image")}
        # etap 1b: część morska
        self._has_marine = self._has_water and "water_mouth" in tables and con.execute(
            "SELECT 1 FROM water WHERE marine=1 LIMIT 1").fetchone() is not None
        self._has_coast = {"coast", "coast_idx"} <= tables
        self._station_ll = self._has_water_extra["water_station"] and "lon" in {
            r[1] for r in con.execute("PRAGMA table_info(water_station)")}
        self._marine_tree = None
        self._big_waters = None
        self._has_point = {"point", "point_idx"} <= tables
        self._has_point_extra = {t: t in tables for t in ("point_summary", "point_image")}
        self._has_point_node = "point_node" in tables
        self._search_cache = {}

    # --- połączenie i cache --------------------------------------------------------------------
    def _conn(self) -> sqlite3.Connection:
        con = getattr(self._local, "con", None)
        if con is None:
            con = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, check_same_thread=False)
            con.execute(f"PRAGMA cache_size=-{self.cache_mb * 1000}")
            con.execute("PRAGMA query_only=1")
            self._local.con = con
        return con

    def close(self) -> None:
        con = getattr(self._local, "con", None)
        if con is not None:
            con.close()
            self._local.con = None

    def _course_row(self, cid: int) -> dict | None:
        with self._lock:
            row = self._cache.get(cid)
            if row is not None:
                self._cache.move_to_end(cid)
                return row
        r = self._conn().execute(f"SELECT {self._cols} FROM course WHERE id=?", (cid,)).fetchone()
        if r is None:
            return None
        row = {"id": r[0], "key": r[1], "name": r[2], "alt_names": json.loads(r[3]) if r[3] else [],
               "kind": r[4], "mouth_id": r[5], "qid": r[6], "plwiki_title": r[7], "length_km": r[8],
               "name_source": r[9], "mouth_source": r[10], "mphp_id": r[11], "geom_source": r[12],
               "gugik": bool(r[13])}
        with self._lock:
            self._cache[cid] = row
            if len(self._cache) > self._cache_max:
                self._cache.popitem(last=False)
        return row

    # --- łańcuch, stacje, wstęp ------------------------------------------------------------------
    @staticmethod
    def _brief(row: dict) -> dict:
        return {"id": row["id"], "key": row["key"], "name": row["name"],
                "display_name": row["name"] or UNNAMED.get(row["kind"], "Ciek bez nazwy"),
                "kind": row["kind"], "qid": row["qid"]}

    def chain(self, cid: int, limit: int = 100) -> tuple[list[dict], int | None]:
        """(kolejne cieki w dół – bez ``cid``, kod morza albo None gdy łańcuch się urywa)."""
        out = []
        seen = {cid}
        row = self._course_row(cid)
        cur = row["mouth_id"] if row else None
        while cur is not None and len(out) < limit:
            if cur < 0:
                return out, cur
            if cur in seen:
                return out, None
            seen.add(cur)
            r = self._course_row(cur)
            if r is None:
                return out, None
            out.append(r)
            cur = r["mouth_id"]
        return out, None

    def stations(self, cid: int, chain_rows: list[dict]) -> list[dict]:
        con = self._conn()
        for i, r in enumerate([{"id": cid}] + chain_rows):
            rows = con.execute("SELECT station_id, distance_m, on_course FROM course_station WHERE course_id=? "
                               "ORDER BY on_course DESC, distance_m", (r["id"],)).fetchall()
            if rows:
                return [{"station_id": s, "distance_m": d, "on_course": bool(o) and i == 0,
                         "course_id": r["id"]} for s, d, o in rows]
        return []

    def summary(self, cid: int) -> dict | None:
        r = self._conn().execute("SELECT text, plwiki_title, revision FROM summary WHERE course_id=?",
                                 (cid,)).fetchone()
        if not r:
            return None
        url = "https://pl.wikipedia.org/wiki/" + r[1].replace(" ", "_") if r[1] else None
        return {"text": r[0], "plwiki_title": r[1], "revision": r[2], "url": url,
                "license": WIKI_LICENSE[0], "license_url": WIKI_LICENSE[1]}

    def image(self, cid: int) -> dict | None:
        """Zdjęcie z Commons z kompletem podpisu (autor, licencja z linkiem, strona pliku)."""
        if not self._has_image:
            return None
        r = self._conn().execute("SELECT url, width, height, page, title, author, license, license_url FROM image "
                                 "WHERE course_id=?", (cid,)).fetchone()
        if not r:
            return None
        return dict(zip(("url", "width", "height", "page", "title", "author", "license", "license_url"), r))

    def attribution_for(self, course_ids, obj=None) -> str:
        """Podpis odpowiedzi: OSM zawsze, GUGiK (BDOT10k, PRNG), gdy któryś ciek albo woda (``obj``) ma nazwę
        z BDOT10k, ciek ma geometrię z rowów BDOT10k (``geom_source``) albo inne dane GUGiK (``gugik``: dawna nazwa
        z BDOT10k w ``alt_names``, kierunek z NMT; ``mphp_id``: atrybut z BDOT10k, #17)."""
        if self.attribution_bdot:
            if obj is not None and _has_bdot_name(obj):
                return f"{self.attribution} {self.attribution_bdot}."
            for cid in course_ids:
                row = self._course_row(cid)
                if row and (row["name_source"] in BDOT_SOURCES or row["geom_source"] in BDOT_SOURCES
                            or row.get("gugik") or row.get("mphp_id")):
                    return f"{self.attribution} {self.attribution_bdot}."
        return self.attribution

    def describe(self, cid: int) -> dict:
        """Opis cieku bez pozycji: nazwa, łańcuch do morza, „dopływ X”, stacje, wstęp."""
        row = self._course_row(cid)
        chain_rows, sea = self.chain(cid)
        trib = next((r for r in chain_rows if r["name"]), None)
        d = self._brief(row)
        d.update({
            "alt_names": row["alt_names"], "plwiki_title": row["plwiki_title"], "name_source": row["name_source"],
            "length_km": row["length_km"], "mouth_source": row["mouth_source"], "mphp_id": row["mphp_id"],
            "chain": [self._brief(r) for r in chain_rows],
            "sea": SEAS[sea][0] if sea is not None else None,
            "sea_name": SEAS[sea][1] if sea is not None else None,
            "chain_complete": sea is not None,
            "tributary_of": self._brief(trib) if trib and not row["name"] else None,
            "stations": self.stations(cid, chain_rows),
            "summary": self.summary(cid),
            "image": self.image(cid),
        })
        if self._has_marine:
            mw = self.mouth_water(row, chain_rows)
            if mw:
                d["mouth_water"] = mw
        if self._has_point:
            d["source"] = self.course_source(cid)
            pts, total = self.course_points(cid)
            d["points"] = pts
            d["points_total"] = total
        return d

    def course(self, key: str) -> dict | None:
        """Karta cieku po kluczu (``Q…`` | ``r…`` | ``w…`` | ``x-…``) – ``GET /v1/courses/{key}``."""
        r = self._conn().execute("SELECT id FROM course WHERE key=?", (key,)).fetchone()
        if not r:
            return None
        d = self.describe(r[0])
        d["attribution"] = self.attribution_for(_ids(d))
        d["data_version"] = self.version
        return d

    # --- zapytania przestrzenne -------------------------------------------------------------------
    def _frags(self, lat, lon, r_m, kx, ky):
        dlat = r_m / (ky * enc.SCALE)
        dlon = r_m / (kx * enc.SCALE)
        return self._conn().execute(
            "SELECT f.id, f.course_id, f.flags, f.geom FROM frag_idx i JOIN frag f ON f.id = i.id "
            "WHERE i.max_lon >= ? AND i.min_lon <= ? AND i.max_lat >= ? AND i.min_lat <= ?",
            (lon - dlon, lon + dlon, lat - dlat, lat + dlat)).fetchall()

    def _polys(self, lat, lon, r_m, kx, ky):
        dlat = r_m / (ky * enc.SCALE)
        dlon = r_m / (kx * enc.SCALE)
        return self._conn().execute(
            "SELECT p.course_id, p.geom FROM water_poly_idx i JOIN water_poly p ON p.id = i.id "
            "WHERE i.max_lon >= ? AND i.min_lon <= ? AND i.max_lat >= ? AND i.min_lat <= ?",
            (lon - dlon, lon + dlon, lat - dlat, lat + dlat)).fetchall()

    def inside_poland(self, lat: float, lon: float) -> bool:
        if not (PL_BBOX[0] <= lat <= PL_BBOX[1] and PL_BBOX[2] <= lon <= PL_BBOX[3]):
            return False
        return self.boundary.contains(lat, lon) if self.boundary else True

    def nearby(self, lat: float, lon: float, accuracy_m: float | None = None, *, with_map: bool = True) -> dict:
        """Rdzeń ``/v1/nearby``. Zwraca::

            {schema, mode: card|list|none|outside, radius_m, accuracy_m,
             candidates: [ {id, key, name, display_name, kind, qid, alt_names, distance_m, underground,
                            surface_distance_m, in_water_polygon, chain: [...], sea, sea_name, chain_complete,
                            tributary_of, nearest_named, stations, summary, ...} ],
             nearest: {course: {...}, distance_m, bearing_deg, direction} | None,
             map: {radius_m, courses: [{id, key, display_name, kind}], lines: [{c, f, p}]} | None,
             attribution, data_version}

        ``map.lines[].c`` – indeks w ``map.courses``; ``f`` – ``frag.flags``; ``p`` – encoded polyline.
        """
        try:
            lat = float(lat)
            lon = float(lon)
            acc = None if accuracy_m is None else float(accuracy_m)
        except (TypeError, ValueError):
            raise ValueError("nieprawidłowa pozycja") from None
        if not (math.isfinite(lat) and math.isfinite(lon)) or (acc is not None and not (math.isfinite(acc) and acc >= 0)):
            raise ValueError("nieprawidłowa pozycja")
        R = radius_for(acc)
        base = {"schema": SCHEMA, "radius_m": R, "accuracy_m": acc, "candidates": [], "nearest": None,
                "map": None, "attribution": self.attribution, "data_version": self.version}
        if self._has_water:
            base["waters"] = []
            base["primary"] = None
        if self._has_point:
            base["points"] = []
        if not self.inside_poland(lat, lon):
            base["mode"] = "outside"
            return base

        kx, ky = _scales(lat)
        lon0, lat0 = round(lon * enc.SCALE), round(lat * enc.SCALE)
        fetch_r = max(R, MAP_R if with_map else R)
        best: dict[int, list] = {}   # course_id -> [d2, underground, px, py, surface_d2, frag_id]
        frag_list = []
        for fid, cid, flags, geom in self._frags(lat, lon, fetch_r, kx, ky):
            lons, lats = enc.decode_line_int(geom)
            xs = [(v - lon0) * kx for v in lons]
            ys = [(v - lat0) * ky for v in lats]
            d2, px, py = _seg_dist2(xs, ys)
            frag_list.append((cid, flags, d2, lons, lats))
            b = best.get(cid)
            under = bool(flags & F_UNDERGROUND)
            if b is None:
                best[cid] = [d2, under, px, py, math.inf if under else d2, fid]
            else:
                if d2 < b[0]:
                    b[0], b[1], b[2], b[3], b[5] = d2, under, px, py, fid
                if not under and d2 < b[4]:
                    b[4] = d2
        # lustro wody: poligony rzek
        poly_d: dict[int, float] = {}
        for cid, geom in self._polys(lat, lon, R, kx, ky):
            rings = enc.decode_polygon_int(geom)
            loc = [([(v - lon0) * kx for v in xs], [(v - lat0) * ky for v in ys]) for xs, ys in rings]
            if _ring_contains(*loc[0]) and not any(_ring_contains(*h) for h in loc[1:]):
                d = 0.0
            else:
                d = min(math.sqrt(_seg_dist2(xs + xs[:1], ys + ys[:1])[0]) for xs, ys in loc)
            if d < poly_d.get(cid, math.inf):
                poly_d[cid] = d

        dist: dict[int, tuple] = {}  # cid -> (d, underground, in_poly)
        for cid, b in best.items():
            dist[cid] = (math.sqrt(b[0]), b[1], False)
        for cid, d in poly_d.items():
            if d <= dist.get(cid, (math.inf,))[0]:
                dist[cid] = (d, False, d == 0.0)
        cands = sorted(((v[0], cid) for cid, v in dist.items() if v[0] <= R))[:MAX_CANDIDATES]

        if cands:
            if acc is not None and acc > WEAK_ACCURACY_M:
                mode = "list"
            elif len(cands) == 1 or cands[1][0] - cands[0][0] > max(CARD_MARGIN_M, acc or 0.0):
                mode = "card"
            else:
                mode = "list"
        else:
            mode = "none"
        base["mode"] = mode

        named_near = None
        for d, cid in cands:
            info = self.describe(cid)
            _, under, in_poly = dist[cid]
            info["distance_m"] = round(d, 1)
            info["underground"] = under
            info["in_water_polygon"] = in_poly
            sd = best.get(cid, [0, 0, 0, 0, math.inf])[4]
            info["surface_distance_m"] = round(math.sqrt(sd), 1) if under and sd < math.inf else None
            info["nearest_named"] = None
            if not info["chain_complete"] and not info["name"] and not info["tributary_of"]:
                if named_near is None:
                    named_near = self._nearest_named(best)
                if named_near:
                    info["nearest_named"] = named_near
            base["candidates"].append(info)

        if mode == "none":
            base["nearest"] = self._nearest(lat, lon, kx, ky, best)
        if with_map:
            base["map"] = self._map(frag_list, {cid for _, cid in cands})

        # --- schemat 2: wody stojące i punkty ---
        if self._has_water:
            found = self._waters_near(lat, lon, R, kx, ky)
            found, big_first = self._big_water_first(found, cands, dist, acc, base["candidates"])
            base["waters"] = [self._water_entry(wid, d, inside, (lat, lon, kx, ky) if marine else None)
                              for d, inside, wid, marine in found]
            base["primary"] = "water" if big_first else self._primary(found, cands, dist, acc, mode)
            if with_map and base["map"] is not None:
                base["map"]["areas"] = self._areas(lat, lon, kx, ky, [wid for _, _, wid, _ in found])
        if self._has_point:
            base["points"] = self._points_near(lat, lon, acc, R, kx, ky, cands, best)
            for c in base["candidates"]:
                if c.get("source"):
                    s = c["source"]
                    s["distance_m"] = round(math.hypot((s["lon"] - lon) * enc.SCALE * kx,
                                                       (s["lat"] - lat) * enc.SCALE * ky), 1)
            if with_map and base["map"] is not None:
                base["map"]["points"] = [{"i": i, "lon": p["lon"], "lat": p["lat"]}
                                         for i, p in enumerate(base["points"])]
        base["attribution"] = self.attribution_for(_ids(base), base)
        return base

    # --- schemat 2: wody stojące ------------------------------------------------------------------
    def _waters_near(self, lat, lon, r_m, kx, ky) -> list[tuple]:
        """[(odległość do brzegu, w_poligonie, water_id, morski)] dla wód ≤ ``r_m`` (akweny morskie ≤ max(300 m,
        ``r_m``) – D8), rosnąco, maks. ``MAX_WATERS``; najwyżej jeden akwen morski."""
        r_q = max(r_m, BIG_WATER_LAND_M, MARINE_LAND_M if self._has_marine else 0.0)
        big = self._big()
        dlat = r_q / (ky * enc.SCALE)
        dlon = r_q / (kx * enc.SCALE)
        lon0, lat0 = round(lon * enc.SCALE), round(lat * enc.SCALE)
        rows = self._conn().execute(
            "SELECT p.water_id, p.flags, p.geom FROM water_poly2_idx i JOIN water_poly2 p ON p.id = i.id "
            "WHERE i.max_lon >= ? AND i.min_lon <= ? AND i.max_lat >= ? AND i.min_lat <= ?",
            (lon - dlon, lon + dlon, lat - dlat, lat + dlat)).fetchall()
        res: dict[int, list] = {}
        marine: set[int] = set()
        for wid, flags, geom in rows:
            if flags & F_MARINE:
                marine.add(wid)
            rings = enc.decode_polygon_int(geom)
            loc = [([(v - lon0) * kx for v in xs], [(v - lat0) * ky for v in ys], xs, ys) for xs, ys in rings]
            inside = _ring_contains(loc[0][0], loc[0][1]) and not any(_ring_contains(h[0], h[1]) for h in loc[1:])
            d2 = math.inf
            for lx, ly, qx, qy in loc:
                skip = None
                if flags & 1:   # krawędzie cięcia siatką nie są brzegiem
                    n = len(qx)

                    def skip(i, qx=qx, qy=qy, n=n):
                        j = (i + 1) % n
                        return ((qx[i] == qx[j] and qx[i] % GRID_Q == 0)
                                or (qy[i] == qy[j] and qy[i] % GRID_Q == 0))
                d2 = min(d2, _edge_dist2(lx, ly, skip))
            r = res.setdefault(wid, [math.inf, False])
            if inside:
                r[1] = True
            r[0] = min(r[0], d2)
        out = []
        sea = []
        for wid, (d2, inside) in res.items():
            d = 0.0 if inside else math.sqrt(d2)
            if wid in marine:
                if d <= r_q:
                    sea.append((round(d, 1), inside, wid, True))
            elif d <= r_m or (wid in big and d <= max(r_m, BIG_WATER_LAND_M)):
                out.append((round(d, 1), inside, wid, False))
        if sea:
            out.append(self._pick_marine(sea))
        # w środku: najpierw jezioro lub zalew natural=water, potem akwen morski (§ 4.6 b 2)
        out.sort(key=lambda t: (t[0], t[3], t[2]))
        return out[:MAX_WATERS]

    def _big(self) -> dict[int, str | None]:
        """Duże wody stojące (≥ ``BIG_WATER_HA``, bez akwenów morskich): id → nazwa (wczytane raz)."""
        if self._big_waters is None:
            self._big_waters = dict(self._conn().execute(
                "SELECT id, name FROM water WHERE marine=0 AND area_ha >= ?", (BIG_WATER_HA,)).fetchall())
        return self._big_waters

    def _big_water_first(self, found, cands, dist, acc, cand_info) -> tuple[list, bool]:
        """Reguła „duża woda” (b): najbliższy ciek bez nazwy (rów, bezimienny ciek), punkt poza poligonem rzeki
        i poza mniejszą wodą, a w wyniku jest nazwana duża woda → ona pierwsza i ``primary = water``. Nazwany ciek
        wygrywa dalej po odległości (c)."""
        if not found or not cands or (acc is not None and acc > WEAK_ACCURACY_M):
            return found, False
        if cand_info[0].get("name") or any(dist[cid][2] for _, cid in cands) or found[0][1]:
            return found, False
        big = self._big()
        hit = next((f for f in found if not f[3] and big.get(f[2])), None)
        if hit is None:
            return found, False
        return [hit] + [f for f in found if f is not hit], True

    # --- etap 1b: część morska ---------------------------------------------------------------------
    def _marine(self) -> dict:
        """Akweny morskie: id → {parent, kind, name, key, part_label, area} (wczytane raz)."""
        if self._marine_tree is None:
            t = {}
            for wid, parent, kind, name, key, part, a_pl, a in self._conn().execute(
                    "SELECT id, parent_id, kind, name, key, part_label, area_pl_ha, area_ha FROM water WHERE marine=1"):
                t[wid] = {"parent": parent, "kind": kind, "name": name, "key": key, "part_label": part,
                          "area": a_pl if a_pl is not None else (a or 0)}
            # „cparent”: rodzic po zawieraniu. Zalew pod zatoką to odpływ (data/marine_outflow.csv: Zalew Wiślany →
            # Zatoka Gdańska), nie zawieranie – łańcuch idzie przez zatokę, stacje i „Uchodzą tu” już nie.
            sea = next((k for k, m in t.items() if m["kind"] == "sea"), None)
            for m in t.values():
                p = t.get(m["parent"])
                m["cparent"] = sea if (m["kind"] == "lagoon" and p is not None and p["kind"] != "sea") else m["parent"]
            with self._lock:
                self._marine_tree = t
        return self._marine_tree

    def _pick_marine(self, sea: list[tuple]) -> tuple:
        """Jeden akwen morski: najmniejszy zawierający punkt; na lądzie – najbliższy (remis do 50 m – mniejszy)."""
        tree = self._marine()
        inside = [t for t in sea if t[1]]
        if inside:
            return min(inside, key=lambda t: tree.get(t[2], {}).get("area", 0))
        dmin = min(t[0] for t in sea)
        near = [t for t in sea if t[0] <= dmin + MARINE_TIE_M]
        return min(near, key=lambda t: tree.get(t[2], {}).get("area", 0))

    def _whole(self, wid: int) -> int:
        """Podział z tą samą nazwą bazową (``part_label``) → całość (rodzic)."""
        m = self._marine().get(wid)
        if m and m["part_label"] and m["parent"] is not None:
            return m["parent"]
        return wid

    def parents(self, wid: int) -> list[dict]:
        """Łańcuch akwenów w górę (D9), bez Oceanu; podział występuje jako całość z ``part_label``."""
        tree = self._marine()
        out = []
        cur = self._whole(wid)
        p = tree.get(cur, {}).get("parent")
        seen = {cur}
        while p is not None and p not in seen:
            seen.add(p)
            m = tree.get(p)
            if m is None:
                break
            w = self._whole(p)
            mw = tree.get(w, m)
            e = {"key": mw["key"], "display_name": mw["name"], "kind": mw["kind"],
                 "kind_label": WATER_KINDS.get(mw["kind"], mw["kind"])}
            if w != p:
                e["part_label"] = m["part_label"]
                seen.add(w)
            out.append(e)
            p = tree.get(w, {}).get("parent")
        return out

    def _descendants(self, wid: int) -> set[int]:
        """Akwen i wszystkie akweny w nim (po zawieraniu – bez zalewów, które tylko odpływają do zatoki)."""
        tree = self._marine()
        down = set()
        for x in tree:
            q, path = x, set()
            while q is not None and q not in path:
                path.add(q)
                if q == wid:
                    down.add(x)
                    break
                q = tree.get(q, {}).get("cparent")
        return down | {wid}

    def _family(self, wid: int) -> set[int]:
        """Akwen, jego przodkowie i potomkowie (stacje IMGW karty morskiej, § 2.8.5)."""
        tree = self._marine()
        up = set()
        p = wid
        while p is not None and p not in up:
            up.add(p)
            p = tree.get(p, {}).get("cparent")
        return up | self._descendants(wid)

    def _marine_stations(self, wid: int, pos=None) -> list[dict]:
        fam = self._family(wid)
        q = ",".join("?" * len(fam))
        rows = self._conn().execute(
            f"SELECT s.station_id, s.distance_m, s.lon, s.lat, w.key FROM water_station s JOIN water w "
            f"ON w.id = s.water_id WHERE s.water_id IN ({q})", tuple(fam)).fetchall()
        out = []
        for sid, dm, slon, slat, key in rows:
            if pos is not None and slon is not None:
                lat, lon, kx, ky = pos
                d = math.hypot((slon - lon) * enc.SCALE * kx, (slat - lat) * enc.SCALE * ky)
                if d > MARINE_STATIONS_R:
                    continue
            else:
                d = dm
            out.append({"station_id": sid, "distance_m": round(d, 1), "water_key": key})
        out.sort(key=lambda s: s["distance_m"])
        return out[:MAX_MARINE_STATIONS] if pos is not None else out

    def shore_distance(self, lat: float, lon: float, kx: float, ky: float) -> float | None:
        """Odległość do linii brzegu morza (tabela ``coast``), szukana w rosnących oknach."""
        if not self._has_coast:
            return None
        con = self._conn()
        lon0, lat0 = round(lon * enc.SCALE), round(lat * enc.SCALE)
        for r_m in SHORE_STEPS:
            dlat = r_m / (ky * enc.SCALE)
            dlon = r_m / (kx * enc.SCALE)
            best = math.inf
            for (geom,) in con.execute(
                    "SELECT c.geom FROM coast_idx i JOIN coast c ON c.id = i.id WHERE i.max_lon >= ? AND "
                    "i.min_lon <= ? AND i.max_lat >= ? AND i.min_lat <= ?",
                    (lon - dlon, lon + dlon, lat - dlat, lat + dlat)):
                lons, lats = enc.decode_line_int(geom)
                d2, _, _ = _seg_dist2([(v - lon0) * kx for v in lons], [(v - lat0) * ky for v in lats])
                best = min(best, d2)
            if best <= r_m * r_m:
                return round(math.sqrt(best), 1)
        return None

    def mouths_near(self, lat: float, lon: float, kx: float, ky: float) -> list[dict]:
        """Nazwane cieki, których koniec (ujście do morza) leży ≤ 2 km od punktu – „Uchodzą tu”."""
        dlat = MOUTHS_R / (ky * enc.SCALE)
        dlon = MOUTHS_R / (kx * enc.SCALE)
        out = []
        for cid, mlon, mlat in self._conn().execute(
                "SELECT course_id, lon, lat FROM water_mouth WHERE lon BETWEEN ? AND ? AND lat BETWEEN ? AND ?",
                (lon - dlon, lon + dlon, lat - dlat, lat + dlat)):
            d = math.hypot((mlon - lon) * enc.SCALE * kx, (mlat - lat) * enc.SCALE * ky)
            row = self._course_row(cid)
            if d <= MOUTHS_R and row and row["name"]:
                out.append({**self._brief(row), "distance_m": round(d, 1)})
        out.sort(key=lambda m: m["distance_m"])
        # ten sam ciek kilka razy (odnogi) – raz
        seen, uniq = set(), []
        for m in out:
            if m["display_name"] not in seen:
                seen.add(m["display_name"])
                uniq.append(m)
        return uniq[:MAX_MOUTHS]

    def mouth_water(self, row: dict, chain_rows: list[dict]) -> dict | None:
        """D11: akwen (zalew lub zatoka), do którego uchodzi ostatnie ogniwo łańcucha („Pasłęka → Zalew Wiślany
        → Morze Bałtyckie”); zalew wygrywa z zatoką w nim (Gowienica → Zatoka Stepnicka → Zalew Szczeciński).
        ``parents``: akweny nad nim bez morza (Zalew Szczeciński → Zatoka Pomorska, ``data/marine_outflow.csv``)."""
        con = self._conn()
        tree = self._marine()
        # od końca: ostatnie ogniwo z ujściem morskim (Krępa kończy się przy Zalewie, ale wpada do Gunicy – liczy się Gunica)
        for r in reversed([row] + list(chain_rows)):
            m = con.execute("SELECT water_id FROM water_mouth WHERE course_id=?", (r["id"],)).fetchone()
            if not m:
                continue
            wid = m[0]
            if tree.get(wid, {}).get("kind") not in MOUTH_WATER_KINDS:
                return None
            p, pick = wid, None
            while p is not None and tree.get(p, {}).get("kind") != "sea":
                if tree[p]["kind"] == "lagoon":
                    pick = p
                    break
                p = tree[p]["parent"]
            w = self._whole(pick if pick is not None else wid)
            mw = tree[w]
            ups = [p for p in self.parents(w) if p["kind"] != "sea"]   # Zalew Szczeciński → Zatoka Pomorska
            return {"key": mw["key"], "display_name": mw["name"], "kind": mw["kind"],
                    "kind_label": WATER_KINDS.get(mw["kind"], mw["kind"]), "course_key": r["key"],
                    "course_name": r["name"], "parents": ups}
        return None

    def _primary(self, found, cands, dist, acc, mode) -> str | None:
        """Podpowiedź serwera (projekt jezior § 4.2, wybrzeże § 4.6 b)."""
        if acc is not None and acc > WEAK_ACCURACY_M:
            return None
        if not found:
            return "course" if mode == "card" else None
        d_w, inside, wid, marine = found[0]
        in_river = [cid for _, cid in cands if dist[cid][2]]
        if inside:
            if in_river and marine and self._marine().get(wid, {}).get("kind") != "sea":
                # nazwana zatoka lub zalew wygrywa z bezimiennym poligonem rzeki (Zalew Kamieński / Dziwna)
                named = self._named_polys(wid)
                return "course" if any(c in named for c in in_river) else "water"
            return "course" if in_river else "water"
        if not cands:
            return "water"
        d_c = cands[0][0]
        margin = max(CARD_MARGIN_M, acc or 0.0)
        if d_c - d_w > margin:
            return "water"
        if d_w - d_c > margin and mode == "card":
            return "course"
        return None

    def _water_row(self, wid: int) -> dict | None:
        r = self._conn().execute(f"SELECT {_WATER_COLS} FROM water WHERE id=?", (wid,)).fetchone()
        if r is None:
            return None
        keys = [c.strip() for c in _WATER_COLS.split(",")]
        row = dict(zip(keys, r))
        row["alt_names"] = json.loads(row["alt_names"]) if row["alt_names"] else []
        return row

    def describe_water(self, wid: int, pos=None) -> dict | None:
        """Opis wody bez pozycji: nazwa, rodzaj, powierzchnia, cieki, łańcuch odpływu, stacje, zapora, wstęp.
        Akwen morski: także ``parents``, ``part_label``, ``area_pl_ha``, ``mouths`` (bez pozycji – cieki uchodzące
        do akwenu), ``stations`` (z ``pos``: najbliższe 2 do 30 km od punktu), ``warnings`` (uzupełnia serwer)."""
        row = self._water_row(wid)
        if row is None:
            return None
        con = self._conn()
        d = {"key": row["key"], "name": row["name"],
             "display_name": row["name"] or WATER_UNNAMED.get(row["kind"], "Zbiornik wodny bez nazwy"),
             "kind": row["kind"], "kind_label": WATER_KINDS.get(row["kind"], row["kind"]),
             "alt_names": row["alt_names"], "qid": row["qid"], "plwiki_title": row["plwiki_title"],
             "area_ha": None if row["area_ha"] is None else round(row["area_ha"], 1 if row["area_ha"] < 100 else 0),
             "area_source": row["area_source"], "name_source": row["name_source"], "marine": bool(row["marine"]),
             "osm": {"type": row["osm_type"], "id": row["osm_id"]}}
        if row["year"]:
            d["year"] = row["year"]
        roles: dict[str, list] = {"in": [], "out": [], "through": []}
        for cid, role in con.execute("SELECT course_id, role FROM water_course WHERE water_id=?", (wid,)):
            r = self._course_row(cid)
            if r is not None:
                roles.setdefault(role, []).append(r)
        out_id = row["outflow_course_id"]

        def order(rs):
            return sorted(rs, key=lambda r: (r["name"] is None, -(r["length_km"] or 0)))
        d["through"] = [self._brief(r) for r in order(roles["through"]) if r["id"] != out_id or r["name"]]
        inflows = order([r for r in roles["in"] if r["id"] != out_id])
        d["inflows"] = [self._brief(r) for r in inflows[:MAX_INFLOWS]]
        d["inflows_total"] = len(inflows)
        if out_id is not None and self._course_row(out_id) is not None:
            orow = self._course_row(out_id)
            chain_rows, sea = self.chain(out_id)
            trib = next((r for r in chain_rows if r["name"]), None)
            d["outflow"] = self._brief(orow)
            d["outflow"]["tributary_of"] = self._brief(trib) if trib and not orow["name"] else None
            d["chain"] = [self._brief(r) for r in chain_rows]
            d["sea"] = SEAS[sea][0] if sea is not None else None
            d["sea_name"] = SEAS[sea][1] if sea is not None else None
            d["chain_complete"] = sea is not None
            d["mouth_water"] = self.mouth_water(orow, chain_rows) if self._has_marine else None
        else:
            d.update({"outflow": None, "chain": [], "sea": None, "sea_name": None, "chain_complete": False})
        d["stations"] = []
        if self._has_water_extra["water_station"]:
            d["stations"] = [{"station_id": s, "distance_m": dm} for s, dm in con.execute(
                "SELECT station_id, distance_m FROM water_station WHERE water_id=? ORDER BY distance_m", (wid,))]
        d["river_key"] = None   # uzupełnia serwer (akwen IMGW → river_key)
        if row["marine"] and self._has_marine:
            self._marine_fields(d, row, roles, pos)
        d["summary"] = self._sub_summary("water_summary", "water_id", wid)
        d["image"] = self._sub_image("water_image", "water_id", wid)
        dam = self._dam(wid) if self._has_water_extra["water_dam"] else None
        if dam:
            d["dam"] = dam
        return d

    def _marine_fields(self, d: dict, row: dict, roles: dict, pos) -> None:
        wid = row["id"]
        tree = self._marine()
        d["marine"] = True
        if row["part_label"] and row["parent_id"] in tree:
            d["display_name"] = tree[row["parent_id"]]["name"]
        d["part_label"] = row["part_label"]
        d["area_pl_ha"] = None if row["area_pl_ha"] is None else round(row["area_pl_ha"])
        d["parents"] = self.parents(wid)
        if not d.get("outflow"):
            d.update({"chain": [], "sea": SEAS[-1][0], "sea_name": SEAS[-1][1], "chain_complete": True})
        if self._station_ll:
            d["stations"] = self._marine_stations(wid, pos)
        # połączenia zalewu z morzem: cieki wypływające lub przepływające, które uchodzą do innego akwenu morskiego
        con = self._conn()
        conn = []
        for r in roles.get("out", []) + roles.get("through", []):
            m = con.execute("SELECT water_id FROM water_mouth WHERE course_id=?", (r["id"],)).fetchone()
            if m and m[0] != wid and r["name"] and all(c["id"] != r["id"] for c in conn):
                conn.append(self._brief(r))
        d["connections"] = conn
        if pos is None:   # karta bez pozycji: cieki uchodzące do akwenu (największe)
            sub = self._descendants(wid)
            rows = [self._course_row(c) for (c,) in con.execute(
                f"SELECT course_id FROM water_mouth WHERE water_id IN ({','.join('?' * len(sub))})", tuple(sub))]
            rows = sorted((r for r in rows if r and r["name"]), key=lambda r: -(r["length_km"] or 0))
            d["mouths"] = [self._brief(r) for r in rows[:10]]
        d["warnings"] = []   # uzupełnia serwer (ostrzeżenia hydrologiczne IMGW, D12)

    def _dam(self, wid: int) -> dict | None:
        r = self._conn().execute("SELECT name, qid, osm_type, osm_id, river_course_id, year, year_src, height_m, "
                                 "height_src, plwiki_title, link FROM water_dam WHERE water_id=?", (wid,)).fetchone()
        if not r:
            return None
        name, qid, osm_type, osm_id, river, year, year_src, height, height_src, title, link = r
        rrow = self._course_row(river) if river is not None else None
        if not any((name, qid, rrow, year, height)):
            return None
        sources = ["osm"]
        if link == "wikidata" or qid or year_src in ("wd_res", "wd_dam") or height_src == "wd":
            sources.append("wikidata")
        if "plwiki" in (year_src, height_src):
            sources.append("wikipedia")
        dam = {"name": name, "qid": qid, "river": self._brief(rrow) if rrow else None, "year": year,
               "height_m": height, "source": link, "sources": sources}
        if title and "wikipedia" in sources:
            dam["wiki"] = {"title": title, "url": "https://pl.wikipedia.org/wiki/" + title.replace(" ", "_")}
        return dam

    def _sub_summary(self, table, col, oid) -> dict | None:
        if not (self._has_water_extra.get(table) or self._has_point_extra.get(table)):
            return None
        r = self._conn().execute(f"SELECT text, plwiki_title, revision FROM {table} WHERE {col}=?", (oid,)).fetchone()
        if not r:
            return None
        url = "https://pl.wikipedia.org/wiki/" + r[1].replace(" ", "_") if r[1] else None
        return {"text": r[0], "plwiki_title": r[1], "revision": r[2], "url": url,
                "license": WIKI_LICENSE[0], "license_url": WIKI_LICENSE[1]}

    def _sub_image(self, table, col, oid) -> dict | None:
        if not (self._has_water_extra.get(table) or self._has_point_extra.get(table)):
            return None
        r = self._conn().execute(f"SELECT url, width, height, page, title, author, license, license_url FROM {table} "
                                 f"WHERE {col}=?", (oid,)).fetchone()
        if not r:
            return None
        return dict(zip(("url", "width", "height", "page", "title", "author", "license", "license_url"), r))

    def _named_polys(self, wid: int) -> set[int]:
        """Cieki z nazwanym poligonem rzeki w akwenie (rola ``named_poly`` w ``water_course``)."""
        return {c for (c,) in self._conn().execute(
            "SELECT course_id FROM water_course WHERE water_id=? AND role='named_poly'", (wid,))}

    def _water_entry(self, wid, d, inside, pos=None) -> dict:
        if pos is None:
            e = self.describe_water(wid)
        else:
            whole = self._whole(wid)
            e = self.describe_water(whole, pos=pos)
            if whole != wid:
                e["part_label"] = self._marine()[wid]["part_label"]
                e["part_key"] = self._marine()[wid]["key"]
            lat, lon, kx, ky = pos
            e["shore_distance_m"] = self.shore_distance(lat, lon, kx, ky) if inside else None
            e["mouths"] = self.mouths_near(lat, lon, kx, ky)
        e["distance_m"] = d
        e["inside"] = inside
        return e

    def _areas(self, lat, lon, kx, ky, wids) -> list[dict]:
        """Zarys wód z ``waters`` w oknie 2 km (``w`` – indeks w ``waters``; ``h`` – dziura)."""
        if not wids:
            return []
        lon0, lat0 = round(lon * enc.SCALE), round(lat * enc.SCALE)
        dlat = MAP_R / (ky * enc.SCALE)
        dlon = MAP_R / (kx * enc.SCALE)
        idx = {wid: i for i, wid in enumerate(wids)}
        q = ",".join("?" * len(wids))
        rows = self._conn().execute(
            "SELECT p.water_id, p.geom FROM water_poly2_idx i JOIN water_poly2 p ON p.id = i.id "
            f"WHERE i.max_lon >= ? AND i.min_lon <= ? AND i.max_lat >= ? AND i.min_lat <= ? AND p.water_id IN ({q})",
            (lon - dlon, lon + dlon, lat - dlat, lat + dlat, *wids)).fetchall()
        out = []
        for wid, geom in rows:
            for k, (xs, ys) in enumerate(enc.decode_polygon_int(geom)):
                pts = [((x - lon0) * kx, (y - lat0) * ky) for x, y in zip(xs, ys)]
                pts = _clip_ring(pts, -MAP_R, -MAP_R, MAP_R, MAP_R)
                if len(pts) < 3:
                    continue
                keep = _dp([p[0] for p in pts] + [pts[0][0]], [p[1] for p in pts] + [pts[0][1]], AREA_SIMPLIFY_M)
                keep = [i for i in keep if i < len(pts)]
                if len(keep) < 3:
                    continue
                qlon = [lon0 + round(pts[i][0] / kx) for i in keep]
                qlat = [lat0 + round(pts[i][1] / ky) for i in keep]
                a = {"w": idx[wid], "p": enc.encode_polyline((qlon, qlat))}
                if k:
                    a["h"] = 1
                out.append(a)
        return out

    def water(self, key: str) -> dict | None:
        """Karta wody po kluczu (``Q…`` | ``wa…`` | ``ra…``) – ``GET /v1/waters/{key}``."""
        if not self._has_water:
            return None
        r = self._conn().execute("SELECT id FROM water WHERE key=?", (key,)).fetchone()
        if not r:
            return None
        d = self.describe_water(r[0])
        d["attribution"] = self.attribution_for(_ids(d), d)
        d["data_version"] = self.version
        return d

    def water_shape(self, key: str) -> dict | None:
        """Pełny zarys wody (pierścienie kawałków jako encoded polyline) – do ``/v1/waters/{key}/shape``."""
        if not self._has_water:
            return None
        con = self._conn()
        r = con.execute("SELECT id FROM water WHERE key=?", (key,)).fetchone()
        if not r:
            return None
        parts = []
        for flags, geom in con.execute("SELECT flags, geom FROM water_poly2 WHERE water_id=? ORDER BY id", (r[0],)):
            parts.append({"cut": bool(flags & 1),
                          "rings": [enc.encode_polyline(ring) for ring in enc.decode_polygon_int(geom)]})
        return {"key": key, "parts": parts, "data_version": self.version}

    def _search_index(self, kind: str) -> list[tuple]:
        with self._lock:
            idx = self._search_cache.get(kind)
        if idx is not None:
            return idx
        idx = []
        part_of = {}   # podział akwenu („Zatoka Pucka Wewnętrzna”) → całość: jego nazwy to aliasy całości
        if kind == "water":
            sql = ("SELECT id, name, alt_names, COALESCE(area_ha, 0), kind = 'sea' FROM water "
                   "WHERE name IS NOT NULL AND key IS NOT NULL")
            if self._has_marine:
                part_of = {wid: self._whole(wid) for wid, m in self._marine().items() if m["part_label"]}
        else:
            sql = ("SELECT id, name, alt_names, (kind = 'waterfall') * 1000 + COALESCE(height_m, 0), 0 FROM point "
                   "WHERE name IS NOT NULL AND key IS NOT NULL")
        for oid, name, alts, weight, sea in self._conn().execute(sql):
            part = oid in part_of and part_of[oid] != oid
            if part:
                oid, weight = part_of[oid], 0.0
            seen = set()
            for k, x in enumerate([name] + (json.loads(alts) if alts else [])):
                n = slug(x or "")
                if not n or n in seen:
                    continue
                seen.add(n)
                # (slug, slug bez członu rodzajowego – tylko wody, id, alias?, waga); aliasy morza („Bałtyk”,
                # „Morze”) liczą się jak nazwa, więc w grupie wygrywa największe – Morze Bałtyckie (§ 5.3)
                idx.append((n, _strip_generic(n) if kind == "water" else n, oid, (k > 0 or part) and not sea,
                            float(weight or 0)))
        with self._lock:
            self._search_cache[kind] = idx
        return idx

    def _search(self, kind: str, q: str, limit: int) -> tuple[list[tuple], int]:
        needle = slug(q or "")
        if len(needle) < 2:
            return [], 0
        needle2 = _strip_generic(needle) if kind == "water" else needle
        best: dict[int, tuple] = {}
        for name, name2, oid, alias, w in self._search_index(kind):
            r = _rank(name, needle)
            r = None if r is None else 2 * r
            if needle2 != needle or name2 != name:
                # „Jezioro Kamionkowskie” znajduje też „Jeziorko Kamionkowskie” (po pełnych dopasowaniach)
                r2 = _rank(name2, needle2) if len(needle2) >= 2 else None
                if r2 is not None and (r is None or 2 * r2 + 1 < r):
                    r = 2 * r2 + 1
            if r is None:
                continue
            key = (r, alias, -w)
            if oid not in best or key < best[oid]:
                best[oid] = key
        order = sorted(best.items(), key=lambda kv: kv[1])
        return order[:limit], len(best)

    def search_waters(self, q: str, limit: int = 20) -> dict:
        """Nazwane wody (``/v1/waters?q=``): cała nazwa → początek → słowo → fragment, w grupie największe.
        Homonimy rozróżnia rodzaj i „odpływ: X”."""
        if not self._has_water:
            return {"items": [], "total": 0, "data_version": self.version}
        order, total = self._search("water", q, limit)
        items, courses = [], set()      # courses: cieki pokazane w wyniku – do podpisu (#29)
        for wid, _ in order:
            row = self._water_row(wid)
            out = self._course_row(row["outflow_course_id"]) if row["outflow_course_id"] is not None else None
            outflow = None
            if out is not None:
                name = out["name"]
                courses.add(out["id"])
                if not name:
                    chain_rows, _ = self.chain(out["id"], limit=30)
                    trib = next((r for r in chain_rows if r["name"]), None)
                    if trib:
                        name = trib["name"]
                        courses.add(trib["id"])
                outflow = {"key": out["key"], "display_name": out["name"] or UNNAMED.get(out["kind"]),
                           "named_downstream": name}
            items.append({"key": row["key"], "name": row["name"], "kind": row["kind"],
                          "kind_label": WATER_KINDS.get(row["kind"], row["kind"]), "area_ha": row["area_ha"],
                          "alt_names": row["alt_names"], "name_source": row["name_source"], "outflow": outflow})
        return {"items": items, "total": total, "attribution": self.attribution_for(courses, items),
                "data_version": self.version}

    # --- schemat 2: punkty (źródła i wodospady) -----------------------------------------------------
    def _point_row(self, pid: int) -> dict | None:
        r = self._conn().execute(f"SELECT {_POINT_COLS} FROM point WHERE id=?", (pid,)).fetchone()
        if r is None:
            return None
        row = dict(zip([c.strip() for c in _POINT_COLS.split(",")], r))
        row["alt_names"] = json.loads(row["alt_names"]) if row["alt_names"] else []
        row["lon"] = row["lon"] / enc.SCALE
        row["lat"] = row["lat"] / enc.SCALE
        return row

    def _point_course(self, row) -> dict | None:
        if row["course_id"] is None:
            return None
        c = self._course_row(row["course_id"])
        if c is None:
            return None
        b = self._brief(c)
        if not c["name"]:
            chain_rows, _ = self.chain(c["id"])
            trib = next((r for r in chain_rows if r["name"]), None)
            b["tributary_of"] = self._brief(trib) if trib else None
        return b

    def _point_brief(self, row, with_text: bool = False) -> dict:
        d = {"key": row["key"], "kind": row["kind"], "kind_label": POINT_KINDS.get(row["kind"], row["kind"]),
             "name": row["name"], "display_name": row["name"] or POINT_UNNAMED.get(row["kind"], "Punkt bez nazwy"),
             "alt_names": row["alt_names"], "qid": row["qid"], "height_m": row["height_m"],
             "height_source": row["height_source"], "role": row["role"], "main_source": bool(row["main_source"]),
             "link_m": row["link_m"] if row["role"] == "near" else None,   # „źródło przy cieku X, 9 m”
             "course": self._point_course(row), "lat": row["lat"], "lon": row["lon"],
             "osm": {"type": row["osm_type"], "id": row["osm_id"]}}
        if with_text:
            d["summary"] = self._sub_summary("point_summary", "point_id", row["id"])
            d["image"] = self._sub_image("point_image", "point_id", row["id"])
        else:
            d["summary"] = d["image"] = None
        return d

    def course_source(self, cid: int) -> dict | None:
        """Źródło głównego początku cieku (wiersz „Początek” na karcie) albo None."""
        r = self._conn().execute("SELECT id FROM point WHERE course_id=? AND main_source=1 LIMIT 1", (cid,)).fetchone()
        if not r:
            return None
        row = self._point_row(r[0])
        return {"key": row["key"], "display_name": row["name"] or POINT_UNNAMED["spring"], "kind": row["kind"],
                "lat": row["lat"], "lon": row["lon"]}

    def course_points(self, cid: int) -> tuple[list[dict], int]:
        """Wodospady na cieku od źródła do ujścia (``course_m`` malejąco), maks. 20, i ich liczba."""
        rows = self._conn().execute(
            "SELECT key, name, kind, height_m, course_m FROM point WHERE course_id=? AND kind='waterfall' "
            "AND role='on' ORDER BY course_m DESC", (cid,)).fetchall()
        return ([{"key": k, "display_name": n or POINT_UNNAMED[kd], "kind": kd, "height_m": h, "course_m": cm}
                 for k, n, kd, h, cm in rows[:COURSE_POINTS_MAX]], len(rows))

    def _points_near(self, lat, lon, acc, R, kx, ky, cands, best) -> list[dict]:
        r_m = max(R, POINTS_COURSE_R)
        dlat = r_m / (ky * enc.SCALE)
        dlon = r_m / (kx * enc.SCALE)
        con = self._conn()
        rows = con.execute("SELECT id FROM point_idx WHERE max_lon >= ? AND min_lon <= ? AND max_lat >= ? "
                           "AND min_lat <= ?", (lon - dlon, lon + dlon, lat - dlat, lat + dlat)).fetchall()
        if not rows:
            return []
        pts = []
        for (pid,) in rows:
            row = self._point_row(pid)
            dx = (row["lon"] - lon) * enc.SCALE * kx
            dy = (row["lat"] - lat) * enc.SCALE * ky
            d = math.hypot(dx, dy)
            if self._has_point_node:
                # punkt scalony z kilku węzłów (Wodogrzmoty Mickiewicza): odległość do najbliższego węzła
                for nlon, nlat in con.execute("SELECT lon, lat FROM point_node WHERE point_id=?", (pid,)):
                    d = min(d, math.hypot((nlon / enc.SCALE - lon) * enc.SCALE * kx,
                                          (nlat / enc.SCALE - lat) * enc.SCALE * ky))
            pts.append((d, row, dx, dy))
        pts.sort(key=lambda t: t[0])
        at_r = max(AT_POINT_M, acc or 0.0)
        cand_ids = {cid for _, cid in cands}
        main_cid = cands[0][1] if cands else None
        chosen: list[tuple] = []
        used = set()
        if pts[0][0] <= at_r:
            chosen.append((pts[0], True))
            used.add(pts[0][1]["id"])
        for t in pts:
            if len(chosen) >= MAX_POINTS:
                break
            if t[1]["id"] not in used and main_cid is not None and t[1]["course_id"] == main_cid \
                    and t[0] <= POINTS_COURSE_R:
                chosen.append((t, False))
                used.add(t[1]["id"])
        for t in pts:
            if len(chosen) >= MAX_POINTS:
                break
            if t[1]["id"] not in used and t[0] <= R:
                chosen.append((t, False))
                used.add(t[1]["id"])
        out = []
        for (d, row, dx, dy), at in chosen:
            e = self._point_brief(row, with_text=at)
            e["distance_m"] = round(d, 1)
            e["at"] = at
            e["along"] = None
            if not at:
                bearing = (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0
                e["bearing_deg"] = round(bearing)
                e["direction"] = COMPASS[int((bearing + 22.5) // 45) % 8]
                if row["course_id"] == main_cid and main_cid in best and row["frag_id"]:
                    e["along"] = self._along(main_cid, best[main_cid][5], (lat, lon), row, kx, ky)
            if row["course_id"] is not None and row["course_id"] not in cand_ids:
                chain_rows, sea = self.chain(row["course_id"])
                e["chain"] = [self._brief(r) for r in chain_rows]
                e["sea"] = SEAS[sea][0] if sea is not None else None
                e["chain_complete"] = sea is not None
                e["mouth_water"] = (self.mouth_water(self._course_row(row["course_id"]), chain_rows)
                                    if self._has_marine else None)
            out.append(e)
        return out

    def _along(self, cid, user_fid, user_ll, row, kx, ky) -> dict | None:
        """W górę / w dół wzdłuż cieku: fragmenty tego cieku w oknie 3 km łączone po wspólnych końcach
        (kierunek rysunku OSM = z biegiem wody). Bez połączenia albo przy ``mouth_source=reversed`` – None."""
        crow = self._course_row(cid)
        if crow is None or crow["mouth_source"] == "reversed":
            return None
        lat, lon = user_ll
        r_m = POINTS_COURSE_R + 500.0
        dlat = r_m / (ky * enc.SCALE)
        dlon = r_m / (kx * enc.SCALE)
        lon0, lat0 = round(lon * enc.SCALE), round(lat * enc.SCALE)
        frs = self._conn().execute(
            "SELECT f.id, f.geom FROM frag_idx i JOIN frag f ON f.id = i.id WHERE i.max_lon >= ? AND i.min_lon <= ? "
            "AND i.max_lat >= ? AND i.min_lat <= ? AND f.course_id = ?",
            (lon - dlon, lon + dlon, lat - dlat, lat + dlat, cid)).fetchall()
        geo: dict[int, tuple] = {}
        starts: dict[tuple, list[int]] = {}
        for fid, geom in frs:
            lons, lats = enc.decode_line_int(geom)
            xs = [(v - lon0) * kx for v in lons]
            ys = [(v - lat0) * ky for v in lats]
            cum = [0.0]
            for i in range(1, len(xs)):
                cum.append(cum[-1] + math.hypot(xs[i] - xs[i - 1], ys[i] - ys[i - 1]))
            geo[fid] = (xs, ys, cum, (lons[0], lats[0]), (lons[-1], lats[-1]))
            starts.setdefault((lons[0], lats[0]), []).append(fid)
        if user_fid not in geo or row["frag_id"] not in geo:
            return None

        def offset(fid, px, py):
            xs, ys, cum, _, _ = geo[fid]
            best_d, best_o = math.inf, 0.0
            for i in range(1, len(xs)):
                ax, ay, bx, by = xs[i - 1] - px, ys[i - 1] - py, xs[i] - px, ys[i] - py
                dx, dy = bx - ax, by - ay
                L = dx * dx + dy * dy
                t = 0.0 if L == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / L))
                qx, qy = ax + t * dx, ay + t * dy
                d = qx * qx + qy * qy
                if d < best_d:
                    best_d, best_o = d, cum[i - 1] + t * math.sqrt(L)
            return best_o
        u_off = offset(user_fid, 0.0, 0.0)
        ppx = (row["lon"] * enc.SCALE - lon0) * kx
        ppy = (row["lat"] * enc.SCALE - lat0) * ky
        p_off = offset(row["frag_id"], ppx, ppy)

        def walk(a, a_off, b, b_off):
            if a == b:
                return b_off - a_off if b_off >= a_off else None
            acc0 = geo[a][2][-1] - a_off
            stack = [(geo[a][4], acc0)]
            seen = {a}
            while stack:
                node, acc = stack.pop()
                if acc > r_m:
                    continue
                for g in starts.get(node, []):
                    if g in seen:
                        continue
                    seen.add(g)
                    if g == b:
                        return acc + b_off
                    stack.append((geo[g][4], acc + geo[g][2][-1]))
            return None
        d = walk(user_fid, u_off, row["frag_id"], p_off)
        if d is not None:
            return {"direction": "downstream", "distance_m": round(d)}
        d = walk(row["frag_id"], p_off, user_fid, u_off)
        if d is not None:
            return {"direction": "upstream", "distance_m": round(d)}
        return None

    def point(self, key: str) -> dict | None:
        """Karta punktu po kluczu (``Q…`` | ``n…`` | ``wp…``) – ``GET /v1/points/{key}``."""
        if not self._has_point:
            return None
        r = self._conn().execute("SELECT id FROM point WHERE key=?", (key,)).fetchone()
        if not r:
            return None
        row = self._point_row(r[0])
        d = self._point_brief(row, with_text=True)
        if row["course_id"] is not None:
            chain_rows, sea = self.chain(row["course_id"])
            d["chain"] = [self._brief(x) for x in chain_rows]
            d["sea"] = SEAS[sea][0] if sea is not None else None
            d["chain_complete"] = sea is not None
            d["mouth_water"] = (self.mouth_water(self._course_row(row["course_id"]), chain_rows)
                                if self._has_marine else None)
        d["attribution"] = self.attribution_for(_ids(d))
        d["data_version"] = self.version
        return d

    def search_points(self, q: str, limit: int = 20) -> dict:
        """Nazwane źródła i wodospady (``/v1/points?q=``); dopasowanie jak dla cieków, także po ``alt_names``;
        homonimy rozróżnia „na cieku X”."""
        if not self._has_point:
            return {"items": [], "total": 0, "data_version": self.version}
        order, total = self._search("point", q, limit)
        items = []
        for pid, _ in order:
            row = self._point_row(pid)
            c = self._point_course(row)
            items.append({"key": row["key"], "name": row["name"], "kind": row["kind"],
                          "kind_label": POINT_KINDS.get(row["kind"]), "height_m": row["height_m"],
                          "alt_names": row["alt_names"], "course": c,
                          "falls_first": any(f in slug(q) for f in FALL_QUERY)})
        return {"items": items, "total": total, "attribution": self.attribution_for(_ids(items)),
                "data_version": self.version}

    def _nearest_named(self, best) -> dict | None:
        bd, bc = math.inf, None
        for cid, b in best.items():
            if b[0] < bd:
                row = self._course_row(cid)
                if row and row["name"]:
                    bd, bc = b[0], row
        if bc is None or math.sqrt(bd) > MAP_R:
            return None
        return {**self._brief(bc), "distance_m": round(math.sqrt(bd), 1)}

    def _nearest(self, lat, lon, kx, ky, best) -> dict | None:
        cand = min(((b[0], cid, b[2], b[3]) for cid, b in best.items()), default=None)
        if cand is None or math.sqrt(cand[0]) > MAP_R:
            cand = None
            lon0, lat0 = round(lon * enc.SCALE), round(lat * enc.SCALE)
            for fid, cid, flags, geom in self._frags(lat, lon, NEAREST_MAX_M, kx, ky):
                lons, lats = enc.decode_line_int(geom)
                d2, px, py = _seg_dist2([(v - lon0) * kx for v in lons], [(v - lat0) * ky for v in lats])
                if cand is None or d2 < cand[0]:
                    cand = (d2, cid, px, py)
        if cand is None:
            return None
        d = math.sqrt(cand[0])
        if d > NEAREST_MAX_M:
            return None
        bearing = (math.degrees(math.atan2(cand[2], cand[3])) + 360.0) % 360.0
        row = self._course_row(cand[1])
        chain_rows, sea = self.chain(cand[1])
        trib = next((r for r in chain_rows if r["name"]), None)
        course = self._brief(row)
        course["tributary_of"] = self._brief(trib) if trib and not row["name"] else None
        return {"course": course, "distance_m": round(d, 1), "bearing_deg": round(bearing),
                "direction": COMPASS[int((bearing + 22.5) // 45) % 8]}

    def _map(self, frag_list, highlight: set) -> dict:
        courses: list[dict] = []
        cidx: dict[int, int] = {}
        lines = []
        r2, r2_minor = MAP_R * MAP_R, MAP_R_MINOR * MAP_R_MINOR
        for cid, flags, d2, lons, lats in frag_list:
            if d2 > r2:
                continue
            kind = KINDS[(flags >> 2) & 7] if ((flags >> 2) & 7) < len(KINDS) else "stream"
            if kind in ("ditch", "drain") and d2 > r2_minor and cid not in highlight:
                row = self._course_row(cid)
                if not row or not row["name"]:
                    continue
            if cid not in cidx:
                row = self._course_row(cid)
                cidx[cid] = len(courses)
                courses.append({"id": cid, "key": row["key"], "display_name": row["name"] or UNNAMED.get(row["kind"]),
                                "kind": row["kind"], "highlight": cid in highlight})
            lines.append({"c": cidx[cid], "f": flags, "p": enc.encode_polyline((lons, lats))})
        return {"radius_m": MAP_R, "courses": courses, "lines": lines}

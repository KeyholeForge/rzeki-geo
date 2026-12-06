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

Odpowiedź – patrz ``GeoDB.nearby``. Linie mapki w formacie „encoded polyline” (precyzja 5, ``encoding``).
"""
from __future__ import annotations

import base64
import json
import math
import sqlite3
import threading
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
        self._cols = _COURSE_COLS + (", mphp_id" if "mphp_id" in cols else "")
        self._has_image = con.execute("SELECT 1 FROM sqlite_master WHERE name='image'").fetchone() is not None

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
               "name_source": r[9], "mouth_source": r[10], "mphp_id": r[11] if len(r) > 11 else None}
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

    def attribution_for(self, course_ids) -> str:
        """Podpis odpowiedzi: OSM zawsze, GUGiK (BDOT10k, PRNG), gdy któryś ciek ma nazwę z BDOT10k."""
        if self.attribution_bdot:
            for cid in course_ids:
                row = self._course_row(cid)
                if row and row["name_source"] in BDOT_SOURCES:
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
        if not self.inside_poland(lat, lon):
            base["mode"] = "outside"
            return base

        kx, ky = _scales(lat)
        lon0, lat0 = round(lon * enc.SCALE), round(lat * enc.SCALE)
        fetch_r = max(R, MAP_R if with_map else R)
        best: dict[int, list] = {}   # course_id -> [d2, underground, px, py, surface_d2]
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
                best[cid] = [d2, under, px, py, math.inf if under else d2]
            else:
                if d2 < b[0]:
                    b[0], b[1], b[2], b[3] = d2, under, px, py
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
        base["attribution"] = self.attribution_for(_ids(base))
        return base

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

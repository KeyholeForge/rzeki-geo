"""Syntetyczny „świat” do testów: kilka cieków wokół punktu (52,0° N, 21,0° E) w lokalnych metrach.

Układ (x na wschód, y na północ, metry)::

    brzeg morza: x = 5000
    Wielka (river): (0,0) → (2000,0) → (3000,0) → (4800,0); poligon rzeki x 2500–3600, y ±50
    Mała (stream): (1000,3000) → (1000,2000) → (1000,1000), dalej przepust do (1000,25) – 25 m od Wielkiej
    rowy bez nazwy: (-1000,2000) → (0,2000) → (1000,2000) [węzeł Małej]
    Rudawka 1: (3000,3000) → (3000,0) [węzeł Wielkiej]
    Rudawka 2: (-3000,-3000) → (-3000,-1000) – kończy się w jeziorze (koło r=200 m wokół (-3000,-1000))
    Odpływ (stream): (-3000,-790) → (-1000,-800) → (0,0) [źródło Wielkiej]
    rów przy poligonie: (3200,70) → (3600,70) – koniec 20 m od poligonu

Schemat 2: jezioro to „Zalew Testowy” (water=reservoir) z zaporą przy wyjściu Odpływu; staw bez nazwy
40 × 40 m (0,16 ha – w bazie) i oczko 20 × 20 m (0,04 ha – poniżej progu D1-B) koło (-4500, 4500);
źródło „Źródło Małej” w pierwszym węźle Małej (10), wodospad „Wodospad Testowy” (5 m) w węźle 2 Wielkiej,
źródło-kapliczka (amenity) przy początku rowu (-1000, 2000) – odsiew.

Etap 1b (morze): linia brzegu x = 5000 przecina granicę (ląd po lewej stronie linii OSM, czyli na zachodzie);
„Zatoka Testowa” (natural=bay) x 4900–5800, y ±800 (na lądzie przycinana do x = 5000) z podziałem „Zatoka
Testowa Wewnętrzna” x 5000–5400, y ±400; „Zatoka Jeziorna” – zatoka jeziora Zalew Testowy (nie morska).
Wielka kończy się 200 m od brzegu – ujście do Zatoki Testowej (część wewnętrzna).
"""
from __future__ import annotations

import math

import numpy as np
import shapely

LAT0, LON0 = 52.0, 21.0
M_LAT = 111250.0
M_LON = 111320.0 * math.cos(math.radians(LAT0))


def ll(x: float, y: float) -> tuple[float, float]:
    """(lon, lat) z lokalnych metrów."""
    return LON0 + x / M_LON, LAT0 + y / M_LAT


def _way(wid, nodes, pts, **tags):
    return {"id": wid, "tags": tags, "nodes": np.array(nodes, dtype=np.int64),
            "lonlat": np.array([ll(*p) for p in pts], dtype=np.float64)}


def world() -> dict:
    ways = [
        _way(1, [1, 2, 3], [(0, 0), (1000, 0), (2000, 0)], waterway="river", name="Wielka"),
        _way(2, [3, 30, 4, 5], [(2000, 0), (3000, 0), (4000, 0), (4800, 0)], waterway="river", name="Wielka"),
        _way(3, [10, 13, 11], [(1000, 3000), (1000, 2000), (1000, 1000)], waterway="stream", name="Mała"),
        _way(4, [11, 12], [(1000, 1000), (1000, 25)], waterway="stream", name="Mała", tunnel="culvert"),
        _way(5, [20, 13], [(0, 2000), (1000, 2000)], waterway="ditch"),
        _way(6, [21, 20], [(-1000, 2000), (0, 2000)], waterway="ditch"),
        _way(7, [31, 30], [(3000, 3000), (3000, 0)], waterway="stream", name="Rudawka"),
        _way(8, [50, 51], [(-3000, -3000), (-3000, -1000)], waterway="stream", name="Rudawka"),
        _way(9, [40, 41, 1], [(-3000, -790), (-1000, -800), (0, 0)], waterway="stream", name="Odpływ"),
        _way(10, [60, 61], [(3200, 70), (3600, 70)], waterway="ditch"),
    ]
    lake = shapely.Polygon([ll(-3000 + 200 * math.cos(a), -1000 + 200 * math.sin(a))
                            for a in np.linspace(0, 2 * math.pi, 64, endpoint=False)])
    river = shapely.Polygon([ll(2500, -50), ll(3600, -50), ll(3600, 50), ll(2500, 50)])
    boundary = shapely.Polygon([ll(-6000, -6000), ll(6000, -6000), ll(6000, 6000), ll(-6000, 6000)])
    coast = [np.array([ll(5000, -7000), ll(5000, 7000)])]
    pond = shapely.Polygon([ll(-4500, 4500), ll(-4460, 4500), ll(-4460, 4540), ll(-4500, 4540)])
    puddle = shapely.Polygon([ll(-4300, 4500), ll(-4280, 4500), ll(-4280, 4520), ll(-4300, 4520)])
    areas = [
        {"id": 100, "from_way": True, "tags": {"natural": "water", "water": "reservoir", "name": "Zalew Testowy"},
         "river": False, "wkb": shapely.to_wkb(lake)},
        {"id": 101, "from_way": True, "tags": {"natural": "water", "water": "river"}, "river": True,
         "wkb": shapely.to_wkb(river)},
        {"id": 102, "from_way": True, "tags": {"natural": "water", "water": "pond"}, "river": False,
         "wkb": shapely.to_wkb(pond)},
        {"id": 103, "from_way": True, "tags": {"natural": "water"}, "river": False, "wkb": shapely.to_wkb(puddle)},
    ]
    dams = [{"type": "w", "id": 900, "tags": {"waterway": "dam"},
             "wkb": shapely.to_wkb(shapely.LineString([ll(-3030, -805), ll(-2970, -805)]))}]
    points = [
        {"type": "n", "id": 10, "tags": {"natural": "spring", "name": "Źródło Małej"},
         "lon": ll(1000, 3000)[0], "lat": ll(1000, 3000)[1], "nodes": [10]},
        {"type": "n", "id": 2, "tags": {"waterway": "waterfall", "name": "Wodospad Testowy", "height": "5"},
         "lon": ll(1000, 0)[0], "lat": ll(1000, 0)[1], "nodes": [2]},
        {"type": "n", "id": 21, "tags": {"natural": "spring", "name": "Kapliczka", "amenity": "place_of_worship"},
         "lon": ll(-1000, 2000)[0], "lat": ll(-1000, 2000)[1], "nodes": [21]},
    ]
    bay = shapely.Polygon([ll(4900, -800), ll(5800, -800), ll(5800, 800), ll(4900, 800)])
    inner = shapely.Polygon([ll(5000, -400), ll(5400, -400), ll(5400, 400), ll(5000, 400)])
    lake_bay = shapely.Polygon([ll(-3100, -1100), ll(-2950, -1100), ll(-2950, -950), ll(-3100, -950)])
    bays = [
        {"id": 700, "from_way": True, "tags": {"natural": "bay", "name": "Zatoka Testowa", "wikidata": "Q99999901"},
         "wkb": shapely.to_wkb(bay)},
        {"id": 701, "from_way": True, "tags": {"natural": "bay", "name": "Zatoka Testowa Wewnętrzna"},
         "wkb": shapely.to_wkb(inner)},
        {"id": 702, "from_way": True, "tags": {"natural": "bay", "name": "Zatoka Jeziorna"},
         "wkb": shapely.to_wkb(lake_bay)},
    ]
    return {"ways": ways, "relations": [], "areas": areas, "coast": coast, "dams": dams, "points": points,
            "bays": bays,
            "boundary": shapely.to_wkb(boundary), "osm_timestamp": "2026-12-01T00:00:00Z"}

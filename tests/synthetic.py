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
    coast = [np.array([ll(5000, -2000), ll(5000, 2000)])]
    areas = [
        {"id": 100, "from_way": True, "tags": {"natural": "water", "water": "lake"}, "river": False,
         "wkb": shapely.to_wkb(lake)},
        {"id": 101, "from_way": True, "tags": {"natural": "water", "water": "river"}, "river": True,
         "wkb": shapely.to_wkb(river)},
    ]
    return {"ways": ways, "relations": [], "areas": areas, "coast": coast,
            "boundary": shapely.to_wkb(boundary), "osm_timestamp": "2026-12-01T00:00:00Z"}

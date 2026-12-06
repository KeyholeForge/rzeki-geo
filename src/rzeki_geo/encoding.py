"""Kodowanie geometrii w kolumnach BLOB bazy ``geo-RRRRMMDD.db``.

Bez zależności (tylko ``struct``) – używa go moduł ``lookup`` w backendzie.

**Linia** (``frag.geom``)::

    int32 LE  lon0, lat0, dlon1, dlat1, dlon2, dlat2, ...

Współrzędne skwantowane do 1e-5° (``round(v * 100000)``, ok. 1,1 m × 0,7 m w Polsce). Pierwszy punkt
bezwzględnie, kolejne jako różnice względem poprzedniego. Długość BLOB-a = 8 B × liczba punktów.

**Poligon** (``water_poly.geom``, jeden poligon z dziurami)::

    uint32 LE liczba_pierścieni
    dla każdego pierścienia: uint32 LE liczba_punktów, potem punkty jak w linii (pierwszy bezwzględnie,
    reszta delta; pierścień nie powtarza pierwszego punktu na końcu)

Pierwszy pierścień to obrys zewnętrzny, kolejne to dziury.

**Format linii w odpowiedzi API** (``encode_polyline``): algorytm „encoded polyline” Google z precyzją 5
(kolejność lat, lon) – gotowe dekodery istnieją w JS.
"""
from __future__ import annotations

import struct
from itertools import accumulate

SCALE = 100_000


def quantize(v: float) -> int:
    return int(round(v * SCALE))


def _pack_ints(q: list[int]) -> bytes:
    return struct.pack(f"<{len(q)}i", *q)


def encode_line(coords) -> bytes:
    """``coords``: sekwencja (lon, lat) w stopniach. Kolejne identyczne punkty po kwantyzacji są usuwane."""
    out: list[int] = []
    plon = plat = None
    for lon, lat in coords:
        qlon, qlat = quantize(lon), quantize(lat)
        if plon is None:
            out += (qlon, qlat)
        elif qlon != plon or qlat != plat:
            out += (qlon - plon, qlat - plat)
        else:
            continue
        plon, plat = qlon, qlat
    return _pack_ints(out)


def decode_line_int(blob: bytes, offset: int = 0, npts: int | None = None) -> tuple[list[int], list[int]]:
    """Zwraca (lon_q, lat_q) jako listy int (1e-5°)."""
    if npts is None:
        npts = (len(blob) - offset) // 8
    vals = struct.unpack_from(f"<{2 * npts}i", blob, offset)
    return list(accumulate(vals[0::2])), list(accumulate(vals[1::2]))


def decode_line(blob: bytes) -> list[tuple[float, float]]:
    lons, lats = decode_line_int(blob)
    return [(x / SCALE, y / SCALE) for x, y in zip(lons, lats)]


def encode_polygon(rings) -> bytes:
    """``rings``: lista pierścieni (lista (lon, lat)); pierwszy zewnętrzny. Zamykający punkt jest pomijany."""
    parts = [b""]
    n = 0
    for ring in rings:
        ring = list(ring)
        if len(ring) > 1 and ring[0] == ring[-1]:
            ring = ring[:-1]
        body = encode_line(ring)
        if len(body) < 24:  # < 3 punkty po kwantyzacji
            if n == 0:
                return b""
            continue
        parts.append(struct.pack("<I", len(body) // 8) + body)
        n += 1
    parts[0] = struct.pack("<I", n)
    return b"".join(parts) if n else b""


def decode_polygon_int(blob: bytes) -> list[tuple[list[int], list[int]]]:
    (nrings,) = struct.unpack_from("<I", blob, 0)
    off = 4
    rings = []
    for _ in range(nrings):
        (npts,) = struct.unpack_from("<I", blob, off)
        off += 4
        rings.append(decode_line_int(blob, off, npts))
        off += 8 * npts
    return rings


def decode_polygon(blob: bytes) -> list[list[tuple[float, float]]]:
    return [[(x / SCALE, y / SCALE) for x, y in zip(xs, ys)] for xs, ys in decode_polygon_int(blob)]


def encode_polyline(lonlat_q: tuple[list[int], list[int]]) -> str:
    """Google encoded polyline (precyzja 5) z punktów skwantowanych 1e-5° (lon_q, lat_q)."""
    out = []
    plat = plon = 0
    for lon, lat in zip(*lonlat_q):
        for v in (lat - plat, lon - plon):
            v = ~(v << 1) if v < 0 else (v << 1)
            while v >= 0x20:
                out.append(chr((0x20 | (v & 0x1F)) + 63))
                v >>= 5
            out.append(chr(v + 63))
        plat, plon = lat, lon
    return "".join(out)


def decode_polyline(s: str) -> list[tuple[float, float]]:
    """Odwrotność ``encode_polyline``; zwraca (lon, lat) w stopniach (do testów i narzędzi)."""
    coords, idx, lat, lon = [], 0, 0, 0
    while idx < len(s):
        vals = []
        for _ in range(2):
            shift = result = 0
            while True:
                b = ord(s[idx]) - 63
                idx += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            vals.append(~(result >> 1) if result & 1 else result >> 1)
        lat += vals[0]
        lon += vals[1]
        coords.append((lon / SCALE, lat / SCALE))
    return coords

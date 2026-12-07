"""Pobranie klasy BDOT10k ``OT_PTWP_A`` (woda powierzchniowa) dla całej Polski → ``work/OT_PTWP_A.parquet``.

Źródło: paczki powiatowe GeoPackage GUGiK, ``https://opendata.geoportal.gov.pl/bdot10k/schemat2021/GPKG/WW/WWPP_GPKG.zip``
(bezpłatne, bez rejestracji i bez licencji – art. 40c ust. 5 PGiK; obowiązek podania źródła „Źródło: BDOT10k, PRNG –
GUGiK”). Każda paczka to ZIP z osobnym plikiem ``*__OT_PTWP_A.gpkg``; z serwera czytamy tylko ten plik (żądania HTTP
Range na katalog ZIP i jeden wpis), więc zamiast ~20 GB paczek pobieramy ~1–3 MB na powiat. Kody powiatów: próba
``HEAD`` dla kodów TERYT WW01–WW40 i WW61–WW79 (Śląskie ma 19 miast na prawach powiatu; 404 = brak powiatu).
Zapisujemy tylko obiekty ``woda stojąca`` z nazwą (kolumny ``NAZWA``, ``IDENTYFIKATORPRNG``, ``GEOM`` – WKB
w EPSG:2180). Gotowe powiaty trzymamy w ``work/bdot_ptwp/`` (wznowienie po przerwie).
"""
from __future__ import annotations

import io
import json
import sqlite3
import ssl
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from .enrichers.http import USER_AGENT

BASE = "https://opendata.geoportal.gov.pl/bdot10k/schemat2021/GPKG"
PAUSE_S = 0.2
DEFAULT_FILE = "OT_PTWP_A.parquet"


def _ssl_context():
    """Certyfikat GUGiK pochodzi od Certum Trusted Root CA – bierzemy magazyn certifi (Python z uv nie widzi
    systemowego)."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


_CTX = _ssl_context()


def _req(url: str, method: str = "GET", rng: tuple[int, int] | None = None):
    h = {"User-Agent": USER_AGENT}
    if rng:
        h["Range"] = f"bytes={rng[0]}-{rng[1]}"
    for attempt in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h, method=method), timeout=60, context=_CTX) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return 404, {}, b""
            if attempt == 4:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == 4:
                raise
        time.sleep(5 * (attempt + 1))


class _RangeFile(io.RawIOBase):
    """Plik tylko do odczytu nad HTTP Range (dla ``zipfile``)."""

    def __init__(self, url: str, size: int):
        self.url, self.size, self.pos, self.fetched = url, size, 0, 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else (self.pos + off if whence == 1 else self.size + off)
        return self.pos

    def read(self, n=-1):
        if n is None or n < 0:
            n = self.size - self.pos
        n = min(n, self.size - self.pos)
        if n <= 0:
            return b""
        _, _, data = _req(self.url, rng=(self.pos, self.pos + n - 1))
        self.pos += len(data)
        self.fetched += len(data)
        return data

    def readinto(self, b):
        d = self.read(len(b))
        b[:len(d)] = d
        return len(d)


def gpkg_wkb(blob: bytes) -> bytes:
    """Nagłówek GeoPackage (GP, flagi, envelope) → czyste WKB."""
    flags = blob[3]
    env = (0, 32, 48, 48, 64)[(flags >> 1) & 7]
    return blob[8 + env:]


def county_codes(log=print) -> list[str]:
    codes = []
    for w in range(2, 33, 2):
        for p in list(range(1, 41)) + list(range(61, 80)):
            c = f"{w:02d}{p:02d}"
            st, _, _ = _req(f"{BASE}/{w:02d}/{c}_GPKG.zip", method="HEAD")
            if st == 200:
                codes.append(c)
            time.sleep(PAUSE_S / 4)
        log(f"bdot-water: województwo {w:02d}, powiatów razem {len(codes)}")
    return codes


def fetch_county(code: str) -> tuple[list[tuple], int]:
    url = f"{BASE}/{code[:2]}/{code}_GPKG.zip"
    st, h, _ = _req(url, method="HEAD")
    f = _RangeFile(url, int(h["Content-Length"]))
    z = zipfile.ZipFile(io.BufferedReader(f, buffer_size=1 << 16))
    name = next(n for n in z.namelist() if n.endswith("__OT_PTWP_A.gpkg"))
    data = z.read(name)
    con = sqlite3.connect(":memory:")
    con.deserialize(data)
    rows = con.execute("SELECT NAZWA, IDENTYFIKATORPRNG, geometria FROM OT_PTWP_A "
                       "WHERE RODZAJ = 'woda stojąca' AND NAZWA IS NOT NULL AND geometria IS NOT NULL").fetchall()
    con.close()
    return [(n, p, gpkg_wkb(g)) for n, p, g in rows], f.fetched


def run(work: Path, log=print) -> Path:
    import pyarrow as pa
    import pyarrow.parquet as pq
    d = work / "bdot_ptwp"
    d.mkdir(parents=True, exist_ok=True)
    codes_f = d / "codes.json"
    if codes_f.exists():
        codes = json.loads(codes_f.read_text())
    else:
        codes = county_codes(log)
        codes_f.write_text(json.dumps(codes))
    total = 0
    for i, c in enumerate(codes):
        out = d / f"{c}.json"
        if out.exists():
            continue
        rows, got = fetch_county(c)
        total += got
        out.write_text(json.dumps([(n, p, g.hex()) for n, p, g in rows], ensure_ascii=False))
        if (i + 1) % 20 == 0:
            log(f"bdot-water: {i + 1}/{len(codes)} powiatów, pobrano {total / 1e6:.0f} MB")
        time.sleep(PAUSE_S)
    names, prng, geom = [], [], []
    for c in codes:
        for n, p, g in json.loads((d / f"{c}.json").read_text()):
            names.append(n)
            prng.append(p)
            geom.append(bytes.fromhex(g))
    path = work / DEFAULT_FILE
    pq.write_table(pa.table({"NAZWA": names, "IDENTYFIKATORPRNG": prng, "GEOM": pa.array(geom, pa.binary())}), path)
    log(f"bdot-water: {len(names)} nazwanych wód stojących z {len(codes)} powiatów → {path} "
        f"(w tej sesji pobrano {total / 1e6:.0f} MB)")
    return path

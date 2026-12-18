"""Wysokość terenu z NMT GUGiK (usługa ``services.gugik.gov.pl/nmt``, GetHByPointList) z pamięcią podręczną.

Drugie źródło przy odwracaniu bezimiennych rowów narysowanych pod prąd (#26): rów odchodzący w bok od linii
cieku płynącego do morza dostaje go jako ujście tylko wtedy, gdy według NMT styk leży niżej niż ślepy koniec.
Punkty w EPSG:2180; pamięć podręczna ``WORK/nmt_heights2.json`` (``nmt_heights.json`` z pierwszej wersji ma
wysokości przesunięte w paczkach z punktem poza zasięgiem) (teren się nie zmienia – bez wygasania).
W trybie offline brakujące punkty zostają bez wysokości (``None``) – reguła wtedy niczego nie odwraca.
"""
from __future__ import annotations

import json
from pathlib import Path

URL = "https://services.gugik.gov.pl/nmt/"
BATCH = 300   # usługa przyjmuje ~500 punktów (dłuższy adres → 414)


def _key(x: float, y: float) -> str:
    return f"{y:.1f} {x:.1f}"   # kolejność usługi: northing easting


class Heights:
    def __init__(self, work: Path | str | None, offline: bool = False, client=None, log=print, area=None):
        """``area``: obszar pokrycia NMT (granica Polski) w EPSG:2180 – punkty poza nim bez wysokości."""
        self.area = area
        if area is not None:
            import shapely
            shapely.prepare(area)
        self.path = Path(work) / "nmt_heights2.json" if work else None
        self.offline = offline
        self.client = client
        self.log = log
        self.cache: dict[str, float | None] = {}
        self.fetched = 0
        if self.path and self.path.exists():
            self.cache = json.loads(self.path.read_text(encoding="utf-8"))

    def _query(self, part: list[str]) -> list[float] | None:
        status, _, body = self.client.get(URL, {"request": "GetHByPointList", "list": ",".join(part)},
                                          accept="text/plain", timeout=60)
        vals = body.decode("utf-8", "replace").strip().split(",") if status == 200 else []
        try:
            out = [float(v.split()[-1]) for v in vals]
        except (ValueError, IndexError):
            out = []
        if len(out) != len(part):
            self.log(f"NMT: odpowiedź HTTP {status}, {len(out)} wartości zamiast {len(part)} – pomijam paczkę")
            return None
        return out

    def _resolve(self, part: list[str]) -> None:
        """Punkt poza zasięgiem NMT usługa zwraca jako 0.0 na końcu listy, a wysokości pozostałych punktów
        przesuwa (etykiety zostają w kolejności zapytania) – paczkę z zerem dzielimy na pół aż do pojedynczego
        punktu; pojedyncze 0.0 = brak wysokości."""
        vals = self._query(part)
        if vals is None:
            return
        if 0.0 in vals:
            if len(part) == 1:
                self.cache[part[0]] = None
                return
            mid = len(part) // 2
            self._resolve(part[:mid])
            self._resolve(part[mid:])
            return
        self.cache.update(zip(part, vals))
        self.fetched += len(part)

    def _fetch(self, keys: list[str]) -> None:
        if self.client is None:
            from .enrichers.http import Client
            self.client = Client(pause_s=0.2, log=self.log)
        try:
            for i in range(0, len(keys), BATCH):
                self._resolve(keys[i:i + BATCH])
        finally:   # przy zerwaniu sieci pobrane już wysokości zostają w pamięci podręcznej
            if self.path:
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.cache), encoding="utf-8")
                tmp.replace(self.path)

    def __call__(self, pts) -> list[float | None]:
        pts = [(float(x), float(y)) for x, y in pts]
        if self.area is not None and pts:   # poza Polską NMT nie ma danych – bez pytania
            import numpy as np
            import shapely
            a = np.asarray(pts)
            inside = shapely.contains_xy(self.area, a[:, 0], a[:, 1])
        else:
            inside = [True] * len(pts)
        keys = [_key(x, y) if ok else None for (x, y), ok in zip(pts, inside)]
        missing = sorted({k for k in keys if k is not None and k not in self.cache})
        if missing and not self.offline:
            self.log(f"NMT: pobieram wysokość {len(missing)} punktów")
            try:
                self._fetch(missing)
            except Exception as e:  # noqa: BLE001 – bez sieci reguła po prostu nie odwraca
                self.log(f"NMT: błąd pobierania ({type(e).__name__}: {e}) – punkty bez wysokości")
        return [self.cache.get(k) if k is not None else None for k in keys]

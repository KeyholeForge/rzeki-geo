"""Wysokość terenu z NMT GUGiK (usługa ``services.gugik.gov.pl/nmt``, GetHByPointList) z pamięcią podręczną.

Drugie źródło przy odwracaniu bezimiennych rowów narysowanych pod prąd (#26): rów odchodzący w bok od linii
cieku płynącego do morza dostaje go jako ujście tylko wtedy, gdy według NMT styk leży niżej niż ślepy koniec.
Punkty w EPSG:2180; pamięć podręczna ``WORK/nmt_heights.json`` (teren się nie zmienia – bez wygasania).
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
    def __init__(self, work: Path | str | None, offline: bool = False, client=None, log=print):
        self.path = Path(work) / "nmt_heights.json" if work else None
        self.offline = offline
        self.client = client
        self.log = log
        self.cache: dict[str, float | None] = {}
        self.fetched = 0
        if self.path and self.path.exists():
            self.cache = json.loads(self.path.read_text(encoding="utf-8"))

    def _fetch(self, keys: list[str]) -> None:
        if self.client is None:
            from .enrichers.http import Client
            self.client = Client(pause_s=0.5, log=self.log)
        for i in range(0, len(keys), BATCH):
            part = keys[i:i + BATCH]
            status, _, body = self.client.get(URL, {"request": "GetHByPointList", "list": ",".join(part)},
                                              accept="text/plain", timeout=60)
            vals = body.decode("utf-8", "replace").strip().split(",") if status == 200 else []
            if len(vals) != len(part):
                self.log(f"NMT: odpowiedź HTTP {status}, {len(vals)} wartości zamiast {len(part)} – pomijam paczkę")
                continue
            for k, v in zip(part, vals):
                try:
                    h = float(v.split()[-1])
                except (ValueError, IndexError):
                    h = None
                self.cache[k] = h if h is not None and h > -100 else None   # poza zasięgiem NMT
            self.fetched += len(part)
        if self.path:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.cache), encoding="utf-8")
            tmp.replace(self.path)

    def __call__(self, pts) -> list[float | None]:
        keys = [_key(float(x), float(y)) for x, y in pts]
        missing = sorted({k for k in keys if k not in self.cache})
        if missing and not self.offline:
            self.log(f"NMT: pobieram wysokość {len(missing)} punktów")
            try:
                self._fetch(missing)
            except Exception as e:  # noqa: BLE001 – bez sieci reguła po prostu nie odwraca
                self.log(f"NMT: błąd pobierania ({type(e).__name__}: {e}) – punkty bez wysokości")
        return [self.cache.get(k) for k in keys]

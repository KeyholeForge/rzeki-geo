"""NMT GUGiK (#26): punkt poza zasięgiem przesuwa wysokości w paczce – podział paczki, pamięć podręczna."""
import urllib.parse

import shapely

from rzeki_geo import nmt


class FakeService:
    """Jak usługa GUGiK: etykiety w kolejności zapytania, wysokości punktów w zasięgu kolejno, 0.0 na końcu."""

    def __init__(self, outside):
        self.outside = outside
        self.calls = 0

    def get(self, url, params, **kw):
        self.calls += 1
        keys = params["list"].split(",")
        hs = [float(k.split()[1]) / 10 for k in keys if k not in self.outside]
        hs += [0.0] * (len(keys) - len(hs))
        return 200, {}, ",".join(f"{k} {h}" for k, h in zip(keys, hs)).encode()


def test_out_of_coverage_point_does_not_shift_heights(tmp_path):
    pts = [(1000.0 + i, 5000.0) for i in range(8)]
    bad = nmt._key(*pts[2])
    svc = FakeService({bad})
    h = nmt.Heights(tmp_path, client=svc, log=lambda *a: None)
    got = h(pts)
    assert got == [None if i == 2 else (1000.0 + i) / 10 for i in range(8)]
    calls = svc.calls
    assert nmt.Heights(tmp_path, offline=True, log=lambda *a: None)(pts) == got   # z pamięci podręcznej
    assert h(pts) == got and svc.calls == calls


def test_points_outside_area_not_queried(tmp_path):
    svc = FakeService(set())
    h = nmt.Heights(tmp_path, client=svc, log=lambda *a: None, area=shapely.box(0, 0, 2000, 10000))
    assert h([(1500.0, 10.0), (2500.0, 10.0)]) == [150.0, None]
    assert svc.calls == 1


def test_offline_without_cache_gives_none(tmp_path):
    assert nmt.Heights(tmp_path, offline=True, log=lambda *a: None)([(1.0, 2.0)]) == [None]


def test_space_encoding():
    assert urllib.parse.urlencode({"list": "1.0 2.0"}) == "list=1.0+2.0"   # usługa przyjmuje „+” (sprawdzone)

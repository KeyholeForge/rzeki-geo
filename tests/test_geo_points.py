"""Lista testowa § 7.3 na zbudowanej bazie (pomijane, gdy brak CSV albo bazy).

Baza: zmienna ``RZEKI_GEO_DB`` albo najnowszy (mtime) ``out/geo-*.db``. Wiersze schematu 2 (wody, punkty,
wyszukiwarka) są pomijane na bazie schematu 1.
"""
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CSV = ROOT / "tests" / "geo_points.csv"


def _db_path():
    if os.environ.get("RZEKI_GEO_DB"):
        return Path(os.environ["RZEKI_GEO_DB"])
    dbs = sorted((ROOT / "out").glob("geo-*.db"), key=lambda d: d.stat().st_mtime)
    return dbs[-1] if dbs else None


DB = _db_path()
pytestmark = pytest.mark.skipif(not CSV.exists() or DB is None or not DB.exists(),
                                reason="brak tests/geo_points.csv albo zbudowanej bazy")


def _rows():
    if not CSV.exists():
        return []
    from rzeki_geo import testpoints
    return testpoints.load(CSV)


@pytest.fixture(scope="module")
def db():
    from rzeki_geo.lookup import GeoDB
    return GeoDB(str(DB))


@pytest.mark.parametrize("row", _rows(), ids=lambda r: r["id"])
def test_point(db, row):
    from rzeki_geo import testpoints
    if db.schema_version < 2 and (row.get("expected_primary") or row.get("checks") or row["expected_mode"].startswith("search")):
        pytest.skip("wiersz schematu 2, baza schematu 1")
    res = testpoints.check(db, row)
    assert res.ok, "; ".join(res.problems) + f"\n{res.got}"

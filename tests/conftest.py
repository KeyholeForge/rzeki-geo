import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))


@pytest.fixture(scope="session")
def synthetic_state(tmp_path_factory):
    from rzeki_geo import pipeline
    import synthetic
    data_dir = tmp_path_factory.mktemp("data")
    return pipeline.run_data(synthetic.world(), data_dir, log=lambda *a: None)


@pytest.fixture(scope="session")
def synthetic_db(synthetic_state, tmp_path_factory):
    from rzeki_geo import build
    from rzeki_geo.lookup import GeoDB
    out = tmp_path_factory.mktemp("out")
    path = build.build(synthetic_state, out, "20260101", log=lambda *a: None)
    return GeoDB(str(path))

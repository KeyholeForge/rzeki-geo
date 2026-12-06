"""rzeki-geo publish: progi jakości, kolejność poleceń, atomowe przełączenie (bez sieci – polecenia przechwycone)."""
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from rzeki_geo import publish


@pytest.fixture
def geo_file(synthetic_db, tmp_path):
    dst = tmp_path / "geo-20260101.db"
    shutil.copy(synthetic_db.path, dst)
    return dst


def set_quality(path: Path, value: str) -> None:
    con = sqlite3.connect(path)
    con.execute("UPDATE meta SET value=? WHERE key='quality'", (value,))
    con.commit()
    con.close()


GOOD = ('{"named_river": {"to_sea_pct": 99}, "named_stream": {"to_sea_pct": 95}, '
        '"unnamed_stream": {"tributary_pct": 91}}')


def test_gate_blocks_below_thresholds(geo_file):
    set_quality(geo_file, '{"named_river": {"to_sea_pct": 50}}')
    problems = publish.gate(geo_file, None)
    assert any("named_river" in p for p in problems) and len(problems) == 3
    with pytest.raises(SystemExit):
        publish.run(geo_file, "srv", "/data/geo", dry_run=True, log=lambda *_: None)


def test_plan_order_and_switch(geo_file):
    set_quality(geo_file, GOOD)
    calls = []
    publish.run(geo_file, "srv", "/data/geo", runner=lambda cmd, check: calls.append(cmd), log=lambda *_: None)
    assert [c[0] for c in calls] == ["ssh", "rsync", "ssh", "ssh"]
    assert calls[1][-1] == "srv:/data/geo/geo-20260101.db"
    assert publish.sha256(geo_file) in calls[2][-1] and "quick_check" in calls[2][-1]
    assert "mv -Tf geo-current.db.new geo-current.db" in calls[3][-1]


def test_switch_only_and_bad_name(tmp_path):
    calls = []
    publish.run(Path("geo-20251101.db"), "srv", "/d", switch_only=True,
                runner=lambda cmd, check: calls.append(cmd), log=lambda *_: None)
    assert len(calls) == 1 and "ln -sfn geo-20251101.db" in calls[0][-1]
    with pytest.raises(SystemExit):
        publish.plan(Path("baza.db"), "srv", "/d", switch_only=True)


@pytest.mark.skipif(shutil.which("mv") is None or sys.platform == "darwin", reason="mv -T tylko w GNU coreutils")
def test_switch_command_is_atomic_locally(tmp_path):
    for n in ("geo-20260101.db", "geo-20260201.db"):
        (tmp_path / n).write_text(n)
    for n in ("geo-20260101.db", "geo-20260201.db"):
        subprocess.run(publish.switch_command(str(tmp_path), n), shell=True, check=True, capture_output=True)
    assert os.readlink(tmp_path / "geo-current.db") == "geo-20260201.db"


def test_remote_verify_script(geo_file):
    """Skrypt weryfikacji uruchomiony lokalnie (na serwerze idzie przez ssh i python3)."""
    ok = subprocess.run([sys.executable, "-c", publish._VERIFY, str(geo_file), publish.sha256(geo_file), "20260101"],
                        capture_output=True, text=True)
    assert ok.returncode == 0 and ok.stdout.startswith("ok")
    bad = subprocess.run([sys.executable, "-c", publish._VERIFY, str(geo_file), "0" * 64, "20260101"],
                         capture_output=True, text=True)
    assert bad.returncode != 0

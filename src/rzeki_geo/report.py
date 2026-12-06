"""Raport jakości bazy (§ 3.1 krok 6, § 7.3): miary łańcuchów, rozmiar, czasy zapytań, lista testowa."""
from __future__ import annotations

import json
import random
import statistics
import time
from pathlib import Path

from . import encoding as enc
from . import testpoints
from .lookup import GeoDB
from .quality import format_quality


def sample_points(db: GeoDB, n: int, seed: int = 7) -> list[tuple[float, float, float]]:
    """Połowa punktów przy losowych fragmentach (0–300 m od linii), połowa losowo w granicach Polski."""
    rnd = random.Random(seed)
    con = db._conn()
    (max_id,) = con.execute("SELECT max(id) FROM frag").fetchone()
    pts = []
    while len(pts) < n // 2:
        r = con.execute("SELECT geom FROM frag WHERE id=?", (rnd.randint(1, max_id),)).fetchone()
        if not r:
            continue
        lon, lat = rnd.choice(enc.decode_line(r[0]))
        lat += rnd.uniform(-0.0027, 0.0027)
        lon += rnd.uniform(-0.0040, 0.0040)
        if db.inside_poland(lat, lon):
            pts.append((lat, lon, rnd.choice([5, 10, 20, 50, 150])))
    while len(pts) < n:
        lat, lon = rnd.uniform(49.0, 54.9), rnd.uniform(14.1, 24.2)
        if db.inside_poland(lat, lon):
            pts.append((lat, lon, rnd.choice([5, 10, 20, 50])))
    rnd.shuffle(pts)
    return pts


def timing(db: GeoDB, n: int) -> dict:
    pts = sample_points(db, n)
    times, sizes, modes = [], [], {}
    for lat, lon, acc in pts:
        t = time.perf_counter()
        res = db.nearby(lat, lon, acc)
        times.append((time.perf_counter() - t) * 1000)
        sizes.append(len(json.dumps(res, ensure_ascii=False)))
        modes[res["mode"]] = modes.get(res["mode"], 0) + 1
    q = statistics.quantiles(times, n=100)
    sz = statistics.quantiles(sizes, n=100)
    return {"n": n, "p50_ms": round(q[49], 1), "p95_ms": round(q[94], 1), "max_ms": round(max(times), 1),
            "json_p50_kB": round(sz[49] / 1000, 1), "json_p95_kB": round(sz[94] / 1000, 1), "modes": modes}


def report(db_path: Path, n: int = 500, points: Path | None = None, out=print) -> dict:
    db = GeoDB(str(db_path))
    m = db.meta
    out(f"Baza {db_path} – {db_path.stat().st_size / 1e6:.1f} MB, wersja {m.get('version')}, "
        f"OSM {m.get('osm_timestamp')}, rzeki-geo {m.get('rzeki_geo_commit')}")
    con = db._conn()
    counts = {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
              for t in ("course", "frag", "water_poly", "summary", "course_station")}
    counts["course_named"] = con.execute("SELECT count(*) FROM course WHERE name IS NOT NULL").fetchone()[0]
    counts["course_qid"] = con.execute("SELECT count(*) FROM course WHERE qid IS NOT NULL").fetchone()[0]
    if con.execute("SELECT 1 FROM sqlite_master WHERE name='image'").fetchone():
        counts["image"] = con.execute("SELECT count(*) FROM image").fetchone()[0]
    for src in ("bdot", "osm+bdot", "wikidata"):
        counts[f"name_{src}"] = con.execute("SELECT count(*) FROM course WHERE name_source=?", (src,)).fetchone()[0]
    counts["course_station_courses"] = con.execute("SELECT count(DISTINCT course_id) FROM course_station").fetchone()[0]
    out("  " + ", ".join(f"{k}={v}" for k, v in counts.items()))
    etl = json.loads(m.get("etl_stats") or "{}")
    rev = etl.get("reversed_list") or []
    if rev:
        out(f"Odcinki pod prąd (ujście z reguły „początek przy cieku do morza”; do poprawy kierunku w OSM): {len(rev)}")
        for r in sorted(rev, key=lambda r: r["name"]):
            out(f"  {r['name']} → {r['target_name'] or '(bez nazwy)'}: https://www.openstreetmap.org/way/{r['way_id']}"
                f"  ({r['lat']}, {r['lon']})")
    enr = etl.get("enrichers") or {}
    for k, v in enr.items():
        out(f"  {k}: {json.dumps(v, ensure_ascii=False)}")
    quality = json.loads(m.get("quality") or "{}")
    out("Łańcuchy ujść (długość odcinków w Polsce):")
    for line in format_quality(quality):
        out(line)
    t = timing(db, n) if n else {}
    if t:
        out(f"Zapytania /v1/nearby ({t['n']} losowych, z mapką): p50 {t['p50_ms']} ms, p95 {t['p95_ms']} ms, "
            f"max {t['max_ms']} ms; JSON p50 {t['json_p50_kB']} kB, p95 {t['json_p95_kB']} kB; tryby {t['modes']}")
    res = None
    if points and points.exists():
        res = testpoints.run(db, points)
        ok = sum(r.ok for r in res)
        out(f"Lista testowa {points.name}: {ok}/{len(res)} OK")
        for r in res:
            if not r.ok:
                out(f"  ✗ {r.id}: {'; '.join(r.problems)}\n      {r.got}")
    return {"counts": counts, "quality": quality, "timing": t,
            "points": None if res is None else {"ok": sum(r.ok for r in res), "total": len(res)}}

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
from .quality import SIZE_HARD_LIMIT_MB, SIZE_LIMIT_MB, format_quality, format_quality2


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
            where = (f"https://www.openstreetmap.org/way/{r['way_id']}" if r["way_id"] > 0
                     else "rów z BDOT10k (kierunek z sieci)")
            out(f"  {r['name']} → {r['target_name'] or '(bez nazwy)'}: {where}  ({r['lat']}, {r['lon']})")
    if etl.get("reversed_unnamed"):
        out(f"Bezimienne cieki pod prąd (wspólny węzeł początkowy z ciekiem do morza): {etl['reversed_unnamed']}, "
            f"wchłonięte przez bezimienny cel: {etl.get('reversed_merged', 0)}")
    if (nmt := etl.get("reversed_nmt")) and nmt.get("candidates"):
        out(f"Styk T z potwierdzeniem NMT (#26): odwrócone {nmt['confirmed']} z {nmt['candidates']} kandydatów; "
            f"NMT przeciw {nmt['rejected']}, płasko {nmt['flat']}, bez wysokości {nmt['no_data']}")
    for k, title in (("side_arms", "Boczne koryta wchłonięte przez ciek o tej samej nazwie"),
                     ("side_arms_skipped", "Boczne koryta z własnym początkiem (zostają osobno)")):
        rows = etl.get(k) or []
        if rows:
            out(f"{title}: {len(rows)}, {sum(r['km'] for r in rows):.1f} km")
            for r in sorted(rows, key=lambda r: -r["km"]):
                out(f"  {r['name']} → {r['target_name']}: {r['km']} km, way {r['way_id']}  ({r['lat']}, {r['lon']})")
    bd = etl.get("bdot_ditches")
    if bd:
        out(f"Rowy z BDOT10k (OT_SWRM_L): {json.dumps(bd, ensure_ascii=False)}")
    enr = etl.get("enrichers") or {}
    for k, v in enr.items():
        out(f"  {k}: {json.dumps(v, ensure_ascii=False)}")
    quality = json.loads(m.get("quality") or "{}")
    out("Łańcuchy ujść (długość odcinków w Polsce):")
    for line in format_quality(quality):
        out(line)
    q2 = format_quality2(quality)
    if q2:
        out("Wody stojące i punkty (schemat 2):")
        for line in q2:
            out(line)
    size_mb = db_path.stat().st_size / 1e6
    out(f"  {'rozmiar bazy':42s} {size_mb:6.1f} MB" + (
        "  OK" if size_mb <= SIZE_LIMIT_MB else
        f"  powyżej celu {SIZE_LIMIT_MB:.0f} MB, w limicie twardym {SIZE_HARD_LIMIT_MB:.0f} MB" if size_mb <= SIZE_HARD_LIMIT_MB
        else f"  POWYŻEJ LIMITU TWARDEGO {SIZE_HARD_LIMIT_MB:.0f} MB"))
    if db._has_water or db._has_point:
        report_schema2(db, quality, json.loads(m.get("review") or "{}"), out)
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


def _osm(t, i) -> str:
    kind = {"n": "node", "w": "way", "r": "relation"}.get(t or "", "way")
    return f"https://www.openstreetmap.org/{kind}/{i}"


def report_schema2(db: GeoDB, quality: dict, review: dict, out=print, seed: int = 7) -> None:
    """Listy do ręcznego przeglądu (projekt jezior § 7.2, projekt źródeł § 7.2)."""
    rnd = random.Random(seed)
    con = db._conn()
    w = quality.get("waters") or {}
    if db._has_water:
        out(f"Wody: {json.dumps({k: v for k, v in w.items() if k not in ('wikidata', 'marine')}, ensure_ascii=False)}")
        out(f"  Wikidata: {json.dumps(w.get('wikidata', {}), ensure_ascii=False)}")
        qn = review.get("water_qid_name") or []
        sample = rnd.sample(qn, min(50, len(qn)))
        out(f"QID wód bez tagu OSM (nazwa + P625) – {len(qn)}; losowe {len(sample)} do przeglądu "
            "(nazwa OSM | QID | etykieta | ha OSM | ha Wikidata):")
        for r in sorted(sample, key=lambda r: r[0] or ""):
            out(f"  {r[0]} | {r[1]} | {r[2]} | {r[3]} | {r[4]}")
        for key, label in (("bdot_names_dropped", "Nazwy z BDOT10k odrzucone – nazwa większej wody obok "
                                                  "(nazwa | ha | większa woda | ha | OSM)"),
                           ("area_conflicts", "Powierzchnia Wikidata niezgodna z geometrią (wzięta z OSM)"),
                           ("dam_year_conflicts", "Zapory: rok – konflikt źródeł (pole puste)"),
                           ("dam_height_conflicts", "Zapory: wysokość – konflikt źródeł > 10 % (pole puste)"),
                           ("dam_qid_same", "Zapory: QID zapory = QID zbiornika (QID pominięty)"),
                           ("dam_wd_far", "Zapory: relacja Wikidata, obiekt OSM > 500 m od zbiornika (brak zapory)"),
                           ("dam_p201", "Zapory: Wikidata P201 zbiornika a odpływ z topologii (kontrola)")):
            rows = review.get(key) or []
            out(f"{label}: {len(rows)}")
            for r in rows[:40]:
                out(f"  {r}")
        mq = w.get("marine") or {}
        if mq:
            rel = json.loads(db.meta.get("marine_relations") or "[]")
            out(f"Morze: {json.dumps({k: v for k, v in mq.items() if k != 'list'}, ensure_ascii=False)}")
            out(f"  relacje z API OSM (data/marine_relations.csv): " + (", ".join(
                f"r{r.get('id')} v{r.get('version')} {r.get('name') or ''}".strip() for r in rel) or "brak"))
            out("Akweny morskie (nazwa [rodzaj] ha w PL → rodzic; część; OSM):")
            for a in mq.get("list") or []:
                out(f"  {a['name']} [{a['kind']}] {a.get('area_pl_ha')} ha → {a.get('parent') or '–'}"
                    f"{'; ' + a['part_label'] if a.get('part_label') else ''}; {a.get('osm') or '–'}"
                    f"{' (API)' if a.get('api') else ''}")
            for key, label in (("lake_bays_rejected", "Zatoki odrzucone jako niemorskie (nazwa | OSM | ha | % w morzu)"),
                               ("harbour_removed", "Bezimienne/portowe wody w morzu usunięte (część akwenu)"),
                               ("river_like", "Wody o nazwie cieku w morzu (zostają rzeką, wycięte z akwenu)"),
                               ("sea_parts_dropped", "Kawałki morza < 50 km² odrzucone (km² | punkt)"),
                               ("marine_overlap_conflicts", "Konflikty QID akwenów morskich"),
                               ("marine_stations", "Stacje IMGW sea/lagoon → akwen (id | nazwa | rzeka IMGW | akwen | m)")):
                rows = review.get(key) or []
                out(f"{label}: {len(rows)}")
                for r in rows[:60]:
                    out(f"  {r}")
        if db._has_water_extra.get("water_dam"):
            dams = con.execute(
                "SELECT w.name, w.kind, COALESCE(w.area_osm_ha, w.area_ha), d.name, d.osm_type, d.osm_id, d.link, d.year, d.year_src, "
                "d.height_m, d.height_src, c.name FROM water_dam d JOIN water w ON w.id = d.water_id "
                "LEFT JOIN course c ON c.id = d.river_course_id ORDER BY COALESCE(w.area_osm_ha, w.area_ha) DESC").fetchall()
            big = [r for r in dams if (r[2] or 0) >= 100]
            small = [r for r in dams if (r[2] or 0) < 100]
            pick = big + rnd.sample(small, min(30, len(small)))
            out(f"Zapory do przeglądu: wszystkie przy zbiornikach ≥ 100 ha ({len(big)}) i 30 losowych mniejszych "
                f"(z {len(small)}):")
            for r in pick:
                out(f"  {r[0] or '(bez nazwy)'} [{r[1]}, {r[2]:.0f} ha] → {r[3] or '(zapora bez nazwy)'} "
                    f"{_osm(r[4], r[5]) if r[5] else ''} link={r[6]} rok={r[7]} ({r[8]}) wys.={r[9]} ({r[10]}) "
                    f"rzeka={r[11]}")
    if db._has_point:
        pt = quality.get("points") or {}
        out(f"Punkty: {json.dumps(pt, ensure_ascii=False)}")
        rows = con.execute("SELECT p.name, p.osm_type, p.osm_id, p.link_m, p.flags, c.name, p.course_id FROM point p "
                           "LEFT JOIN course c ON c.id = p.course_id WHERE p.kind='spring' AND p.role='source'").fetchall()
        sample = rnd.sample(rows, min(50, len(rows)))
        out(f"Źródła R1/R2 – losowe {len(sample)} z {len(rows)} do przeglądu (nazwa | OSM | odległość | klasa | ciek):")
        for r in sample:
            cname = r[5]
            if not cname and r[6] is not None:
                ch, _ = db.chain(r[6])
                t = next((x for x in ch if x["name"]), None)
                cname = f"bezimienny, dopływ {t['name']}" if t else "bezimienny"
            out(f"  {r[0] or '(bez nazwy)'} | {_osm(r[1], r[2])} | {r[3]} m | R{r[4]} | {cname}")
        for key, label in (("qid_name", "Punkty: QID bez tagu OSM (wszystkie do przeglądu)"),
                           ("qid_rejected", "Punkty: tag wikidata spoza klasy źródło/wodospad (QID pominięty)"),
                           ("spring_rejected", "Źródła R1/R2 odrzucone (odsiew techniczny)"),
                           ("waterfall_rejected", "Wodospady odrzucone (nazwa techniczna)")):
            rows = review.get(key) or []
            out(f"{label}: {len(rows)}")
            for r in rows:
                r = list(r)
                if len(r) > 1 and isinstance(r[1], str) and r[1][:1] in "nwr" and r[1][1:].isdigit():
                    r[1] = _osm(r[1][0], r[1][1:])
                out(f"  {' | '.join(str(x) for x in r)}")

"""Polecenie ``rzeki-geo``: extract, bdot-water, bdot-ditches, ksng-parse, ksng-report, build, report, query, publish."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

DEFAULT_WORK = Path("work")
DEFAULT_OUT = Path("out")
DEFAULT_DATA = Path("data")


def _log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def cmd_extract(a):
    from . import extract
    extract.run(Path(a.pbf), Path(a.work), _log, data_dir=Path(a.data))


def builtin_enrichers(a) -> tuple[list[str], dict]:
    """Wbudowane rozszerzenia (kolejność: bdot, wikidata, wikipedia, imgw) i ich opcje."""
    from .enrichers import BUILTIN
    opts = {"work": Path(a.work), "offline": a.offline, "refresh": a.refresh,
            "bdot": Path(a.bdot) if a.bdot else None, "stations": Path(a.stations) if a.stations else None,
            "image_overrides": Path(a.image_overrides) if a.image_overrides else Path(a.data) / "image_overrides.csv",
            "no_images": a.no_images, "no_waters": a.no_waters, "no_points": a.no_points,
            "no_marine": a.no_marine,
            "oxbow_as_river": a.oxbow_as_river, "no_bdot_water": a.no_bdot_water,
            "bdot_water": Path(a.bdot_water) if a.bdot_water else None,
            "no_bdot_ditches": a.no_bdot_ditches, "no_nmt": a.no_nmt, "bdot_ditches": Path(a.bdot_ditches) if a.bdot_ditches else None}
    mods = []
    for name in BUILTIN:
        if getattr(a, f"no_{name}"):
            opts[f"no_{name}"] = True
            continue
        if name == "wikipedia" and a.no_wikidata:
            continue  # tytuły artykułów pochodzą z Wikidata
        mods.append(f"rzeki_geo.enrichers.{name}")
    return mods, opts


def cmd_bdot_water(a):
    from . import bdotwater
    bdotwater.run(Path(a.work), _log)


def cmd_ksng_parse(a):
    from . import ksng
    ksng.parse([Path(p) for p in a.pdf], Path(a.data), _log)


def cmd_ksng_report(a):
    from . import ksng
    ksng.report(Path(a.db), Path(a.data), Path(a.out), _log)


def cmd_bdot_ditches(a):
    from . import bdotditch
    bdotditch.fetch(Path(a.work), _log)


def cmd_build(a):
    from . import build, pipeline
    t0 = time.monotonic()
    mods, opts = builtin_enrichers(a)
    st = pipeline.run(Path(a.work), Path(a.data), mods + (a.enricher or []), _log, opts)
    path = build.build(st, Path(a.out), a.version, _log)
    _log(f"gotowe w {time.monotonic() - t0:.0f} s: {path}")
    print(path)


def cmd_report(a):
    from .report import report
    report(Path(a.db), n=a.n, points=Path(a.points) if a.points else None)


def cmd_query(a):
    from .lookup import GeoDB
    db = GeoDB(a.db)
    if a.key:
        res = db.course(a.key)
    else:
        res = db.nearby(a.lat, a.lon, a.accuracy, with_map=a.map)
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_publish(a):
    from . import publish
    publish.run(Path(a.db), a.host, a.remote_dir, points=Path(a.points) if a.points else None, force=a.force,
                dry_run=a.dry_run, ssh_port=a.port, switch_only=a.switch_only, log=_log)


def main(argv=None):
    p = argparse.ArgumentParser(prog="rzeki-geo", description="ETL bazy cieków „Co tu płynie”")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("extract", help="wyciąg z PBF OSM do katalogu roboczego")
    s.add_argument("pbf", help="plik *.osm.pbf (np. poland-latest.osm.pbf z Geofabrik)")
    s.add_argument("--work", default=str(DEFAULT_WORK))
    s.add_argument("--data", default=str(DEFAULT_DATA), help="katalog z marine_relations.csv (relacje z API OSM)")
    s.set_defaults(fn=cmd_extract)

    s = sub.add_parser("bdot-water", help="pobierz BDOT10k OT_PTWP_A (nazwy wód stojących) → WORK/OT_PTWP_A.parquet")
    s.add_argument("--work", default=str(DEFAULT_WORK))
    s.set_defaults(fn=cmd_bdot_water)

    s = sub.add_parser("ksng-parse", help="wykazy hydronimów KSNG (PDF) → DATA/ksng/wody_plynace.csv, wody_stojace.csv")
    s.add_argument("pdf", nargs="+", help="wykaz-wod-plynacych.pdf i/lub wykaz-wod-stojacych.pdf")
    s.add_argument("--data", default=str(DEFAULT_DATA))
    s.set_defaults(fn=cmd_ksng_parse)

    s = sub.add_parser("ksng-report", help="kontrola z wykazami KSNG: łańcuch kontra recypient, nazwy wód stojących")
    s.add_argument("db", help="geo-RRRRMMDD.db")
    s.add_argument("--data", default=str(DEFAULT_DATA))
    s.add_argument("--out", default=str(DEFAULT_OUT / "ksng"))
    s.set_defaults(fn=cmd_ksng_report)
    s = sub.add_parser("bdot-ditches", help="pobierz BDOT10k OT_SWRM_L (rowy melioracyjne) → WORK/OT_SWRM_L.parquet")
    s.add_argument("--work", default=str(DEFAULT_WORK))
    s.set_defaults(fn=cmd_bdot_ditches)

    s = sub.add_parser("build", help="cieki, topologia, baza geo-RRRRMMDD.db")
    s.add_argument("--work", default=str(DEFAULT_WORK))
    s.add_argument("--data", default=str(DEFAULT_DATA), help="katalog z course_overrides.csv itd.")
    s.add_argument("--out", default=str(DEFAULT_OUT))
    s.add_argument("--version", help="RRRRMMDD (domyślnie dziś)")
    s.add_argument("--enricher", action="append", metavar="MODUŁ",
                   help="moduł z pre_topology/pre_chain/post_chain(ctx) (rzeki_geo.enrich); można powtarzać")
    g = s.add_argument_group("wbudowane rozszerzenia (domyślnie włączone, gdy są dane wejściowe)")
    g.add_argument("--no-bdot", action="store_true", help="bez nazw z BDOT10k/PRNG (krok 7)")
    g.add_argument("--no-wikidata", action="store_true", help="bez Wikidata: QID, P403 (kroki 3c, 4)")
    g.add_argument("--no-ksngfix", action="store_true",
                   help="bez automatycznych poprawek literówek wg KSNG (potwierdzonych BDOT10k albo Wikidata)")
    g.add_argument("--no-wikipedia", action="store_true", help="bez wstępów Wikipedii i zdjęć (krok 4)")
    g.add_argument("--no-imgw", action="store_true", help="bez powiązania ze stacjami IMGW (krok 5)")
    g.add_argument("--no-images", action="store_true", help="bez zdjęć z Commons")
    g.add_argument("--no-waters", action="store_true", help="bez wód stojących i zapór (schemat 2: tabele puste)")
    g.add_argument("--no-points", action="store_true", help="bez źródeł i wodospadów (schemat 2: tabela pusta)")
    g.add_argument("--no-marine", action="store_true",
                   help="bez części morskiej (akwen „Morze”, zatoki, ujścia, stacje morskie; etap 1b)")
    g.add_argument("--oxbow-as-river", action="store_true",
                   help="starorzecza (water=oxbow) jako poligony rzeczne, jak w schemacie 1 (awaryjnie, D7)")
    g.add_argument("--no-bdot-water", action="store_true", help="bez nazw wód stojących z BDOT10k OT_PTWP_A")
    g.add_argument("--bdot-water", metavar="PLIK", help="GeoParquet OT_PTWP_A (domyślnie WORK/OT_PTWP_A.parquet, "
                   "polecenie bdot-water)")
    g.add_argument("--no-bdot-ditches", action="store_true",
                   help="bez rowów z BDOT10k OT_SWRM_L jako geometrii (#7)")
    g.add_argument("--bdot-ditches", metavar="PLIK", help="GeoParquet OT_SWRM_L (domyślnie WORK/OT_SWRM_L.parquet, "
                   "polecenie bdot-ditches)")
    g.add_argument("--bdot", metavar="PLIK", help="GeoParquet OT_SWRS_L (domyślnie WORK/OT_SWRS_L.parquet)")
    g.add_argument("--stations", metavar="PLIK", help="CSV stacji IMGW (domyślnie WORK/imgw_stations.csv)")
    g.add_argument("--image-overrides", metavar="PLIK", help="ręczne podpisy zdjęć: file,author "
                   "(domyślnie DATA/image_overrides.csv, jeśli istnieje)")
    g.add_argument("--offline", action="store_true", help="Wikidata/Wikipedia/NMT tylko z pamięci podręcznej w WORK")
    g.add_argument("--no-nmt", action="store_true", help="bez wysokości z NMT GUGiK: rowy pod prąd ze stykiem T zostają bez ujścia (#26)")
    g.add_argument("--refresh", action="store_true", help="pobierz Wikidata od nowa mimo ważnej pamięci podręcznej")
    s.set_defaults(fn=cmd_build)

    s = sub.add_parser("report", help="raport jakości, rozmiar, czasy zapytań, lista testowa")
    s.add_argument("db")
    s.add_argument("-n", type=int, default=500, help="liczba losowych zapytań do pomiaru czasu")
    s.add_argument("--points", default="tests/geo_points.csv")
    s.set_defaults(fn=cmd_report)

    s = sub.add_parser("query", help="zapytanie jak /v1/nearby (do debugowania)")
    s.add_argument("db")
    s.add_argument("lat", type=float, nargs="?")
    s.add_argument("lon", type=float, nargs="?")
    s.add_argument("--accuracy", type=float)
    s.add_argument("--key", help="zamiast punktu: karta cieku po kluczu (Q…, r…, w…)")
    s.add_argument("--map", action="store_true", help="dołącz linie mapki")
    s.set_defaults(fn=cmd_query)

    s = sub.add_parser("publish", help="progi jakości, wysyłka bazy na serwer i atomowe przełączenie geo-current.db")
    s.add_argument("db", help="out/geo-RRRRMMDD.db (z --switch-only wystarczy nazwa wersji na serwerze)")
    s.add_argument("--host", required=True, help="alias lub user@host ssh")
    s.add_argument("--port", type=int, help="port ssh")
    s.add_argument("--remote-dir", default="/var/lib/rzeki/geo", help="katalog baz na serwerze (RZEKI_DATA/geo)")
    s.add_argument("--points", default="tests/geo_points.csv", help="lista testowa (100 %% wymagane)")
    s.add_argument("--force", action="store_true", help="publikuj mimo niespełnionych progów jakości")
    s.add_argument("--dry-run", action="store_true", help="tylko wypisz polecenia")
    s.add_argument("--switch-only", action="store_true",
                   help="tylko przełącz geo-current.db na wersję już obecną na serwerze (cofnięcie)")
    s.set_defaults(fn=cmd_publish)

    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()

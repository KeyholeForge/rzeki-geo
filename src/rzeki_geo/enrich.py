"""Punkt rozszerzeń ETL: Wikidata/P403, Wikipedia, powiązanie z IMGW, BDOT10k (kroki 3c, 4, 5, 7).

Rozszerzenie to moduł Pythona z jedną, dwiema albo trzema funkcjami::

    def pre_topology(ctx: EnrichContext) -> None:  # po wczytaniu sieci odcinków, przed topologią i ciekami
        ...                                        # nazwy odcinków z innych źródeł (BDOT10k)

    def pre_chain(ctx: EnrichContext) -> None:   # przed ustaleniem łańcuchów ujść
        ...                                      # QID, nazwy, wskazówki ujść (P403)

    def post_chain(ctx: EnrichContext) -> None:  # po ustaleniu łańcuchów (tylko odczyt ujść)
        ...                                      # wstępy Wikipedii, stacje IMGW

Uruchomienie: ``rzeki-geo build --enricher pakiet.modul [--enricher inny.modul]`` (kolejność jak w argumentach).
Wbudowane rozszerzenia (``rzeki_geo.enrichers``: bdot, wikidata, wikipedia, imgw) ``build`` włącza sam, gdy są
ich dane wejściowe; opcje (ścieżki, tryb offline) są w ``ctx.options``, a wyniki dzielone między rozszerzeniami
w ``ctx.shared``.

Kolejność w ``pipeline.run``::

    sieć odcinków → pre_topology(...) → następniki i łaty → cieki (OSM) → ujścia z OSM i łat (a)/(b)/brzeg → pre_chain(...) → wskazówki (P403, poprawki ręczne)
    → reguła Żuław → rozcięcie cykli → klucze → post_chain(...) → zapis bazy

W ``pre_chain`` ``course.mouth_id``/``mouth_source`` są już wyliczone z OSM (do porównania z P403), ale
rozszerzenie nie zmienia ich bezpośrednio – dodaje ``add_mouth_hint`` (ręczne poprawki z
``data/course_overrides.csv`` i tak wygrywają). Po ``pre_chain`` klucz cieku (``course.key``) przyjmuje QID.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass, field

import numpy as np

from .courses import Course, CourseLocator, MouthHint, chain
from .network import Network


@dataclass
class SummaryRow:
    text: str
    plwiki_title: str
    revision: int | None = None


@dataclass
class StationRow:
    station_id: str
    distance_m: float | None
    on_course: int  # 1 = stacja na tym cieku, 0 = pierwsza w dół łańcucha


@dataclass
class EnrichContext:
    net: Network
    courses: list[Course] = field(default_factory=list)   # indeks listy = course.id
    course_of: np.ndarray | None = None                    # odcinek → id cieku
    locator: CourseLocator | None = None
    log: callable = print
    options: dict = field(default_factory=dict)            # work, data, offline, bdot, stations…
    shared: dict = field(default_factory=dict)             # wymiana danych między rozszerzeniami
    relations: list[dict] = field(default_factory=list)    # relacje type=waterway (faza pre_topology)
    summaries: dict[int, SummaryRow] = field(default_factory=dict)
    images: dict[int, dict] = field(default_factory=dict)  # zdjęcie z podpisem (kolumny tabeli image)
    stations: dict[int, list[StationRow]] = field(default_factory=dict)
    sources: dict[str, dict] = field(default_factory=dict)  # źródło → opis (meta.sources)
    stats: dict[str, dict] = field(default_factory=dict)    # rozszerzenie → liczby (meta.etl_stats)
    phase: str = "pre"

    # --- odczyt ----------------------------------------------------------------------------------
    def iter_courses(self, named_only: bool = False):
        for c in self.courses:
            if c.foreign or (named_only and not c.name):
                continue
            yield c

    def course_lines_lonlat(self, cid: int) -> list[np.ndarray]:
        """Linie cieku jako tablice (k, 2) [lon, lat] (pełna geometria OSM, bez uproszczenia)."""
        return [self.net.lonlat[w] for w in self.courses[cid].ways]

    def course_lines_xy(self, cid: int) -> list[np.ndarray]:
        """Linie cieku w metrach EPSG:2180 (do buforów i odległości)."""
        return [self.net.xy[w] for w in self.courses[cid].ways]

    def find_course(self, name: str, lat: float, lon: float, max_m: float = 5000) -> int | None:
        return self.locator.find(name, lat, lon, max_m)

    def chain(self, cid: int) -> tuple[list[int], int | None]:
        """Łańcuch ujść (lista id cieków, kod morza albo None). Ostateczny dopiero w ``post_chain``."""
        return chain(self.courses, cid)

    # --- zapis (pre_topology) -----------------------------------------------------------------------
    def set_way_name(self, w: int, name: str | None, source: str, mphp: str | None = None) -> None:
        """Nazwa (i ID MPHP) odcinka ``w`` z innego źródła; ``name=None`` – tylko ID MPHP."""
        if self.phase != "net":
            raise RuntimeError("nazwy odcinków można zmieniać tylko w pre_topology")
        if name:
            self.net.set_name(w, name, source)
        if mphp:
            self.net.mphp[w] = mphp

    def add_source(self, key: str, **info) -> None:
        """Wpis do ``meta.sources`` (np. ``bdot``: nazwa, licencja, wymagany podpis)."""
        self.sources[key] = info

    # --- zapis (pre_chain) -------------------------------------------------------------------------
    def add_foreign_course(self, name: str, qid: str | None = None, kind: str = "river") -> int:
        """Ciek spoza danych OSM (bez geometrii), np. zagraniczne ujście z P403. Zwraca id."""
        self._pre()
        if qid:
            for c in self.courses:
                if c.foreign and c.qid == qid:
                    return c.id
        c = Course(id=len(self.courses), ways=[], name=name, kind=kind, name_source="wikidata", qid=qid,
                   foreign=True, key=None)
        self.courses.append(c)
        return c.id

    def set_qid(self, cid: int, qid: str | None) -> None:
        self._pre()
        self.courses[cid].qid = qid

    def set_name(self, cid: int, name: str, source: str, *, keep_osm_as_alt: bool = True) -> None:
        """Nazwa z innego źródła (``source``: ``bdot`` | ``wikidata`` | ``manual``). Dotychczasowa nazwa z BDOT10k,
        która zostaje w ``alt_names`` albo jest taka sama, dalej wymaga podpisu GUGiK (``gugik``, #17)."""
        self._pre()
        c = self.courses[cid]
        if keep_osm_as_alt and c.name and c.name != name and c.name not in c.alt_names:
            c.alt_names.insert(0, c.name)
        if "bdot" in (c.name_source or "") and (c.name == name or c.alt_names):
            c.gugik = True
        c.name = name
        c.name_source = source

    def set_plwiki_title(self, cid: int, title: str | None) -> None:
        self.courses[cid].plwiki_title = title

    def add_mouth_hint(self, cid: int, target: int | str | None, source: str = "p403",
                       mode: str = "fallback", note: str = "") -> None:
        """``target``: id cieku | ``'Q…'`` | kod morza (-1 Bałtyk, -2 Morze Północne, -3 Morze Czarne)
        | ``None`` (jawnie nieustalony). ``mode``: ``'fallback'`` albo ``'override'``."""
        self._pre()
        self.courses[cid].hints.append(MouthHint(target, source, mode, note))

    # --- zapis (post_chain) ------------------------------------------------------------------------
    def set_summary(self, cid: int, text: str, plwiki_title: str, revision: int | None = None) -> None:
        self.summaries[cid] = SummaryRow(text, plwiki_title, revision)

    def set_image(self, cid: int, image: dict) -> None:
        """Zdjęcie z Commons z kompletem podpisu (``url, width, height, page, title, author, license,
        license_url``) – tylko gdy umiemy spełnić warunki licencji."""
        self.images[cid] = image

    def add_station(self, cid: int, station_id: str, distance_m: float | None, on_course: bool) -> None:
        self.stations.setdefault(cid, []).append(StationRow(station_id, distance_m, int(on_course)))

    def _pre(self):
        if self.phase != "pre":
            raise RuntimeError("tę zmianę można zrobić tylko w pre_chain")


def load_enrichers(names: list[str]):
    mods = []
    for n in names:
        mods.append(importlib.import_module(n))
    return mods


def run_phase(mods, ctx: EnrichContext, phase: str) -> None:
    ctx.phase = phase
    fn_name = {"net": "pre_topology", "pre": "pre_chain", "post": "post_chain"}[phase]
    for m in mods:
        fn = getattr(m, fn_name, None)
        if fn is not None:
            ctx.log(f"rozszerzenie {m.__name__}.{fn_name}")
            fn(ctx)

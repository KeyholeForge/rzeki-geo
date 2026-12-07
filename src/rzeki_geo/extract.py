"""Krok 1 ETL: wyciąg z PBF OpenStreetMap.

Dwa przebiegi:

1. ``filter_pbf`` – filtry pyosmium w C++ (``TagFilter`` + ``BackReferenceWriter``) wybierają linie cieków,
   relacje ``type=waterway``, poligony wód, linię brzegu morza, granicę Polski, zapory (``waterway=dam``)
   oraz źródła i wodospady (``natural=spring``, ``waterway=waterfall`` – także węzły, z tagami) i zapisują je
   (z węzłami i członkami relacji) do małego pliku ``work/water.osm.pbf``. Etap 1b (część morska): także
   zatoki ``natural=bay`` i akweny ``place=sea`` (poligony – lista ``bays``; relacje przekraczające granicę są
   w wycinku Polski niekompletne, dlatego ``run`` pobiera je dodatkowo z API OSM – ``marine.fetch_relations``).
2. ``read_filtered`` – składa geometrię (współrzędne węzłów, poligony z relacji multipolygon) i zapisuje
   wynik pośredni ``work/extract.pkl`` (słownik list i tablic numpy), który czytają dalsze kroki.
   Schemat 2: listy ``dams`` (zapory), ``points`` (źródła i wodospady) i ``bays`` (zatoki i akweny morskie).
"""
from __future__ import annotations

import pickle
import time
from pathlib import Path

import numpy as np
import osmium
import osmium.filter
import shapely
from shapely import wkb

LINE_KINDS = ("river", "stream", "canal", "tidal_channel", "ditch", "drain")
# tagi linii przenoszone do wyniku pośredniego
WAY_TAGS = ("waterway", "name", "name:pl", "alt_name", "old_name", "loc_name", "official_name",
            "tunnel", "location", "layer", "wikidata", "intermittent", "covered")
REL_TAGS = ("type", "waterway", "name", "name:pl", "alt_name", "old_name", "official_name", "wikidata")
AREA_TAGS = ("natural", "water", "waterway", "name", "name:pl", "alt_name", "official_name", "old_name",
             "wikidata", "boundary", "admin_level", "ISO3166-1")
# poligony „rzeczne” (kawałki przypisywane do cieku). Starorzecza (water=oxbow) od schematu 2 są wodą stojącą
# (projekt jezior § 4.5, D7) – trafiają do tabeli ``water`` z rodzajem „starorzecze”.
RIVER_WATER = {"river", "canal", "stream", "riverbank", "ditch", "drain", "fish_pass"}
# zapory (projekt jezior § 4.7) i punkty (projekt źródeł § 2.1)
DAM_TAGS = ("waterway", "name", "name:pl", "wikidata", "start_date", "height", "disused", "abandoned", "ruins",
            "disused:waterway", "abandoned:waterway")
BAY_TAGS = ("natural", "place", "water", "name", "name:pl", "alt_name", "official_name", "old_name", "wikidata")
POINT_TAGS = ("natural", "waterway", "name", "name:pl", "alt_name", "official_name", "wikidata", "wikipedia",
              "height", "drinking_water", "amenity", "man_made", "tourism", "historic", "religion", "building",
              "intermittent")


def _is_point(t) -> bool:
    return t.get("natural") == "spring" or t.get("waterway") == "waterfall"


def filter_pbf(src: Path, dst: Path, log=print) -> None:
    t0 = time.monotonic()
    tags = [("waterway", k) for k in LINE_KINDS] + [
        ("waterway", "riverbank"), ("natural", "water"), ("natural", "coastline"),
        ("type", "waterway"), ("ISO3166-1", "PL"),
        ("waterway", "dam"), ("natural", "spring"), ("waterway", "waterfall"),
        ("natural", "bay"), ("place", "sea"),
    ]
    node_tags = [("waterway", "dam"), ("natural", "spring"), ("waterway", "waterfall")]
    dst.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with osmium.BackReferenceWriter(str(dst), ref_src=str(src), overwrite=True) as writer:
        # węzły z tagami (zapory, źródła, wodospady) – BackReferenceWriter zachowuje tagi obiektów dodanych wprost
        for obj in osmium.FileProcessor(str(src), osmium.osm.NODE).with_filter(osmium.filter.TagFilter(*node_tags)):
            writer.add(obj)
            n += 1
        fp = osmium.FileProcessor(str(src), osmium.osm.WAY | osmium.osm.RELATION).with_filter(
            osmium.filter.TagFilter(*tags))
        for obj in fp:
            if obj.is_relation():
                t = obj.tags
                ok = (t.get("type") == "waterway"
                      or (t.get("type") in ("multipolygon", "boundary")
                          and (t.get("natural") in ("water", "bay") or t.get("place") == "sea"
                               or t.get("waterway") in ("riverbank", "dam")
                               or (t.get("ISO3166-1") == "PL" and t.get("admin_level") == "2"))))
                if not ok:
                    continue
            writer.add(obj)
            n += 1
    log(f"extract: filtr PBF – {n} obiektów → {dst} ({dst.stat().st_size / 1e6:.0f} MB) w {time.monotonic() - t0:.0f} s")


def _tags(t, keys) -> dict:
    out = {}
    for k in keys:
        v = t.get(k)
        if v is not None:
            out[k] = v
    return out


def read_filtered(src: Path, dst: Path, log=print) -> dict:
    t0 = time.monotonic()
    wkbf = osmium.geom.WKBFactory()
    ways: list[dict] = []
    coast: list[np.ndarray] = []
    rels: list[dict] = []
    areas: list[dict] = []
    dams: list[dict] = []
    points: list[dict] = []
    bays: list[dict] = []
    boundary = None
    fp = osmium.FileProcessor(str(src)).with_locations().with_areas()
    for obj in fp:
        if obj.is_node():
            t = obj.tags
            if not len(t):
                continue
            if t.get("waterway") == "dam":
                dams.append({"type": "n", "id": obj.id, "tags": _tags(t, DAM_TAGS),
                             "wkb": shapely.to_wkb(shapely.points(obj.location.lon, obj.location.lat))})
            elif _is_point(t):
                points.append({"type": "n", "id": obj.id, "tags": _tags(t, POINT_TAGS),
                               "lon": obj.location.lon, "lat": obj.location.lat, "nodes": [obj.id]})
            continue
        if obj.is_way():
            wt = obj.tags.get("waterway")
            if wt == "dam" or _is_point(obj.tags):
                try:
                    nds = obj.nodes
                    ll = np.array([(nd.lon, nd.lat) for nd in nds], dtype=np.float64)
                    ids = [nd.ref for nd in nds]
                except osmium.InvalidLocationError:
                    continue
                if wt == "dam":
                    if len(ll) >= 4 and ids[0] == ids[-1]:
                        g = shapely.polygons(ll)
                    elif len(ll) >= 2:
                        g = shapely.linestrings(ll)
                    else:
                        g = shapely.points(ll[0])
                    dams.append({"type": "w", "id": obj.id, "tags": _tags(obj.tags, DAM_TAGS),
                                 "wkb": shapely.to_wkb(g)})
                else:
                    c = ll[:-1].mean(axis=0) if len(ll) > 2 and ids[0] == ids[-1] else ll[len(ll) // 2]
                    points.append({"type": "w", "id": obj.id, "tags": _tags(obj.tags, POINT_TAGS),
                                   "lon": float(c[0]), "lat": float(c[1]), "nodes": ids})
                continue
            if wt in LINE_KINDS:
                try:
                    nds = obj.nodes
                    ids = np.fromiter((n.ref for n in nds), dtype=np.int64, count=len(nds))
                    ll = np.array([(n.lon, n.lat) for n in nds], dtype=np.float64)
                except osmium.InvalidLocationError:
                    continue
                if len(ids) < 2:
                    continue
                ways.append({"id": obj.id, "tags": _tags(obj.tags, WAY_TAGS), "nodes": ids, "lonlat": ll})
            elif obj.tags.get("natural") == "coastline":
                try:
                    coast.append(np.array([(n.lon, n.lat) for n in obj.nodes], dtype=np.float64))
                except osmium.InvalidLocationError:
                    pass
        elif obj.is_relation():
            if obj.tags.get("type") == "waterway":
                rels.append({"id": obj.id, "tags": _tags(obj.tags, REL_TAGS),
                             "members": [(m.type, m.ref, m.role) for m in obj.members]})
        elif obj.is_area():
            t = obj.tags
            is_pl = t.get("ISO3166-1") == "PL" and t.get("admin_level") == "2"
            is_water = t.get("natural") == "water" or t.get("waterway") == "riverbank"
            if t.get("waterway") == "dam" and not obj.from_way():   # zapory jako multipoligony
                try:
                    dams.append({"type": "r", "id": obj.orig_id(), "tags": _tags(t, DAM_TAGS),
                                 "wkb": shapely.to_wkb(wkb.loads(wkbf.create_multipolygon(obj), hex=True))})
                except Exception:
                    pass
                continue
            if (t.get("natural") == "bay" or t.get("place") == "sea") and not is_water:   # etap 1b
                try:
                    g = wkb.loads(wkbf.create_multipolygon(obj), hex=True)
                except Exception:   # relacja niekompletna w wycinku – pełną pobiera marine.fetch_relations
                    continue
                bays.append({"id": obj.orig_id(), "from_way": obj.from_way(), "tags": _tags(t, BAY_TAGS),
                             "wkb": shapely.to_wkb(g)})
                continue
            if not (is_pl or is_water):
                continue
            try:
                g = wkb.loads(wkbf.create_multipolygon(obj), hex=True)
            except Exception:  # niekompletne/nieprawidłowe poligony pomijamy
                continue
            if is_pl and not obj.from_way():
                boundary = g
                continue
            water = t.get("water")
            river_like = t.get("waterway") == "riverbank" or water in RIVER_WATER
            areas.append({"id": obj.orig_id(), "from_way": obj.from_way(), "tags": _tags(t, AREA_TAGS),
                          "river": bool(river_like), "wkb": shapely.to_wkb(g)})
    data = {"ways": ways, "relations": rels, "areas": areas, "coast": coast, "dams": dams, "points": points,
            "bays": bays,
            "boundary": shapely.to_wkb(boundary) if boundary is not None else None,
            "osm_timestamp": _header_timestamp(src)}
    with open(dst, "wb") as f:
        pickle.dump(data, f, protocol=pickle.HIGHEST_PROTOCOL)
    log(f"extract: {len(ways)} linii, {len(rels)} relacji, {len(areas)} poligonów "
        f"({sum(a['river'] for a in areas)} rzecznych), {len(coast)} odcinków brzegu, {len(dams)} zapór, "
        f"{len(points)} źródeł i wodospadów, {len(bays)} zatok i akwenów morskich, "
        f"granica PL: {'tak' if boundary is not None else 'BRAK'} – {time.monotonic() - t0:.0f} s")
    return data


def _header_timestamp(path: Path) -> str | None:
    try:
        h = osmium.io.Reader(str(path), osmium.osm.osm_entity_bits.NOTHING).header()
        return h.get("osmosis_replication_timestamp") or h.get("timestamp") or None
    except Exception:
        return None


def load(work: Path) -> dict:
    with open(work / "extract.pkl", "rb") as f:
        return pickle.load(f)


def run(pbf: Path, work: Path, log=print, data_dir: Path | None = None) -> None:
    work.mkdir(parents=True, exist_ok=True)
    filtered = work / "water.osm.pbf"
    filter_pbf(pbf, filtered, log)
    data = read_filtered(filtered, work / "extract.pkl", log)
    if data["osm_timestamp"] is None:
        data["osm_timestamp"] = _header_timestamp(pbf)
        with open(work / "extract.pkl", "wb") as f:
            pickle.dump(data, f, protocol=pickle.HIGHEST_PROTOCOL)
    if data_dir is not None:   # etap 1b: pełne relacje akwenów morskich z API OSM (pamięć podręczna w WORK)
        from . import marine
        marine.fetch_relations(data_dir / marine.RELATIONS_CSV, work, refresh=True, log=log)

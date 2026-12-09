"""Schemat 2, etap 1b: część morska (projekt jezior § 2.8, § 3.4, § 4.4, § 4.6, D8–D12).

Wejście: linia brzegu ``natural=coastline`` i granica Polski z wyciągu (granica obejmuje wody wewnętrzne i morze
terytorialne), zatoki ``natural=bay`` / ``place=sea`` z wyciągu (lista ``bays``), pełne relacje akwenów
przekraczających granicę z API OSM (``data/marine_relations.csv``, pamięć podręczna ``WORK/marine/``), wody stojące
z kroku wód (Zalew Szczeciński to ``natural=water`` + ``water=lagoon``), cieki z ujściem do morza, stacje IMGW
``sea``/``lagoon``.

Kroki (``build_marine``, po ``waters.build_waters``):

1. **Akwen „Morze”** – twarze podziału granicy Polski (z buforem 500 m, jak test ``outside`` w ``lookup``) linią
   brzegu, po stronie wody (OSM rysuje ląd po lewej stronie linii brzegu). Od niego odejmujemy poligony rzek
   (``water=river`` itd. – Odra w Szczecinie, Martwa Wisła, Świna, odnogi Odry: § 4.6 b 1, ciek zostaje kartą
   cieku) i jeziora z kroku wód leżące w morzu (Wicko Wielkie, Jezioro Nowowarpieńskie: § 4.6 b 2). Wiersz
   ``water``: ``Morze Bałtyckie``, ``kind=sea``, klucz ``Q545``.
2. **Zatoki i zalewy morskie** – nazwane ``natural=bay`` (z wyciągu albo z API OSM), których część w Polsce leży
   w ≥ 50 % w akwenie „Morze” lub w morskim zalewie ``natural=water`` (inaczej to zatoka jeziora – Wigry, Jeziorak);
   przycięte do akwenu morskiego (obrys nie wchodzi na ląd) i do granicy z buforem. ``natural=water`` + ``lagoon``
   w ≥ 50 % w akwenie „Morze” (Zalew Szczeciński) dostaje ``marine=1``. Baseny portowe bez ``water=*`` (lub
   ``harbour``) leżące w morzu nie są osobną wodą (§ 4.6 b 5). Rodzaj: ``lagoon`` z tagu albo nazwy „Zalew …”,
   inaczej ``bay``. Nazwa: ``name:pl``, a bez niej część ``name`` przed „ - ” (nazwy dwujęzyczne).
3. **Hierarchia** (D9): ``parent_id`` – najmniejszy akwen morski zawierający ≥ 95 % obiektu (Morze dla
   wszystkich na samej górze). Gdy geometria daje Morze, rodzica może podać ``data/marine_outflow.csv``: zalew →
   zatoka, do której odpływa (Zalew Szczeciński → Zatoka Pomorska), albo zatoka → zalew, którego jest częścią
   (Zatoka Wrzosowska → Zalew Kamieński). Podział z tą samą nazwą bazową („Zatoka Pucka Wewnętrzna” w „Zatoce Puckiej”)
   dostaje ``part_label`` „część wewnętrzna”; karta pokazuje nazwę rodzica. Kolizja QID (Zatoka Pucka
   i Zewnętrzna Zatoka Pucka mają Q2119446) – QID zostaje przy większym.
4. **Ujścia** (``water_mouth``, rola ``mouth`` w ``water_course``): cieki z ujściem do Bałtyku, których koniec
   głównego wyjścia leży ≤ ``MOUTH_M`` (500 m, jak łata „brzeg morza” w topologii) od akwenu morskiego, oraz cieki
   kończące się w morskim zalewie (Gowienica → Zalew Szczeciński); akwen = najmniejszy zawierający koniec (albo
   najbliższy). Z tego ``lookup`` buduje „Uchodzą tu” i ``mouth_water`` karty cieku (D11).
5. **Stacje IMGW** ``sea``/``lagoon`` (§ 2.8.5): najmniejszy akwen morski, w którym stacja leży albo do którego ma
   ≤ ``STATION_M`` (1 km) – po położeniu, nie po nazwie akwenu IMGW (Hel to w IMGW „Morze Bałtyckie”, a leży
   w Zatoce Puckiej).
6. **Linia brzegu** do odległości „od brzegu” (``shore_distance_m``): odcinki ``natural=coastline`` w Polsce,
   uproszczone 3 m, pocięte na fragmenty ≤ 2 km (tabela ``coast`` z R*Tree). Krawędzi akwenu „Morze” nie da się
   do tego użyć, bo jego zewnętrzna krawędź to granica morza terytorialnego (Kołobrzeg +15 km: 13 km do brzegu,
   9 km do granicy).

Za morzem terytorialnym ``lookup`` zwraca ``outside`` jak dotąd (D10 = A): bez strefy ekonomicznej.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import shapely
from shapely import STRtree

from .waters import good_alt

RELATIONS_CSV = "marine_relations.csv"
OUTFLOW_CSV = "marine_outflow.csv"
OSM_API = "https://api.openstreetmap.org/api/0.6/relation/{id}/full"
RELATIONS_MAX_AGE_DAYS = 30
BOUNDARY_BUFFER_M = 500.0       # jak build.BOUNDARY_BUFFER_M (test „poza Polską” w lookup)
MIN_MARINE_SHARE = 0.5          # zatoka morska: ≥ 50 % części polskiej w akwenie morskim
PARENT_SHARE = 0.95             # rodzic: zawiera ≥ 95 % obiektu
MOUTH_M = 500.0
MIN_SEA_PART_M2 = 50e6          # część akwenu „Morze” odcięta od reszty (po odjęciu rzek) mniejsza niż 50 km² – poza nim
STATION_M = 1000.0
STATION_NAME_M = 5000.0
COAST_FRAG_M = 2000.0
SEA_QID = "Q545"
SEA_NAME = "Morze Bałtyckie"
SEA_ALIASES = ["Bałtyk", "Morze"]
PART_WORDS = {"wewnętrzna": "część wewnętrzna", "zewnętrzna": "część zewnętrzna",
              "wewnętrzny": "część wewnętrzna", "zewnętrzny": "część zewnętrzna",
              "północna": "część północna", "południowa": "część południowa",
              "wschodnia": "część wschodnia", "zachodnia": "część zachodnia"}


# --------------------------------------------------------------------------------------------------
# pełne relacje z API OSM
def load_relation_ids(path: Path) -> list[tuple[int, str]]:
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        rows = list(csv.DictReader(ln for ln in f if ln.strip() and not ln.lstrip().startswith("#")))
    out = []
    for r in rows:
        try:
            out.append((int(r["relation"]), (r.get("name") or "").strip()))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _cache_dir(work: Path) -> Path:
    return Path(work) / "marine"


def fetch_relations(csv_path: Path, work: Path, *, refresh: bool = False, offline: bool = False,
                    log=print) -> dict:
    """Pobiera ``relation/{id}/full`` z API OSM do ``WORK/marine/relation-{id}.osm`` (pamięć podręczna ważna
    ``RELATIONS_MAX_AGE_DAYS``; ``refresh`` – zawsze od nowa, ``offline`` – tylko pamięć podręczna). Przy błędzie
    pobrania zostaje poprzednia wersja z pamięci podręcznej (ostrzeżenie w ``warnings``). Zwraca stan pamięci
    podręcznej ``{"relations": {id: {...}}, "warnings": [...]}``."""
    ids = load_relation_ids(csv_path)
    if not ids:
        return {"relations": {}, "warnings": [], "ids": []}
    d = _cache_dir(work)
    d.mkdir(parents=True, exist_ok=True)
    state_path = d / "relations.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    warnings: list[str] = []
    client = None
    now = dt.datetime.now(dt.timezone.utc)
    for rid, name in ids:
        f = d / f"relation-{rid}.osm"
        st = state.get(str(rid)) or {}
        fresh = False
        if f.exists() and st.get("fetched_at"):
            age = now - dt.datetime.fromisoformat(st["fetched_at"])
            fresh = age.days <= RELATIONS_MAX_AGE_DAYS
        if f.exists() and (offline or (fresh and not refresh)):
            continue
        if offline:
            warnings.append(f"relacja {rid} ({name}): brak w pamięci podręcznej, tryb offline")
            continue
        if client is None:
            from .enrichers.http import Client
            client = Client(pause_s=1.0, log=log)   # umiarkowanie: 1 żądanie na sekundę
        try:
            status, _, body = client.get(OSM_API.format(id=rid), accept="application/xml", timeout=120)
            if status != 200 or b"<osm" not in body[:400]:
                raise RuntimeError(f"HTTP {status}")
        except Exception as e:   # noqa: BLE001 – każde niepowodzenie: zostaje poprzednia wersja
            msg = f"relacja {rid} ({name}): pobranie z API OSM nie powiodło się ({e})"
            msg += " – używam poprzedniej wersji z pamięci podręcznej" if f.exists() else " – brak poprzedniej wersji"
            warnings.append(msg)
            log("marine: " + msg)
            continue
        tmp = f.with_suffix(".tmp")
        tmp.write_bytes(body)
        tmp.replace(f)
        info = relation_info(f, rid)
        state[str(rid)] = {"fetched_at": now.isoformat(timespec="seconds"), "name": name, **info}
        log(f"marine: relacja {rid} ({name}) z API OSM – wersja {info.get('version')}, {len(body) / 1e3:.0f} kB")
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"relations": state, "warnings": warnings, "ids": [r for r, _ in ids]}


def relation_info(path: Path, rid: int) -> dict:
    import osmium
    for obj in osmium.FileProcessor(str(path), osmium.osm.RELATION):
        if obj.id == rid:
            return {"version": obj.version, "timestamp": obj.timestamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "changeset": obj.changeset}
    return {}


def read_relations(work: Path, ids: list[int]) -> list[dict]:
    """Poligony relacji z pamięci podręcznej (format jak lista ``bays`` wyciągu)."""
    import osmium
    from shapely import wkb
    out = []
    wkbf = osmium.geom.WKBFactory()
    for rid in ids:
        f = _cache_dir(work) / f"relation-{rid}.osm"
        if not f.exists():
            continue
        for obj in osmium.FileProcessor(str(f)).with_locations().with_areas():
            if obj.is_area() and not obj.from_way() and obj.orig_id() == rid:
                try:
                    g = wkb.loads(wkbf.create_multipolygon(obj), hex=True)
                except Exception:
                    continue
                t = obj.tags
                tags = {k: t.get(k) for k in ("natural", "place", "water", "name", "name:pl", "alt_name",
                                               "official_name", "old_name", "wikidata") if t.get(k) is not None}
                out.append({"id": rid, "from_way": False, "tags": tags, "wkb": shapely.to_wkb(g), "api": True})
    return out


# --------------------------------------------------------------------------------------------------
@dataclass
class MarineResult:
    sea_id: int | None = None
    mouths: list[tuple] = field(default_factory=list)        # (course_id, water_id, lon, lat)
    coast: list[np.ndarray] = field(default_factory=list)    # fragmenty linii brzegu (lon/lat)
    relations: list[dict] = field(default_factory=list)      # meta.marine_relations
    stats: dict = field(default_factory=dict)
    review: dict = field(default_factory=dict)


def bay_name(tags: dict) -> tuple[str | None, list[str]]:
    """``name:pl``, a bez niego część ``name`` przed „ - ” („Zatoka Gdańska - Гданьская бухта”)."""
    full = " ".join((tags.get("name") or "").split())
    name = " ".join((tags.get("name:pl") or "").split()) or (full.split(" - ")[0].strip() if full else "") or None
    alts = []
    for k in ("name", "alt_name", "official_name", "old_name"):
        for v in (tags.get(k) or "").split(";"):
            v = " ".join(v.split())
            if v and v != name and v not in alts and good_alt(name, v):
                alts.append(v)
    return name, alts


def part_label(name: str | None, parent_name: str | None) -> str | None:
    """„Zatoka Pucka Wewnętrzna” / „Zewnętrzna Zatoka Pucka” w „Zatoce Puckiej” → „część wewnętrzna”."""
    if not name or not parent_name:
        return None
    toks = name.split()
    label = None
    rest = []
    for t in toks:
        lab = PART_WORDS.get(t.lower())
        if lab and label is None:
            label = lab
        else:
            rest.append(t)
    if label and " ".join(rest).lower() == parent_name.lower():
        return label
    return None


def _xy(fwd):
    def f(c):
        return np.column_stack(fwd.transform(c[:, 0], c[:, 1]))
    return f


def sea_faces(boundary_xy, coast_xy: list, log=print):
    """Twarze podziału granicy (z buforem) linią brzegu po stronie wody (ląd po lewej stronie linii OSM)."""
    from shapely.ops import polygonize
    bb = shapely.buffer(boundary_xy, BOUNDARY_BUFFER_M)
    lines = [ln for ln in coast_xy if ln is not None and not ln.is_empty]
    if not lines:
        return None, bb
    lines_arr = np.array(lines, dtype=object)
    near = shapely.intersects(lines_arr, bb)
    lines_arr = lines_arr[near]
    edges = shapely.union_all(np.concatenate([np.array([shapely.boundary(bb)], dtype=object), lines_arr]))
    faces = list(polygonize(shapely.get_parts(edges)))
    tree = STRtree(lines_arr)
    shapely.prepare(bb)
    sea = []
    for f in faces:
        p = shapely.point_on_surface(f)
        if not shapely.contains(bb, p) or f.area > 5e10:   # > 50 000 km² – ląd Polski
            continue
        ln = lines_arr[int(tree.nearest(p))]
        s = shapely.line_locate_point(ln, p)
        a = shapely.line_interpolate_point(ln, max(0.0, s - 0.5))
        b = shapely.line_interpolate_point(ln, min(float(shapely.length(ln)), s + 0.5))
        cross = (b.x - a.x) * (p.y - a.y) - (b.y - a.y) * (p.x - a.x)
        if cross < 0:          # po prawej stronie linii brzegu – woda
            sea.append(f)
    log(f"morze: {len(faces)} twarzy podziału granicy linią brzegu, po stronie wody {len(sea)}")
    return (shapely.make_valid(shapely.union_all(np.array(sea, dtype=object))) if sea else None), bb


def _polys_only(g):
    if g is None or g.is_empty:
        return g
    parts = [p for p in shapely.get_parts(g) if p.geom_type in ("Polygon", "MultiPolygon") and not p.is_empty]
    if not parts:
        return shapely.Polygon()
    return shapely.union_all(np.array(parts, dtype=object)) if len(parts) > 1 else parts[0]


def build_marine(st, data: dict, waters: list, river_pieces, wd, fwd, log=print):
    """Etap 1b. ``waters`` – lista ``waters.Water`` z kroku wód (zmieniana w miejscu: oznaczenie zalewów
    morskich, usunięcie basenów portowych, dopisanie zatok i akwenu „Morze”). Zwraca (MarineResult, usunięte id)."""
    import time
    from .waters import Water, WD_MATCH_M, match_wikidata   # noqa: F401
    t0 = time.monotonic()
    res = MarineResult()
    opts = st.ctx.options
    work = Path(opts.get("work", "work"))
    data_dir = Path(opts.get("data", "data"))
    if st.boundary is None or not data.get("coast"):
        log("morze: brak granicy albo linii brzegu – krok pominięty")
        return res, set()
    B = shapely.make_valid(shapely.transform(st.boundary, _xy(fwd)))
    coast = [shapely.transform(shapely.linestrings(c), _xy(fwd)) for c in data["coast"] if len(c) >= 2]
    sea_raw, bb = sea_faces(B, coast, log)
    if sea_raw is None:
        return res, set()
    shapely.prepare(sea_raw)
    log(f"morze: twarze ({time.monotonic() - t0:.0f} s)")
    # odcinki cieków w pasie wybrzeża (prostokąt akwenu „Morze” + 2 km) – mniej pamięci niż cała sieć
    x0, y0, x1, y1 = shapely.bounds(sea_raw)
    x0, y0, x1, y1 = x0 - 2000, y0 - 2000, x1 + 2000, y1 + 2000
    near_ways = _ways_in_box(st.net.xy, x0, y0, x1, y1)
    lines = np.full(len(st.net.xy), None, dtype=object)
    lines[near_ways] = [shapely.linestrings(st.net.xy[i]) for i in near_ways]
    ltree = STRtree(lines)
    from .network import norm_name
    # zalewy natural=water w morzu (Zalew Szczeciński) i baseny portowe bez water=*
    removed: set[int] = set()
    river_like = []     # bez water=*, ale z nazwą cieku, który przez nią płynie (Martwa Wisła, Kanał Portowy)
    marine_lagoons = []
    sel = [w for w in waters if w.tag_water in ("lagoon", None)]
    hit = shapely.intersects(np.array([w.geom for w in sel], dtype=object), sea_raw) if sel else []
    for w, h in zip(sel, hit):
        if not h:
            continue
        g = w.geom
        inter = float(shapely.area(shapely.intersection(g, sea_raw)))
        pl = float(shapely.area(shapely.intersection(g, B))) or float(shapely.area(g))
        if pl <= 0 or inter < MIN_MARINE_SHARE * pl:
            continue
        if w.tag_water == "lagoon":
            w.marine = True
            w.kind = "lagoon"
            w.geom = _polys_only(shapely.intersection(g, bb))
            w.area_pl_ha = float(shapely.area(shapely.intersection(w.geom, B))) / 1e4
            marine_lagoons.append(w)
        else:
            removed.add(w.id)      # basen portowy / część morza bez water=* (§ 4.6 b 5)
            kn = norm_name(w.name) if w.name else None
            is_river = bool(kn) and any(norm_name(st.courses[int(st.course_of[int(l)])].name or "") == kn
                                        for l in ltree.query(g, predicate="intersects"))
            if is_river:
                river_like.append(g)   # jak poligon rzeki (§ 4.6 b 1): poza akwenem „Morze”
            res.review.setdefault("river_like" if is_river else "harbour_removed", []).append(
                (w.name, f"{w.osm_type}{w.osm_id}", round(float(shapely.area(g)) / 1e4, 2)))
    if removed:
        waters[:] = [w for w in waters if w.id not in removed]
    log(f"morze: zalewy natural=water w morzu {[w.name for w in marine_lagoons]}, usunięte baseny portowe "
        f"i części morza bez water=* {len(removed)}")
    M = sea_raw
    if marine_lagoons:
        M = shapely.union_all(np.array([sea_raw] + [w.geom for w in marine_lagoons], dtype=object))
    shapely.prepare(M)

    # zatoki: wyciąg + pełne relacje z API OSM
    rel_csv = data_dir / RELATIONS_CSV
    fetched = fetch_relations(rel_csv, work, offline=bool(opts.get("offline")), log=log)
    res.review["relation_warnings"] = fetched["warnings"]
    api = read_relations(work, fetched["ids"])
    api_ids = {b["id"] for b in api}
    for rid in fetched["ids"]:
        stt = fetched["relations"].get(str(rid)) or {}
        res.relations.append({"id": rid, "name": stt.get("name"), "version": stt.get("version"),
                              "timestamp": stt.get("timestamp"), "changeset": stt.get("changeset"),
                              "fetched_at": stt.get("fetched_at"), "assembled": rid in api_ids})
        if rid not in api_ids:
            res.review["relation_warnings"].append(f"relacja {rid}: brak poprawnego poligonu z API OSM")
    bays_in = [b for b in (data.get("bays") or []) if not (not b["from_way"] and b["id"] in api_ids)] + api
    next_id = max((w.id for w in waters), default=0) + 1
    bays: list = []
    rejected = []
    for b in bays_in:
        t = b["tags"]
        if t.get("natural") != "bay" and t.get("place") != "sea":
            continue
        name, alts = bay_name(t)
        if not name or name == SEA_NAME:
            continue
        g = shapely.make_valid(shapely.transform(shapely.from_wkb(b["wkb"]), _xy(fwd)))
        g = _polys_only(g)
        if g is None or g.is_empty:
            continue
        gp = shapely.intersection(g, B)
        a_pl = float(shapely.area(gp))
        if a_pl < 1.0:
            continue
        share = float(shapely.area(shapely.intersection(gp, M))) / a_pl
        if share < MIN_MARINE_SHARE:
            if share > 0 or a_pl > 1e6:
                rejected.append((name, ("w" if b["from_way"] else "r") + str(b["id"]), round(a_pl / 1e4, 1),
                                 round(100 * share, 1)))
            continue
        clip = _polys_only(shapely.intersection(shapely.intersection(g, M), bb))
        if clip is None or clip.is_empty or clip.area < 1.0:
            continue
        q = (t.get("wikidata") or "").strip()
        lagoon = t.get("water") == "lagoon" or name.lower().startswith("zalew")
        w = Water(id=next_id, members=[], geom=clip, name=name, alt_names=alts, tag_water=None,
                  osm_type="w" if b["from_way"] else "r", osm_id=int(b["id"]),
                  tag_qid=q if re.fullmatch(r"Q\d+", q) else None, area_osm_ha=float(shapely.area(g)) / 1e4)
        w.kind = "lagoon" if lagoon else "bay"
        w.marine = True
        w.area_pl_ha = float(shapely.area(shapely.intersection(clip, B))) / 1e4
        w.marine_share = round(100 * share, 1)
        w.from_api = bool(b.get("api"))
        next_id += 1
        bays.append(w)
    # ten sam obiekt z drogi i relacji / dwa razy ta sama nazwa i obrys – zostaje większy
    res.review["lake_bays_rejected"] = sorted(rejected, key=lambda r: -r[3])
    log(f"morze: zatoki morskie {len(bays)} (odrzucone jako niemorskie {len(rejected)})")

    # akwen „Morze”: bez poligonów rzek i jezior leżących w morzu
    cut = list(river_like)
    if river_pieces is not None and len(river_pieces):
        rp = np.asarray(river_pieces, dtype=object)
        cut += list(rp[shapely.intersects(rp, sea_raw)])
    lakes = [w.geom for w in waters if not getattr(w, "marine", False)]
    if lakes:
        la = np.array(lakes, dtype=object)
        cut += list(la[shapely.intersects(la, sea_raw)])
    sea_g = sea_raw
    if cut:
        sea_g = _polys_only(shapely.difference(sea_raw, shapely.union_all(np.array(cut, dtype=object))))
    # resztki odcięte od morza po odjęciu poligonów rzek (baseny portowe w Szczecinie za Odrą) – poza akwenem
    parts = [p for p in shapely.get_parts(sea_g) if p.geom_type == "Polygon"]
    keep = [p for p in parts if p.area >= MIN_SEA_PART_M2]
    res.review["sea_parts_dropped"] = sorted((round(p.area / 1e4, 2), [round(v, 4) for v in st.to_lonlat.transform(
        *shapely.get_coordinates(shapely.point_on_surface(p))[0])]) for p in parts if p.area < MIN_SEA_PART_M2)[::-1][:50]
    sea_g = shapely.union_all(np.array(keep, dtype=object)) if keep else sea_g
    sea = Water(id=next_id, members=[], geom=sea_g, name=SEA_NAME, alt_names=list(SEA_ALIASES), tag_water=None,
                osm_type=None, osm_id=None, tag_qid=SEA_QID, area_osm_ha=float(shapely.area(sea_g)) / 1e4)
    sea.kind, sea.marine = "sea", True
    sea.area_pl_ha = float(shapely.area(shapely.intersection(sea_g, B))) / 1e4
    next_id += 1
    log(f"morze: akwen „Morze” {sea.area_pl_ha / 100:.0f} km² w Polsce (odjęte poligony rzek i jezior: {len(cut)})")

    # Wikidata: QID z tagu, bez tagu nazwa + P625 (jak jeziora); kolizja QID – zostaje przy większym
    stats_wd = match_wikidata(bays, wd, None, log=lambda *a: None)
    for w in [sea]:
        w.qid, w.qid_how = SEA_QID, "osm"
    allm = marine_lagoons + bays + [sea]
    taken = {w.qid for w in waters if w.qid and not getattr(w, "marine", False)}
    seen: dict[str, object] = {}
    for w in sorted(bays, key=lambda w: -w.area_osm_ha):
        if w.qid and (w.qid in seen or w.qid in taken):
            res.review.setdefault("marine_qid_collision", []).append((w.name, w.qid))
            w.qid, w.qid_how = None, None
        elif w.qid:
            seen[w.qid] = w
    if wd is not None and wd.ok:
        wd.ensure([w.qid for w in allm if w.qid])
    for w in bays + [sea]:
        e = wd.item(w.qid) if (wd is not None and w.qid) else {}
        w.name_source = "osm" if w is not sea else "wikidata"
        if e.get("plwiki"):
            w.plwiki_title = e["plwiki"]
        lab = (e.get("label") or "").strip()
        if lab and lab != w.name and lab not in w.alt_names:
            w.alt_names.append(lab)
        w.area_ha, w.area_source = w.area_osm_ha, "osm"
        if e.get("area_m2"):
            ha = e["area_m2"] / 1e4
            if w is sea or 0.2 <= ha / max(w.area_osm_ha, 1e-6) <= 5:
                w.area_ha, w.area_source = ha, "wikidata"
        if w.qid:
            w.key = w.qid
        else:
            w.key = ("wa" if w.osm_type == "w" else "ra") + str(w.osm_id)

    # hierarchia (D9): najmniejszy akwen zawierający ≥ 95 % obiektu; na górze Morze
    cands = marine_lagoons + bays
    area = {w.id: float(shapely.area(w.geom)) for w in cands}
    tree = STRtree(np.array([w.geom for w in cands], dtype=object)) if cands else None
    conflicts = []
    for w in cands:
        best = None
        for j in (tree.query(w.geom, predicate="intersects") if tree is not None else []):
            p = cands[int(j)]
            if p is w or area[p.id] <= area[w.id]:
                continue
            inter = float(shapely.area(shapely.intersection(w.geom, p.geom)))
            if inter >= PARENT_SHARE * area[w.id]:
                if best is None or area[p.id] < area[best.id]:
                    best = p
            elif inter > 0.05 * area[w.id]:
                conflicts.append((w.name, p.name, round(100 * inter / area[w.id], 1)))
        w.parent_id = best.id if best is not None else sea.id
        w.part_label = part_label(w.name, best.name if best is not None else None)
    sea.parent_id = None
    res.review["marine_overlap_conflicts"] = conflicts
    _apply_outflow(cands, sea, data_dir / OUTFLOW_CSV, res)
    waters.extend(bays)
    waters.append(sea)
    res.sea_id = sea.id

    # przepływające cieki przez zatoki (Dziwna przez Zalew Kamieński) – rola „through”
    log(f"morze: akweny i hierarchia ({time.monotonic() - t0:.0f} s)")
    through = _through(bays, st, lines, ltree)
    named_poly = _named_polys([w for w in allm if w.kind != "sea"], data, st, fwd, ltree)
    # ujścia
    res.mouths, mouth_rows = _mouths(allm, st, fwd, log)
    # stacje IMGW morskie i zalewowe
    stations = _stations(allm, st.ctx.shared.get("imgw_stations") or [], fwd, res)
    # linia brzegu
    res.coast = _coast_frags(coast, bb, st.to_lonlat)
    by_id = {w.id: w for w in allm}
    res.stats = {
        "akweny": len(allm), "bays": sum(1 for w in bays if w.kind == "bay"),
        "lagoons": sum(1 for w in allm if w.kind == "lagoon"), "sea_km2_pl": round(sea.area_pl_ha / 100),
        "mouths": len(res.mouths), "mouths_named": sum(1 for m in res.mouths if st.courses[m[0]].name),
        "through": len(through), "stations": len(stations["rows"]), "stations_total": stations["total"],
        "harbour_removed": len(removed), "seconds": round(time.monotonic() - t0),
        "wikidata": stats_wd, "relations_api": len(api_ids),
        "list": [{"name": w.name, "kind": w.kind, "key": w.key, "qid": w.qid, "area_ha": round(w.area_ha),
                  "area_pl_ha": round(w.area_pl_ha), "share_pct": getattr(w, "marine_share", None),
                  "parent": by_id[w.parent_id].name if w.parent_id in by_id else None,
                  "part_label": w.part_label, "osm": f"{w.osm_type}{w.osm_id}" if w.osm_id else None,
                  "api": getattr(w, "from_api", False)}
                 for w in sorted(allm, key=lambda w: -w.area_pl_ha)],
    }
    res.station_rows = stations["rows"]
    res.course_rows = through + mouth_rows + named_poly
    res.review["marine_stations"] = stations["review"]
    log(f"morze gotowe: {len(allm)} akwenów, ujść {len(res.mouths)}, stacji {len(stations['rows'])} "
        f"z {stations['total']}, fragmentów brzegu {len(res.coast)} ({res.stats['seconds']} s)")
    return res, removed


def _ways_in_box(xy: list, x0, y0, x1, y1) -> np.ndarray:
    """Indeksy odcinków, których prostokąt przecina prostokąt (x0, y0, x1, y1)."""
    if not len(xy):
        return np.zeros(0, dtype=np.int64)
    n = np.fromiter((len(a) for a in xy), dtype=np.int64, count=len(xy))
    start = np.concatenate([[0], np.cumsum(n)[:-1]])
    allc = np.concatenate(xy)
    mx, Mx = np.minimum.reduceat(allc[:, 0], start), np.maximum.reduceat(allc[:, 0], start)
    my, My = np.minimum.reduceat(allc[:, 1], start), np.maximum.reduceat(allc[:, 1], start)
    return np.flatnonzero((Mx >= x0) & (mx <= x1) & (My >= y0) & (my <= y1))


def _through(bays: list, st, lines, tree) -> list[tuple]:
    """Cieki przecinające zatokę (≥ 100 m w środku), których główne wyjście leży poza nią."""
    if not bays:
        return []
    net, courses, course_of = st.net, st.courses, st.course_of
    rows = []
    for w in bays:
        idx = tree.query(w.geom, predicate="intersects")
        if not len(idx):
            continue
        inside = shapely.length(shapely.intersection(lines[idx], w.geom))
        per: dict[int, float] = {}
        for l, L in zip(idx, inside):
            c = int(course_of[l])
            per[c] = per.get(c, 0.0) + float(L)
        shapely.prepare(w.geom)
        for c, L in per.items():
            crs = courses[c]
            if L < 100.0 or crs.foreign or crs.exit_way is None:
                continue
            end = net.xy[crs.exit_way][-1]
            if float(shapely.distance(w.geom, shapely.points(end))) > 15.0:
                rows.append((w.id, c, "through"))
    return rows


def _named_polys(ws: list, data: dict, st, fwd, ltree) -> list[tuple]:
    """(akwen, ciek, „named_poly”): cieki, których linia przecina nazwany poligon rzeki (``name``) w akwenie – taki
    poligon wygrywa z zatoką (§ 4.6 b 3), bezimienny nie (Zalew Kamieński przykryty poligonem Dziwny)."""
    if not ws:
        return []
    named = [a for a in data["areas"] if a["river"] and (a["tags"].get("name") or a["tags"].get("name:pl"))]
    if not named:
        return []
    geoms = np.array([shapely.from_wkb(a["wkb"]) for a in named], dtype=object)
    wb = shapely.union_all(np.array([shapely.transform(shapely.envelope(w.geom), lambda c: np.column_stack(
        st.to_lonlat.transform(c[:, 0], c[:, 1]))) for w in ws], dtype=object))
    geoms = geoms[shapely.intersects(geoms, wb)]
    if not len(geoms):
        return []
    geoms = shapely.make_valid(shapely.transform(geoms, _xy(fwd)))
    gtree = STRtree(geoms)
    rows = set()
    for w in ws:
        for j in gtree.query(w.geom, predicate="intersects"):
            part = shapely.intersection(geoms[int(j)], w.geom)
            if shapely.area(part) < 1000.0:
                continue
            for l in ltree.query(part, predicate="intersects"):
                rows.add((w.id, int(st.course_of[int(l)]), "named_poly"))
    return sorted(rows)


def _smallest(cands, area, pt, max_m: float, tie_m: float = 50.0):
    """Najmniejszy akwen zawierający punkt; inaczej najbliższy ≤ ``max_m`` (remis do ``tie_m`` – mniejszy)."""
    d = [(float(shapely.distance(w.geom, pt)), w) for w in cands]
    inside = [w for dd, w in d if dd == 0.0]
    if inside:
        return min(inside, key=lambda w: area[w.id]), 0.0
    near = [(dd, w) for dd, w in d if dd <= max_m]
    if not near:
        return None, None
    dmin = min(dd for dd, _ in near)
    w = min((w for dd, w in near if dd <= dmin + tie_m), key=lambda w: area[w.id])
    return w, next(dd for dd, x in near if x is w)


def _mouths(allm: list, st, fwd, log) -> tuple[list[tuple], list[tuple]]:
    net, courses = st.net, st.courses
    area = {w.id: float(shapely.area(w.geom)) for w in allm}
    tree = STRtree(np.array([w.geom for w in allm], dtype=object))
    inner = {w.id for w in allm if w.kind != "sea"}
    out, rows = [], []
    cs = [c for c in courses if not c.foreign and c.exit_way is not None]
    if not cs:
        return out, rows
    ends = np.array([net.xy[c.exit_way][-1] for c in cs])
    pts = shapely.points(ends)
    pi, wi = tree.query(pts, predicate="dwithin", distance=MOUTH_M)
    by_c: dict[int, list] = {}
    for a, b in zip(pi, wi):
        by_c.setdefault(int(a), []).append(allm[int(b)])
    for k, cand in by_c.items():
        c, end, pt = cs[k], ends[k], pts[k]
        if c.mouth_id != -1:
            # ciek kończący się w zalewie lub zatoce morskiej (Gowienica → Zalew Szczeciński)
            cand = [w for w in cand if w.id in inner and float(shapely.distance(w.geom, pt)) <= 15.0]
            if not cand:
                continue
        w, _ = _smallest(cand, area, pt, MOUTH_M)
        if w is None:
            continue
        lon, lat = st.to_lonlat.transform(float(end[0]), float(end[1]))
        out.append((c.id, w.id, round(lon, 6), round(lat, 6)))
        rows.append((w.id, c.id, "mouth"))
    return out, rows


def _stations(allm: list, stations: list[dict], fwd, res) -> dict:
    """Po położeniu (≤ 1 km); stacja dalej od akwenów (wodowskaz w porcie lub w ujściu rzeki: Świnoujście, Łebsko,
    Osłonka) – akwen o nazwie z IMGW („Zatoka Pomorska (ujście Świny)” → Zatoka Pomorska) ≤ 5 km."""
    from .network import norm_name
    sea_st = [s for s in stations if s.get("kind") in ("sea", "lagoon")]
    area = {w.id: float(shapely.area(w.geom)) for w in allm}
    rows, review = [], []
    for s in sea_st:
        x, y = fwd.transform(s["lon"], s["lat"])
        pt = shapely.points(x, y)
        w, d = _smallest(allm, area, pt, STATION_M)
        if w is None:
            keys = {norm_name(p) for p in re.split(r"\s*[;()]\s*", s.get("river") or "") if p.strip()}
            named = [m for m in allm if m.name and norm_name(m.name) in keys]
            if named:
                dd, m = min(((float(shapely.distance(m.geom, pt)), m) for m in named), key=lambda t: t[0])
                if dd <= STATION_NAME_M:
                    w, d = m, dd
        if w is None:
            review.append((s["station_id"], s["name"], s.get("river"), None, None))
            continue
        rows.append((w.id, s["station_id"], round(d, 1), s["lon"], s["lat"]))
        review.append((s["station_id"], s["name"], s.get("river"), w.name, round(d, 1)))
    return {"rows": rows, "total": len(sea_st), "review": review}


def _coast_frags(coast: list, bb, to_ll) -> list[np.ndarray]:
    """Linia brzegu w granicy (z buforem), uproszczona 3 m, fragmenty ≤ ``COAST_FRAG_M`` (lon/lat)."""
    from .waters import SIMPLIFY_M
    out = []
    arr = np.array(coast, dtype=object)
    if not len(arr):
        return out
    arr = shapely.intersection(arr, bb)
    for g in arr:
        for ln in shapely.get_parts(shapely.line_merge(g) if g.geom_type == "MultiLineString" else g):
            if ln.geom_type != "LineString" or ln.is_empty:
                continue
            xy = shapely.get_coordinates(shapely.simplify(ln, SIMPLIFY_M))
            if len(xy) < 2:
                continue
            seg = np.hypot(*np.diff(xy, axis=0).T)
            i0, acc = 0, 0.0
            parts = []
            for j, s in enumerate(seg):
                if acc + s > COAST_FRAG_M and j > i0:
                    parts.append(xy[i0:j + 1])
                    i0, acc = j, 0.0
                acc += s
            parts.append(xy[i0:])
            for p in parts:
                lon, lat = to_ll.transform(p[:, 0], p[:, 1])
                out.append(np.column_stack([lon, lat]))
    return out


def read_outflow(path: Path) -> dict[str, str]:
    """``data/marine_outflow.csv``: nazwa akwenu → nazwa akwenu nadrzędnego (odpływ zalewu albo część zalewu)."""
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        rows = csv.DictReader(line for line in f if line.strip() and not line.startswith("#"))
        return {r["name"].strip(): r["parent"].strip() for r in rows if r.get("name") and r.get("parent")}


def _apply_outflow(cands: list, sea, path: Path, res) -> None:
    """Rodzic z pliku – tylko gdy geometria dała Morze, bez cykli; nieznane nazwy i cykle do przeglądu."""
    by_name = {w.name: w for w in cands}
    missing = []
    for name, pname in read_outflow(path).items():
        w, p = by_name.get(name), by_name.get(pname)
        if w is None or p is None:
            missing.append((name, pname))
            continue
        if w.parent_id != sea.id:
            continue
        q, path_ids = p, set()
        while q is not None and q.id not in path_ids:   # p nie może leżeć pod w
            if q is w:
                break
            path_ids.add(q.id)
            q = next((c for c in cands if c.id == q.parent_id), None)
        if q is w:
            missing.append((name, pname))
            continue
        w.parent_id = p.id
    res.review["marine_outflow_missing"] = missing

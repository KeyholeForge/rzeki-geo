"""Kroki 3(c) i 4 ETL: Wikidata – QID, tytuł plwiki, zdjęcie (P18) i ujście (P403) cieków.

Dane: zapytania SPARQL do ``query.wikidata.org`` (CC0) – wszystkie cieki w Polsce (``P17 = Q36``, ``P31`` będące
podklasą „ciek wodny” Q355304) z etykietą i aliasami pl, współrzędnymi P625, ujściem P403, artykułem plwiki
i zdjęciem P18; do tego elementy wskazane tagiem ``wikidata`` w OSM spoza tej listy i cele P403 (rekurencyjnie:
zagraniczne rzeki, jeziora, zalewy, morza). Wynik w ``work/wikidata/wikidata.json`` (ważny 30 dni; ``--offline``
używa tylko pamięci podręcznej).

Dopasowanie (``pre_chain``):

1. tag ``wikidata`` z relacji albo odcinków OSM (najdłuższy; tag relacji wygrywa);
2. bez tagu: nazwa cieku (albo inna nazwa z OSM) = etykieta lub alias pl **i** punkt P625 ≤ 2 km od całej
   geometrii cieku; kilku kandydatów → wygrywa jedyny, którego P403 zgadza się z ujściem cieku z OSM; dalej
   niejednoznaczne → bez QID.

P403 → ``add_mouth_hint(..., mode="fallback")`` – tylko dla cieków bez ujścia z OSM albo uchodzących do
bezimiennego kikuta, który nigdzie nie dochodzi (ręczne poprawki i tak wygrywają; wskazówka tworząca pętlę jest
odrzucana). Jeziora, zalewy i zatoki w P403 są pomijane (konwencja 1 listy testowej): idziemy dalej po ich P403/
P201 (odpływ) aż do cieku albo morza. Rzeki zagraniczne bez geometrii stają się ciekami ``foreign``.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from collections import defaultdict
from pathlib import Path
from urllib.parse import unquote

import numpy as np
import shapely

from ..courses import _NAME_SPLIT
from ..network import norm_name
from ..topology import SEA_BALTIC, SEA_BLACK, SEA_NORTH
from .http import Client

WATERCOURSE = "Q355304"
POLAND = "Q36"
SEAS = {"Q545": SEA_BALTIC, "Q1693": SEA_NORTH, "Q166": SEA_BLACK}
MATCH_M = 2000.0
MAX_AGE_DAYS = 30
BATCH = 400
CACHE_NAME = "wikidata.json"

Q_CLASSES = f"SELECT ?c WHERE {{ ?c wdt:P279* wd:{WATERCOURSE} }}"
Q_ITEMS = f"SELECT DISTINCT ?item WHERE {{ ?item wdt:P17 wd:{POLAND}; wdt:P31/wdt:P279* wd:{WATERCOURSE} . }}"
DETAIL = {
    "base": 'OPTIONAL { ?item rdfs:label ?label FILTER(LANG(?label)="pl") } '
            'OPTIONAL { ?a schema:about ?item; schema:isPartOf <https://pl.wikipedia.org/>; schema:name ?plwiki } '
            'OPTIONAL { ?item wdt:P18 ?image }',
    "aliases": '?item skos:altLabel ?alias FILTER(LANG(?alias)="pl")',
    "coords": "?item p:P625 ?st . ?st ps:P625 ?coord ; wikibase:rank ?rank FILTER(?rank != wikibase:DeprecatedRank)",
    "mouths": "?item p:P403 ?st . ?st ps:P403 ?mouth ; wikibase:rank ?rank FILTER(?rank != wikibase:DeprecatedRank)",
    "classes": "?item wdt:P31 ?cls",
    "outflows": "?item wdt:P201 ?out",
    "country": "?item wdt:P17 ?country",
}
_POINT = re.compile(r"Point\(([-\d.eE]+) ([-\d.eE]+)\)")


def _qid(uri: str) -> str:
    return uri.rsplit("/", 1)[-1]


def _empty() -> dict:
    return {"label": None, "aliases": [], "coords": [], "mouths": [], "preferred_mouths": [], "plwiki": None,
            "image": None, "classes": [], "outflows": [], "countries": []}


def fetch_details(client: Client, qids: list[str], log=print) -> dict[str, dict]:
    out = {q: _empty() for q in qids}
    for i in range(0, len(qids), BATCH):
        vals = " ".join("wd:" + q for q in qids[i:i + BATCH])
        for kind, body in DETAIL.items():
            for r in client.sparql(f"SELECT * WHERE {{ VALUES ?item {{ {vals} }} {body} }}"):
                e = out[_qid(r["item"])]
                if kind == "base":
                    e["label"] = e["label"] or r.get("label")
                    e["plwiki"] = e["plwiki"] or r.get("plwiki")
                    if r.get("image") and not e["image"]:
                        # http://commons.wikimedia.org/wiki/Special:FilePath/Nazwa%20pliku.jpg → nazwa pliku
                        e["image"] = unquote(r["image"].rsplit("/", 1)[-1])
                elif kind == "aliases":
                    if r["alias"] not in e["aliases"]:
                        e["aliases"].append(r["alias"])
                elif kind == "coords":
                    m = _POINT.match(r["coord"])
                    if not m:
                        continue
                    lat, lon = float(m.group(2)), float(m.group(1))
                    if (lat, lon) != (0.0, 0.0) and [lat, lon] not in e["coords"]:  # 0,0 = brak
                        e["coords"].append([lat, lon])
                elif kind == "mouths":
                    q = _qid(r["mouth"])
                    if q not in e["mouths"]:
                        e["mouths"].append(q)
                    if r["rank"].endswith("PreferredRank") and q not in e["preferred_mouths"]:
                        e["preferred_mouths"].append(q)
                elif kind == "classes":
                    e["classes"].append(_qid(r["cls"]))
                elif kind == "outflows":
                    e["outflows"].append(_qid(r["out"]))
                elif kind == "country":
                    e["countries"].append(_qid(r["country"]))
        log(f"wikidata: szczegóły {min(i + BATCH, len(qids))}/{len(qids)}")
    return out


def _save(path: Path, cache: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def load(work: Path, extra_qids: set[str], offline: bool = False, refresh: bool = False, client: Client | None = None,
         log=print, extra_names: set[str] = frozenset()) -> dict | None:
    """Pamięć podręczna ``work/wikidata/wikidata.json``: {fetched_at, classes, items, poland, by_label}.

    ``extra_names``: nazwy cieków bez QID, których łańcuch urywa się w Polsce – szukamy ich po etykiecie pl także
    wśród cieków bez ``P17 = Q36`` (np. Rominta ma w Wikidata tylko Rosję)."""
    path = work / "wikidata" / CACHE_NAME
    cache = None
    if path.exists():
        cache = json.loads(path.read_text(encoding="utf-8"))
        age = dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(cache["fetched_at"])
        if (age.days > MAX_AGE_DAYS or refresh) and not offline:
            log(f"wikidata: pamięć podręczna z {cache['fetched_at']} – pobieram od nowa")
            cache = None
    if cache is None:
        if offline:
            log("wikidata: brak pamięci podręcznej, tryb offline – pomijam")
            return None
        client = client or Client(log=log)
        classes = sorted({_qid(r["c"]) for r in client.sparql(Q_CLASSES)})
        poland = sorted({_qid(r["item"]) for r in client.sparql(Q_ITEMS)})
        log(f"wikidata: {len(poland)} cieków w Polsce, {len(classes)} klas „ciek wodny”")
        cache = {"fetched_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                 "classes": classes, "poland": poland, "items": fetch_details(client, poland, log)}
        _save(path, cache)
    changed = False
    by_label = cache.setdefault("by_label", {})
    names = sorted(n for n in extra_names if n not in by_label)
    if names and not offline:
        client = client or Client(log=log)
        classes = set(cache["classes"])
        for i in range(0, len(names), 100):
            part = names[i:i + 100]
            vals = " ".join(json.dumps(n, ensure_ascii=False) + "@pl" for n in part)
            found: dict[str, list[str]] = {n: [] for n in part}
            # klasa sprawdzana tu, nie w SPARQL (P279* przy popularnych etykietach przekracza limit czasu)
            for r in client.sparql(f"SELECT ?item ?name ?cls WHERE {{ VALUES ?name {{ {vals} }} "
                                   f"?item rdfs:label ?name ; wdt:P31 ?cls . }}"):
                q = _qid(r["item"])
                if _qid(r["cls"]) in classes and q not in found.setdefault(r["name"], []):
                    found[r["name"]].append(q)
            by_label.update(found)
        changed = True
        log(f"wikidata: wyszukanie po etykiecie {len(names)} nazw")
    # dociągnięcie brakujących: tagi OSM spoza listy, wyniki po etykiecie i cele P403/P201 (do 6 poziomów)
    want = set(extra_qids) | {q for n in extra_names for q in by_label.get(n, [])}
    for _ in range(7):
        missing = sorted(q for q in want if q not in cache["items"])
        if missing and not offline:
            client = client or Client(log=log)
            cache["items"].update(fetch_details(client, missing, log))
            changed = True
        want = {t for q in cache["items"] for t in cache["items"][q]["mouths"] + cache["items"][q]["outflows"]}
        if all(q in cache["items"] for q in want) or offline:
            break
    if changed or not path.exists():
        _save(path, cache)
    return cache


# --------------------------------------------------------------------------------------------------
def _name_keys(*names: str | None) -> set[str]:
    out = set()
    for n in names:
        for part in [n] + _NAME_SPLIT.split(n or ""):
            k = norm_name(part)
            if k:
                out.add(k)
    return out


class Resolver:
    """Cel P403 → id cieku / kod morza, z pominięciem jezior, zalewów i zatok."""

    def __init__(self, items: dict, classes: set[str]):
        self.items, self.classes = items, classes

    def is_watercourse(self, q: str) -> bool:
        return bool(self.classes & set(self.items.get(q, {}).get("classes", [])))

    def mouths(self, q: str) -> list[str]:
        e = self.items.get(q) or {}
        return e.get("preferred_mouths") or e.get("mouths") or []

    def resolve(self, q: str, depth: int = 0, seen: frozenset = frozenset()) -> set:
        """Zbiór możliwych celów: QID cieku albo kod morza (int). Pusty = nie wiadomo."""
        if q in SEAS:
            return {SEAS[q]}
        if q in seen or depth > 6:
            return set()
        if self.is_watercourse(q):
            return {q}
        e = self.items.get(q) or {}
        nxt = self.mouths(q) or e.get("outflows") or []
        out: set = set()
        for t in nxt:
            out |= self.resolve(t, depth + 1, seen | {q})
        return out


def course_geoms(ctx, cids) -> dict[int, object]:
    return {cid: shapely.multilinestrings([shapely.linestrings(a) for a in ctx.course_lines_xy(cid)])
            for cid in cids}


def match(ctx, items: dict, poland: set[str], to_xy, log=print, only: set[int] | None = None,
          ) -> dict[int, tuple[str, str]]:
    """id cieku → (QID, sposób: 'osm' | 'name'). ``poland``: elementy brane pod uwagę przy dopasowaniu po nazwie;
    ``only``: dopasowanie po nazwie tylko dla tych cieków."""
    out: dict[int, tuple[str, str]] = {}
    for c in ctx.iter_courses(named_only=False):
        if c.osm_wikidata:
            q = max(c.osm_wikidata, key=c.osm_wikidata.get).strip()
            if re.fullmatch(r"Q\d+", q):
                out[c.id] = (q, "osm")
    # indeks nazw Wikidata (tylko cieki w Polsce)
    by_name: dict[str, set[str]] = defaultdict(set)
    for q in poland:
        e = items.get(q)
        if not e or not e["coords"]:
            continue
        for k in _name_keys(e["label"], *e["aliases"]):
            by_name[k].add(q)
    pts_xy = {}
    todo = []
    for c in ctx.iter_courses(named_only=True):
        if c.id in out or (only is not None and c.id not in only):
            continue
        cands = set()
        for k in _name_keys(c.name, *c.alt_names):
            cands |= by_name.get(k, set())
        if cands:
            todo.append((c, cands))
    geoms = course_geoms(ctx, [c.id for c, _ in todo])
    ambiguous = 0
    resolver = Resolver(items, set())
    for c, cands in todo:
        g = geoms[c.id]
        near = []
        for q in sorted(cands):
            if q not in pts_xy:
                ll = np.array(items[q]["coords"], dtype=float)
                x, y = to_xy(ll[:, 1], ll[:, 0])
                pts_xy[q] = shapely.points(np.column_stack([x, y]))
            if float(shapely.distance(g, pts_xy[q]).min()) <= MATCH_M:
                near.append(q)
        if len(near) > 1:
            # homonimy: P403 zgodny z ujściem z OSM (QID ujścia albo jego nazwa)
            m = ctx.courses[c.mouth_id] if c.mouth_id is not None and c.mouth_id >= 0 else None
            if m is not None:
                mkeys = _name_keys(m.name, *m.alt_names)
                mq = out.get(m.id, (m.qid, ""))[0]
                fit = []
                for q in near:
                    targets = set(resolver.mouths(q))
                    labels = set()
                    for t in targets:
                        te = items.get(t) or {}
                        labels |= _name_keys(te.get("label"), *te.get("aliases", []))
                    if (mq and mq in targets) or (mkeys & labels):
                        fit.append(q)
                near = fit
            else:
                near = []
            if len(near) != 1:
                ambiguous += 1
        if len(near) == 1:
            out[c.id] = (near[0], "name")
    log(f"wikidata: QID z tagu OSM {sum(v[1] == 'osm' for v in out.values())}, z nazwy i P625 "
        f"{sum(v[1] == 'name' for v in out.values())}, niejednoznacznych {ambiguous}")
    return out


def _dead_stub(ctx, c) -> bool:
    """Ujście z OSM to bezimienny ciek, którego łańcuch nigdzie nie dochodzi (kikut przy granicy itp.)."""
    if c.mouth_id is None or c.mouth_id < 0:
        return False
    ch, sea = ctx.chain(c.id)
    return sea is None and not any(ctx.courses[x].name for x in ch[1:])


def pre_chain(ctx) -> None:
    opts = ctx.options
    if opts.get("no_wikidata"):
        return
    from ..pipeline import transformers
    fwd, _ = transformers()
    osm_tags = {max(c.osm_wikidata, key=c.osm_wikidata.get).strip() for c in ctx.iter_courses() if c.osm_wikidata}
    osm_tags = {q for q in osm_tags if re.fullmatch(r"Q\d+", q)}
    foreign_q = {c.qid for c in ctx.courses if c.foreign and c.qid}
    work, offline = Path(opts.get("work", "work")), bool(opts.get("offline"))
    data = load(work, osm_tags | foreign_q, offline=offline, refresh=bool(opts.get("refresh")), log=ctx.log)
    if data is None:
        return
    items, poland, classes = data["items"], set(data["poland"]), set(data["classes"])
    matched = match(ctx, items, poland, fwd.transform, ctx.log)
    # cieki bez QID, których łańcuch urywa się w Polsce: szukamy po etykiecie także poza P17 = Q36
    broken = {c.id: c.name for c in ctx.iter_courses(named_only=True)
              if c.id not in matched and (c.mouth_id is None or _dead_stub(ctx, c))}
    if broken:
        data = load(work, osm_tags | foreign_q, offline=offline, log=ctx.log, extra_names=set(broken.values()))
        items = data["items"]
        extra = {q for n in broken.values() for q in data.get("by_label", {}).get(n, [])} - poland
        if extra:
            more = match(ctx, items, extra, fwd.transform, ctx.log, only=set(broken))
            matched.update({cid: v for cid, v in more.items() if v[1] == "name" and cid not in matched})
    resolver = Resolver(items, classes)
    for cid, (q, how) in matched.items():
        ctx.set_qid(cid, q)
        e = items.get(q) or {}
        if e.get("plwiki"):
            ctx.set_plwiki_title(cid, e["plwiki"])
        c = ctx.courses[cid]
        # nazwa dwujęzyczna z OSM („Olše / Olza”) → forma polska z Wikidata
        label = e.get("label")
        if label and not c.name and how == "osm":
            ctx.set_name(cid, label, "wikidata")  # bezimienny w OSM, ale z tagiem wikidata
        elif label and c.name and norm_name(label) != norm_name(c.name) and _NAME_SPLIT.search(c.name) \
                and norm_name(label) in _name_keys(*_NAME_SPLIT.split(c.name)):
            ctx.set_name(cid, label, "wikidata")
    # P403 → wskazówki ujść
    qid_course: dict[str, int] = {}
    for c in sorted(ctx.courses, key=lambda c: c.length_m):
        if c.qid:
            qid_course[c.qid] = c.id

    def target_course(q: str) -> int | None:
        """QID cieku → id (cieki zagraniczne bez geometrii tworzymy z etykiety)."""
        if q in qid_course:
            return qid_course[q]
        e = items.get(q) or {}
        if not e.get("label") or POLAND in e.get("countries", []):
            return None  # polski ciek bez geometrii w OSM – nie zgadujemy
        cid = ctx.add_foreign_course(e["label"], q)
        qid_course[q] = cid
        for t in resolve_one(q):
            ctx.add_mouth_hint(cid, t, source="p403", mode="fallback", note=f"P403 {q}")
        return cid

    def resolve_one(q: str) -> list:
        res = set()
        for m in resolver.mouths(q):
            res |= resolver.resolve(m)
        if len(res) != 1:
            # kilka celów: morze + ciek → ciek (np. Odra: Bałtyk i Zalew Szczeciński → morze); inaczej nic
            seas = {t for t in res if isinstance(t, int)}
            rivers = res - seas
            if len(seas) == 1 and not rivers:
                res = seas
            else:
                return []
        t = next(iter(res))
        if isinstance(t, int):
            return [t]
        cid = target_course(t)
        return [] if cid is None else [cid]

    n_hint = n_none = 0
    stats = defaultdict(int)
    for cid, (q, _) in matched.items():
        c = ctx.courses[cid]
        if c.mouth_id is not None and not _dead_stub(ctx, c):
            continue
        targets = resolve_one(q)
        if not targets:
            n_none += 1
            continue
        mode = "override" if c.mouth_id is not None else "fallback"
        ctx.add_mouth_hint(cid, targets[0], source="p403", mode=mode, note=f"P403 {q}")
        stats[mode] += 1
        n_hint += 1
    ctx.shared["wikidata"] = data
    ctx.add_source("wikidata", name="Wikidata", license="CC0 1.0", attribution="Wikidata (CC0)")
    ctx.log(f"wikidata: wskazówki P403 {n_hint} ({dict(stats)}), bez rozstrzygniętego P403 {n_none}, "
            f"cieków zagranicznych z P403 {sum(1 for c in ctx.courses if c.foreign and c.name_source == 'wikidata')}")

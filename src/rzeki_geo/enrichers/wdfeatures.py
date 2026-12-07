"""Wikidata (CC0) i infoboks plwiki dla wód stojących, zapór, źródeł i wodospadów (schemat 2).

Projekt jezior § 2.3 i § 4.7, projekt źródeł § 2.5. Pamięć podręczna ``work/wikidata/features.json`` (ważna
30 dni, ``--offline`` – tylko pamięć podręczna, ``--refresh`` – od nowa). User-Agent i przerwy jak w ``wikidata``.

Zawartość pamięci podręcznej:

* ``classes``: domknięcia ``P279*`` klas: ``water`` (jezioro Q23397, zbiornik zaporowy Q131681, staw Q3253281
  i Q12719646, laguna Q187223, starorzecze Q209333), ``spring`` (źródło Q124714 – z wywierzyskiem),
  ``waterfall`` (Q34038);
* ``poland``: elementy z ``P17 = Q36`` tych klas (kandydaci dopasowania bez tagu OSM);
* ``items``: szczegóły elementów – etykieta i aliasy pl, P625, P31, artykuł plwiki, P18, P2046 (m², znormalizowane),
  P2048 (m), rok z P571 i P1619, P4792 (zapora), P4661 (zbiornik zaporowy), P201, P177; ``have`` – pobrane grupy;
* ``dam_links``: pary (zapora, zbiornik) z ``P4661`` dla zbiorników w Polsce.

Infoboks plwiki „Zbiornik infobox” (D13): ``work/wikipedia/infobox.json`` – tylko pola ``data uruchomienia``
i ``wysokość zapory`` (same liczby, bez tekstu; podpis „wg Wikipedii (CC BY-SA 4.0)” z linkiem do artykułu).
"""
from __future__ import annotations

import datetime as dt
import json
import re
import time
import urllib.parse
from pathlib import Path
from urllib.parse import unquote

from .http import Client

MAX_AGE_DAYS = 30
BATCH = 300
CACHE = "features.json"
POLAND = "Q36"
ROOTS = {
    "water": ("Q23397", "Q131681", "Q3253281", "Q12719646", "Q187223", "Q209333"),
    "spring": ("Q124714",),
    "waterfall": ("Q34038",),
}
DAM_RESERVOIR = "Q131681"
_POINT = re.compile(r"Point\(([-\d.eE]+) ([-\d.eE]+)\)")

# grupy szczegółów: nazwa → treść zapytania (``?item`` z VALUES)
GROUPS = {
    "base": 'OPTIONAL { ?item rdfs:label ?label FILTER(LANG(?label)="pl") } '
            'OPTIONAL { ?a schema:about ?item; schema:isPartOf <https://pl.wikipedia.org/>; schema:name ?plwiki } '
            'OPTIONAL { ?item wdt:P18 ?image }',
    "aliases": '?item skos:altLabel ?alias FILTER(LANG(?alias)="pl")',
    "coords": "?item p:P625 ?st . ?st ps:P625 ?coord ; wikibase:rank ?rank FILTER(?rank != wikibase:DeprecatedRank)",
    "classes": "?item wdt:P31 ?cls",
    "area": "?item p:P2046/psn:P2046/wikibase:quantityAmount ?area",
    "height": "?item p:P2048/psn:P2048/wikibase:quantityAmount ?height",
    "years": "{ ?item wdt:P571 ?inception } UNION { ?item wdt:P1619 ?service }",
    "links": "{ ?item wdt:P4792 ?dam } UNION { ?item wdt:P4661 ?res } UNION { ?item wdt:P201 ?out } "
             "UNION { ?item wdt:P177 ?cross }",
}
LIST_GROUPS = ("base", "aliases", "coords", "classes")
ALL_GROUPS = tuple(GROUPS)


def _qid(uri: str) -> str:
    return uri.rsplit("/", 1)[-1]


def _year(v: str | None) -> int | None:
    m = re.match(r"^\+?(\d{4})-", v or "")
    return int(m.group(1)) if m else None


def _empty() -> dict:
    return {"label": None, "aliases": [], "coords": [], "classes": [], "plwiki": None, "image": None,
            "area_m2": None, "height_m": None, "inception": None, "service": None, "dams": [], "reservoirs": [],
            "outflows": [], "crosses": [], "have": []}


def fetch(client: Client, items: dict, qids: list[str], groups=ALL_GROUPS, log=print) -> int:
    """Dociąga brakujące grupy szczegółów dla ``qids`` do ``items`` (w miejscu). Zwraca liczbę zapytań."""
    nq = 0
    for g in groups:
        todo = sorted(q for q in qids if g not in items.setdefault(q, _empty())["have"])
        for i in range(0, len(todo), BATCH):
            part = todo[i:i + BATCH]
            vals = " ".join("wd:" + q for q in part)
            rows = client.sparql(f"SELECT * WHERE {{ VALUES ?item {{ {vals} }} {GROUPS[g]} }}")
            nq += 1
            for r in rows:
                e = items[_qid(r["item"])]
                if g == "base":
                    e["label"] = e["label"] or r.get("label")
                    e["plwiki"] = e["plwiki"] or r.get("plwiki")
                    if r.get("image") and not e["image"]:
                        e["image"] = unquote(r["image"].rsplit("/", 1)[-1])
                elif g == "aliases":
                    if r["alias"] not in e["aliases"]:
                        e["aliases"].append(r["alias"])
                elif g == "coords":
                    m = _POINT.match(r["coord"])
                    if m:
                        ll = [float(m.group(2)), float(m.group(1))]
                        if ll != [0.0, 0.0] and ll not in e["coords"]:
                            e["coords"].append(ll)
                elif g == "classes":
                    c = _qid(r["cls"])
                    if c not in e["classes"]:
                        e["classes"].append(c)
                elif g == "area":
                    v = float(r["area"])
                    e["area_m2"] = v if e["area_m2"] is None else max(e["area_m2"], v)
                elif g == "height":
                    v = float(r["height"])
                    e["height_m"] = v if e["height_m"] is None else max(e["height_m"], v)
                elif g == "years":
                    for k in ("inception", "service"):
                        y = _year(r.get(k))
                        if y and (e[k] is None or y < e[k]):
                            e[k] = y
                elif g == "links":
                    for k, f in (("dam", "dams"), ("res", "reservoirs"), ("out", "outflows"), ("cross", "crosses")):
                        if r.get(k):
                            q = _qid(r[k])
                            if q not in e[f]:
                                e[f].append(q)
            for q in part:
                items[q]["have"].append(g)
            if len(todo) > BATCH:
                log(f"wdfeatures: {g} {min(i + BATCH, len(todo))}/{len(todo)}")
    return nq


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


class Features:
    """Pamięć podręczna Wikidata dla wód, zapór i punktów; ``ensure`` dociąga brakujące elementy."""

    def __init__(self, work: Path, offline: bool = False, refresh: bool = False, log=print):
        self.path = Path(work) / "wikidata" / CACHE
        self.offline = offline
        self.log = log
        self.client: Client | None = None
        self.data: dict | None = None
        self.queries = 0
        if self.path.exists():
            d = json.loads(self.path.read_text(encoding="utf-8"))
            age = dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(d["fetched_at"])
            if (age.days > MAX_AGE_DAYS or refresh) and not offline:
                log(f"wdfeatures: pamięć podręczna z {d['fetched_at']} – pobieram od nowa")
            else:
                self.data = d
        if self.data is None and not offline:
            self._fetch_lists()

    @property
    def ok(self) -> bool:
        return self.data is not None

    def _cl(self) -> Client:
        if self.client is None:
            self.client = Client(log=self.log)
        return self.client

    def _fetch_lists(self) -> None:
        c = self._cl()
        classes, poland = {}, {}
        for kind, roots in ROOTS.items():
            cls = set()
            for r in roots:
                cls |= {_qid(x["c"]) for x in c.sparql(f"SELECT ?c WHERE {{ ?c wdt:P279* wd:{r} }}")}
                self.queries += 1
            classes[kind] = sorted(cls)
            items = set()
            cl = sorted(cls)
            for i in range(0, len(cl), 150):
                vals = " ".join("wd:" + q for q in cl[i:i + 150])
                items |= {_qid(x["item"]) for x in c.sparql(
                    f"SELECT DISTINCT ?item WHERE {{ VALUES ?c {{ {vals} }} ?item wdt:P31 ?c ; wdt:P17 wd:{POLAND} . }}")}
                self.queries += 1
            poland[kind] = sorted(items)
            self.log(f"wdfeatures: {kind}: {len(cls)} klas, {len(items)} elementów w Polsce")
        links = c.sparql(f"SELECT ?dam ?res WHERE {{ ?dam wdt:P4661 ?res . ?res wdt:P17 wd:{POLAND} . }}")
        self.queries += 1
        self.data = {"fetched_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                     "classes": classes, "poland": poland, "items": {},
                     "dam_links": sorted({(_qid(r["dam"]), _qid(r["res"])) for r in links})}
        allq = sorted({q for v in poland.values() for q in v})
        self.queries += fetch(c, self.data["items"], allq, LIST_GROUPS, self.log)
        _save(self.path, self.data)

    def ensure(self, qids, groups=ALL_GROUPS) -> None:
        if not self.ok:
            return
        qids = sorted({q for q in qids if q and re.fullmatch(r"Q\d+", q)})
        items = self.data["items"]
        missing = [q for q in qids if any(g not in items.get(q, {}).get("have", []) for g in groups)]
        if not missing:
            return
        if self.offline:
            for q in missing:
                items.setdefault(q, _empty())
            return
        self.queries += fetch(self._cl(), items, missing, groups, self.log)
        _save(self.path, self.data)

    def item(self, q: str | None) -> dict:
        if not q or not self.ok:
            return {}
        return self.data["items"].get(q) or {}

    def classes(self, kind: str) -> set[str]:
        return set(self.data["classes"].get(kind, [])) if self.ok else set()

    def poland(self, kind: str) -> list[str]:
        return list(self.data["poland"].get(kind, [])) if self.ok else []

    def is_class(self, q: str, kind: str) -> bool:
        return bool(self.classes(kind) & set(self.item(q).get("classes", [])))

    def dam_links(self) -> list[tuple[str, str]]:
        return [tuple(x) for x in self.data.get("dam_links", [])] if self.ok else []


# --- infoboks plwiki „Zbiornik infobox” (D13) -------------------------------------------------------
API = "https://pl.wikipedia.org/w/api.php"
INFOBOX_MAX_AGE_S = MAX_AGE_DAYS * 86400
_YEAR = re.compile(r"(?<!\d)(1[6-9]\d\d|20[0-4]\d)(?!\d)")
_NUM = re.compile(r"(\d+(?:[.,]\d+)?)")


def _template(text: str, name: str) -> str | None:
    m = re.search(r"\{\{\s*" + name.replace(" ", r"[ _]") + r"\s*\|", text, re.I)
    if not m:
        return None
    i, depth = m.start(), 0
    while i < len(text):
        if text.startswith("{{", i):
            depth += 1
            i += 2
        elif text.startswith("}}", i):
            depth -= 1
            i += 2
            if depth == 0:
                return text[m.start():i]
        else:
            i += 1
    return None


def parse_infobox(text: str) -> dict:
    """Pola ``data uruchomienia`` (rok) i ``wysokość zapory`` (m) z szablonu „Zbiornik infobox”."""
    tpl = _template(text or "", "Zbiornik infobox")
    if not tpl:
        return {}
    body = tpl[2:-2]
    # parametry najwyższego poziomu (bez zagnieżdżonych szablonów i linków)
    parts, depth, cur = [], 0, []
    i = 0
    while i < len(body):
        two = body[i:i + 2]
        if two in ("{{", "[["):
            depth += 1
            cur.append(two)
            i += 2
            continue
        if two in ("}}", "]]"):
            depth -= 1
            cur.append(two)
            i += 2
            continue
        if body[i] == "|" and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(body[i])
        i += 1
    parts.append("".join(cur))
    fields = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            fields[" ".join(k.split()).lower()] = v.strip()
    out = {}
    v = re.sub(r"<ref[^>]*/>|<ref.*?</ref>|<!--.*?-->", "", fields.get("data uruchomienia", ""), flags=re.S)
    years = _YEAR.findall(v)
    if years and len(set(years)) == 1:   # zakres lat albo kilka dat → bez roku
        out["year"] = int(years[0])
    v = re.sub(r"<ref[^>]*/>|<ref.*?</ref>|<!--.*?-->", "", fields.get("wysokość zapory", ""), flags=re.S)
    m = _NUM.search(v)
    if m and not re.search(r"\d\s*[-–]\s*\d", v):
        h = float(m.group(1).replace(",", "."))
        if 0 < h < 300:
            out["height_m"] = h
    return out


def infoboxes(titles: list[str], work: Path, offline: bool, log=print) -> dict[str, dict]:
    """tytuł → {year?, height_m?, revision} (pamięć podręczna ``work/wikipedia/infobox.json``)."""
    path = Path(work) / "wikipedia" / "infobox.json"
    cache = {}
    if path.exists():
        now = time.time()
        cache = {k: v for k, v in json.loads(path.read_text(encoding="utf-8")).items()
                 if now - v.get("fetched_at", 0) < INFOBOX_MAX_AGE_S}
    todo = sorted({t for t in titles if t and t not in cache})
    if todo and not offline:
        client = Client(pause_s=0.5, log=log)
        for i in range(0, len(todo), 40):
            part = todo[i:i + 40]
            j = client.get_json(API, {"action": "query", "format": "json", "formatversion": 2, "redirects": 1,
                                      "prop": "revisions", "rvprop": "content|ids", "rvslots": "main",
                                      "titles": "|".join(part)})
            q = j.get("query", {})
            alias = {}
            for n in q.get("normalized", []) + q.get("redirects", []):
                alias[n["to"]] = alias.get(n["from"], n["from"])
            now = time.time()
            for p in q.get("pages", []):
                name = alias.get(p["title"], p["title"])
                rev = (p.get("revisions") or [{}])[0]
                text = ((rev.get("slots") or {}).get("main") or {}).get("content", "")
                cache[name] = {"fetched_at": now, "revision": rev.get("revid"), **parse_infobox(text)}
            for t in part:
                cache.setdefault(t, {"fetched_at": now})
        _save(path, cache)
        log(f"wdfeatures: infoboksy plwiki {len(todo)} artykułów")
    return {t: cache.get(t, {}) for t in titles if t}


def summaries_and_images(titles: list[str], files: list[str], work: Path, offline: bool, overrides, log=print):
    """Wstępy i zdjęcia tą samą ścieżką (i z tymi samymi filtrami podpisu) co dla cieków."""
    from .wikipedia import fetch_images, fetch_summaries, image_credit
    client = None if offline else Client(pause_s=0.2, log=log)
    sums = fetch_summaries(client, sorted(set(titles)), Path(work) / "wikipedia" / "summaries.json", offline, log) \
        if titles else {}
    imgs = {}
    if files:
        meta = fetch_images(client, sorted(set(files)), Path(work) / "wikipedia" / "images.json", offline, log)
        for f in set(files):
            m = meta.get(f) or {}
            if not m.get("info") or (f in overrides and not overrides[f]):
                continue
            cols, _ = image_credit(m["info"], overrides.get(f))
            if cols:
                imgs[f] = cols
    return sums, imgs


def plwiki_url(title: str) -> str:
    return "https://pl.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_"))

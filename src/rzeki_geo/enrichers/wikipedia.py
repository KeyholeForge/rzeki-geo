"""Krok 4 ETL: wstępy artykułów polskiej Wikipedii i zdjęcia z Wikimedia Commons (``post_chain``).

* Wstęp: REST ``https://pl.wikipedia.org/api/rest_v1/page/summary/{tytuł}`` dla cieków z tytułem plwiki
  (z Wikidata). Zapisujemy tekst, tytuł i numer rewizji – podpis CC BY-SA 4.0 („Fragment artykułu »X«,
  autorzy: współtwórcy Wikipedii, licencja CC BY-SA 4.0”) składa aplikacja. Strony ujednoznaczniające pomijamy.
* Zdjęcie: plik z P18; ``extmetadata`` z Commons. Pokazujemy tylko pliki, których warunki licencji umiemy
  spełnić: domena publiczna, CC0, CC BY / CC BY-SA (każda wersja) i {{Attribution}}; odrzucamy pliki niewolne,
  z ograniczeniami (wizerunek, znak towarowy), bez autora, gdy jest wymagany, i z nieczytelnym autorstwem
  (> 100 znaków). Adresy e-mail wycinamy z podpisu. Miniatura 960 px bez kadrowania. Opcjonalny plik
  ``--image-overrides`` (``file,author``; pusty autor = nie pokazywać) pozwala ręcznie poprawić podpis.

Pamięć podręczna: ``work/wikipedia/summaries.json`` i ``images.json`` (ważne 30 dni). Logika licencji jest
przeniesiona z modułu ``enrich`` backendu aplikacji (ten sam podpis zdjęć w całej aplikacji).
"""
from __future__ import annotations

import csv
import json
import re
import time
import urllib.parse
from html import unescape
from pathlib import Path

from .http import Client

SUMMARY_API = "https://pl.wikipedia.org/api/rest_v1/page/summary/"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
THUMB_WIDTH = 960
EXTMETADATA = ("ObjectName", "Artist", "Attribution", "AttributionRequired", "License", "LicenseShortName",
               "LicenseUrl", "NonFree", "Restrictions")
MAX_AUTHOR = 100
MAX_AGE_S = 30 * 86400
ASSUMED = re.compile(r"^No machine-readable author provided\.\s*(.+?)\s+assumed \(based on copyright claims\)\.?$")


# --- licencje zdjęć (jak w backendzie) --------------------------------------------------------------
def _text(html: str | None) -> str:
    """Pole extmetadata (HTML) → zwykły tekst."""
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html or "")).split())


def license_ok(code: str, short: str) -> bool:
    code = code.strip().lower()
    if code in ("pd", "cc0"):
        return True
    if code.startswith("cc-by-") and "-nc" not in code and "-nd" not in code:
        return True
    return short.strip().lower() == "attribution"


def _tidy(author: str) -> str:
    author = re.sub(r"\s*(e-?mail:?\s*)?[\w.+-]+@[\w-]+\.[\w.-]+", "", author, flags=re.I)
    author = re.sub(r"\s*This image was created with .*$", "", author)
    author = re.sub(r"\(\s+", "(", re.sub(r"\s+([),.])", r"\1", author))
    return author.strip(" ,;")


def author_of(em: dict) -> str:
    att = _text(em.get("Attribution"))
    if att:
        return _tidy(re.sub(r"^I\s*,\s*", "", att))
    art = _text(em.get("Artist"))
    m = ASSUMED.match(art)
    return _tidy(m.group(1) if m else art)


def image_credit(info: dict, author: str | None = None) -> tuple[dict | None, str | None]:
    """imageinfo z Commons → (zdjęcie z podpisem, None) albo (None, powód odrzucenia)."""
    em = {k: (v or {}).get("value", "") for k, v in (info.get("extmetadata") or {}).items()}
    code, short = str(em.get("License", "")), _text(em.get("LicenseShortName"))
    if _text(em.get("NonFree")).lower() not in ("", "false"):
        return None, "plik niewolny"
    if _text(em.get("Restrictions")):
        return None, f"ograniczenia: {_text(em.get('Restrictions'))}"
    if not license_ok(code, short):
        return None, f"licencja: {short or code or 'brak'}"
    author = author or author_of(em)
    if len(author) > MAX_AUTHOR:
        return None, "nieczytelny autor"
    required = _text(em.get("AttributionRequired")).lower()
    if not author and (required == "true" or (required == "" and code.lower() not in ("pd", "cc0"))):
        return None, "brak autora"
    url = info.get("thumburl") or info.get("url")
    if not url or not info.get("descriptionurl"):
        return None, "brak adresu"
    return {
        "url": url.split("?", 1)[0],
        "width": info.get("thumbwidth") or info.get("width"),
        "height": info.get("thumbheight") or info.get("height"),
        "page": info["descriptionurl"],
        "title": _text(em.get("ObjectName")) or None,
        "author": author or None,
        "license": "domena publiczna" if code.lower() == "pd" else (short or code),
        "license_url": _text(em.get("LicenseUrl")) or None,
    }, None


def image_overrides(path: Path | None) -> dict[str, str]:
    if not path or not Path(path).exists():
        return {}
    with open(path, encoding="utf-8") as f:
        reader = csv.DictReader(line for line in f if line.strip() and not line.startswith("#"))
        return {r["file"].strip(): (r.get("author") or "").strip() for r in reader}


# --- pamięć podręczna ---------------------------------------------------------------------------------
def _load(path: Path) -> dict:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    now = time.time()
    return {k: v for k, v in data.items() if now - v.get("fetched_at", 0) < MAX_AGE_S}


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def fetch_summaries(client: Client | None, titles: list[str], cache_path: Path, offline: bool, log=print) -> dict:
    cache = _load(cache_path)
    todo = [t for t in titles if t not in cache]
    if todo and not offline:
        client = client or Client(log=log)
        log(f"wikipedia: pobieram {len(todo)} wstępów (w pamięci {len(cache)})")
        for i, t in enumerate(todo, 1):
            status, _, body = client.get(SUMMARY_API + urllib.parse.quote(t.replace(" ", "_"), safe=""))
            if status not in (200, 404):
                continue  # błąd przejściowy – nie zapamiętujemy, spróbujemy przy następnej budowie
            rec = {"fetched_at": time.time()}
            if status == 200:
                j = json.loads(body)
                if j.get("type") != "disambiguation" and j.get("extract"):
                    rev = j.get("revision")
                    rec.update(text=j["extract"], title=j.get("title") or t,
                               revision=int(rev) if rev and str(rev).isdigit() else None)
            cache[t] = rec
            if i % 100 == 0:
                _save(cache_path, cache)
                if i % 500 == 0:
                    log(f"wikipedia: {i}/{len(todo)}")
        _save(cache_path, cache)
    return cache


def fetch_images(client: Client | None, files: list[str], cache_path: Path, offline: bool, log=print) -> dict:
    """plik → {"info": imageinfo} albo {"missing": True}."""
    cache = _load(cache_path)
    todo = sorted({f for f in files if f not in cache})
    if todo and not offline:
        client = client or Client(log=log)
        for i in range(0, len(todo), 50):
            part = todo[i:i + 50]
            j = client.get_json(COMMONS_API, {
                "action": "query", "format": "json", "formatversion": 2, "redirects": 1,
                "prop": "imageinfo", "iiprop": "url|size|extmetadata", "iiurlwidth": THUMB_WIDTH,
                "iiextmetadatafilter": "|".join(EXTMETADATA), "titles": "|".join("File:" + f for f in part)})
            q = j.get("query", {})
            alias: dict[str, str] = {}
            for n in q.get("normalized", []):
                alias[n["to"]] = n["from"]
            for rd in q.get("redirects", []):
                alias[rd["to"]] = alias.get(rd["from"], rd["from"])
            now = time.time()
            for p in q.get("pages", []):
                name = alias.get(p["title"], p["title"]).removeprefix("File:")
                info = (p.get("imageinfo") or [None])[0]
                cache[name] = {"fetched_at": now, **({"info": info} if info and not p.get("missing")
                                                     else {"missing": True})}
            for f in part:
                cache.setdefault(f, {"fetched_at": now, "missing": True})
        _save(cache_path, cache)
        log(f"wikipedia: metadane {len(todo)} zdjęć z Commons")
    return cache


def post_chain(ctx) -> None:
    opts = ctx.options
    if opts.get("no_wikipedia"):
        return
    work = Path(opts.get("work", "work"))
    offline = bool(opts.get("offline"))
    by_title: dict[str, list[int]] = {}
    for c in ctx.courses:
        if c.plwiki_title and c.key:
            by_title.setdefault(c.plwiki_title, []).append(c.id)
    if not by_title:
        return
    client = None if offline else Client(pause_s=0.2, log=ctx.log)
    sums = fetch_summaries(client, sorted(by_title), work / "wikipedia" / "summaries.json", offline, ctx.log)
    n = 0
    for t, cids in by_title.items():
        s = sums.get(t) or {}
        if s.get("text"):
            for cid in cids:
                ctx.set_summary(cid, s["text"], s.get("title") or t, s.get("revision"))
                n += 1
    ctx.log(f"wikipedia: wstępy dla {n} cieków ({len(by_title)} artykułów)")
    if n:
        ctx.add_source("wikipedia", name="Wikipedia (pl)", license="CC BY-SA 4.0",
                       attribution="Fragmenty artykułów polskiej Wikipedii, autorzy: współtwórcy Wikipedii, "
                                   "licencja CC BY-SA 4.0")

    # zdjęcia (P18)
    wd = ctx.shared.get("wikidata")
    if not wd or opts.get("no_images"):
        return
    files: dict[str, list[int]] = {}
    for c in ctx.courses:
        img = (wd["items"].get(c.qid) or {}).get("image") if c.qid and c.key else None
        if img:
            files.setdefault(img, []).append(c.id)
    if not files:
        return
    meta = fetch_images(client, list(files), work / "wikipedia" / "images.json", offline, ctx.log)
    manual = image_overrides(opts.get("image_overrides"))
    ok = rejected = 0
    for f, cids in files.items():
        m = meta.get(f) or {}
        if not m.get("info") or (f in manual and not manual[f]):
            rejected += 1
            continue
        cols, _reason = image_credit(m["info"], manual.get(f))
        if not cols:
            rejected += 1
            continue
        ok += 1
        for cid in cids:
            ctx.set_image(cid, cols)
    ctx.log(f"wikipedia: zdjęcia {ok} plików z podpisem, odrzuconych {rejected}")
    if ok:
        ctx.add_source("commons", name="Wikimedia Commons", license="per plik (PD, CC0, CC BY, CC BY-SA)",
                       attribution="podpis przy każdym zdjęciu")


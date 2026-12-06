"""Minimalny klient HTTP (stdlib) dla Wikidata, Wikipedii i Commons.

Ogólny User-Agent z adresem projektu (zasady Wikimedia), bez danych osobowych. Odstęp między żądaniami
``pause_s`` i ponawianie przy 429/503 z poszanowaniem ``Retry-After``.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request

from .. import __version__

USER_AGENT = f"rzeki-geo/{__version__} (+https://cotuplynie.pl)"
SPARQL_PAUSE_S = 1.0


class Client:
    def __init__(self, pause_s: float = 0.1, log=print):
        self.pause_s = pause_s
        self.log = log
        self._last = 0.0

    def get(self, url: str, params: dict | None = None, *, accept: str = "application/json",
            timeout: float = 120, data: bytes | None = None) -> tuple[int, dict, bytes]:
        if params:
            url += "?" + urllib.parse.urlencode(params)
        for attempt in range(6):
            wait = self._last + self.pause_s - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            req = urllib.request.Request(url, data=data, headers={
                "User-Agent": USER_AGENT, "Accept": accept, "Accept-Encoding": "identity",
                **({"Content-Type": "application/x-www-form-urlencoded"} if data else {})})
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    status, headers, body = r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
            except urllib.error.HTTPError as e:
                status, headers, body = e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt == 5:
                    raise
                self.log(f"http: {type(e).__name__}, ponawiam")
                time.sleep(5 * 2 ** attempt)
                continue
            finally:
                self._last = time.monotonic()
            if status not in (429, 503, 502, 504):
                return status, headers, body
            delay = float(headers.get("retry-after", "") or 0) or 5 * 2 ** attempt
            self.log(f"http: limit/serwer ({status}), czekam {min(delay, 120):.0f} s")
            time.sleep(min(delay, 120))
        return status, headers, body

    def get_json(self, url: str, params: dict | None = None, **kw):
        status, _, body = self.get(url, params, **kw)
        if status >= 400:
            raise RuntimeError(f"HTTP {status} {url[:80]}: {body[:200]!r}")
        return json.loads(body)

    def sparql(self, query: str) -> list[dict]:
        """Zapytanie do query.wikidata.org → lista wierszy {zmienna: wartość (str)}."""
        for attempt in range(4):
            time.sleep(SPARQL_PAUSE_S)  # zasady WDQS: bez serii zapytań
            status, _, body = self.get("https://query.wikidata.org/sparql",
                                       accept="application/sparql-results+json",
                                       data=urllib.parse.urlencode({"query": query}).encode(), timeout=300)
            if status == 500 and b"TimeoutException" in body:
                self.log("SPARQL: przekroczony czas po stronie serwera, ponawiam")
            elif status >= 400:
                raise RuntimeError(f"SPARQL HTTP {status}: {body[:300]!r}")
            else:
                try:
                    res = json.loads(body)
                    return [{k: v["value"] for k, v in b.items()} for b in res["results"]["bindings"]]
                except (json.JSONDecodeError, KeyError):
                    self.log("SPARQL: urwana odpowiedź, ponawiam")  # WDQS potrafi uciąć strumień wyniku
            time.sleep(30 * (attempt + 1))
        raise RuntimeError("SPARQL: brak poprawnej odpowiedzi po 4 próbach")

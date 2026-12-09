"""Sieć odcinków (linii OSM ``waterway=*``) w pamięci ETL.

Geometria w układzie metrycznym EPSG:2180 (PUWG 1992), żeby odległości i uproszczenia liczyć w metrach.
Testy budują ``Network`` bezpośrednio z list (``Network.build``), bez PBF.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np

# klasa odcinka: wyższa = ważniejsza (pierwszeństwo przy wyborze następnika i łataniu luk)
KIND_CLASS = {"river": 5, "canal": 4, "stream": 3, "tidal_channel": 3, "drain": 2, "ditch": 1}
# rodzaj w bazie (course.kind) – tidal_channel traktujemy jak strumień
KIND_OUT = {"river": "river", "canal": "canal", "stream": "stream", "tidal_channel": "stream",
            "drain": "drain", "ditch": "ditch"}
KINDS = ("river", "stream", "canal", "ditch", "drain")
KIND_CODE = {k: i for i, k in enumerate(KINDS)}  # do bitów frag.flags

BDOT_SOURCE = "BDOT10k OT_SWRM_L"   # tag ``source`` odcinków z rowów BDOT10k (bdotditch.SOURCE_TAG)

_ws = re.compile(r"\s+")


def norm_name(s: str | None) -> str | None:
    """Klucz porównania nazw: małe litery, pojedyncze spacje."""
    if not s:
        return None
    s = _ws.sub(" ", s).strip().lower()
    return s or None


def way_name(tags: dict) -> str | None:
    n = tags.get("name:pl") or tags.get("name")
    n = _ws.sub(" ", n).strip() if n else None
    return n or None


def is_underground(tags: dict) -> bool:
    t = tags.get("tunnel")
    if t and t != "no":
        return True
    if tags.get("location") in ("underground",):
        return True
    return tags.get("covered") == "yes"


@dataclass
class Network:
    way_id: np.ndarray            # int64[n]
    kind: list[str]               # rodzaj wyjściowy (KINDS)
    cls: np.ndarray               # int8[n] (KIND_CLASS)
    name: list[str | None]
    key: list[str | None]         # norm_name(name)
    nodes: list[np.ndarray]       # id węzłów OSM
    xy: list[np.ndarray]          # (k, 2) metry EPSG:2180
    lonlat: list[np.ndarray] | None
    underground: np.ndarray       # bool[n]
    tags: list[dict]
    length: np.ndarray            # float64[n] [m]
    # źródło nazwy odcinka ('osm' | 'bdot' | None) i identyfikator MPHP z BDOT10k (rozszerzenie ``bdot``)
    name_src: list[str | None] | None = None
    mphp: list[str | None] | None = None
    # odcinek z geometrią z BDOT10k OT_SWRM_L (rowy bez odpowiednika w OSM, #7)
    bdot: np.ndarray | None = None
    # indeks węzłów: posortowane id węzłów → (odcinek, pozycja)
    _nidx: tuple | None = field(default=None, repr=False)

    def __post_init__(self):
        if self.bdot is None:
            self.bdot = np.fromiter((t.get("source") == BDOT_SOURCE for t in self.tags), dtype=bool,
                                    count=len(self.tags))
        if self.name_src is None:
            self.name_src = [("bdot" if b else "osm") if n else None for n, b in zip(self.name, self.bdot)]
        if self.mphp is None:
            self.mphp = [None] * len(self.name)

    def set_name(self, i: int, name: str, source: str) -> None:
        """Nazwa odcinka z innego źródła (przed topologią i budową cieków)."""
        self.name[i] = name
        self.key[i] = norm_name(name)
        self.name_src[i] = source

    def __len__(self) -> int:
        return len(self.way_id)

    @classmethod
    def build(cls, ways: list[dict], transform=None) -> "Network":
        """``ways``: dict z kluczami ``id``, ``tags``, ``nodes`` oraz ``xy`` (metry) albo ``lonlat``.

        ``transform(lon, lat) -> (x, y)`` (wektorowo) używany, gdy podano tylko ``lonlat``.
        """
        n = len(ways)
        way_id = np.fromiter((w["id"] for w in ways), dtype=np.int64, count=n)
        kinds_raw = [w["tags"].get("waterway", "stream") for w in ways]
        kind = [KIND_OUT.get(k, "stream") for k in kinds_raw]
        clsa = np.fromiter((KIND_CLASS.get(k, 3) for k in kinds_raw), dtype=np.int8, count=n)
        names = [way_name(w["tags"]) for w in ways]
        keys = [norm_name(x) for x in names]
        nodes = [np.asarray(w["nodes"], dtype=np.int64) for w in ways]
        lonlat = None
        if ways and "xy" in ways[0]:
            xy = [np.asarray(w["xy"], dtype=np.float64) for w in ways]
            if "lonlat" in ways[0]:
                lonlat = [np.asarray(w["lonlat"], dtype=np.float64) for w in ways]
        else:
            lonlat = [np.asarray(w["lonlat"], dtype=np.float64) for w in ways]
            if lonlat:
                allc = np.concatenate(lonlat)
                x, y = transform(allc[:, 0], allc[:, 1])
                allxy = np.column_stack([x, y])
                splits = np.cumsum([len(a) for a in lonlat])[:-1]
                xy = np.split(allxy, splits)
            else:
                xy = []
        under = np.fromiter((is_underground(w["tags"]) for w in ways), dtype=bool, count=n)
        length = np.fromiter((float(np.hypot(*np.diff(a, axis=0).T).sum()) for a in xy), dtype=np.float64, count=n)
        return cls(way_id, kind, clsa, names, keys, nodes, xy, lonlat, under, [w["tags"] for w in ways], length)

    # --- indeks węzłów -------------------------------------------------------------------------------
    def node_index(self):
        if self._nidx is None:
            counts = np.fromiter((len(a) for a in self.nodes), dtype=np.int64, count=len(self))
            allnodes = np.concatenate(self.nodes) if len(self) else np.zeros(0, np.int64)
            way = np.repeat(np.arange(len(self), dtype=np.int32), counts)
            pos = np.concatenate([np.arange(c, dtype=np.int32) for c in counts]) if len(self) else np.zeros(0, np.int32)
            last = pos == np.repeat(counts - 1, counts).astype(np.int32)
            order = np.argsort(allnodes, kind="stable")
            self._nidx = (allnodes[order], way[order], pos[order], last[order])
        return self._nidx

    def ways_at(self, node: int) -> list[tuple[int, int, bool]]:
        """Lista (odcinek, pozycja, czy_ostatni) dla węzła."""
        ids, way, pos, last = self.node_index()
        a = np.searchsorted(ids, node, "left")
        b = np.searchsorted(ids, node, "right")
        return [(int(way[i]), int(pos[i]), bool(last[i])) for i in range(a, b)]

    def first_xy(self, i: int) -> np.ndarray:
        return self.xy[i][0]

    def last_xy(self, i: int) -> np.ndarray:
        return self.xy[i][-1]

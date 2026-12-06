"""Publikacja bazy na serwerze API (§ 2.3 architektury v4): progi jakości → rsync → weryfikacja → przełączenie.

Kroki ``rzeki-geo publish out/geo-RRRRMMDD.db --host SERWER``:

1. **Progi publikacji** (pomijane z ``--force``): miary z ``meta.quality`` (``quality.THRESHOLDS``) i 100 %
   listy testowej ``tests/geo_points.csv`` (gdy plik istnieje).
2. **Wysyłka** rsync-iem do ``REMOTE_DIR/geo-RRRRMMDD.db``. rsync pisze do pliku tymczasowego i podmienia go
   rename-em, więc nawet ponowna publikacja tej samej wersji nie psuje pliku otwartego przez API.
3. **Weryfikacja na serwerze**: SHA-256 jak lokalnie, ``PRAGMA quick_check`` i ``meta.version``.
4. **Atomowe przełączenie** dowiązania ``geo-current.db`` (``ln -sfn`` na nazwę tymczasową + ``mv -T``,
   czyli rename(2)). API sprawdza dowiązanie przy każdym żądaniu i otwiera nową wersję przy kolejnym.

Poprzednie wersje zostają w ``REMOTE_DIR`` do ręcznego cofnięcia (``--switch-only`` z nazwą starej wersji).
"""
from __future__ import annotations

import hashlib
import json
import re
import shlex
import sqlite3
import subprocess
from pathlib import Path

NAME_RE = re.compile(r"^geo-\d{8}[A-Za-z0-9_-]*\.db$")
CURRENT = "geo-current.db"
# Zgodne z quality.THRESHOLDS – powtórzone, żeby publikacja nie wymagała numpy (dodatek etl).
THRESHOLDS = (("named_river", "to_sea_pct", 97.0), ("named_stream", "to_sea_pct", 93.0),
              ("unnamed_stream", "tributary_pct", 90.0))

# Weryfikacja po stronie serwera: tylko python3 z biblioteką standardową.
_VERIFY = """
import hashlib, sqlite3, sys
path, want_sha, want_ver = sys.argv[1:4]
h = hashlib.sha256()
with open(path, "rb") as f:
    for chunk in iter(lambda: f.read(1 << 20), b""):
        h.update(chunk)
if h.hexdigest() != want_sha:
    sys.exit("SHA-256 niezgodne")
con = sqlite3.connect("file:" + path + "?mode=ro", uri=True)
if con.execute("PRAGMA quick_check").fetchone()[0] != "ok":
    sys.exit("quick_check nie przeszedł")
ver = dict(con.execute("SELECT key, value FROM meta").fetchall()).get("version")
if ver != want_ver:
    sys.exit("meta.version " + str(ver) + " != " + want_ver)
print("ok", ver)
"""


def gate(db_path: Path, points: Path | None) -> list[str]:
    """Lista problemów blokujących publikację (pusta = można publikować)."""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        meta = dict(con.execute("SELECT key, value FROM meta").fetchall())
    finally:
        con.close()
    problems = []
    quality = json.loads(meta.get("quality") or "{}")
    for key, field, thr in THRESHOLDS:
        v = (quality.get(key) or {}).get(field)
        if v is None or v < thr:
            problems.append(f"{key}.{field} = {v} (próg {thr})")
    if points is not None and points.exists():
        from . import testpoints
        from .lookup import GeoDB
        db = GeoDB(str(db_path))
        try:
            res = testpoints.run(db, points)
        finally:
            db.close()
        bad = [r.id for r in res if not r.ok]
        if bad:
            problems.append(f"lista testowa: {len(res) - len(bad)}/{len(res)} OK (błędne: {', '.join(bad)})")
    return problems


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def db_version(path: Path) -> str:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        row = con.execute("SELECT value FROM meta WHERE key='version'").fetchone()
    finally:
        con.close()
    if not row:
        raise SystemExit(f"{path}: brak meta.version")
    return row[0]


def switch_command(remote_dir: str, name: str) -> str:
    d, n = shlex.quote(remote_dir), shlex.quote(name)
    tmp = shlex.quote(CURRENT + ".new")
    return (f"cd {d} && test -f {n} && ln -sfn {n} {tmp} && mv -Tf {tmp} {shlex.quote(CURRENT)} "
            f"&& readlink {shlex.quote(CURRENT)}")


def plan(db_path: Path, host: str, remote_dir: str, *, ssh_port: int | None = None,
         switch_only: bool = False) -> list[list[str]]:
    """Polecenia do wykonania (listy argumentów dla subprocess)."""
    name = db_path.name
    if not NAME_RE.match(name):
        raise SystemExit(f"nazwa pliku musi mieć postać geo-RRRRMMDD.db, jest: {name}")
    ssh = ["ssh"] + (["-p", str(ssh_port)] if ssh_port else [])
    cmds = []
    if not switch_only:
        version, digest = db_version(db_path), sha256(db_path)
        cmds.append(ssh + [host, f"mkdir -p {shlex.quote(remote_dir)}"])
        remote = f"{remote_dir.rstrip('/')}/{name}"
        # bez --chmod (rsync w macOS to openrsync); prawa do odczytu dla usługi API nadaje krok weryfikacji
        cmds.append(["rsync", "-a", "--partial-dir=.rsync-partial", "-e", " ".join(ssh), str(db_path),
                     f"{host}:{remote}"])
        cmds.append(ssh + [host, f"chmod 0644 {shlex.quote(remote)} && python3 - "
                           + " ".join(shlex.quote(a) for a in (remote, digest, version))
                           + " <<'EOF'\n" + _VERIFY + "EOF"])
    cmds.append(ssh + [host, switch_command(remote_dir, name)])
    return cmds


def run(db_path: Path, host: str, remote_dir: str, *, points: Path | None = None, force: bool = False,
        dry_run: bool = False, ssh_port: int | None = None, switch_only: bool = False, log=print,
        runner=subprocess.run) -> None:
    if not switch_only:
        if not db_path.exists():
            raise SystemExit(f"nie ma pliku {db_path}")
        problems = gate(db_path, points)
        if problems:
            for p in problems:
                log(f"próg publikacji: {p}")
            if not force:
                raise SystemExit("publikacja wstrzymana (progi jakości); --force pomija sprawdzenie")
            log("--force: publikuję mimo niespełnionych progów")
    cmds = plan(db_path, host, remote_dir, ssh_port=ssh_port, switch_only=switch_only)
    for cmd in cmds:
        log("$ " + shlex.join(cmd))
        if not dry_run:
            runner(cmd, check=True)
    if not dry_run:
        log(f"opublikowano: {host}:{remote_dir.rstrip('/')}/{CURRENT} → {db_path.name}")

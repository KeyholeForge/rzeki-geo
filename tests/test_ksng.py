"""Parser wykazów KSNG i pomocnicze porównania nazw (#8, #9)."""
from rzeki_geo import ksng

P1 = """\
                                                    Rodzaj                                Współrzędne geograficzne
   Nazwa obiektu          Końcówka nazwy           obiektu
Aleksandrowska,          -ej, -i                 struga          Widawka                51°18’20”        19°09’56”
Struga
Babięcka Struga          -ej -i                  rzeka           jez. Zyzdrój Wielki   53°40’01”        21°17’17”      gb. − Sobiepanka (do jez.
                                                                                                                       Dłużec);
                                                                                                                       śrb. − Spychowska Struga
                                                                                                                       (od jez. Zyzdrój Mały)
                                                                                                                                              1
Białoborski, Kanał       -ego, -u                kanał           Wisłoka                50°13’05”        21°30’12”      gb. − Ligejska Rzeczka
                                                     WYKAZ NAZW ŹRÓDEŁ
Cudowne Źródła         -ych -eł        źródła   Jelenia Góra −       Jelenia Góra −   dolnośląskie       50°54’37” 15°43’10”
"""

P2 = """\
Berlińskie, Jezioro      -ego, -a           jezioro      Borne Sulinowo –      szczecinecki       zachodniopomorskie 53°29’13” 16°29’15”
                                                         obszar wiejski
Borzymowskie, Jezioro -ego, -a         jezioro   Choceń               włocławski     kujawsko-pomorskie 52°28’47” 18°59’12”
Kamińskiego, Jezioro     Kamińskiego, -a jezioro   Torzym – obszar      sulęciński     lubuskie           52°13’22” 15°02’02”
Sierżant                 -a                 jezioro      Witnica              gorzowski          lubuskie           14°53’15” 52°38’04”
"""


def test_parse_flowing():
    rows = ksng.parse_text(P1, standing=False)
    assert [r["nazwa"] for r in rows] == ["Struga Aleksandrowska", "Babięcka Struga", "Kanał Białoborski"]
    assert rows[1]["recypient"] == "jez. Zyzdrój Wielki"
    assert rows[1]["uwagi"].startswith("gb. − Sobiepanka (do jez. Dłużec); śrb. − Spychowska Struga")
    assert (rows[0]["lat"], rows[0]["lon"]) == (51.30556, 19.16556)
    assert [s.strip() for _, s in ksng.SECTION.findall(rows[1]["uwagi"])] == ["Sobiepanka", "Spychowska Struga"]


def test_parse_standing():
    rows = ksng.parse_text(P2, standing=True)
    assert [r["nazwa"] for r in rows] == ["Jezioro Berlińskie", "Jezioro Borzymowskie", "Jezioro Kamińskiego",
                                          "Sierżant"]
    assert rows[0]["jednostka"] == "Borne Sulinowo – szczecinecki zachodniopomorskie obszar wiejski"
    assert (rows[3]["lat"], rows[3]["lon"]) == (52.63444, 14.8875)     # zamienione kolumny


def test_names_and_recipients():
    assert ksng.natural_name("Biały Grunt, Kanał") == "Kanał Biały Grunt"
    assert ksng.recipient_main("Odra (Jez. Goplany)") == ("Odra", False)
    assert ksng.recipient_main("jez. Kocioł") == ("Kocioł", True)
    assert ksng.recipient_main("cieśn. Dziwna") == ("Dziwna", False)
    assert ksng.lev(ksng.fold("Jaworów"), ksng.fold("Jaworow")) == 0
    assert ksng.lev("nareśl", "nereśl") == 1
    assert ksng.strip_generic("Jezioro Berlińskie") == "berlińskie"


def test_genitive():
    g = ksng.genitive
    assert g("Białka", "-i") == "Białki"
    assert g("Astrabiec", "-bca") == "Astrabca"
    assert g("Abramów", "-owa") == "Abramowa"
    assert g("Bóbr", "-bru") == "Bobru"
    assert g("Narew", "-rwi") == "Narwi"
    assert g("Rów", "-u") == "Rowu"
    assert g("Sołokija", "-ii") == "Sołokii"
    assert g("Kamienna", "-ej") == "Kamiennej"
    assert g("Białoborski, Kanał", "-ego, -u") == "Kanału Białoborskiego"
    assert g("Opaczewski, Rów", "-ego, Rowu") == "Rowu Opaczewskiego"
    assert g("Ambrowski Potok", "-ego -u") == "Ambrowskiego Potoku"
    assert g("Babia Ława", "-ej -y") == "Babiej Ławy"
    assert g("Aniołowo, Potok", "Aniołowo, -u") == "Potoku Aniołowo"
    assert g("Biały Dunajec", "-ego -jca") == "Białego Dunajca"
    assert g("Aleksandrowska, Struga", "-ej, -i") == "Strugi Aleksandrowskiej"
    rows = ksng.parse_text(P1, standing=False)
    assert [r["dopelniacz"] for r in rows] == ["Strugi Aleksandrowskiej", "Babięckiej Strugi",
                                               "Kanału Białoborskiego"]


def _row(nazwa, rec, lat, lon, dop=""):
    return {"nazwa": nazwa, "nazwa_wykaz": nazwa, "dopelniacz": dop, "rodzaj": "rzeka", "recypient": rec,
            "lat": lat, "lon": lon, "uwagi": ""}


def test_name_dict_and_checks():
    import sqlite3
    import shapely
    rows = [_row("Nereśl", "Narew", 53.2, 22.75, "Nereśli"), _row("Narew", "Wisła", 53.0, 22.0, "Narwi"),
            _row("Pleśnianka", "Narew", 53.3, 22.8, "Pleśnianki"), _row("Lipka", "Nereśl", 53.25, 22.7, "Lipki")]
    nd = ksng.NameDict(rows, [{"nazwa": "Jezioro Białe", "nazwa_wykaz": "Białe, Jezioro",
                               "dopelniacz": "Jeziora Białego"}])
    assert nd.flag("Białe Jezioro") == "" and nd.flag("Jezioro Białe") == "w_ksng_gdzie_indziej"
    assert nd.flag("Narwi") == "dopelniacz"
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE course(id INTEGER PRIMARY KEY, key TEXT, name TEXT, mouth_id INTEGER)")
    con.executemany("INSERT INTO course VALUES (?,?,?,?)", [
        (1, "p1", "Narew", -1), (2, "p2", "Nareśl", 3), (3, None, None, 1),   # przez bezimienny odcinek
        (4, "p4", "Pleśnianki", 1), (5, "p5", "Lipka", 2), (6, "p6", "Hořec", 1)])
    tf = ksng._to_xy()
    geoms, by_owner = [], {}
    for cid, (lat, lon) in {1: (53.0, 22.0), 2: (53.2, 22.75), 3: (53.1, 22.3), 4: (53.3, 22.8),
                            5: (53.25, 22.7), 6: (53.2, 22.75)}.items():
        x, y = tf.transform(lon, lat)
        by_owner[cid] = [len(geoms)]
        geoms.append(shapely.linestrings([[x, y], [x + 100, y + 100]]))
    info = lambda: {c: (k, n, m) for c, k, n, m in con.execute("SELECT * FROM course")}  # noqa: E731
    geom_of = lambda c: geoms[by_owner[c][0]]  # noqa: E731
    out = ksng.name_checks(info(), rows, nd, geom_of, tf)
    got = {(r["wynik"], r["nazwa_u_nas"], r["nazwa"], r["dowod"]) for r in out}
    assert got == {("literowka", "Nareśl", "Nereśl", "łańcuch: Narew"),
                   ("dopelniacz", "Pleśnianki", "Pleśnianka", "dopełniacz: Pleśnianki")}
    # dowód w dopływach: Lipka (z wykazu wpada do Nereśli) wpada u nas do „Nareśl”
    con.execute("UPDATE course SET mouth_id=NULL WHERE id=3")
    out = ksng.name_checks(info(), rows, ksng.NameDict(rows), geom_of, tf)
    assert [(r["wynik"], r["dowod"]) for r in out if r["nazwa_u_nas"] == "Nareśl"] == [("literowka", "dopływy: Lipka")]
    assert ksng.polish_only("Nereśl") and not ksng.polish_only("Hořec")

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

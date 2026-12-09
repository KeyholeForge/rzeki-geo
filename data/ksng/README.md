# Wykazy hydronimów KSNG

Pliki CSV wyciągnięte poleceniem `rzeki-geo ksng-parse` z publikacji Komisji Standaryzacji Nazw Geograficznych
**„Nazewnictwo geograficzne Polski. Tom I. Hydronimy”** (2006), część 1 (wody płynące) i część 2 (wody stojące),
pobranej 2026-12-07 ze strony <https://www.gov.pl/web/ksng/publikacje-dotyczace-nazewnictwa-geograficznego-polski>.

Źródło: KSNG, Nazewnictwo geograficzne Polski, t. I Hydronimy, 2006. Teksty na gov.pl są udostępniane na licencji
CC BY-SA 4.0, a wykaz jest materiałem urzędowym. Te pliki (utwór zależny) są na tej samej licencji.

| Plik | Pozycje | Kolumny |
|---|---|---|
| `wody_plynace.csv` | 8100 (bez źródeł i wodospadów) | `nazwa` (zwykły szyk), `nazwa_wykaz` (szyk z wykazu: „Białoborski, Kanał”), `koncowka` (końcówka dopełniacza z wykazu: „-ego, -u”), `dopelniacz` (pełna forma wyliczona z końcówki: „Kanału Białoborskiego”), `rodzaj`, `recypient`, `lat`, `lon` (ujście), `uwagi` (m.in. nazwy odcinków gb./śrb./db.) |
| `wody_stojace.csv` | 7605 | `nazwa`, `nazwa_wykaz`, `koncowka`, `dopelniacz`, `rodzaj`, `jednostka` (gmina, powiat, województwo – kolumny sklejone), `lat`, `lon`, `uwagi` |

Wykaz służy tylko do kontroli (`rzeki-geo ksng-report`): nic z niego nie trafia do bazy ani do aplikacji. Stan
z 2006 r.; przy rozbieżności z PRNG wygrywa PRNG. Znane niedokładności parsowania: kolumna `jednostka` łączy
łamane wiersze bez podziału na gminę i powiat; w dwóch wierszach wykazu zamienione są kolumny współrzędnych
(poprawiane przy parsowaniu). `dopelniacz` jest wyliczany regułami (zamiana końcowej samogłoski, końcówka
nadpisująca końcówkę wyrazu – Astrabiec -bca, ó→o – Rów → Rowu, -iego/-iej po k/g); nietypowe formy mogą wyjść
źle – do kontroli wystarcza.

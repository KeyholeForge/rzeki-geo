# Lista testowa `geo_points.csv` – jak sprawdzono punkty

Lista realizuje § 7.3 `architektura-v4-propozycja.md` (32 punkty). Uruchamiana na zbudowanej bazie w ETL
i jako test integracyjny `POST /v1/nearby` w backendzie.

## Kolumny

| Kolumna | Znaczenie |
|---|---|
| `accuracy_m` | wysyłana dokładność; promień `R = clamp(2 × accuracy, 150, 1000)` |
| `expected_mode` | `card` / `list` / `none` / `outside` |
| `expected_names` | dopuszczalne nazwy głównego kandydata, rozdzielone `\|`; dla `list` – wszystkie oczekiwane pozycje listy, pierwsza najbliższa; dla bezimiennych `dopływ <X>` (X w mianowniku, tak jak nazwa w bazie); dla `none` – ciek z komunikatu „Najbliżej: …” |
| `expected_qid` | QID głównego kandydata (kilka dopuszczalnych rozdzielone `\|`, np. odcinek Odry Zachodniej należący do relacji Odry); puste, gdy ciek nie ma QID albo nie dało się go potwierdzić |
| `expected_chain` | łańcuch ujść oddzielony ` → `; puste = „dalszy bieg nieustalony” (albo tryb bez karty) |
| `tests` | co sprawdza punkt (znaczniki) |

## Przyjęte konwencje

1. **Łańcuch zawiera tylko cieki.** Jeziora, zbiorniki, zalewy, zatoki i limany pomijamy: Jezioro Orawskie,
   Jezioro Solińskie, Jezioro Drużno, Zalew Szczeciński, Zalew Wiślany, Zatoka Gdańska, Liman Dniestru.
   Ostatnim ogniwem jest zawsze jedno z trzech mórz: `Bałtyk`, `Morze Północne` albo `Morze Czarne`. Dlatego
   `Odra → Bałtyk`, choć Wikidata podaje w P403 dla Odry i Morze Bałtyckie, i Zalew Szczeciński, a dla Wisły – Zatokę Gdańską.
2. **Łańcuch zaczyna się od cieku z karty.** Dla bezimiennego zaczyna się od X z podtytułu „dopływ X”.
3. **Krótkie łączniki i cieśniny w ujściu nie są ogniwami.** Dotyczy to Cieślicy, Kanału Piastowskiego, Kanału
   Mielińskiego i Świny w ujściu Odry. Łańcuch kończy się na cieku, który niesie nazwę do zalewu albo do morza.
4. **Rzeki graniczne** (Olza w Cieszynie, Opawa, Izera): linia OSM leży na granicy, więc punkt postawiono na
   polskim brzegu, ok. 15 m w głąb Polski. Granicę sprawdzono na relacji OSM r49715 („Polska”, admin_level=2).
5. Nazwy w `expected_names` są **nazwami z OSM** (`name`), np. `Olše / Olza` i `Opava / Opawa`. Obok nich podana
   jest polska forma, którą może pokazać karta po dopasowaniu do Wikidata.

## Metoda weryfikacji

- **OSM:** lokalny `poland-latest.osm.pbf` (Geofabrik, pobrany 2026-12-05). Obiekty wodne wycięto przez
  `osmium tags-filter` (`waterway`, `natural=water`, `water`, `landuse=reservoir`), a geometrie wczytano przez
  pyosmium + shapely w układzie EPSG:2180. Dla każdego punktu policzono odległości do linii `waterway=river|stream|canal|ditch|drain`
  oraz do poligonów `water=river|canal` w promieniu R. Publicznego Overpass nie użyto, bo był przeciążony.
- **Bieg w dół:** przejście po grafie OSM. Dopływ łączy się końcowym węzłem z węzłem innego cieku, a idziemy
  zgodnie z kierunkiem linii. Tak ustalono „dopływ X” i łańcuchy cieków bez P403.
- **Wikidata:** `wbgetentities` / `wbsearchentities`, łańcuch P403 („ujście”) rozwijany rekurencyjnie. Zapytania szły
  z ogólnym User-Agentem, bez danych osobowych.

## Punkty

Odległości są zmierzone na danych z 2026-12-05. „Poligon” oznacza poligon wody rzecznej; punkt w poligonie ma 0 m.

| id | Na czym leży (OSM) | Konkurencja / uwagi | Łańcuch – źródło |
|---|---|---|---|
| rudawka_bielany | w1330781799 Rudawka, 0,2 m (odcinek otwarty) | dalsze odcinki Rudawki w przepuście 53–63 m | P403 Q9323686 → Wisła (Q548) |
| rudawka_bielany_slaby_gps | jak wyżej, ±150 m → R = 300 m | w R tylko Rudawka; tryb `list`, bo dokładność 100–500 m | jw. |
| rudawka_ujscie | w1330770406 Rudawka, 0,2 m | poligon Wisły r215712 – 10,7 m; oś Wisły w456262354 – 129 m; różnica 10,5 m < 25 m → lista | jw. |
| rudawka_przepust | w1371164405 Rudawka `tunnel=culvert`, 0,4 m | najbliższy odcinek naziemny: Rudawka `canal` w273674736 – 161 m; bezimienny kanał 122 m | jw. |
| wisla_bulwary | punkt z dokumentu (52.244, 21.026), bulwar | poligon r2147531 – 35,9 m; bezimienny strumień w38710285 – 98,4 m; oś Wisły w61133499 – 140 m. Bez reguły poligonu wygrałby strumień | P403 Q548 |
| wisla_wawel | bulwar pod Wawelem, w poligonie r6080041 (0 m) | bezimienny drain w1353402721 – 42 m; oś Wisły w34614316 – 52 m. Z samego zamku (50.0540, 19.9355) poligon i rów są w 202 / 212 m, co dałoby listę, dlatego punkt na bulwarze | P403 Q548 |
| potok_sluzewiecki | w182225603, 0,1 m | bezimienny rów w przepuście 68 m | OSM: Potok Służewiecki → Kanał Sobieskiego (w7991499) → Wilanówka (w188231639) → Wisła; P403 brak |
| kanal_sobieskiego | w7991499 (`wikidata=Q18817188`), 0,3 m | – | OSM jw.; P403 Wilanówka Q9374301 → Wisła |
| rudawka_doplyw_rudawy | w166951178 Rudawka (koło Zabierzowa), 0,1 m | homonim Rudawki warszawskiej (Q9323686) | P403 Q9323685 → Rudawa (Q1543147) → Wisła; OSM to potwierdza |
| biala_tarnowska | w846635599 Biała (`wikidata=Q9170229`), 0,2 m | Dębnica 127 m | P403 → Dunajec → Wisła |
| biala_glucholaska | w1120976715, 0,3 m | – | P403 Q855904 → Nysa Kłodzka → Odra |
| nysa_klodzka_otmuchow | w1120644763, 0,5 m | Jez. Otmuchowskie r3148151 – 2,29 km w górę, Jez. Nyskie r2908769 – 2,20 km w dół; Maciejowicki Potok 102 m | P403 Q1455991 → Odra |
| skawa_wadowice | w691288908, 0,1 m (poniżej zapory Świnna Poręba) | Dąbrówka 62 m | P403 Q1253322 → Wisła |
| olza_cieszyn | polski brzeg: 16 m od granicy, 15,9 m od linii w316531789, w poligonie w237105135 | Młynówka 56 m | P403 Q1331973 → Odra |
| olza_istebna | w1146884598, 0,1 m (Olza dalej płynie przez Czechy) | Olecka 91 m | jw. |
| opawa | polski brzeg: 15 m od granicy, 10,1 m od linii w264599752 | poligon w899899070 7 m | P403 Q577026 → Odra |
| izera | polski brzeg: 15 m od granicy, 15 m od linii w298056519 | bezimienny strumień 81 m | P403 Q582675 → Łaba → Morze Północne |
| jagniecy_potok | w164647078, 0,2 m; 2,7 km od granicy, w całości w Polsce | – | OSM: pierwszy nazwany ciek w dół to Izera; dalej P403 Izery |
| czarna_orawa | w1086681864, 0,2 m | – | P403: Jezioro Orawskie (pominięte) → Orawa Q510481 → Wag → Dunaj → Morze Czarne |
| strwiaz | w479359248, 0,3 m | – | P403 → Dniestr → Liman Dniestru (pominięty) |
| parseta_kolobrzeg | w357803796 (`wikidata=Q2071851`), 0,2 m | Kanał Drzewny 110 m | P403 → Morze Bałtyckie |
| odra_szczecin | w901625043 Odra Zachodnia (Wały Chrobrego), 0,2 m | bezimienny kanał 90 m, Duńczyca 114 m | P403 Odry Zachodniej daje pętlę (→ Skośnica → Odra Zachodnia), więc łańcuch wzięto z OSM: Odra Zachodnia → Cieślica → Odra (w28003862) → Kanał Piastowski → Świna; po konwencji 3: Odra Zachodnia → Odra → Bałtyk |
| kanal_elblaski | w35283008, 0,2 m (poniżej ostatniej pochylni) | bezimienne rowy ≥ 50 m | OSM: → w456292464 → Elbląg (w901628662) → Zalew Wiślany; P403 kanału brak |
| warta_poznan | w473343772, 0,1 m | – | P403 → Odra |
| bug_wyszkow | w792129108, 0,3 m | – | P403 → Narew → Wisła |
| wisla_przekop | w408890760, 0,0 m (Przekop Wisły) | – | P403 Q548 |
| zulawy_row | w347473712 (`ditch`, bez nazwy), 0,1 m | rowy 43–45 m należą do tej samej sieci; najbliższy ciek spoza niej 267 m | 9 rowów bez nazwy, sieć nie łączy się z niczym (składowa spójna bez nazwanego cieku) → nieustalony |
| bieszczady_bezimienny | w436989198 (`stream`), 0,3 m | inny bezimienny strumień 50 m | OSM: po 3 odcinkach Wetlina (w128363672); P403 Wetlina Q9372225 → Solinka → (Jez. Solińskie) → San → Wisła |
| mazowsze_row | w1183667585 (`ditch`), 0,3 m | – | OSM: po 1 odcinku Jeziorka (w360169791); P403 Q11726055 → Wisła |
| brak_wody | teren otwarty w Lubelskiem (Wyżyna Lubelska) | najbliższy ciek: Marianka w363351032 – 2,76 km, azymut 335° (NNW); najbliższa woda stojąca 2,88 km; od rowów BDOT10k (#7, 2026-12-09) najbliżej jest rów bez nazwy 1,58 km na SW | – |
| poza_pl_gorlitz | Görlitz (DE), 1,77 km od granicy | – | – |
| poza_pl_cesky_tesin | Czeski Cieszyn (CZ), 0,62 km od granicy; Olza 0,3 km | – | – |
| kanal_brodnowski_dolny | relacja r12664114, 0 m (dolny odcinek) | – | reguła „odcinek pod prąd”: dolny bieg narysowany od Narwi (52.4899, 20.9123) w głąb lądu; początek cieku na Narwi → ujście Narew |

## Niepewne / do przejrzenia

- **odra_szczecin:** łańcuch zależy od konwencji 3. Jeśli ETL potraktuje Cieślicę jako ogniwo, trzeba zmienić
  albo test, albo regułę łańcucha.
  Aktualizacja 2026-12-06: odcinek Odry Zachodniej należy do cieku Odra (Q552), a nazwa odcinka obejmującego < 10 % długości nie jest już inną nazwą cieku – oczekiwany łańcuch to „Odra → Bałtyk”.
- **jagniecy_potok:** w Wikidata jest Q128868827 („Jagnięcy Potok”, river in Poland), ale bez współrzędnych i bez P403,
  więc nie da się go potwierdzić. `expected_qid` zostawiono puste.
- **zulawy_row:** „nieustalony” wynika z braku połączeń w OSM. Rów zapewne odprowadza wodę do pompowni, której
  OSM nie ma. Jeśli ktoś dorysuje połączenie, test trzeba zaktualizować.
- **brak_wody:** QID nie jest wymagany; Marianka (dopływ Wieprza) to prawdopodobnie Q18817246.
- **wisla_bulwary:** to współrzędna z dokumentu. Leży 36 m od krawędzi poligonu, a nie na lustrze wody; zostawiona
  celowo, bo dla tego miejsca zmierzono 98 m i 140 m.
- **duza_woda_bialobrzegi:** reguła „duża woda” (2026-12-07): Zalew Zegrzyński ok. 230 m od punktu, bliżej rów bez
  nazwy (73 m) i staw bez nazwy (28 m). Na górze ma być karta zalewu, rów zostaje na liście.
- **duza_woda_rudawka:** kontrola reguły (c) – nazwany ciek bez dużej wody w pobliżu dalej daje kartę cieku.
- **neresl_gorny_bieg:** górny bieg Nereśli ma w OSM nazwę „Nareśl” (17 linii koło Moniek). KSNG (t. I, cz. 1) zna tylko Nereśl, a jej dopływy Nereślka, Pianka, Rumejka i Tyrgonka uchodzą właśnie na tym odcinku. `data/name_overrides.csv` poprawia nazwę; bez niego rzeka rozpada się na dwa cieki (2026-12-09).
- **tobolice_row_bdot** (2026-12-09, #7): Tobolice (gm. Rzekuń), skrzyżowanie Wspólnej i Jodłowej. Rowu nie ma w OSM;
  jest w BDOT10k `OT_SWRM_L` (46 m i 64 m od skrzyżowania). Bliższy rów ma po imporcie „dopływ Narew”.

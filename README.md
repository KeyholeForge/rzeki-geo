# rzeki-geo

Budowa bazy cieków Polski dla aplikacji **„Co tu płynie”** – odpowiedź na pytanie „przy jakiej rzece, potoku
czy rowie stoję i dokąd ta woda płynie”. Repozytorium zawiera:

- **ETL** (`rzeki-geo extract | build | report`): z publicznego wyciągu OpenStreetMap buduje plik SQLite
  `geo-RRRRMMDD.db` z liniami cieków (indeks R*Tree), poligonami rzek i grafem ujść aż do morza, a od schematu 2
  także z wodami stojącymi (jeziora, stawy, zbiorniki z zaporą) oraz źródłami i wodospadami;
- **moduł wyszukiwania** `rzeki_geo.lookup` (czysty Python, tylko biblioteka standardowa) – rdzeń
  endpointu `POST /v1/nearby` serwera aplikacji;
- **rozszerzenia** (`rzeki_geo.enrichers`): Wikidata (QID, ujścia P403), wstępy polskiej Wikipedii i zdjęcia
  z Commons z podpisem, nazwy z BDOT10k/PRNG (GUGiK), powiązanie ze stacjami IMGW;
- **ręczne poprawki** w `data/` – część metody tworzenia bazy (ODbL 4.6, patrz niżej).

Kod: licencja MIT (`LICENSE`). Baza wynikowa jest bazą pochodną OpenStreetMap i podlega
[ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) – © współtwórcy OpenStreetMap. Pozostałe źródła
i obowiązki – „Źródła danych i podpisy”.

## Uruchomienie

Wymagania: Python ≥ 3.12, [uv](https://docs.astral.sh/uv/), ok. 4 GB RAM (szczyt przy wyciągu).

```sh
uv sync                                                    # zależności (dodatki etl i bdot, pytest)
curl -LO https://download.geofabrik.de/europe/poland-latest.osm.pbf
uv run rzeki-geo extract poland-latest.osm.pbf             # → work/water.osm.pbf, work/extract.pkl
uv run rzeki-geo bdot-water                                # opcjonalnie: → work/OT_PTWP_A.parquet (nazwy wód, ok. 5 min)
uv run rzeki-geo bdot-ditches                              # opcjonalnie: → work/OT_SWRM_L.parquet (rowy BDOT10k, ~220 MB pobierania)
# opcjonalnie: work/OT_SWRS_L.parquet (BDOT10k) i work/imgw_stations.csv (stacje IMGW) – patrz niżej
uv run rzeki-geo build                                     # → out/geo-RRRRMMDD.db
uv run rzeki-geo report out/geo-RRRRMMDD.db                # miary jakości, czasy, lista testowa
uv run rzeki-geo query out/geo-RRRRMMDD.db 52.2846 20.9708 --accuracy 10   # jak /v1/nearby
uv run rzeki-geo query out/geo-RRRRMMDD.db --key r18893396                 # karta cieku po kluczu
uv run rzeki-geo publish out/geo-RRRRMMDD.db --host SERWER # progi jakości, rsync, weryfikacja, przełączenie
uv run rzeki-geo ksng-report out/geo-RRRRMMDD.db           # kontrola z wykazami KSNG → out/ksng/*.csv
uv run pytest                                              # testy
```

Opcje `build`: `--work`, `--data`, `--out`, `--version RRRRMMDD` (druga budowa tego samego dnia: `RRRRMMDD-2`), `--enricher moduł` (własne rozszerzenia, niżej).
Wbudowane rozszerzenia działają domyślnie, gdy mają dane wejściowe: `bdot` (plik `--bdot`, domyślnie
`work/OT_SWRS_L.parquet`), `wikidata` i `wikipedia` (sieć albo pamięć podręczna w `work/wikidata/`,
`work/wikipedia/`, ważna 30 dni), `ksngfix` (wykazy w `data/ksng/`), `imgw` (plik `--stations`, domyślnie `work/imgw_stations.csv`). Wyłączanie:
`--no-bdot`, `--no-wikidata`, `--no-ksngfix`, `--no-wikipedia`, `--no-imgw`, `--no-images`, `--no-bdot-water` (nazwy wód z
`OT_PTWP_A`, plik `--bdot-water`), `--no-bdot-ditches` (rowy z BDOT10k `OT_SWRM_L`, plik `--bdot-ditches`); schemat 2: `--no-waters`, `--no-points` (puste tabele), `--oxbow-as-river`
(starorzecza jako poligony rzeczne, jak w schemacie 1 – awaryjnie); `--offline` – Wikidata, Wikipedia i NMT
tylko z pamięci podręcznej; `--no-nmt` – bez wysokości terenu (rowy pod prąd ze stykiem T zostają bez ujścia); `--refresh` – Wikidata od nowa; `--image-overrides PLIK` – ręczne podpisy zdjęć
(`file,author`; pusty autor = nie pokazywać).

### Publikacja na serwerze

`rzeki-geo publish out/geo-RRRRMMDD.db --host SERWER [--port N] [--remote-dir /var/lib/rzeki/geo]`:
sprawdza progi jakości (miary z `meta.quality`: nazwane rzeki ≥ 97 % i strumienie ≥ 93 % długości z łańcuchem
do morza, bezimienne strumienie ≥ 90 % z „dopływ X”; 100 % listy testowej), wysyła bazę rsync-iem, na serwerze
sprawdza SHA-256, `PRAGMA quick_check` i `meta.version`, a potem atomowo przełącza dowiązanie `geo-current.db`
(rename). Serwer API otwiera nową wersję przy kolejnym żądaniu. Starsze wersje zostają w katalogu; cofnięcie:
`rzeki-geo publish geo-RRRRMMDD.db --host SERWER --switch-only`. `--dry-run` tylko wypisuje polecenia, `--force`
pomija progi. Na serwerze potrzebne są tylko `rsync` i `python3`.

## Kroki ETL

1. **Wyciąg** (`extract.py`). pyosmium, filtry w C++ (`TagFilter` + `BackReferenceWriter`):
   linie `waterway=river|stream|canal|tidal_channel|ditch|drain`, relacje `type=waterway`, poligony
   `natural=water` i `waterway=riverbank`, linia brzegu `natural=coastline`, granica Polski
   (`ISO3166-1=PL`, `admin_level=2`), zatoki i akweny morskie (`natural=bay`, `place=sea` – obszary).
   Drugi przebieg składa geometrię (węzły, multipoligony) do `work/extract.pkl`. Relacje z
   `data/marine_relations.csv` (Zatoka Gdańska, Zatoka Pomorska, Zalew Wiślany – w wyciągu Geofabrik niepełne,
   bo wychodzą poza Polskę) pobiera z API OSM (`/api/0.6/relation/{id}/full`, ogólny User-Agent, 1 s przerwy)
   do `work/marine/` (ważne 30 dni; `extract` odświeża, `build --offline` czyta tylko pamięć podręczną, błąd
   sieci → stara kopia i ostrzeżenie).
2. **Cieki** (`courses.py`): (1) relacja `type=waterway` – członkowie z rolą `""`, `main_stream`, `side_stream`
   (bez `tributary`; odcinek z własnym tagiem `wikidata` innym niż relacji to osobny ciek); (2) spójne ciągi
   odcinków o tej samej nazwie (`name:pl`, potem `name`) – rozdziela homonimy; ciągi łączą się też przez łaty
   luk i krótkie wtrącenia innego cieku (śluza, bezimienny kawałek; ≤ 30 odcinków, ≤ 3 km) – bezimienne
   odcinki wtrącenia spoza relacji (przepust bez tagu `name`) wchodzą do cieku, ale nie zmieniają jego klucza
   ani rodzaju, a nazwane (śluza z własną nazwą) zostają osobnym ciekiem (#18; na wyciągu z 2026-12-04:
   6719 odcinków, 693 km, mediana 10 m); (3) bez nazwy: drzewa spływu – bezimienny odcinek łączy się
   z bezimiennym następnikiem tego samego rodzaju, a innego rodzaju tylko jako jego główny dopływ (najdłuższy
   bieg w górę) – przepust `ditch` w rowie `drain` nie tnie cieku, krótszy dopływ innego rodzaju zostaje osobnym
   ciekiem; tylko między strumieniami, rowami i rowami odwadniającymi (#20); bez odcinków wtrąceń – rów wpadający do przepustu jest dopływem cieku; każdy taki ciek ma
   jedno wyjście.
3. **Topologia** (`topology.py`, `courses.py`). Kierunek = kierunek rysunku OSM. Następnik odcinka to odcinek
   zawierający jego ostatni węzeł: ta sama nazwa → nazwany → wyższa klasa (rzeka > kanał > strumień >
   rów odwadniający > rów). Łatanie luk dla końców bez następnika, od najpewniejszych:
   - (a) linia tej samej nazwy, wyższej lub równej klasy ≤ 30 m, albo poligon rzeki (jego główna linia)
     tej samej nazwy lub wyższej klasy ≤ 30 m (Rudawka → krawędź poligonu Wisły);
   - brzeg morza ≤ 500 m → Bałtyk;
   - (b) koniec w poligonie `natural=water` (stykające się poligony łączone w zespoły) → odpływ: odcinek
     zaczynający się przy jeziorze – także za tamą, do `0,1·√powierzchni`, maks. 300 m – i oddalający się od
     niego (Skawa przez Jezioro Mucharskie);
   - (e) początek odcinka tej samej nazwy ≤ 1 km;
   - łata, która utworzyłaby cykl, jest odrzucana (bierzemy kolejnego kandydata).

   Ujście cieku = cel jego „głównego” wyjścia (tego, do którego spływa największa długość cieku). Potem:
   rozszerzenia `pre_chain` (Wikidata P403 itd.), (d) ręczne poprawki `data/course_overrides.csv`,
   **reguła Żuław** (`data/polder_zones.csv`: rowy i cieki bez nazwy z wyjściem w strefie polderów – „dalszy
   bieg nieustalony”, chyba że ujście pochodzi z P403 lub poprawek), **reguła odcinków pod prąd** (nazwany ciek
   bez ujścia, którego początek leży ≤ 20 m od dokładnie jednego cieku płynącego do morza – dopływ uchodzący do
   tego cieku w tym samym miejscu się nie liczy – dostaje go jako ujście –
   `mouth_source='reversed'`; typowo dolny odcinek narysowany w OSM od rzeki w głąb lądu, np. Kanał Bródnowski
   Dolny; lista z linkami do OSM w `rzeki-geo report` – po poprawie kierunku w OSM reguła przestaje być potrzebna;
   ciek bez nazwy – tylko gdy zaczyna się w tym samym węźle OSM, z którego wychodzi odcinek cieku płynącego do
   morza, bo kierunek rowów BDOT10k jest wyprowadzany z sieci; w raporcie tylko liczba, #20; albo w węźle
   środkowym linii takiego cieku (styk w kształcie litery T), ale tylko gdy według NMT GUGiK styk leży co najmniej
   0,5 m niżej niż ślepy koniec rowu – drugie źródło, pamięć podręczna `work/nmt_heights2.json`, punkty poza granicą Polski bez wysokości, #26; gdy cel też jest
   bez nazwy – oba strumienie albo rowy – ciek pod prąd staje się częścią celu, a jego ścieżka od węzła
   wspólnego do ślepego końca zostaje odwrócona, #22),
   **wyjście zapasowe** (gdy główne wyjście cieku wciąż bez ujścia to ślepy koniec – zwykle górny odcinek narysowany
   pod prąd – ujściem jest największe wyjście, które prowadzi do innego cieku, np. Sowina → Barycz; bez cykli,
   z regułą Żuław),
   pomijanie łączników w ujściu
   (`data/chain_connectors.csv`: „Odra → Bałtyk”, nie „Odra → Kanał Piastowski → Świna → Bałtyk”), rozcięcie
   cykli ujść, **boczne koryta** (nazwany ciek, który każdym początkiem odchodzi od swojego ujścia i do niego wraca,
   a nazwę ma taką samą albo różną tylko słowem rodzajowym – „Rzeczka Perełka” → „Perełka” – staje się jego częścią;
   `length_km` celu nie obejmuje ramienia, inna nazwa trafia do `alt_names`; lista w `rzeki-geo report`, #24).
   Wynik: `course.mouth_id` (id cieku; −1 Bałtyk, −2 Morze Północne, −3 Morze Czarne; `NULL` =
   „dalszy bieg nieustalony”; poza regułą odcinków pod prąd i wyjściem zapasowym nie zgadujemy).
4. **Wikidata i Wikipedia** (`enrichers/wikidata.py`, `enrichers/wikipedia.py`) – patrz „Rozszerzenia wbudowane”.
5. **Stacje IMGW** (`enrichers/imgw.py`).
7. **BDOT10k/PRNG** (`enrichers/bdot.py`) – działa przed krokiem 3 (nazwa odcinka wpływa na topologię i cieki).
   **Rowy z BDOT10k** (`bdotditch.py`, #7) – jeszcze przed nazwami: rów `OT_SWRM_L`, którego ponad połowa próbek
   (co 20 m) leży dalej niż 25 m od linii OSM `waterway=*`, wchodzi do sieci jako odcinek `waterway=ditch` (ujemne
   id, węzły syntetyczne, nazwa z `NAZWA`). Kierunek z sieci, bo rysunek BDOT zgadza się z OSM tylko w ~82 %
   (pomiar na 7 powiatach): rów stykający się z OSM jednym końcem (≤ 10 m) płynie ku niemu, dalej BFS w górę po
   stykach rowów BDOT (≤ 2 m); wyspy zachowują kierunek rysunku. Połączenie z siecią – łata (a), dla rowów BDOT
   ≤ 10 m. Pełna baza (2026-12-09): 1,18 mln rowów, 235 tys. km, z tego ~132 tys. km połączone; baza 392 MB.
8. **Wody stojące** (`waters.py`, schemat 2; projekt jezior § 2, § 4.1–4.5, § 4.7) – po łańcuchach cieków:
   - wybór: poligony `natural=water` bez `water=river|canal|stream|wastewater|fountain|pool|lock|harbour…`
     (lista `SKIP_WATER`; starorzecza `water=oxbow` są od schematu 2 wodą stojącą, nie poligonem rzeki – D7),
     punkt wewnątrz granicy;
   - łączenie stykających się poligonów (union-find): ta sama nazwa zawsze, bezimienny z sąsiadem tylko przy
     wspólnej krawędzi ≥ 10 m (wygrywa największy nazwany), dwie różne nazwy nigdy;
   - nazwy: `name:pl` → `name`, inne nazwy z `alt_name`, `official_name`, `old_name`; bezimiennej wodzie nazwę daje
     BDOT10k `OT_PTWP_A` („woda stojąca” pokrywająca ≥ 50 % powierzchni, inna nazwa < 25 %; `name_source=bdot`); nazwa z BDOT odpada, gdy
     ≤ 2 km leży ≥ 10× większa woda o tej samej nazwie lub innej nazwie – Jezioro Zegrzyńskie na stawach obok zalewu);
     inne nazwy bez sklejonych wersji językowych („Zatoka Gdańska - Гданьская бухта”) i bez alfabetów innych niż łaciński;
   - **próg D1-B**: nazwane bez względu na wielkość, bezimienne ≥ 0,1 ha;
   - rodzaj (`kind`): `water=*` (lake, pond, fishpond, reservoir, basin, lagoon, oxbow, moat), „glinian/żwirown/
     wyrobisk/piaskowni/kamieniołom” w nazwie → `quarry`, bez tagu z przedrostka nazwy; `dam_reservoir` – P31 = Q131681 albo zapora;
   - Wikidata (`enrichers/wdfeatures.py`, CC0): tag `wikidata` albo nazwa/alias + P625 ≤ 200 m (niejednoznaczne →
     brak; dwa obiekty z jednym QID → większy); powierzchnia P2046 tylko przy stosunku do geometrii 0,2–5 (D5), rok
     P571/P1619, artykuł plwiki i P18 → wstęp i zdjęcie tą samą ścieżką i z tymi samymi filtrami licencji co cieki;
   - cieki: wpływające (koniec w wodzie), wypływające (początek przy wodzie i oddalanie się albo łata „jezioro” z
     kroku 3b), przepływające; **odpływ główny** = wypływający z największą długością sieci powyżej (Kahn);
   - **zapory** (§ 4.7, D13–D15): jawna relacja Wikidata (P4792 zbiornika / P4661 zapory; obiekt OSM ≤ 500 m),
     inaczej `waterway=dam` ≤ 50 m od miejsca, w którym odpływ główny opuszcza poligon, albo ≤ 25 m od brzegu
     i ≤ 300 m od tego miejsca (kalibracja na liście testowej: Zapora Włocławek stoi 270 m od wyjścia Wisły przez
     jaz). Kilka kandydatów: przecina linię odpływu → ma nazwę/QID → bliżej → dłuższa. Reguła ostra D14 dla wód
     innych niż `reservoir`/`basin`. Nazwa tylko „Zapora…/Tama…/Stopień wodny…”; rok: Wikidata zbiornika → Wikidata
     zapory → OSM `start_date` → plwiki „Zbiornik infobox” (`data uruchomienia`); wysokość: Wikidata → OSM →
     plwiki; rozbieżność (rok > 1, wysokość > 10 %) → pole puste i wpis w raporcie;
   - stacje IMGW `lake`/`reservoir` (nazwa akwenu = nazwa lub inna nazwa wody, ≤ 1 km od brzegu);
   - geometria: uproszczenie 3 m, cięcie siatką 0,02° (flaga bit 0), R*Tree.
   - **część morska** (`marine.py`, etap 1b; projekt jezior § 2.8, § 4.4, § 4.6, D8–D12): akwen „Morze
     Bałtyckie” (Q545, aliasy „Bałtyk”, „Morze”) = twarze podziału granicy Polski (bufor 500 m) linią brzegu po
     stronie wody, minus poligony rzek, wody o nazwie przecinającego je cieku (Martwa Wisła) i jeziora; kawałki
     < 50 km² odpadają. Zalew `natural=water` + `water=lagoon` w ≥ 50 % w morzu → `marine=1` (Zalew
     Szczeciński); bezimienne wody portowe w morzu – usunięte (część akwenu). Zatoki `natural=bay`/`place=sea`
     z nazwą, w ≥ 50 % (część polska) w morzu → akwen, obcięty do morza w granicy; `kind=lagoon`, gdy
     `water=lagoon` albo nazwa „Zalew…”. `parent_id` = najmniejszy akwen zawierający ≥ 95 % (inaczej Morze);
     `part_label` („część zewnętrzna/wewnętrzna”), gdy nazwa podziału zawiera nazwę rodzica. Ujścia
     (`water_mouth`): koniec cieku z ujściem do Bałtyku ≤ 500 m od najmniejszego akwenu. Stacje IMGW `sea`/`lagoon`
     → akwen pod wodowskazem (≤ 1 km), inaczej po nazwie akwenu IMGW ≤ 5 km. Fragmenty linii brzegu (tabela
     `coast`) do `shore_distance_m`. Poza morzem terytorialnym – `outside` jak dotąd (D10 = A, bez strefy
     ekonomicznej). Wyłącznik `--no-marine`;
9. **Źródła i wodospady** (`points.py`, projekt źródeł § 3–4): węzły `natural=spring` i `waterway=waterfall`
   (także drogi/obszary – punkt reprezentatywny); klasy R1 (węzeł początku cieku), R2 (≤ 25 m od początku), R3
   (na linii cieku), R4 (≤ 250 m); odsiew techniczny (źródło z dowolnym `amenity=*`, `man_made=*` poza `spring_box`,
   `tourism=artwork`…; wodospad z nazwą zawierającą „zapor/jaz/stopień/próg/fontann/młyn/ujści/elektrown/kopalni”,
   chyba że także „wodospad/kaskad/siklaw/wodogrzm”); źródła R3/R4 tylko z QID klasy źródło/wywierzysko (`role=near`); QID z tagu tylko,
   gdy P31 jest podklasą źródła lub wodospadu, bez tagu nazwa + P625 ≤ 150 m; scalanie po QID albo nazwie
   ≤ 300 m (Wodogrzmoty Mickiewicza = 3 węzły, tabela `point_node`); `main_source` – źródło najdłuższego cieku.
6. **Baza** (`build.py`): fragmenty linii ≤ ~500 m po uproszczeniu 3 m (Douglas–Peucker w EPSG:2180),
   poligony rzek pocięte siatką 2 km, odcinki do 3 km za granicą (mapka przy granicy). Miary jakości trafiają
   do `meta.quality`, a `rzeki-geo report` je drukuje.

### Pliki `data/`

| Plik | Zawartość |
|---|---|
| `name_overrides.csv` | ręczne poprawki nazw linii OSM (literówki potwierdzone w PRNG/KSNG): `osm,name,note`, `osm` = `way:<id>`; stosowane zaraz po zbudowaniu sieci, źródło nazwy zostaje `osm`; wiersz do usunięcia, gdy OSM ma już dobrą nazwę |
| `course_overrides.csv` | ręczne ujścia: `course,lat,lon,mouth,mouth_lat,mouth_lon,note`; ciek wskazany nazwą i punktem ≤ 5 km (albo `way:<id>`, `rel:<id>`); `mouth` = `sea:baltic\|north\|black`, `foreign:<klucz>`, `none` albo nazwa cieku z `mouth_lat,mouth_lon` |
| `foreign_courses.csv` | cieki za granicą bez geometrii (Łaba, Dunaj, Niemen, Pregoła…) domykające łańcuchy; `mouth` jak wyżej albo `"nazwa@lat,lon"` |
| `chain_connectors.csv` | krótkie łączniki i cieśniny w ujściu, które nie są ogniwami łańcucha |
| `polder_zones.csv` | strefy polderów (WKT, lon lat) dla reguły Żuław |
| `marine_relations.csv` | relacje akwenów morskich pobierane w całości z API OSM: `relation,name,note` (wersje trafiają do `meta.marine_relations`) |
| `marine_outflow.csv` | akwen nadrzędny, gdy geometria daje od razu Morze: zalew → zatoka, do której odpływa (łańcuch, bez zawierania), albo zatoka → zalew, którego jest częścią: `name,parent,note` |

Każdy wiersz to „zmiana w bazie” w rozumieniu ODbL 4.6 – dlatego te pliki są publiczne.

## Kontrola z wykazami KSNG (`ksng-parse`, `ksng-report`)

Urzędowe wykazy hydronimów KSNG (2006) w `data/ksng/` (README tam: źródło, licencja, kolumny). `rzeki-geo ksng-parse
PDF…` odtwarza pliki CSV z PDF (`pdftotext -layout`). `rzeki-geo ksng-report geo-RRRRMMDD.db` czyta gotową bazę
i zapisuje listy do przejrzenia (nic nie zmienia w bazie; przy konflikcie z PRNG wygrywa PRNG):

- `out/ksng/wody_plynace-<wersja>.csv` – **łańcuch kontra recypient** (#8): ciek o nazwie z wykazu (także inna
  nazwa, oba szyki), którego linia leży ≤ 1 km od punktu ujścia z wykazu; recypient porównany z pierwszym nazwanym
  ogniwem łańcucha albo z wodą, do której ciek wpływa. Kategorie: `zgodny`, `recypient_prawie` (różnica ≤ 2 znaki
  bez polskich liter – literówka albo wariant), `recypient_dalej` (recypient dalej w łańcuchu), `inny_recypient`,
  `brak_ujscia_u_nas`, `nazwa_prawie` (w pobliżu ciek o podobnej nazwie – możliwa literówka w OSM, jak
  Nareśl/Nereśl), `brak_dopasowania` (z najbliższym nazwanym ciekiem); kolumna `odcinki_brak` – nazwy odcinków
  z uwag (gb./śrb./db.), których nie ma u nas w obrębie cieku ± 1 km. Dodatkowo nazwy naszych cieków **spoza
  słownika KSNG** (mianowniki obu wykazów w obu szykach + dopełniacze; pomijane nazwy z literami spoza polskiego
  alfabetu, np. czeskie przy granicy): `literowka` (różnica 1 znak, przy ≥ 7 literach do 2 znaków; pozycja
  z wykazu ≤ 2 km od cieku i dowód w kolumnie `dowod` – `łańcuch:` recypient z wykazu jest u nas następnym
  nazwanym ciekiem w dół, `dopływy:` cieki, które według wykazu wpadają do tej nazwy, wpadają u nas do tego
  cieku) i `dopelniacz` (nazwa jest dopełniaczem nazwy z wykazu, np. „Pleśnianki” zamiast „Pleśnianka”).
  Kolumna `znacznik` przy `nazwa_prawie`: `w_ksng_gdzie_indziej` (nasza nazwa to inny ciek z wykazu – raczej
  nie literówka) albo `dopelniacz`;
- `out/ksng/wody_stojace-<wersja>.csv` – **nazwy wód stojących** (#9): woda zawierająca punkt z wykazu albo
  najbliższa ≤ 200 m (pierwszeństwo ma woda o pasującej nazwie). Kategorie: `zgodna` (nazwa, inna nazwa albo bez
  członu rodzajowego), `prawie` (≤ 2 znaki), `inna_nazwa`, `u_nas_bez_nazwy`, `brak_wody_u_nas`, `inny_rodzaj`
  (nazwa zgodna, rodzaj z wykazu nie pasuje do naszego `kind`); `znacznik` przy `prawie` – jak wyżej.

Literówki potwierdzone przez BDOT10k albo Wikidata poprawia w bazie krok `ksngfix`; reszta raportu to tylko
informacja (bez przeglądu ręcznego). `data/name_overrides.csv` zostaje na pojedyncze ręczne poprawki.

## Schemat bazy `geo-RRRRMMDD.db`

`meta.schema_version` = 2 (zmiana tylko dodająca: tabele schematu 1 bez zmian; `lookup` czyta oba schematy,
sprawdzając obecność tabel). Część morska (etap 1b) dodała tabelę `coast`, kolumny `lon`, `lat` w `water_station`
i wypełnia `water.marine`, `parent_id`, `part_label`, `area_pl_ha`, `water_mouth`; `lookup` działa też na bazie
z etapu 1a (bez tych danych).

```
meta(key PK, value)   -- schema_version, version, osm_timestamp, built_at, rzeki_geo_commit, attribution,
                      -- attribution_bdot („Źródło: BDOT10k, PRNG, NMT – GUGiK”, gdy krok 7 działał),
                      -- sources (JSON: źródło → nazwa, licencja, podpis), boundary (JSON: base64 poligonów
                      -- granicy z buforem 500 m), params, quality, etl_stats (JSON, z liczbami rozszerzeń),
                      -- review (listy do przeglądu), marine_relations (JSON: id, nazwa, wersja, znacznik czasu
                      -- relacji pobranych z API OSM)
course(id PK, key UNIQUE, name, alt_names /*JSON*/, kind /*river|stream|canal|ditch|drain*/,
       mouth_id /*id | -1 | -2 | -3 | NULL*/, qid, plwiki_title, length_km,
       name_source /*osm|osm+bdot|bdot|wikidata|manual*/, mouth_source /*osm|gap|p403|manual*/,
       mphp_id /*IDENTYFIKATORMPHP z BDOT10k*/, geom_source /*NULL – OSM | bdot | osm+bdot – rowy BDOT10k*/,
       gugik /*1 – inne dane GUGiK: dawna nazwa z BDOT10k w alt_names, kierunek z NMT*/)
summary(course_id PK, text, plwiki_title, revision)                 -- wstępy Wikipedii (CC BY-SA 4.0)
image(course_id PK, url, width, height, page, title, author, license, license_url)  -- zdjęcia z Commons
frag(id PK, course_id, flags, geom BLOB) + frag_idx USING rtree(id, min_lon, max_lon, min_lat, max_lat)
                                          + indeks frag_course(course_id)
water_poly(id PK, course_id, geom BLOB) + water_poly_idx USING rtree(...)
course_station(course_id, station_id, distance_m, on_course)
-- schemat 2: wody stojące
water(id PK, key UNIQUE /*QID | wa<droga> | ra<relacja> | NULL = bezimienna*/, name, alt_names /*JSON*/,
      kind /*lake|pond|fishpond|reservoir|dam_reservoir|basin|lagoon|oxbow|moat|quarry|water|bay|sea*/,
      area_ha, area_source /*osm|wikidata*/, area_osm_ha /*NULL = area_ha*/, qid, plwiki_title,
      name_source /*osm|bdot|wikidata*/, outflow_course_id, osm_type, osm_id, prng_id /*BDOT10k*/,
      marine /*1 – akwen morski*/, parent_id /*akwen nadrzędny*/, part_label /*„część zewnętrzna”…*/,
      area_pl_ha /*powierzchnia części w Polsce*/, year,
      bbox_min_lon, bbox_max_lon, bbox_min_lat, bbox_max_lat /*INTEGER, 1e-5°*/)
water_poly2(id PK, water_id, flags /*bit 0: kawałek cięty siatką 0,02°; bit 1: akwen morski*/, geom BLOB)
      + water_poly2_idx USING rtree
water_course(water_id, course_id, role /*in|out|through|mouth|named_poly*/)
water_mouth(course_id PK, water_id, lon, lat)                       -- ujście cieku do akwenu morskiego
water_station(water_id, station_id, distance_m, lon, lat)           -- lon/lat: wodowskaz (1e-5°)
coast(id PK, geom BLOB) + coast_idx USING rtree                     -- linia brzegu po polskiej stronie, ≤ 2 km
water_dam(water_id PK, name, qid, osm_type, osm_id, river_course_id, year, year_src /*wd_res|wd_dam|osm|plwiki*/,
          height_m, height_src /*wd|osm|plwiki*/, plwiki_title /*gdy rok lub wysokość z plwiki*/, link /*wikidata|geom*/)
water_summary(water_id PK, text, plwiki_title, revision), water_image(water_id PK, …jak image)
-- schemat 2: źródła i wodospady
point(id PK, key UNIQUE /*QID | n<węzeł> | w…; NULL – bezimienne*/, kind /*spring|waterfall*/, name, alt_names,
      qid, plwiki_title, height_m, height_source /*wikidata|osm*/, course_id, role /*source|on|near|none*/,
      main_source /*1 = źródło najdłuższego cieku*/, course_m /*odległość do wyjścia cieku*/, link_m, frag_id,
      lon, lat /*INTEGER, 1e-5°*/, osm_type, osm_id, osm_ids /*JSON*/, flags /*klasa R1–R4 = 1–4*/)
      + point_idx USING rtree (prostokąt wszystkich węzłów punktu scalonego)
point_node(point_id, lon, lat)                                      -- węzły punktów scalonych z kilku obiektów OSM
point_summary(point_id PK, …), point_image(point_id PK, …)
```

- `course.name_source`: `bdot` – nazwa tylko z BDOT10k/PRNG; `osm+bdot` – nazwa z OSM, ale część odcinków
  bezimiennych w OSM dołączyła do cieku dzięki nazwie z BDOT10k; `wikidata` – polska forma z Wikidata zamiast
  dwujęzycznej nazwy OSM („Olše / Olza” → „Olza”; nazwa OSM zostaje w `alt_names`). Poprawka literówki
  (`ksngfix`) daje `bdot` albo `wikidata` – źródło, które potwierdziło nazwę z wykazu KSNG. Dla `bdot` i `osm+bdot`
  `lookup` dokłada do pola `attribution` odpowiedzi podpis GUGiK.
- `course.gugik` (#17): 1, gdy ciek ma dane GUGiK poza bieżącą nazwą i geometrią: nazwę z BDOT10k sprzed poprawki
  (zostaje w `alt_names`) albo kierunek ustalony wg NMT (#26). Podpis jak wyżej; tak samo podpisany jest ciek z `mphp_id`.
  Bazy bez tej kolumny działają jak dotąd.
- `course.key`: QID → `r<id relacji>` → `w<najmniejszy id odcinka>` (nazwane bez relacji; mniej stabilny;
  nazwany ciek tylko z rowów BDOT10k – `p<identyfikator PRNG>`) →
  `x-…` (cieki zagraniczne) → `NULL` (bez nazwy – nieobserwowalne).
- `frag.flags`: bit 0 – pod ziemią (`tunnel≠no`, `covered=yes`, `location=underground`); bit 1 – środek
  fragmentu w poligonie rzeki; bity 2–4 – rodzaj odcinka OSM (0 river, 1 stream, 2 canal, 3 ditch, 4 drain); bit 5 –
  geometria z BDOT10k `OT_SWRM_L`. Podpis GUGiK trafia do `attribution`, gdy ciek ma `geom_source` `bdot`/`osm+bdot`.
- **Kodowanie geometrii** (`encoding.py`): współrzędne skwantowane do 1e-5° (`round(v·100000)`), linia to
  ciąg `int32 LE`: `lon0, lat0, dlon1, dlat1, …` (pierwszy punkt bezwzględnie, dalej różnice; 8 B na punkt).
  Poligon: `uint32` liczba pierścieni, dla każdego `uint32` liczba punktów i punkty jak w linii (bez
  powtórzonego punktu zamykającego); pierwszy pierścień zewnętrzny, dalej dziury.

## Wyszukiwanie (`rzeki_geo.lookup`)

```python
from rzeki_geo.lookup import GeoDB
db = GeoDB("geo-current.db")                  # read-only, cache_size 32 MB, połączenie na wątek
res = db.nearby(lat, lon, accuracy_m)         # dict → JSON odpowiedzi /v1/nearby
card = db.course("r18893396")                 # /v1/courses/{key}
db.water("Q163246"), db.point("Q3489999")     # /v1/waters/{key}, /v1/points/{key} (schemat 2)
db.search_waters("morskie oko"), db.search_points("wodogrzmoty")   # /v1/waters?q=, /v1/points?q=
```

Moduł niczego nie zapisuje ani nie loguje; wyjątki nie zawierają współrzędnych. Promienie (§ 1.1 architektury):

| Parametr | Wartość |
|---|---|
| promień kandydatów `R` | `clamp(2 × accuracy_m, 150 m, 1000 m)`; bez `accuracy_m` (pinezka) 150 m |
| odległość | do lustra wody: punkt w poligonie rzeki = 0 m, inaczej min(linia, krawędź poligonu) |
| `card` | 1 kandydat albo `d2 − d1 > max(25 m, accuracy_m)`, przy `accuracy_m ≤ 100 m` |
| `list` | pozostałe (maks. 5, rosnąco); przy `accuracy_m > 100 m` zawsze lista |
| `none` + `nearest` | nic w `R`; najbliższy ciek do 5 km z azymutem i kierunkiem (N, NE, …) |
| `outside` | poza granicą Polski z buforem 500 m (rzeki graniczne działają z obu brzegów) |
| mapka | fragmenty ≤ 2 km; rowy bez nazwy ≤ 1 km; linie jako encoded polyline (precyzja 5) |

Kandydat zawiera m.in. `key`, `name`, `display_name` („Rów bez nazwy”…), `kind`, `distance_m`, `underground`,
`surface_distance_m` (do najbliższego odcinka na powierzchni), `chain` (kolejne cieki w dół), `sea`
(`baltic|north|black` albo `null` = „dalszy bieg nieustalony”), `tributary_of` („dopływ X” dla bezimiennych),
`nearest_named` (gdy łańcuch się urywa), `stations`, `summary` (tekst, tytuł, rewizja, adres artykułu, licencja),
`image` (adres miniatury, strona pliku, autor, licencja z linkiem), `name_source`, `mphp_id`. Pole `attribution`
odpowiedzi to podpis OSM, a gdy w odpowiedzi jest ciek z danymi GUGiK (nazwa, geometria, `mphp_id`, `course.gugik`) – także „Źródło: BDOT10k, PRNG, NMT – GUGiK”. Mapka: `map.courses[]` i `map.lines[]`
(`c` – indeks w `courses`, `f` – `frag.flags`, `p` – polyline).

**Schemat 2** (gdy baza ma tabele `water*`/`point*`; na bazie schematu 1 odpowiedź jest jak dotąd):

- `waters` – do 3 wód ≤ `R`, wody od 50 ha ≤ max(300 m, `R`) („duża woda”, 2026-12-07) (odległość do brzegu, w środku 0 m; krawędzie cięcia siatką się nie liczą), każda
  z `key`, `display_name` („Staw bez nazwy”…), `kind`, `kind_label`, `area_ha` (+ `area_source`), `inside`,
  `distance_m`, `inflows` (maks. 10 + `inflows_total`), `through`, `outflow` + `chain`/`sea`, `stations`, `dam`
  (`name`, `qid`, `river`, `year`, `height_m`, `source`, `sources`), `year`, `summary`, `image`, `name_source`, `osm`;
- `primary` – podpowiedź (§ 4.2 projektu jezior): `water` (w wodzie, poza poligonem rzeki; albo brzeg bliżej niż
  ciek o > max(25 m, dokładność)), `course` (karta cieku albo punkt w poligonie rzeki), `null` (lista; zawsze przy
  dokładności > 100 m); reguła „duża woda”: najbliższy ciek bez nazwy, punkt poza poligonem rzeki i poza inną
  wodą, a w `waters` jest nazwana woda od 50 ha → ona pierwsza i `water` (nazwany ciek wygrywa dalej po odległości);
- `points` – do 5 punktów: najpierw „Jesteś przy” (`at`, ≤ max(50 m, dokładność); punkt scalony – do najbliższego
  węzła), potem punkty na cieku z `candidates[0]` ≤ 3 km z `along` (`upstream|downstream`, odległość wzdłuż
  cieku), potem inne ≤ `R` (azymut, kierunek); kandydaci cieku mają `source`, gdy znane jest ich źródło;
- `map.areas[]` – zarys wód z `waters` w oknie mapki (`w` – indeks w `waters`, `p` – polyline, `h` – dziura;
  uproszczenie 10 m), `map.points[]`;
- wyszukiwarka: cała nazwa → początek → słowo → fragment (bez polskich znaków), także po innych nazwach i etykiecie
  Wikidata; dla wód także bez członu rodzajowego („Jezioro Kamionkowskie” → „Jeziorko Kamionkowskie”, po pełnych
  dopasowaniach); w grupie: nazwa przed aliasem, potem największa woda / wodospad przed źródłem (aliasy morza
  liczą się jak nazwa: „bałtyk” → Morze Bałtyckie przed jeziorami „Bałtyk”).

**Część morska** (etap 1b, gdy baza ma `water.marine`):

- akwen morski trafia do `waters`, gdy punkt jest w nim albo na lądzie ≤ max(300 m, `R`) od niego (D8: plaża,
  molo, port) – zawsze jeden: najmniejszy nazwany (D9; przy równej odległości ± 50 m mniejszy); podział z
  `part_label` jest pokazywany jako cały akwen nadrzędny (`display_name` „Zatoka Pucka”, `part_label`
  „część zewnętrzna”, `part_key`);
- pola akwenu: `marine: true`, `area_pl_ha`, `parents` (łańcuch akwenów do Morza), `shore_distance_m` (w wodzie,
  do linii brzegu; `null` na lądzie), `mouths` (do 3 cieków uchodzących ≤ 2 km), `stations` (wodowskazy akwenu i
  jego podakwenów, do 2, ≤ 30 km), `connections` (dla zalewów: cieki łączące z morzem), `chain: []`, `sea: baltic`;
- `primary`: w akwenie morskim `water`, chyba że punkt leży w poligonie rzeki należącej do cieku (Przekop Wisły,
  Odra w Szczecinie, Martwa Wisła – ciek pierwszy, bez regresji);
- karta cieku ma `mouth_water` (zatoka lub zalew, do którego uchodzi; dla podziałów – cały akwen; `null` przy
  ujściu do otwartego morza); karta akwenu (`/v1/waters/{key}`) – `parents`, `mouths`, stacje rodziny akwenów.

## Punkt rozszerzeń (kroki 3c, 4, 5, 7)

Rozszerzenie to moduł Pythona z funkcjami `pre_topology(ctx)`, `pre_chain(ctx)` i/lub `post_chain(ctx)`,
uruchamiany przez `rzeki-geo build --enricher pakiet.modul` (`ctx`: `rzeki_geo.enrich.EnrichContext`;
`ctx.options` – opcje `build`, `ctx.shared` – wymiana danych między rozszerzeniami, `ctx.stats` → `meta.etl_stats`).

```
sieć odcinków → pre_topology(ctx) → następniki i łaty → cieki z OSM → ujścia z OSM i łat → pre_chain(ctx)
→ wskazówki ujść (P403) i poprawki ręczne → reguła Żuław → odcinki pod prąd → wyjście zapasowe → łączniki → rozcięcie cykli
→ boczne koryta → klucze (QID)
→ post_chain(ctx) → zapis bazy
```

| Faza | Metoda `ctx` | Działanie |
|---|---|---|
| `pre_topology` | `net`, `relations`, `set_way_name(w, nazwa, source, mphp=None)` | nazwa (i ID MPHP) odcinka OSM z innego źródła |
| każda | `add_source(klucz, name=…, license=…, attribution=…)` | wpis do `meta.sources` |
| obie | `iter_courses(named_only=False)`, `courses[id]` | cieki (`Course`: `id, name, alt_names, kind, rel_id, osm_wikidata` – `Counter` tagów `wikidata` z relacji i odcinków ważony długością, `length_m`, `mouth_id`, `mouth_source`, `qid`) |
| obie | `course_lines_lonlat(id)`, `course_lines_xy(id)` | pełna geometria cieku (lon/lat albo metry EPSG:2180) |
| obie | `find_course(nazwa, lat, lon, max_m=5000)`, `chain(id)` | wyszukanie cieku; łańcuch ujść |
| `pre_chain` | `set_qid(id, qid)` | QID (staje się kluczem `course.key`) |
| `pre_chain` | `set_name(id, nazwa, source)` | nazwa z innego źródła (`bdot`, `wikidata`, `manual`); nazwa OSM trafia do `alt_names` |
| obie | `set_plwiki_title(id, tytuł)` | tytuł artykułu plwiki |
| `pre_chain` | `add_foreign_course(nazwa, qid)` | ciek zagraniczny bez geometrii (cel P403 spoza Polski) |
| `pre_chain` | `add_mouth_hint(id, target, source="p403", mode="fallback")` | `target`: id cieku, `"Q…"` (rozwiązywany po QID), −1/−2/−3 albo `None`; `mode="fallback"` – tylko gdy ujście z OSM jest nieustalone, `"override"` – zastępuje je (np. Żuławy, gdy kierunek przeczy P403). Poprawki ręczne wygrywają zawsze |
| `post_chain` | `set_summary(id, text, plwiki_title, revision)` | wiersz `summary` |
| `post_chain` | `set_image(id, {url, width, height, page, title, author, license, license_url})` | wiersz `image` |
| `post_chain` | `add_station(id, station_id, distance_m, on_course)` | wiersz `course_station` |

Wskazówka P403 (i każda inna poza ręczną), po której łańcuch wróciłby do tego samego cieku, jest odrzucana
(pętla Odra ↔ Zalew Szczeciński ↔ Skośnica); pozostałe cykle rozcina krok „rozcięcie cykli”.

## Rozszerzenia wbudowane

**`bdot` – krok 7, nazwy z BDOT10k/PRNG** (`pre_topology`, dodatek `rzeki-geo[bdot]` = pyarrow). Linie klasy
`OT_SWRS_L` (rzeki i strumienie) z nazwą lub `IDENTYFIKATORMPHP` próbkujemy co 20 m; każdą próbkę przypisujemy do
najbliższego odcinka OSM (także nazwanego) w promieniu 25 m. Odcinek OSM bez nazwy i spoza nazwanej relacji dostaje
nazwę, której próbki pokrywają ≥ 50 % jego długości (dłuższy wspólny odcinek), jeśli druga nazwa pokrywa < 25 %
(jednoznaczność); tak samo ID MPHP. Rów biegnący obok nazwanej rzeki nie przejmuje jej nazwy, bo próbki trafiają do
rzeki. Nazwa z BDOT10k działa jak nazwa OSM: łączy odcinki w cieki i dołącza bezimienne kawałki do nazwanych cieków.

**`wikidata` – kroki 3(c) i 4** (`pre_chain`). SPARQL do `query.wikidata.org` (ogólny User-Agent
`rzeki-geo/<wersja> (+https://cotuplynie.pl)`, przerwa między zapytaniami): wszystkie cieki w Polsce
(`P17 = Q36`, `P31` – podklasa „ciek wodny” Q355304) z etykietą i aliasami pl, P625, P403, artykułem plwiki i P18;
do tego elementy z tagów OSM spoza tej listy i cele P403 (rekurencyjnie). Dopasowanie: (1) tag `wikidata` relacji
albo odcinków OSM; (2) inaczej nazwa lub inna nazwa cieku = etykieta lub alias **i** punkt P625 ≤ 2 km od całej
geometrii cieku; kilku kandydatów → jedyny, którego P403 zgadza się z ujściem z OSM; dalej niejednoznaczne → bez
QID. P403 daje wskazówkę `fallback` dla cieków bez ujścia z OSM, a `override` dla uchodzących do bezimiennego kikuta,
który nigdzie nie dochodzi. Jeziora, zalewy i zatoki w P403 pomijamy (idziemy dalej po ich P403/P201); morza:
Q545 → Bałtyk, Q1693 → Morze Północne, Q166 → Morze Czarne. Rzeka zagraniczna spoza `foreign_courses.csv` staje się
ciekiem bez geometrii (klucz = QID). Wyniki: `work/wikidata/wikidata.json`.

**`ksngfix` – literówki w nazwach OSM** (`pre_chain`, po `wikidata`). Kandydaci jak kategorie `literowka`
i `dopelniacz` w `ksng-report` (niżej). Nazwę z wykazu KSNG ustawiamy tylko z drugim niezależnym źródłem:
etykietą Wikidata przypisanego elementu (`name_source` = `wikidata`) albo liniami BDOT10k `OT_SWRS_L` z tą nazwą
na ≥ 50 % długości cieku (próbki co 20 m, najbliższy odcinek OSM ≤ 25 m; `name_source` = `bdot`, w aplikacji
podpis GUGiK). Sam wykaz (2006) nie wystarcza. Nazwa z OSM zostaje w `alt_names`; OSM nie jest edytowany
(automatyczne edycje wymagają zgody społeczności OSM). Lista poprawek: log i `meta.etl_stats` → `ksngfix.fixed`.

**`wikipedia` – krok 4** (`post_chain`). Wstępy przez REST
`https://pl.wikipedia.org/api/rest_v1/page/summary/{tytuł}` (bez stron ujednoznaczniających) z tytułem i numerem
rewizji do podpisu CC BY-SA 4.0. Zdjęcia: plik P18, `extmetadata` z Commons; przechodzą tylko domena publiczna, CC0,
CC BY / CC BY-SA i {{Attribution}} z czytelnym autorem (odrzucane: pliki niewolne, z ograniczeniami, bez wymaganego
autora, z autorstwem > 100 znaków); adresy e-mail wycinane z podpisu; miniatura 960 px bez kadrowania. Te same
reguły co w serwerze aplikacji – czego nie da się podpisać, nie pokazujemy. Pamięć podręczna: `work/wikipedia/`.

**`imgw` – krok 5** (`post_chain`). Plik CSV stacji (niżej). Powiązanie: QID stacji = QID cieku (najbliższy ciek
z tym QID, ≤ 2 km), inaczej nazwa rzeki z IMGW = nazwa cieku i wodowskaz ≤ 300 m od linii cieku.

### Stacje IMGW (`work/imgw_stations.csv`)

```
station_id,name,river,lat,lon,wikidata_qid,kind
149180020,Chałupki,Odra,49.9219,18.3278,Q552,river
```

`river` – nazwa cieku (akwenu) z IMGW, `wikidata_qid` – QID rzeki (puste, gdy nieznany), `kind` – `water_body_kind`
IMGW (`river|canal|lake|reservoir|lagoon|sea`; kolumna opcjonalna – bez niej wszystkie stacje są rzeczne). Cieki
dostają stacje `river`/`canal`, wody stojące `lake`/`reservoir` (`lagoon`/`sea` – etap 1b). `rzeki-geo` nie czyta bazy serwera
aplikacji; plik eksportuje serwer, np. (w katalogu backendu z tabelami `stations` i `rivers`):

```sh
uv run python - data/local/hydro.db > ../rzeki-geo/work/imgw_stations.csv <<'PY'
import csv, sqlite3, sys
from rzeki import rivers
con = sqlite3.connect(sys.argv[1])
qid = dict(con.execute("SELECT river_key, wikidata_qid FROM rivers"))
w = csv.writer(sys.stdout)
w.writerow(["station_id", "name", "river", "lat", "lon", "wikidata_qid", "kind"])
for sid, name, river, lat, lon, kind in con.execute("SELECT id, name, water_body, lat, lon, water_body_kind "
        "FROM stations WHERE lat IS NOT NULL ORDER BY id"):
    w.writerow([sid, name, rivers.river_name(sid, river), lat, lon, qid.get(rivers.river_key(sid, river), ""), kind])
PY
```

Lista stacji pochodzi z publicznych danych IMGW-PIB (danepubliczne.imgw.pl); baza geo zawiera tylko identyfikatory
stacji i odległości, bez pomiarów.

### BDOT10k (`work/OT_SWRS_L.parquet`)

BDOT10k jest bezpłatny i dostępny bez rejestracji w serwisie GUGiK
[Geoportal – Baza Danych Obiektów Topograficznych (BDOT10k)](https://www.geoportal.gov.pl/pl/dane/baza-danych-obiektow-topograficznych-bdot10k/)
(pobieranie danych). Potrzebna jest klasa `OT_SWRS_L` (rzeki i strumienie, z atrybutami `NAZWA` z PRNG
i `IDENTYFIKATORMPHP`) dla całej Polski w EPSG:2180 jako GeoParquet (kolumny `NAZWA`, `IDENTYFIKATORMPHP`, `GEOM`
w WKB). Paczki powiatowe lub wojewódzkie w GML można złączyć i przekonwertować np. poleceniem
`ogr2ogr -f Parquet OT_SWRS_L.parquet <plik OT_SWRS_L>.xml` (GDAL ≥ 3.8). Pomiar niżej: plik krajowy, 506 tys.
linii.

### BDOT10k – wody stojące (`work/OT_PTWP_A.parquet`, `rzeki-geo bdot-water`)

Klasa `OT_PTWP_A` („woda powierzchniowa”) z paczek powiatowych GeoPackage GUGiK
(`https://opendata.geoportal.gov.pl/bdot10k/schemat2021/GPKG/WW/WWPP_GPKG.zip`, bezpłatne, bez rejestracji).
Polecenie czyta z każdej paczki tylko plik `*__OT_PTWP_A.gpkg` (żądania HTTP Range do katalogu ZIP), więc dla 380
powiatów pobiera ok. 210 MB zamiast kilkunastu GB; zapisuje obiekty `woda stojąca` z nazwą (`NAZWA`,
`IDENTYFIKATORPRNG`, geometria EPSG:2180). Powiaty gotowe trzymamy w `work/bdot_ptwp/` (wznowienie). Pomiar
2026-12-07: 10 335 nazwanych poligonów; nazwę dostało 2597 bezimiennych wód OSM.

## Źródła danych i podpisy

| Źródło | Licencja | Obowiązek | W bazie |
|---|---|---|---|
| OpenStreetMap | ODbL 1.0 | atrybucja; baza pochodna → metoda (to repozytorium, ODbL 4.6) | `meta.attribution`, pole `attribution` odpowiedzi |
| Wikidata (QID, P403, P625, aliasy) | CC0 1.0 | brak (podajemy źródło) | `meta.sources.wikidata` |
| polska Wikipedia (wstępy) | CC BY-SA 4.0 | tytuł i link do artykułu, autorzy (historia), licencja, informacja o fragmencie | `summary` (tytuł, rewizja); podpis składa aplikacja |
| Wikimedia Commons (zdjęcia) | per plik: PD, CC0, CC BY, CC BY-SA | autor, licencja z linkiem, strona pliku | `image` |
| BDOT10k, PRNG, NMT (GUGiK) | bez licencji (art. 40c ust. 5 PGiK), bezpłatne (art. 40a ust. 2 pkt 1 lit. b i h) | **podanie źródła: „Źródło: BDOT10k, PRNG, NMT – GUGiK”** (art. 40c ust. 3) | `meta.attribution_bdot`, `meta.sources.bdot`/`bdot_water`/`nmt`, `course.name_source` = `bdot`/`osm+bdot`, `course.gugik`, `course.mphp_id`, `water.name_source` = `bdot` (podpis dokładany do odpowiedzi z taką wodą) |
| plwiki, „Zbiornik infobox” (rok, wysokość zapory) | CC BY-SA 4.0 | tylko liczby; „wg Wikipedii (CC BY-SA 4.0)” z linkiem | `water_dam.plwiki_title`, `year_src`/`height_src` = `plwiki`; `meta.sources.plwiki_infobox` |
| IMGW-PIB (lista stacji) | Regulamin danepubliczne.imgw.pl | źródło przy danych pomiarowych (pokazuje serwer aplikacji) | `course_station` (tylko identyfikatory) |

Warstw MPHP Wód Polskich nie używamy; `mphp_id` to atrybut obiektu BDOT10k.

## Testy

`uv run pytest`: kodowanie, topologia na małych grafach, lookup na syntetycznej bazie (także schemat 2:
`tests/test_schema2.py` – zbiornik z zaporą, staw nad i pod progiem, źródło, wodospad, odsiew, baza schematu 1),
a gdy istnieją `tests/geo_points.csv` i zbudowana baza (najnowsza `out/geo-*.db` albo `RZEKI_GEO_DB`) – lista
testowa (`tests/geo_points.md`; QID sprawdzany, gdy baza ma QID; punkty morskie z prefiksem `morze_`). Kolumny schematu 2: `expected_primary` i `checks`
(asercje `ścieżka=wartość`, `~` – zawiera, `>=`…; korzenie `water`, `waters`, `point`, `points`, `cand`, `cands`;
skróty `nowater`, `nopoint`, `nodam`); wiersze `search:waters|points` sprawdzają wyszukiwarkę. Na bazie schematu 1
wiersze schematu 2 są pomijane.

## Pomiar (2026-12-06, Mac, `poland-latest.osm.pbf` z 2026-12-04, wszystkie rozszerzenia)

| Miara | Bez rozszerzeń (0.1) | Z rozszerzeniami (0.2) |
|---|---|---|
| wyciąg (`extract`) | 138 s, szczyt 3,5 GB RAM; 913 620 linii, 3631 relacji, 319 068 poligonów | bez zmian |
| budowa (`build`) | 58 s | 140 s z pamięcią podręczną (`--offline`); pierwsza budowa ok. 30 min (Wikidata, 1,9 tys. wstępów, 1,2 tys. zdjęć) |
| baza | 160,7 MB; 195 612 cieków | 162,6 MB; 204 388 cieków (1 264 590 fragmentów) |
| cieki z QID / ze wstępem / ze zdjęciem | – | 2564 (1526 z tagu OSM, 1038 z nazwy i P625) / 2064 / 1256 |
| BDOT10k: nazwane odcinki OSM | – | 21 507 odcinków, 10,5 tys. km (bezimiennych: rzeki 48,7 %, kanały 15,2 %, strumienie 8,8 %, rowy odwadniające 4,0 %, rowy 3,0 %); ID MPHP dla 58 165 odcinków; 2805 cieków z nazwą tylko z BDOT |
| stacje IMGW powiązane | – | 812 z 837 (767 przez QID, 45 przez nazwę) |
| wskazówki P403 / ręczne poprawki ujść | – / 13 | 210 (188 `fallback`, 22 `override`, 3 odrzucone – pętle) / 0 |
| nazwane rzeki → morze | 97,7 % długości (próg 97 %) | 98,3 % |
| nazwane strumienie → morze | 95,6 % (próg 93 %) | 95,3 % (o 5,9 tys. km więcej nazwanych strumieni) |
| nazwane kanały → morze | 88,4 % | 88,7 % |
| bezimienne strumienie z „dopływ X” | 90,3 % (próg 90 %) | 91,2 % |
| rowy / rowy odwadniające bez nazwy z „dopływ X” | 50,3 % / 64,9 % | 51,4 % / 65,8 % |
| `nearby` (1000 losowych punktów, z mapką) | p50 0,4 ms, p95 1,5 ms; JSON p50 3,8 kB, p95 17,5 kB | p50 0,4 ms, p95 1,6 ms; JSON p50 4,2 kB, p95 18,9 kB |
| lista testowa (z QID) | 32/32 (bez QID) | 32/32 |

## Pomiar schematu 2 (2026-12-07, Mac, ten sam PBF z 2026-12-04, wszystkie rozszerzenia)

| Miara | Wartość |
|---|---|
| wyciąg (`extract`) | 149 s, szczyt 3,1 GB RAM; dodatkowo 1118 zapór, 2908 źródeł i wodospadów |
| `bdot-water` | ok. 5 min, 210 MB pobrane (HTTP Range), 10 335 nazwanych poligonów |
| budowa (`build`) | 161 s z pamięcią podręczną (wody i punkty 122 s), szczyt 5,7 GB RAM; pierwsza budowa z siecią ok. 40 min (Wikidata dla 2,5 tys. wód, 2,4 tys. wstępów, 1,4 tys. zdjęć) |
| baza | **222,3 MB** (schemat 1: 177,6 MB); wody: `water_poly2` 30 MB z indeksem, `water` 11 MB |
| wody | 131 117 (nazwanych 13 568, w tym 2597 z nazwą tylko z BDOT10k; z QID 2520 – 1511 z tagu, 1009 z nazwy i P625), 159 350 kawałków; z odpływem 21 195; wstępy 2384, zdjęcia 1343 |
| zapory | 225 (z nazwą 34, z rokiem 45, z wysokością 38); stacje IMGW na wodach stojących 41 z 49 |
| źródła / wodospady | 1341 (287 nazwanych, 1328 początkiem cieku) / 369 (94 nazwane); odsiew 33 / 12 |
| progi § 7.2 jezior | zbiorniki > 100 ha z nazwą 97,6 % (próg 95 %), z odpływem z topologii 84,6 % (próg 75 %) |
| próg § 7.2 źródeł | nazwane wodospady z ciekiem ≤ 25 m 97,9 % (próg 95 %) |
| cieki (bez regresji) | nazwane rzeki → morze 98,6 %, strumienie 96,1 %, bezimienne strumienie z „dopływ X” 91,2 % (schemat 1: 98,3 / 95,3 / 91,2 %) |
| `nearby` (200 losowych punktów, z mapką) | p50 0,5 ms, p95 1,7 ms, maks. 3,9 ms; JSON p50 4,9 kB, p95 19,4 kB; proces z bazą 54 MB RSS |
| lista testowa | 78/78 (32 dawne + 46 schematu 2, bez punktów morskich) |

## Pomiar części morskiej (2026-12-07, Mac, ten sam PBF, `build --offline`)

| Miara | Wartość |
|---|---|
| wyciąg (`extract`) | 145 s, szczyt 4,0 GB RAM; 73 zatoki i akweny morskie; 3 relacje z API OSM (Zatoka Gdańska v77, Zatoka Pomorska v89, Zalew Wiślany v117; 4,5 MB) |
| budowa (`build`) | 175 s, krok morski 15 s; szczyt 7,4–9,1 GB RAM (ten sam kod etapu 1a na tej maszynie: 7,8 GB, `--no-marine`: 8,1 GB) |
| baza | **223,7 MB** (+1,4 MB względem 222,3 MB); `coast` 0,3 MB z indeksem, `water_mouth` 16 kB |
| akweny | 24: Morze Bałtyckie (10 706 km² w Polsce), 20 zatok, 3 zalewy (Szczeciński, Wiślany, Kamieński); ujścia 357 (92 nazwanych cieków); stacje IMGW `sea`/`lagoon` 18 z 18 |
| progi „morze” § 7.2 | akweny z § 2.8.1 z poprawnym rodzicem 24 z 24; akweny spoza tabeli 0 (6 zatok jezior odrzuconych); cieki bez regresji (98,6 / 96,1 / 91,2 %) |
| `nearby` 200 losowych punktów | p50 0,5 ms, p95 1,9 ms, maks. 3,8 ms; JSON p95 19,9 kB |
| `nearby` 50 punktów wybrzeża (≤ ok. 2 km od linii brzegu) | p50 0,8 ms, p95 2,3 ms, maks. 2,4 ms; JSON p95 12,2 kB |
| proces z bazą (`lookup`, 400 zapytań) | 62 MB RSS |
| lista testowa | 101/101 (78 dotychczasowych + 20 punktów morskich + 3 wyszukiwania) |

## Znane ograniczenia

- Część morska: najmniejszy nazwany akwen pochodzi z OSM, więc plaża w Świnoujściu daje „Zatoka Świdna” (droga
  w1229895489, 489 ha, w Zatoce Pomorskiej), a nie samą Zatokę Pomorską. Zalew Szczeciński łączy się z morzem
  przez Świnę i Dziwnę; Piana (Peenestrom) jest w Niemczech, poza wyciągiem. Kontroli nazw zatok z PRNG nie ma.
  Morze poza morzem terytorialnym – `outside` (D10 = A).
- Baza przekracza cel 220 MB z § 7.2 projektu jezior (wartość w pomiarze niżej), mieści się w limicie twardym 250 MB.
- Źródła i wodospady z tagiem `wikidata`, których element nie ma `P31` (Wywierzysko Chochołowskie, Wodospad
  Wielki…), nie dostają QID – reguła „P31 podklasą źródła/wodospadu” (lista w `rzeki-geo report`; poprawka
  w Wikidata).

- Zapytanie o listę cieków w Wikidata trwa blisko limitu 60 s usługi WDQS i bywa ucinane – klient ponawia
  (do 4 razy); wynik trzymamy 30 dni w `work/wikidata/`.
- Cieki, których element Wikidata nie ma P625 ≤ 2 km od linii w Polsce (współrzędne tylko ujścia za granicą), nie
  dostają QID z nazwy; dla cieków z urwanym łańcuchem szukamy jeszcze po etykiecie poza `P17 = Q36` (Rominta).
- Odcinek o innej nazwie należący do relacji innego cieku (Odra Zachodnia jako `side_stream` relacji Odry) jest
  częścią tego cieku i ma jego QID.
- Jeziora bez narysowanego odpływu (Jezioro Obrzańskie dla Środkowego Kanału Obry, staw na Odrzysku)
  urywają łańcuch.
- Połowa długości rowów bez nazwy nie ma „dopływ X”: izolowane sieci melioracyjne bez połączenia w OSM.
- Strefa Żuław w `polder_zones.csv` jest przybliżona.
- Kierunek odcinka bierzemy z rysunku OSM; błędnie narysowane odcinki dają złe ujście (cykle są rozcinane).
- 25 z 837 stacji IMGW zostaje bez powiązania: wodowskaz dalej niż 2 km od cieku z tym QID (rzeka przepływa przez
  jezioro albo jest w OSM pocięta na kilka cieków: Krutynia w Spychowie, Netta w Raczkach) lub mały ciek ma w OSM
  inną nazwę niż w IMGW.

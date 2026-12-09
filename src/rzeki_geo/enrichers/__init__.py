"""Wbudowane rozszerzenia ETL (``rzeki_geo.enrich``): kroki 7, 4/3(c), 4 i 5.

* ``bdot`` – nazwy i ID MPHP z BDOT10k (``OT_SWRS_L``) dla bezimiennych odcinków OSM (``pre_topology``);
* ``wikidata`` – QID, tytuł plwiki, P403 → ujścia (``pre_chain``);
* ``ksngfix`` – literówki w nazwach OSM poprawiane wg wykazu KSNG, gdy nazwę potwierdza BDOT10k albo Wikidata
  (``pre_chain``, po ``wikidata``);
* ``wikipedia`` – wstępy artykułów plwiki i zdjęcia z Commons z podpisem (``post_chain``);
* ``imgw`` – powiązanie cieków ze stacjami wodowskazowymi IMGW (``post_chain``).

``rzeki-geo build`` uruchamia te, których dane wejściowe są dostępne (flagi ``--no-…`` wyłączają).
"""
BUILTIN = ("bdot", "wikidata", "ksngfix", "wikipedia", "imgw")

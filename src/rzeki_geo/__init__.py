"""rzeki-geo: ETL bazy cieków dla aplikacji „Co tu płynie” i wyszukiwanie cieku przy punkcie.

Backend importuje tylko ``rzeki_geo.lookup`` (i ``rzeki_geo.encoding``) – bez zależności zewnętrznych.
Pozostałe moduły (ETL) wymagają dodatku ``rzeki-geo[etl]``.
"""
__version__ = "0.2.0"

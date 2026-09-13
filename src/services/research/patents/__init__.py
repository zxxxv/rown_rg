"""특허 커넥터 — 웹검색으로는 못 찾는 특허 집계 데이터의 진입로.

`connector.build_patent_source`가 단일 관문이다. 자료원은 KIPRIS Plus 하나로,
국내(특허·실용)와 해외(절마다 고른 관청 — US·EP·JP·CN)를 같은 키로 조회한다.
"""

from src.services.research.patents.connector import build_document, build_patent_source
from src.services.research.patents.cpc import (
    PatentSuggestion,
    suggest_patent_query,
    translate_patent_keyword,
)
from src.services.research.patents.foreign import ForeignPatentClient
from src.services.research.patents.kipris import KiprisClient
from src.services.research.patents.query import (
    COUNTRY_LABELS,
    DEFAULT_COUNTRIES,
    PatentQuery,
    countries_phrase,
    country_label,
)

__all__ = [
    "COUNTRY_LABELS",
    "DEFAULT_COUNTRIES",
    "ForeignPatentClient",
    "KiprisClient",
    "PatentQuery",
    "PatentSuggestion",
    "build_document",
    "build_patent_source",
    "countries_phrase",
    "country_label",
    "suggest_patent_query",
    "translate_patent_keyword",
]

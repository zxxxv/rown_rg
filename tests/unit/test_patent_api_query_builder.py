from datetime import date

import pytest

from src.api.schemas.patents import PatentSearchRequest
from src.services.patents.query_builder import build_search_query


@pytest.mark.unit
def test_build_search_query_maps_official_kipris_fields() -> None:
    built = build_search_query(
        query="반도체",
        title="센서",
        abstract="웨이퍼",
        claims="검출",
        ipc="H01L",
        applicant="삼성전자",
        inventor="홍길동",
        application_date_from=date(2024, 1, 1),
        application_date_to=date(2025, 12, 31),
        patent=True,
        utility=False,
        legal_status="R",
        sort_by="AD",
        descending=True,
        page_no=2,
        num_of_rows=50,
    )

    assert built.params == {
        "patent": "true",
        "utility": "false",
        "pageNo": 2,
        "numOfRows": 50,
        "word": "반도체",
        "inventionTitle": "센서",
        "astrtCont": "웨이퍼",
        "claimScope": "검출",
        "ipcNumber": "H01L",
        "applicant": "삼성전자",
        "inventors": "홍길동",
        "applicationDate": "20240101~20251231",
        "lastvalue": "R",
        "sortSpec": "AD",
        "descSort": "true",
    }
    assert "TL=[센서]" in built.search_expression
    assert "AD=[20240101~20251231]" in built.search_expression
    assert "STATUS=[등록]" in built.search_expression


@pytest.mark.unit
def test_patent_search_request_requires_search_term() -> None:
    with pytest.raises(ValueError):
        PatentSearchRequest()


@pytest.mark.unit
def test_patent_search_request_requires_complete_date_range() -> None:
    with pytest.raises(ValueError):
        PatentSearchRequest(query="센서", application_date_from=date(2025, 1, 1))

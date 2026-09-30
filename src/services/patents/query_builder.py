"""KIPRIS getAdvancedSearch 파라미터 생성.

이 모듈은 사람이 보는 `search_expression`과 실제 API 파라미터를 한 곳에서 만든다.
둘이 따로 생성되면 화면에 표시된 검색식과 실제 조회 조건이 갈라질 수 있기 때문이다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

PatentLegalStatus = Literal["A", "C", "F", "G", "I", "J", "R"]
PatentSortSpec = Literal["PD", "AD", "GD", "OPD", "FD", "FOD", "RD"]


@dataclass(frozen=True)
class PatentSearchCriteria:
    query: str = ""
    title: str = ""
    abstract: str = ""
    claims: str = ""
    ipc: str = ""
    applicant: str = ""
    inventor: str = ""
    application_date_from: date | None = None
    application_date_to: date | None = None
    patent: bool = True
    utility: bool = False
    legal_status: PatentLegalStatus | None = None
    sort_by: PatentSortSpec | None = None
    descending: bool = True
    page_no: int = 1
    num_of_rows: int = 20


@dataclass(frozen=True)
class KiprisSearchQuery:
    params: dict[str, str | int]
    search_expression: str


_STATUS_LABELS = {
    "A": "공개",
    "C": "취하",
    "F": "소멸",
    "G": "포기",
    "I": "무효",
    "J": "거절",
    "R": "등록",
}


def _clean(value: str) -> str:
    return " ".join(value.split())


def _date_range(start: date | None, end: date | None) -> str | None:
    if start is None or end is None:
        return None
    return f"{start:%Y%m%d}~{end:%Y%m%d}"


def build_search_query(
    *,
    query: str = "",
    title: str = "",
    abstract: str = "",
    claims: str = "",
    ipc: str = "",
    applicant: str = "",
    inventor: str = "",
    application_date_from: date | None = None,
    application_date_to: date | None = None,
    patent: bool = True,
    utility: bool = False,
    legal_status: str | None = None,
    sort_by: str | None = None,
    descending: bool = True,
    page_no: int = 1,
    num_of_rows: int = 20,
) -> KiprisSearchQuery:
    """검증된 입력을 KIPRIS 공식 파라미터로 변환한다."""

    params: dict[str, str | int] = {
        "patent": "true" if patent else "false",
        "utility": "true" if utility else "false",
        "pageNo": page_no,
        "numOfRows": num_of_rows,
    }
    expression_parts: list[str] = []

    mappings = (
        ("word", "FREE", query),
        ("inventionTitle", "TL", title),
        ("astrtCont", "AB", abstract),
        ("claimScope", "CL", claims),
        ("ipcNumber", "IPC", ipc),
        ("applicant", "AP", applicant),
        ("inventors", "IN", inventor),
    )
    for param_name, display_name, raw in mappings:
        value = _clean(raw)
        if not value:
            continue
        params[param_name] = value
        expression_parts.append(f"{display_name}=[{value}]")

    app_date = _date_range(application_date_from, application_date_to)
    if app_date is not None:
        params["applicationDate"] = app_date
        expression_parts.append(f"AD=[{app_date}]")

    if legal_status:
        params["lastvalue"] = legal_status
        expression_parts.append(f"STATUS=[{_STATUS_LABELS.get(legal_status, legal_status)}]")

    if sort_by:
        params["sortSpec"] = sort_by
        params["descSort"] = "true" if descending else "false"
        expression_parts.append(f"SORT=[{sort_by} {'DESC' if descending else 'ASC'}]")

    rights = []
    if patent:
        rights.append("특허")
    if utility:
        rights.append("실용신안")
    expression_parts.append(f"RIGHT=[{'+'.join(rights)}]")

    return KiprisSearchQuery(
        params=params,
        search_expression=" AND ".join(expression_parts),
    )

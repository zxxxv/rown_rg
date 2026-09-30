from __future__ import annotations

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

PatentLegalStatus = Literal["A", "C", "F", "G", "I", "J", "R"]
PatentSortSpec = Literal["PD", "AD", "GD", "OPD", "FD", "FOD", "RD"]
PatentImportStatus = Literal["imported", "already_imported", "failed"]


class PatentSearchRequest(BaseModel):
    """KIPRIS getAdvancedSearch 입력.

    각 필드는 KIPRIS Plus 공식 파라미터와 1:1로 대응한다. `query`는 자유검색(word),
    나머지는 필드 검색이다. 적어도 하나의 검색어 필드는 필요하다.
    """

    query: str = Field("", max_length=500, description="자유검색(word)")
    title: str = Field("", max_length=500, description="발명의 명칭(inventionTitle)")
    abstract: str = Field("", max_length=1000, description="초록(astrtCont)")
    claims: str = Field("", max_length=1000, description="청구범위(claimScope)")
    ipc: str = Field("", max_length=200, description="IPC 분류코드(ipcNumber)")
    applicant: str = Field("", max_length=300, description="출원인명/특허고객번호(applicant)")
    inventor: str = Field("", max_length=300, description="발명자명/특허고객번호(inventors)")

    application_date_from: date | None = None
    application_date_to: date | None = None

    patent: bool = True
    utility: bool = False
    legal_status: PatentLegalStatus | None = None
    sort_by: PatentSortSpec | None = None
    descending: bool = True

    page_no: int = Field(1, ge=1)
    num_of_rows: int = Field(20, ge=1, le=100)

    @model_validator(mode="after")
    def validate_search(self) -> PatentSearchRequest:
        searchable = (
            self.query,
            self.title,
            self.abstract,
            self.claims,
            self.ipc,
            self.applicant,
            self.inventor,
        )
        if not any(value.strip() for value in searchable):
            raise ValueError("검색어를 하나 이상 입력해야 합니다")
        if not self.patent and not self.utility:
            raise ValueError("특허 또는 실용신안 중 하나 이상을 포함해야 합니다")
        if (self.application_date_from is None) != (self.application_date_to is None):
            raise ValueError("출원일 범위는 시작일과 종료일을 함께 입력해야 합니다")
        if (
            self.application_date_from is not None
            and self.application_date_to is not None
            and self.application_date_from > self.application_date_to
        ):
            raise ValueError("출원일 시작일은 종료일보다 늦을 수 없습니다")
        return self


class PatentNaturalSearchRequest(BaseModel):
    """사람이 말한 특허 요구를 자동으로 KIPRIS 검색식으로 변환한다."""

    text: str = Field(..., min_length=2, max_length=1000)
    application_date_from: date | None = None
    application_date_to: date | None = None
    patent: bool = True
    utility: bool = False
    legal_status: PatentLegalStatus | None = None
    sort_by: PatentSortSpec | None = None
    descending: bool = True
    page_no: int = Field(1, ge=1)
    num_of_rows: int = Field(20, ge=1, le=100)

    @model_validator(mode="after")
    def validate_natural_search(self) -> PatentNaturalSearchRequest:
        if not self.text.strip():
            raise ValueError("자연어 검색 요청을 입력해야 합니다")
        if not self.patent and not self.utility:
            raise ValueError("특허 또는 실용신안 중 하나 이상을 포함해야 합니다")
        if (self.application_date_from is None) != (self.application_date_to is None):
            raise ValueError("출원일 범위는 시작일과 종료일을 함께 입력해야 합니다")
        if (
            self.application_date_from is not None
            and self.application_date_to is not None
            and self.application_date_from > self.application_date_to
        ):
            raise ValueError("출원일 시작일은 종료일보다 늦을 수 없습니다")
        return self


class PatentQueryInterpretationRead(BaseModel):
    original_query: str
    normalized_topic: str
    keyword: str
    keyword_en: str = ""
    cpc_prefixes: list[str] = []
    used_fallback: bool = False


class PatentCandidateRead(BaseModel):
    application_number: str
    invention_title: str
    applicant_name: str = ""
    application_date: str = ""
    register_status: str = ""
    register_number: str = ""
    register_date: str = ""
    open_number: str = ""
    open_date: str = ""
    publication_number: str = ""
    publication_date: str = ""
    ipc_number: str = ""
    abstract: str = ""
    drawing_url: str = ""
    big_drawing_url: str = ""


class PatentSearchResponse(BaseModel):
    search_id: UUID
    search_expression: str
    total_count: int
    page_no: int
    num_of_rows: int
    items: list[PatentCandidateRead]
    created_at: datetime


class PatentNaturalSearchResponse(PatentSearchResponse):
    interpretation: PatentQueryInterpretationRead


class PatentImportRequest(BaseModel):
    search_id: UUID
    application_numbers: list[str] = Field(..., min_length=1, max_length=20)

    @model_validator(mode="after")
    def deduplicate_selection(self) -> PatentImportRequest:
        normalized = [value.strip() for value in self.application_numbers if value.strip()]
        if not normalized:
            raise ValueError("선택한 특허가 없습니다")
        # 입력 순서는 유지하되 중복 호출은 제거한다.
        self.application_numbers = list(dict.fromkeys(normalized))
        return self


class PatentImportItemRead(BaseModel):
    application_number: str
    status: PatentImportStatus
    document_id: UUID | None = None
    source_id: UUID | None = None
    title: str | None = None
    error: str | None = None


class PatentImportResponse(BaseModel):
    search_id: UUID
    imported: int
    already_imported: int
    failed: int
    items: list[PatentImportItemRead]

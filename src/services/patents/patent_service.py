"""검색 후보 저장 → 사용자 선택 → 상세 특허 저장 유스케이스."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.clients.llm.base import LLMClient
from src.core.exceptions import NotFoundError, ValidationError
from src.db.models.patent_document import PatentDocument
from src.db.models.patent_search import PatentSearch
from src.db.models.project_source import ProjectSource
from src.services.patents.kipris_client import KiprisClient, KiprisClientError
from src.services.patents.natural_query import NaturalPatentQuery, interpret_patent_request
from src.services.patents.parser import (
    PatentCandidate,
    PatentSearchPage,
    build_content_markdown,
    parse_detail_response,
    parse_search_response,
)
from src.services.patents.query_builder import PatentSearchCriteria, build_search_query

logger = structlog.get_logger(__name__)

KIPRIS_SOURCE_URL = "https://plus.kipris.or.kr/"


@dataclass(frozen=True)
class PatentImportResult:
    application_number: str
    status: Literal["imported", "already_imported", "failed"]
    document_id: UUID | None = None
    source_id: UUID | None = None
    title: str | None = None
    error: str | None = None


class PatentService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        client: KiprisClient | None = None,
        llm_client: LLMClient | None = None,
    ) -> None:
        self._session = session
        self._client = client or KiprisClient()
        self._llm_client = llm_client

    @property
    def available(self) -> bool:
        return self._client.available

    async def search(
        self,
        *,
        project_id: UUID,
        created_by: UUID,
        criteria: PatentSearchCriteria,
        query_text: str | None = None,
    ) -> PatentSearch:
        if not self.available:
            raise ValidationError(
                message="KIPRIS 특허 커넥터가 설정되지 않았습니다",
                code="KIPRIS_NOT_CONFIGURED",
            )

        built = build_search_query(
            query=criteria.query,
            title=criteria.title,
            abstract=criteria.abstract,
            claims=criteria.claims,
            ipc=criteria.ipc,
            applicant=criteria.applicant,
            inventor=criteria.inventor,
            application_date_from=criteria.application_date_from,
            application_date_to=criteria.application_date_to,
            patent=criteria.patent,
            utility=criteria.utility,
            legal_status=criteria.legal_status,
            sort_by=criteria.sort_by,
            descending=criteria.descending,
            page_no=criteria.page_no,
            num_of_rows=criteria.num_of_rows,
        )
        try:
            root = await self._client.search(built.params)
        except KiprisClientError as exc:
            raise ValidationError(
                message=str(exc),
                code="KIPRIS_SEARCH_FAILED",
            ) from exc

        page = parse_search_response(root)
        row = PatentSearch(
            project_id=project_id,
            created_by=created_by,
            query_text=(query_text or criteria.query).strip() or built.search_expression,
            search_expression=built.search_expression,
            kipris_params=built.params,
            results=[item.to_dict() for item in page.items],
            total_count=page.total_count,
            page_no=page.page_no,
            num_of_rows=page.num_of_rows,
        )
        self._session.add(row)
        await self._session.flush()
        await self._session.refresh(row)
        logger.info(
            "patents.search.saved",
            project_id=str(project_id),
            search_id=str(row.id),
            total_count=page.total_count,
            returned=len(page.items),
        )
        return row

    async def search_natural(
        self,
        *,
        project_id: UUID,
        created_by: UUID,
        text: str,
        application_date_from=None,
        application_date_to=None,
        patent: bool = True,
        utility: bool = False,
        legal_status: str | None = None,
        sort_by: str | None = None,
        descending: bool = True,
        page_no: int = 1,
        num_of_rows: int = 20,
    ) -> tuple[PatentSearch, NaturalPatentQuery]:
        """자연어 요청을 검색식으로 변환한 뒤 곧바로 KIPRIS를 조회한다."""
        interpreted = await interpret_patent_request(text, client=self._llm_client)
        if not interpreted.keyword:
            raise ValidationError(
                message="특허 검색 의도를 해석하지 못했습니다",
                code="PATENT_QUERY_INTERPRETATION_FAILED",
            )

        row = await self.search(
            project_id=project_id,
            created_by=created_by,
            query_text=interpreted.original_query,
            criteria=PatentSearchCriteria(
                query=interpreted.keyword,
                application_date_from=application_date_from,
                application_date_to=application_date_to,
                patent=patent,
                utility=utility,
                legal_status=legal_status,
                sort_by=sort_by,
                descending=descending,
                page_no=page_no,
                num_of_rows=num_of_rows,
            ),
        )
        return row, interpreted

    async def get_search(self, *, project_id: UUID, search_id: UUID) -> PatentSearch:
        row = (
            await self._session.execute(
                select(PatentSearch).where(
                    PatentSearch.id == search_id,
                    PatentSearch.project_id == project_id,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise NotFoundError(
                message="특허 검색 결과를 찾을 수 없습니다",
                code="PATENT_SEARCH_NOT_FOUND",
            )
        return row

    async def import_selected(
        self,
        *,
        project_id: UUID,
        search_id: UUID,
        selected_by: UUID,
        application_numbers: list[str],
    ) -> list[PatentImportResult]:
        if not self.available:
            raise ValidationError(
                message="KIPRIS 특허 커넥터가 설정되지 않았습니다",
                code="KIPRIS_NOT_CONFIGURED",
            )

        search = await self.get_search(project_id=project_id, search_id=search_id)
        candidates = {
            str(item.get("application_number") or ""): item
            for item in search.results
            if item.get("application_number")
        }
        unknown = [number for number in application_numbers if number not in candidates]
        if unknown:
            raise ValidationError(
                message="현재 검색 결과에 없는 특허가 선택되었습니다",
                code="PATENT_SELECTION_INVALID",
            )

        results: list[PatentImportResult] = []
        for application_number in application_numbers:
            existing = (
                await self._session.execute(
                    select(PatentDocument).where(
                        PatentDocument.project_id == project_id,
                        PatentDocument.application_number == application_number,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                results.append(
                    PatentImportResult(
                        application_number=application_number,
                        status="already_imported",
                        document_id=existing.id,
                        source_id=existing.project_source_id,
                        title=existing.title,
                    )
                )
                continue

            try:
                root = await self._client.detail(application_number)
                detail = parse_detail_response(root)
            except KiprisClientError as exc:
                logger.warning(
                    "patents.import.detail_failed",
                    project_id=str(project_id),
                    application_number=application_number,
                    error=str(exc),
                )
                results.append(
                    PatentImportResult(
                        application_number=application_number,
                        status="failed",
                        error=str(exc),
                    )
                )
                continue

            if detail is None:
                results.append(
                    PatentImportResult(
                        application_number=application_number,
                        status="failed",
                        error="KIPRIS 상세 서지정보를 해석하지 못했습니다",
                    )
                )
                continue

            # 상세 응답의 번호가 비어 있는 오래된 문헌도 검색 결과의 키로 정체성을 유지한다.
            if not detail.application_number:
                results.append(
                    PatentImportResult(
                        application_number=application_number,
                        status="failed",
                        error="상세 응답에 출원번호가 없습니다",
                    )
                )
                continue

            content_md = build_content_markdown(detail)
            source = ProjectSource(
                project_id=project_id,
                source_type="patent",
                title=(
                    detail.title
                    or candidates[application_number].get("invention_title")
                    or application_number
                )[:500],
                url=KIPRIS_SOURCE_URL,
                reliability="high",
                is_included=True,
                metadata_={
                    "origin": "kipris",
                    "source_kind": "patent",
                    "application_number": detail.application_number,
                    "search_id": str(search.id),
                    "search_expression": search.search_expression,
                    "kipris_params": search.kipris_params,
                    "register_status": detail.register_status,
                    "ipc": detail.ipc,
                    "content_md": content_md,
                    "size_bytes": len(content_md.encode("utf-8")),
                },
            )
            self._session.add(source)
            await self._session.flush()

            document = PatentDocument(
                project_id=project_id,
                project_source_id=source.id,
                search_id=search.id,
                selected_by=selected_by,
                application_number=detail.application_number,
                title=detail.title or detail.application_number,
                applicant_names=detail.applicants,
                inventor_names=detail.inventors,
                application_date=detail.application_date,
                register_status=detail.register_status,
                register_number=detail.register_number,
                register_date=detail.register_date,
                open_number=detail.open_number,
                open_date=detail.open_date,
                publication_number=detail.publication_number,
                publication_date=detail.publication_date,
                ipc_codes=detail.ipc,
                abstract=detail.abstract,
                claims=detail.claims,
                claim_count=detail.claim_count,
                final_disposal=detail.final_disposal,
                examiner_cited=detail.examiner_cited,
                rnd_info=detail.rnd,
                content_md=content_md,
                raw_data=detail.raw_data,
            )
            self._session.add(document)
            await self._session.flush()
            results.append(
                PatentImportResult(
                    application_number=application_number,
                    status="imported",
                    document_id=document.id,
                    source_id=source.id,
                    title=document.title,
                )
            )

        logger.info(
            "patents.import.done",
            project_id=str(project_id),
            search_id=str(search_id),
            requested=len(application_numbers),
            imported=sum(item.status == "imported" for item in results),
            failed=sum(item.status == "failed" for item in results),
        )
        return results


def candidates_from_search(row: PatentSearch) -> PatentSearchPage:
    """DB의 JSONB 검색 스냅샷을 parser DTO로 복원한다."""
    items = [
        PatentCandidate(
            application_number=str(item.get("application_number") or ""),
            invention_title=str(item.get("invention_title") or ""),
            applicant_name=str(item.get("applicant_name") or ""),
            application_date=str(item.get("application_date") or ""),
            register_status=str(item.get("register_status") or ""),
            register_number=str(item.get("register_number") or ""),
            register_date=str(item.get("register_date") or ""),
            open_number=str(item.get("open_number") or ""),
            open_date=str(item.get("open_date") or ""),
            publication_number=str(item.get("publication_number") or ""),
            publication_date=str(item.get("publication_date") or ""),
            ipc_number=str(item.get("ipc_number") or ""),
            abstract=str(item.get("abstract") or ""),
            drawing_url=str(item.get("drawing_url") or ""),
            big_drawing_url=str(item.get("big_drawing_url") or ""),
        )
        for item in row.results
    ]
    return PatentSearchPage(
        total_count=row.total_count,
        page_no=row.page_no,
        num_of_rows=row.num_of_rows,
        items=items,
    )

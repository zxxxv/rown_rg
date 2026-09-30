"""프로젝트 특허 검색 — KIPRIS 후보 확인 후 선택한 문헌만 프로젝트 자료로 저장."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.dependencies.auth import get_current_active_user
from src.api.dependencies.db import get_async_session
from src.api.dependencies.permissions import ADMINS, require_writer
from src.api.schemas.patents import (
    PatentCandidateRead,
    PatentImportItemRead,
    PatentImportRequest,
    PatentImportResponse,
    PatentNaturalSearchRequest,
    PatentNaturalSearchResponse,
    PatentQueryInterpretationRead,
    PatentSearchRequest,
    PatentSearchResponse,
)
from src.core.exceptions import AuthorizationError, NotFoundError
from src.db.models.project import Project
from src.db.models.user import User
from src.services.patents.patent_service import PatentService, candidates_from_search
from src.services.patents.query_builder import PatentSearchCriteria

router = APIRouter(prefix="/projects/{project_id}/patents", tags=["patents"])


async def _authorize_project(
    project_id: UUID,
    session: AsyncSession,
    current_user: User,
) -> Project:
    project = await session.get(Project, project_id)
    if project is None:
        raise NotFoundError(message="프로젝트를 찾을 수 없습니다", code="PROJECT_NOT_FOUND")
    if project.owner_id != current_user.id and current_user.role not in ADMINS:
        raise AuthorizationError(message="권한이 없습니다", code="FORBIDDEN")
    return project


def _search_response(row) -> PatentSearchResponse:
    page = candidates_from_search(row)
    return PatentSearchResponse(
        search_id=row.id,
        search_expression=row.search_expression,
        total_count=page.total_count,
        page_no=page.page_no,
        num_of_rows=page.num_of_rows,
        items=[PatentCandidateRead(**item.to_dict()) for item in page.items],
        created_at=row.created_at,
    )


@router.post("/search", response_model=PatentSearchResponse)
async def search_patents(
    project_id: UUID,
    data: PatentSearchRequest,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> PatentSearchResponse:
    await _authorize_project(project_id, session, current_user)
    service = PatentService(session)
    criteria = PatentSearchCriteria(
        query=data.query,
        title=data.title,
        abstract=data.abstract,
        claims=data.claims,
        ipc=data.ipc,
        applicant=data.applicant,
        inventor=data.inventor,
        application_date_from=data.application_date_from,
        application_date_to=data.application_date_to,
        patent=data.patent,
        utility=data.utility,
        legal_status=data.legal_status,
        sort_by=data.sort_by,
        descending=data.descending,
        page_no=data.page_no,
        num_of_rows=data.num_of_rows,
    )
    row = await service.search(
        project_id=project_id,
        created_by=current_user.id,
        criteria=criteria,
    )
    return _search_response(row)


@router.post("/search/natural", response_model=PatentNaturalSearchResponse)
async def search_patents_natural(
    project_id: UUID,
    data: PatentNaturalSearchRequest,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> PatentNaturalSearchResponse:
    await _authorize_project(project_id, session, current_user)
    row, interpreted = await PatentService(session).search_natural(
        project_id=project_id,
        created_by=current_user.id,
        text=data.text,
        application_date_from=data.application_date_from,
        application_date_to=data.application_date_to,
        patent=data.patent,
        utility=data.utility,
        legal_status=data.legal_status,
        sort_by=data.sort_by,
        descending=data.descending,
        page_no=data.page_no,
        num_of_rows=data.num_of_rows,
    )
    base = _search_response(row)
    return PatentNaturalSearchResponse(
        **base.model_dump(),
        interpretation=PatentQueryInterpretationRead(
            original_query=interpreted.original_query,
            normalized_topic=interpreted.normalized_topic,
            keyword=interpreted.keyword,
            keyword_en=interpreted.keyword_en,
            cpc_prefixes=interpreted.cpc_prefixes,
            used_fallback=interpreted.used_fallback,
        ),
    )


@router.get("/searches/{search_id}", response_model=PatentSearchResponse)
async def get_patent_search(
    project_id: UUID,
    search_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> PatentSearchResponse:
    await _authorize_project(project_id, session, current_user)
    row = await PatentService(session).get_search(project_id=project_id, search_id=search_id)
    return _search_response(row)


@router.post("/import", response_model=PatentImportResponse)
async def import_patents(
    project_id: UUID,
    data: PatentImportRequest,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> PatentImportResponse:
    await _authorize_project(project_id, session, current_user)
    results = await PatentService(session).import_selected(
        project_id=project_id,
        search_id=data.search_id,
        selected_by=current_user.id,
        application_numbers=data.application_numbers,
    )
    items = [
        PatentImportItemRead(
            application_number=item.application_number,
            status=item.status,
            document_id=item.document_id,
            source_id=item.source_id,
            title=item.title,
            error=item.error,
        )
        for item in results
    ]
    return PatentImportResponse(
        search_id=data.search_id,
        imported=sum(item.status == "imported" for item in results),
        already_imported=sum(item.status == "already_imported" for item in results),
        failed=sum(item.status == "failed" for item in results),
        items=items,
    )

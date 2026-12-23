import asyncio
import copy
import hashlib
import re
from collections.abc import Awaitable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4
from zipfile import BadZipFile

import sentry_sdk
import structlog
from fastapi import APIRouter, BackgroundTasks, Depends, File, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.api.dependencies.auth import get_current_active_user
from src.api.dependencies.cost_limit import enforce_cost_limit
from src.api.dependencies.db import get_async_session
from src.api.dependencies.permissions import ADMINS, require_writer
from src.api.schemas.execution import DecideRequest, ProgressResponse, RunResponse
from src.api.schemas.project import (
    AnalystRead,
    ConfigUpdateRequest,
    LibraryAttachRequest,
    ManualVersionRequest,
    ManualVersionResponse,
    OutlineIn,
    PresetChapterRead,
    PresetDetailRead,
    PresetRead,
    PresetSectionRead,
    PresetVisibilityUpdate,
    ProjectCreate,
    ProjectRead,
    ReportVersionDetail,
    ReportVersionRead,
    SectionHistoryEntry,
    SectionHistoryResponse,
    SourceIncludeUpdate,
    SourceItemRead,
    UserPresetRead,
    UserPresetUpsert,
    VerifyFindingRead,
    VerifyFindingResolve,
    VersionDiffEntry,
    VersionDiffResponse,
    VersionSection,
)
from src.api.schemas.section import (
    ChapterNode,
    ClaimAlignmentRead,
    ElsewhereNumberRead,
    EvidenceChunk,
    EvidenceInfo,
    FigurePlaceholder,
    GroundedNumberRead,
    InjectionSuspectRead,
    LostEvidenceBlock,
    NumberRelocationRead,
    ProcessingInfo,
    SectionBlockRewriteRequest,
    SectionCitation,
    SectionContentResponse,
    SectionContentUpdate,
    SectionEvidenceResponse,
    SectionNode,
    SectionRewriteRequest,
    SectionTreeResponse,
    SourceChunkRead,
    SourceDocumentResponse,
    SpanCandidateRead,
)
from src.api.schemas.source_stats import (
    ChapterEvidenceComposition,
    EvidenceCompositionResponse,
    EvidenceTally,
    SourceUsageResponse,
)
from src.api.uploads import read_validated_upload
from src.core.charts import has_chart_fence
from src.core.citations import numbers_in_order
from src.core.clock import now as clock_now
from src.core.config import settings
from src.core.exceptions import AuthorizationError, NotFoundError, ValidationError
from src.core.outline import normalize_outline
from src.core.section_plan import (
    SECTION_PLAN_KEY,
    _countries_or_default,
    dump_section_plan,
    load_section_plan,
    plan_from_config,
)
from src.core.sentry_budget import capture_budgeted
from src.core.state import ProjectState
from src.core.types import (
    ProjectStage,
    ReviewGate,
    SectionCandidate,
    SectionCandidateSet,
    SectionDraft,
    SectionPlan,
    SourceRef,
    SourceType,
)
from src.db.models.chunk import Chunk
from src.db.models.library_node import LibraryNode
from src.db.models.project import Project
from src.db.models.project_source import ProjectSource
from src.db.models.review_point import ReviewPoint
from src.db.models.section import Section
from src.db.models.token_usage import TokenUsage
from src.db.models.user import User
from src.db.models.user_prompt import UserPrompt
from src.db.models.verify_finding import VerifyFinding
from src.db.session import open_session
from src.prompts import list_presets, load_preset
from src.services.export.report import export_file_pattern, export_filename
from src.services.generation.planner import MAX_SECTIONS
from src.services.indexing.exclusion import apply_index_outcome
from src.services.indexing.published_year import year_from_page_age
from src.services.indexing.vector import SourceInput
from src.services.jobs import is_running as job_running
from src.services.projects.derive import sync_project_stage
from src.services.prompts import resolve_analysts
from src.services.qa.alignment import align_section
from src.services.qa.gate import line_accounting, uncited_units, uncovered_units
from src.services.sections.drift import content_fingerprint
from src.services.sections.evidence import marker_chunk_ids
from src.services.stats.source_usage import build_source_usage
from src.services.user_presets import (
    create_user_preset,
    delete_user_preset,
    get_readable_preset,
    get_user_preset,
    import_public_preset,
    list_public_presets,
    list_user_presets,
    parse_personal_key,
    personal_preset_key,
    update_user_preset,
)
from src.workflows import cancel
from src.workflows.events import active_steps, emit_error, last_event_at, last_step
from src.workflows.runner import get_pending_gate, is_running, queue_status, resume_run, start_run

# 단계 기반 근사 진행률 — 섹션 단위 세밀화는 추후 진행 이벤트로
_STAGE_PERCENT: dict[str, int] = {
    ProjectStage.CREATED.value: 0,
    ProjectStage.PLANNING.value: 5,
    ProjectStage.RESEARCHING.value: 20,
    ProjectStage.INDEXING.value: 40,
    ProjectStage.WRITING.value: 60,
    ProjectStage.REVIEWING.value: 85,
    ProjectStage.COMPLETED.value: 100,
    ProjectStage.ARCHIVED.value: 100,
    ProjectStage.CANCELLED.value: 0,
}

# 목록 화면의 '진행 중' 탭 — 단일 단계가 아니라 완료·보관·취소가 아닌 모든 진행 단계를 묶는다.
# (created·researching·indexing·writing·reviewing) 프론트는 status=in_progress로 요청한다.
_IN_PROGRESS_FILTER = "in_progress"
_IN_PROGRESS_STATUSES = (
    ProjectStage.CREATED.value,
    ProjectStage.PLANNING.value,
    ProjectStage.RESEARCHING.value,
    ProjectStage.INDEXING.value,
    ProjectStage.WRITING.value,
    ProjectStage.REVIEWING.value,
)

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/projects", tags=["projects"])

# 생성 화면 프리셋 드롭다운용 — 카탈로그(src.prompts)가 단일 진실.
presets_router = APIRouter(prefix="/presets", tags=["presets"])

# 섹션별 담당 에이전트 배정 UI용 — 역시 파일 카탈로그가 단일 진실.
analysts_router = APIRouter(prefix="/analysts", tags=["analysts"])


def _validate_outline_config(
    config: dict, known_analysts: set[str], *, fresh_ids: bool = False
) -> dict:
    """config.outline이 있으면 형태·섹션 수·에이전트 이름을 검증하고 **정규화해 돌려준다**.

    outline은 planner LLM을 우회해 그대로 실행되므로 생성/수정 시점에 막는 게
    마지막 방어선이다. known_analysts는 개인→시스템 병합 카탈로그의 id·name 집합
    (개인 에이전트도 배정 가능하도록 호출부에서 resolve_analysts로 계산해 넘긴다).

    정규화(core/outline.normalize_outline)는 두 가지다: ① 장·절에 안정 id를 채운다
    (절 정체성의 닻 — plan·리허설·본문 행이 이 id를 따른다), ② builds_on의 번호
    표기("4.1")를 제출된 위치 기준으로 id 토큰("s:<uuid>")으로 바꿔 저장한다 —
    이후 절을 끼워 넣어도 참조가 말없이 다른 절을 가리키지 않는다. 호출부는
    **반드시 반환값을 저장**해야 한다(원본 config는 id가 비어 있다).
    """
    outline = config.get("outline")
    if outline is None:
        return config
    try:
        parsed = OutlineIn.model_validate(outline)
    except PydanticValidationError as e:
        # 어느 절의 어느 칸이 왜 틀렸는지 사람 말로 — "String should have at most 300
        # characters"만 보여줘서는 300자가 어느 칸인지 알 수 없다(2026-09-17 운영: 목차
        # 저장 422를 11번 받고도 원인을 못 찾았다. 300자 칸은 특허 검색어뿐이었다).
        from src.api.middleware.error_handler import _field_path, _friendly_reason

        first = e.errors()[0]
        where = _field_path(("chapters", *tuple(first.get("loc", ()))[1:]))
        reason = _friendly_reason(first)
        detail = f"{where}: {reason}" if where else reason
        raise ValidationError(
            message=f"목차 저장 불가 — {detail}", code="INVALID_OUTLINE"
        ) from None
    sections = [s for ch in parsed.chapters for s in ch.sections]
    if not sections:
        raise ValidationError(message="outline에 섹션이 없습니다", code="INVALID_OUTLINE")
    if len(sections) > MAX_SECTIONS:
        raise ValidationError(
            message=f"섹션이 너무 많습니다: {len(sections)}개 (최대 {MAX_SECTIONS})",
            code="OUTLINE_TOO_LARGE",
        )
    unknown = sorted({name for s in sections for name in s.analysts} - known_analysts)
    if unknown:
        raise ValidationError(
            message=f"알 수 없는 분석 에이전트: {', '.join(unknown)}",
            code="UNKNOWN_ANALYST",
        )
    # builds_on 검증+정규화 — 유령 절·자기 참조·상한 초과는 생성 시점에 막는다.
    # 실행 시점(assign_levels)에도 같은 가드가 있지만 그건 절단·경고이고, 여기는
    # 사람이 고칠 수 있는 마지막 자리라 명시적으로 알린다.
    normalized_outline, ref_errors = normalize_outline(outline, fresh_ids=fresh_ids)
    if ref_errors:
        raise ValidationError(
            message=f"builds_on 오류: {ref_errors[0]}",
            code="INVALID_BUILDS_ON",
        )
    return {**config, "outline": normalized_outline}


async def _validate_rules_config(session: AsyncSession, owner_id: UUID, config: dict) -> None:
    """config.rules(개인 작성 규칙 id 목록)가 내 규칙인지 확인한다.

    규칙은 보고서 전체의 문체·출처 계약이라 프로젝트에서 한 번 고르고 고정된다.
    남의 id를 넣어도 조용히 무시되면 '골랐는데 안 먹는' 거짓 스위치가 되므로 막는다.
    """
    raw = config.get("rules")
    if not raw:
        return
    if not isinstance(raw, list) or len(raw) > 10:
        raise ValidationError(message="rules 형식이 올바르지 않습니다", code="INVALID_RULES")
    try:
        ids = [UUID(str(x)) for x in raw]
    except (ValueError, TypeError):
        raise ValidationError(
            message="rules 형식이 올바르지 않습니다", code="INVALID_RULES"
        ) from None
    rows = (
        (
            await session.execute(
                select(UserPrompt.id).where(
                    UserPrompt.owner_id == owner_id,
                    UserPrompt.kind == "rule",
                    UserPrompt.id.in_(ids),
                )
            )
        )
        .scalars()
        .all()
    )
    missing = sorted(str(i) for i in set(ids) - set(rows))
    if missing:
        raise ValidationError(
            message=f"내 작성 규칙이 아닙니다: {', '.join(missing)}", code="UNKNOWN_RULE"
        )


async def _known_analyst_names(session: AsyncSession, owner_id: UUID) -> set[str]:
    """개인→시스템 병합 에이전트의 id·name 집합(outline 검증용)."""
    known: set[str] = set()
    for a in await resolve_analysts(session, owner_id):
        known.add(a.id)
        known.add(a.name)
    return known


def _preset_summary(domain_context: str | None) -> str | None:
    """프리셋 카드에 실을 한 줄 설명 — domain_context의 첫 문장.

    domain_context는 설계 브리프에 넣는 긴 배경 설명이라 통째로는 카드에 못 싣는다.
    첫 문장이 "R&D 사업의 예비타당성조사 기획 보고서"처럼 유형을 그대로 말해 준다
    (8종 전부 확인). 첫 문장이 없거나 너무 길면 카드를 비운다 — 잘린 문장을 보여
    주느니 개수 골격만 보이는 편이 낫다.
    """
    text = (domain_context or "").strip()
    if not text:
        return None
    first = text.split(". ")[0].strip().rstrip(".")
    return first if 0 < len(first) <= 60 else None


def _preset_counts(outline: dict) -> tuple[int, int]:
    chapters = outline.get("chapters") or []
    return len(chapters), sum(len(ch.get("sections") or []) for ch in chapters)


@presets_router.get("", response_model=list[PresetRead])
async def get_presets(
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> list[PresetRead]:
    """보고서 유형 프리셋 카탈로그 — 시스템(파일) + 내 프리셋(DB) 병합.

    자유 주제는 preset=None으로 생성하면 된다. 개인 프리셋은 scope='personal',
    id="u:<uuid>"로 실려 시스템 프리셋과 같은 선택 코드 경로를 탄다.
    """
    items = [
        PresetRead(
            id=p.id,
            name=p.name,
            desc=p.desc,
            summary=_preset_summary(p.domain_context),
            n_chapters=len(p.chapters),
            n_sections=sum(len(ch.sections) for ch in p.chapters),
        )
        for p in list_presets()
    ]
    for row in await list_user_presets(session, current_user.id):
        n_ch, n_sec = _preset_counts(row.outline)
        items.append(
            PresetRead(
                id=personal_preset_key(row.id),
                name=row.name,
                desc=row.description or "내가 저장한 목차 구성",
                n_chapters=n_ch,
                n_sections=n_sec,
                scope="personal",
                updated_at=row.updated_at,
                is_public=row.is_public,
            )
        )
    # 남이 공개한 프리셋 — 덮어쓰지 않고 뒤에 붙기만 한다(에이전트 공유와 같은 규약).
    taken = {p.name for p in items}
    for row, owner_name in await list_public_presets(session, current_user.id):
        n_ch, n_sec = _preset_counts(row.outline)
        # 이름이 겹칠 때만 소유자를 덧붙인다 — 안 겹치면 원래 이름 그대로 보인다.
        name = row.name if row.name not in taken else f"{row.name} ({owner_name})"
        taken.add(name)
        items.append(
            PresetRead(
                id=personal_preset_key(row.id),
                name=name,
                desc=row.description or f"{owner_name}이 공개한 목차 구성",
                n_chapters=n_ch,
                n_sections=n_sec,
                scope="shared",
                owner_name=owner_name,
                updated_at=row.updated_at,
            )
        )
    return items


@presets_router.post(
    "/personal", response_model=UserPresetRead, status_code=status.HTTP_201_CREATED
)
async def create_personal_preset(
    data: UserPresetUpsert,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> UserPresetRead:
    """목차 편집기의 현재 구성을 내 프리셋으로 저장 — 프로젝트 간 구성 재사용."""
    row = await create_user_preset(
        session,
        current_user.id,
        name=data.name.strip(),
        description=data.description,
        outline={"chapters": [ch.model_dump() for ch in data.chapters]},
        is_public=data.is_public,
        overwrite=data.overwrite,
    )
    n_ch, n_sec = _preset_counts(row.outline)
    return UserPresetRead(
        id=row.id,
        key=personal_preset_key(row.id),
        name=row.name,
        description=row.description,
        n_chapters=n_ch,
        n_sections=n_sec,
        is_public=row.is_public,
        updated_at=row.updated_at,
    )


@presets_router.put("/personal/{preset_id}", response_model=UserPresetRead)
async def update_personal_preset(
    preset_id: UUID,
    data: UserPresetUpsert,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> UserPresetRead:
    row = await update_user_preset(
        session,
        current_user.id,
        preset_id,
        name=data.name.strip(),
        description=data.description,
        outline={"chapters": [ch.model_dump() for ch in data.chapters]},
        is_public=data.is_public,
    )
    n_ch, n_sec = _preset_counts(row.outline)
    return UserPresetRead(
        id=row.id,
        key=personal_preset_key(row.id),
        name=row.name,
        description=row.description,
        n_chapters=n_ch,
        n_sections=n_sec,
        is_public=row.is_public,
        updated_at=row.updated_at,
    )


@presets_router.patch("/personal/{preset_id}/visibility", response_model=UserPresetRead)
async def set_preset_visibility(
    preset_id: UUID,
    data: PresetVisibilityUpdate,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> UserPresetRead:
    """공개 토글 전용 — 목록에서 바로 켜고 끈다(2026-08-20 사용자 요청).

    PUT은 목차 전체를 요구해 토글용으로 못 쓴다(목록 화면은 outline을 안 들고 있다).
    """
    row = await get_user_preset(session, current_user.id, preset_id)
    row.is_public = data.is_public
    await session.flush()
    await session.refresh(row)
    n_ch, n_sec = _preset_counts(row.outline)
    return UserPresetRead(
        id=row.id,
        key=personal_preset_key(row.id),
        name=row.name,
        description=row.description,
        n_chapters=n_ch,
        n_sections=n_sec,
        is_public=row.is_public,
        updated_at=row.updated_at,
    )


@presets_router.post(
    "/personal/import/{source_id}",
    response_model=UserPresetRead,
    status_code=status.HTTP_201_CREATED,
)
async def import_shared_preset(
    source_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> UserPresetRead:
    """공개된 남의 목차 프리셋을 내 것으로 가져온다(복제, 비공개로).

    바로 쓰는 건 목록에서 고르면 되고(3층 병합), 가져오기는 고쳐 쓸 때를 위한 것이다.
    """
    row = await import_public_preset(session, current_user.id, source_id)
    n_ch, n_sec = _preset_counts(row.outline)
    return UserPresetRead(
        id=row.id,
        key=personal_preset_key(row.id),
        name=row.name,
        description=row.description,
        n_chapters=n_ch,
        n_sections=n_sec,
        is_public=row.is_public,
        updated_at=row.updated_at,
    )


@presets_router.delete("/personal/{preset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_personal_preset(
    preset_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> None:
    await delete_user_preset(session, current_user.id, preset_id)


@presets_router.get("/{preset_key}", response_model=PresetDetailRead)
async def get_preset_detail(
    preset_key: str,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> PresetDetailRead:
    """프리셋 전체 골격(챕터·섹션·방향·핵심포인트·담당 에이전트).

    생성 화면에서 프리셋을 클릭해 들어가면 이 골격이 목차 편집기의 초기값이 된다.
    "u:<uuid>"는 내 프리셋 — 시스템과 같은 응답 모양이라 프론트 로드 코드가 같다.
    """
    personal_id = parse_personal_key(preset_key)
    if personal_id is not None:
        # 내 것이거나 공개된 것 — 골격을 봐야 목차 편집기의 초기값으로 쓸 수 있다.
        # 관리자는 비공개도 열람만 가능(라이브러리 '사용자별 자료' 미러).
        row = await get_readable_preset(
            session,
            current_user.id,
            personal_id,
            is_admin=current_user.role in ADMINS,
        )
        return PresetDetailRead(
            id=preset_key,
            name=row.name,
            desc=row.description or "",
            domain_context="",
            chapters=row.outline.get("chapters") or [],
        )
    try:
        p = load_preset(preset_key)
    except KeyError:
        raise NotFoundError(message="프리셋을 찾을 수 없습니다", code="PRESET_NOT_FOUND") from None
    return PresetDetailRead(
        id=p.id,
        name=p.name,
        desc=p.desc,
        domain_context=p.domain_context,
        chapters=[
            PresetChapterRead(
                title=ch.title,
                sections=[
                    PresetSectionRead(
                        title=s.title,
                        direction=s.direction,
                        key_points=list(s.key_points),
                        agents=list(s.agents),
                        builds_on=list(s.builds_on),
                        patent_keyword=getattr(s, "patent_keyword", "") or "",
                        # 시스템 프리셋(prompts/loader.PresetSection)에는 이 필드가 없다 -
                        # 기본 4개국. 빈 목록은 '해외 안 함'이라 or로 덮지 않는다.
                        patent_countries=_countries_or_default(
                            getattr(s, "patent_countries", None)
                        ),
                    )
                    for s in ch.sections
                ],
            )
            for ch in p.chapters
        ],
    )


@analysts_router.get("", response_model=list[AnalystRead])
async def get_analysts(
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> list[AnalystRead]:
    """분석 에이전트 카탈로그 — 섹션별 담당 배정 UI의 선택지.

    시스템 → 내 개인(덮어쓰기/추가) → 남이 공개한 에이전트(추가) 순 병합 목록.
    """
    return [
        AnalystRead(
            id=a.id,
            name=a.name,
            cat=a.cat,
            desc=a.desc,
            pages=a.volume_target.pages if a.volume_target else None,
            shared=a.shared,
            owner_name=a.owner_name,
            queries=list(a.queries),
        )
        for a in await resolve_analysts(session, current_user.id)
    ]


async def _get_authorized_project(
    project_id: UUID,
    session: AsyncSession,
    current_user: User,
) -> Project:
    """프로젝트 로드 + 소유자/관리자 권한 확인."""
    project = await session.get(Project, project_id, options=[selectinload(Project.owner)])
    if project is None:
        raise NotFoundError(message="프로젝트를 찾을 수 없습니다", code="PROJECT_NOT_FOUND")
    if project.owner_id != current_user.id and current_user.role not in ADMINS:
        raise AuthorizationError(message="권한이 없습니다", code="FORBIDDEN")
    return project


@router.post("", response_model=ProjectRead, status_code=status.HTTP_201_CREATED)
async def create_project(
    data: ProjectCreate,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> Project:
    # preset은 파일 카탈로그(src.prompts)가 단일 진실 — 생성 시점에 키를 검증해 확정한다.
    # None이면 자유 주제(프리셋 없는 일반 목차 설계), "u:<uuid>"면 내가 저장한 프리셋.
    if data.preset is not None:
        personal_id = parse_personal_key(data.preset)
        if personal_id is not None:
            try:
                # 남이 공개한 프리셋으로도 프로젝트를 만들 수 있어야 공유가 성립한다.
                await get_readable_preset(session, current_user.id, personal_id)
            except NotFoundError:
                raise ValidationError(
                    message=f"알 수 없는 프리셋입니다: {data.preset}", code="UNKNOWN_PRESET"
                ) from None
        else:
            try:
                load_preset(data.preset)
            except KeyError:
                available = ", ".join(p.name for p in list_presets())
                raise ValidationError(
                    message=f"알 수 없는 프리셋입니다: {data.preset} (가능: {available})",
                    code="UNKNOWN_PRESET",
                ) from None
    # 목차는 사람이 만든다(2026-08-03 확정): AI 목차 설계 경로를 쓰지 않으므로
    # outline 없는 생성은 거부한다 — 실행 시점이 아니라 생성 시점에 막는다.
    if data.config.get("outline") is None:
        raise ValidationError(
            message="목차가 필요합니다 - 생성 화면에서 장·절을 구성하세요 (config.outline)",
            code="OUTLINE_REQUIRED",
        )
    # 서버 내부 키 제거 — 다른 프로젝트 config를 복사해 생성하는 경로(검증런 복제
    # 스크립트)가 _section_plan까지 실어 보내면, 새 프로젝트가 **남의 절 id로** 돈다.
    # sections.id는 전역 PK라 원본 프로젝트의 행이 살아 있는 동안 이 프로젝트의 절
    # 저장이 전부 duplicate key로 실패한다(2026-08-21 6차 검증런 실사고 — 증분 20회
    # + 조립 전량 저장까지 침묵 실패, 본문 유실). 계획·스냅샷은 서버가 만든다.
    stripped_config = {k: v for k, v in data.config.items() if k not in _INTERNAL_CONFIG_KEYS}
    # fresh_ids: sections.id는 전역 PK라, 남의 config를 복사해 만들어도 절 id가
    # 겹치면 안 된다 — 생성은 항상 새 정체성으로 시작한다.
    normalized_config = _validate_outline_config(
        stripped_config, await _known_analyst_names(session, current_user.id), fresh_ids=True
    )
    await _validate_rules_config(session, current_user.id, normalized_config)
    # 한도 사전 검사 — 초과 상태면 생성 자체를 429로 막는다(만들어놓고 실행 못 하는 orphan·
    # '생성됨'+'실행 실패' 겹침 방지). 메시지는 사람이 읽을 수 있는 사유를 그대로 전달한다.
    from src.clients.llm.quota_gate import check_user_quota

    await check_user_quota(current_user.id)
    project = Project(
        title=data.title,
        topic=data.topic,
        preset=data.preset,
        config=normalized_config,
        depth_mode=data.depth_mode,
        owner_id=current_user.id,
        status=ProjectStage.CREATED.value,
    )
    session.add(project)
    await session.flush()
    await session.refresh(project, ["owner"])
    # 커밋 소유권 규칙의 예외: 생성 직후 클라이언트가 곧바로 /run·조회를 부른다
    # (자동 실행 UX). 티어다운 커밋은 응답 전송 뒤라 그 사이 도착한 요청이
    # 미커밋 행을 못 보고 404가 난다(2026-08-03 실측, 13ms 간격) — 응답 전에
    # 커밋한다. expire_on_commit=False라 이후 직렬화도 안전.
    await session.commit()
    return project


@router.get("", response_model=list[ProjectRead])
async def list_projects(
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
    limit: int = 50,
    offset: int = 0,
    status: str | None = None,
    q: str | None = None,
    preset: str | None = None,
    scope: str = "mine",
) -> list[ProjectRead]:
    """프로젝트 목록(최신순).

    scope=mine(기본)은 내 것만, scope=all은 전체 — 단 all은 admin·super_admin만 허용
    (일반 사용자는 scope와 무관하게 항상 자기 것). status=단계 필터, q=제목·주제·소유자명 검색.
    """
    if status is not None and status != _IN_PROGRESS_FILTER and status not in _STAGE_PERCENT:
        raise ValidationError(
            message=(
                f"알 수 없는 status: {status} "
                f"(가능: {_IN_PROGRESS_FILTER}, {', '.join(_STAGE_PERCENT)})"
            ),
            code="INVALID_STATUS_FILTER",
        )
    if scope not in ("mine", "all"):
        raise ValidationError(message="scope는 mine 또는 all 이어야 합니다", code="INVALID_SCOPE")
    is_admin = current_user.role in ADMINS

    stmt = select(Project).options(selectinload(Project.owner))
    # 가시성: 일반 사용자는 항상 자기 것. 관리자는 scope=all일 때만 전체.
    if not (is_admin and scope == "all"):
        stmt = stmt.where(Project.owner_id == current_user.id)
    if status == _IN_PROGRESS_FILTER:
        # 조립까지 끝났어도 **확정 전이면 진행 중**이다 - 아직 손보는 문서라
        # 완료 칸에 두면 "다 된 것"으로 읽힌다(2026-08-26 결정).
        stmt = stmt.where(
            or_(
                Project.status.in_(_IN_PROGRESS_STATUSES),
                and_(
                    Project.status == ProjectStage.COMPLETED.value,
                    Project.finalized_at.is_(None),
                ),
            )
        )
    elif status == ProjectStage.COMPLETED.value:
        # 완료 = **최종 확정된 것만**. 파이프라인 완주는 사이클이 끝난 것일 뿐이고,
        # 사람이 확정 버튼을 눌러야 납품본이다(0045 완성 선언 분리의 화면 쪽 결말).
        stmt = stmt.where(
            Project.status == ProjectStage.COMPLETED.value,
            Project.finalized_at.is_not(None),
        )
    elif status is not None:
        stmt = stmt.where(Project.status == status)
    # 보고서 유형(프리셋) 필터 — 목록에서 유형별로 좁혀 보기 위함. 자유 주제는
    # preset이 비어 있으므로 'blank' 토큰으로 그것만 고를 수 있게 한다.
    if preset:
        # 자유 주제 = 프리셋 없음 + 개인 프리셋(u:<uuid>). 개인 프리셋은 보고서
        # '유형'이 아니라 개인이 저장한 목차라 유형 분류상 자유 주제다(2026-09-02 결정
        # — 저장할 때마다 유형 필터에 새 항목이 자라던 문제).
        stmt = stmt.where(
            or_(Project.preset.is_(None), Project.preset.like("u:%"))
            if preset == "blank"
            else Project.preset == preset
        )
    if q:
        pattern = f"%{q}%"
        # 제목·주제·소유자명 검색(소유자명은 owner join으로).
        stmt = stmt.join(User, Project.owner_id == User.id).where(
            or_(
                Project.title.ilike(pattern),
                Project.topic.ilike(pattern),
                User.name.ilike(pattern),
            )
        )
    stmt = stmt.order_by(Project.created_at.desc()).limit(limit).offset(offset)
    projects = list((await session.execute(stmt)).scalars())
    # 개인 프리셋(u:<uuid>) 이름 해석 — 카탈로그 프리셋은 id가 곧 라벨이지만 개인
    # 프리셋 이름은 서버만 안다. 안 내려주면 카드에 원시 키가 노출된다(2026-09-02 실측).
    names = await _personal_preset_names(session, {p.preset for p in projects if p.preset})
    out: list[ProjectRead] = []
    for p in projects:
        read = ProjectRead.model_validate(p)
        read.preset_name = names.get(p.preset or "")
        out.append(read)
    return out


async def _personal_preset_names(session: AsyncSession, keys: set[str]) -> dict[str, str]:
    """u:<uuid> 프리셋 키 → 표시 이름. 지워진 프리셋 키는 조용히 빠진다(호출부 폴백)."""
    from src.db.models.user_preset import UserPreset

    by_key = {k: pid for k in keys if (pid := parse_personal_key(k)) is not None}
    if not by_key:
        return {}
    rows = (
        await session.execute(
            select(UserPreset.id, UserPreset.name).where(UserPreset.id.in_(by_key.values()))
        )
    ).all()
    by_id = dict(rows)
    return {k: by_id[pid] for k, pid in by_key.items() if pid in by_id}


@router.get("/{project_id}", response_model=ProjectRead)
async def get_project(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> ProjectRead:
    project = await _get_authorized_project(project_id, session, current_user)
    # 본문 총 글자 수 — DB에서 합산한다(수천 자 본문을 파이썬으로 끌어오지 않는다).
    total = (
        await session.execute(
            select(func.coalesce(func.sum(func.length(Section.content)), 0)).where(
                Section.project_id == project.id
            )
        )
    ).scalar_one()
    # 단계는 **산출물에서 되짚어** 답한다. 컬럼 하나가 "어디까지 왔나"와 "지금 뭐가
    # 도나"를 겸하던 탓에, 멈춘 뒤에도 "AI가 자료를 검색하고 있습니다"가 스피너와 함께
    # 남았다(2026-08-25 재개 사고). 여기서 다시 새겨 옛 행도 열어 보는 순간 낫는다.
    if await sync_project_stage(session, project, running=is_running(project.id)):
        # flush가 updated_at(onupdate)을 만료시킨다 - 그대로 직렬화하면 pydantic이
        # 그 칸을 읽다가 비동기 밖에서 IO를 시도한다(MissingGreenlet). 미리 되읽는다.
        await session.refresh(project)
    # 최근 수정 = 프로젝트 행과 본문(절) 편집 중 늦은 쪽 — 절 재작성·수동 편집은
    # projects.updated_at을 안 건드려 화면의 "최근 수정"이 옛 날짜에 멈춰 보였다
    # (2026-08-31 지시: 본문이 바뀌면 자동 반영).
    last_section_edit = (
        await session.execute(
            select(func.max(Section.updated_at)).where(Section.project_id == project.id)
        )
    ).scalar_one()
    read = ProjectRead.model_validate(project)
    read.total_chars = int(total)
    if last_section_edit is not None and (
        read.updated_at is None or last_section_edit > read.updated_at
    ):
        read.updated_at = last_section_edit
    if project.preset:
        read.preset_name = (await _personal_preset_names(session, {project.preset})).get(
            project.preset
        )
    return read


@router.post("/{project_id}/run", response_model=RunResponse, status_code=status.HTTP_202_ACCEPTED)
async def run_project(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    # 역할 먼저, 비용 나중 — 뷰어에게 "한도 초과(429)"라고 답하면 거짓말이다. 실제 사유는
    # "열람 전용이라 실행할 수 없음(403)"이고, 뷰어 한도가 $0인 덕에 우연히 막히고
    # 있었을 뿐이다(2026-08-26 실측: 한도를 올리면 뷰어가 런을 시작할 수 있었다).
    _writer: Annotated[User, Depends(require_writer)],
    # 비용 한도 게이트를 실행 진입점에 배선 — 초과 시 프로젝트 조회 전에 429로 빠르게 막는다.
    # (enforce_cost_limit이 내부에서 get_current_active_user를 호출하고 User를 반환)
    current_user: Annotated[User, Depends(enforce_cost_limit)],
) -> RunResponse:
    project = await _get_authorized_project(project_id, session, current_user)
    # 게이트 대기는 '멈춘 런'이 아니다 — 아래 크래시 복구용 재개와 겉모습(작업 단계
    # status + 살아 있는 태스크 없음)이 같아 /run이 승인 없이 다음 단계로 넘어갔다.
    # SOURCE_POOL을 건너뛰면 자료 채택·제외가 미반영인 채 작성되고, section_plan도
    # 미복원(pending payload는 _rehydrate_section_plan이 못 읽음) →
    # write.plan_fallback으로 목차가 2절(개요·분석)로 붕괴한다. 올바른 경로는 /decide.
    if await get_pending_gate(session, project.id) is not None:
        raise ValidationError(
            message="검토 대기 중입니다 - 검토를 완료(승인)해야 이어서 진행됩니다",
            code="GATE_PENDING",
        )
    # 새로 생성된 프로젝트만 실행(thread_id=project_id 재사용 충돌 회피).
    # 주의: 여기서 status를 미리 researching으로 바꾸면 안 된다 — 상태는 척추의
    # 진행 위치라서 선점하면 _execute가 research 단계를 건너뛴다(2026-08-03 실사고:
    # 자료 0건·게이트 없이 폴백 목차로 완료). 중복 기동 차단은 runner의
    # 인프로세스 가드(_RUNNING, 단일 워커 전제)가 담당한다.
    # 시작 전(created·cancelled)이거나, 작업 단계인데 살아 있는 실행이 없는 '멈춘' 런은
    # 이어서 재개한다. 후자는 프로세스 재시작·자원 고갈로 태스크가 사라진 경우로, 이
    # 경로가 없으면 보고서를 처음부터 다시 만드는 수밖에 없다(2026-08-09 실사고: 메모리
    # 고갈로 작성 3절에서 정지 → 재개 수단 없음). 재개 위치는 runner가 status로 판단한다.
    from src.workflows.runner import is_running

    resumable = project.status not in _UNRUNNABLE_STATUSES and not is_running(project.id)
    if project.status != ProjectStage.CREATED.value and not resumable:
        raise ValidationError(
            message=f"실행할 수 없는 상태입니다(현재: {project.status})",
            code="PROJECT_NOT_RUNNABLE",
        )
    # 한도 사전 검사 — 시작됐다가 첫 LLM 콜에서 조용히 죽는 대신 여기서 429로 알린다.
    from src.clients.llm.quota_gate import check_user_quota

    await check_user_quota(project.owner_id)
    if not await start_run(project.id):
        raise ValidationError(
            message="이미 실행 중인 프로젝트입니다",
            code="ALREADY_RUNNING",
        )
    return RunResponse(project_id=str(project.id), status=ProjectStage.RESEARCHING)


_TERMINAL_STATUSES = (
    ProjectStage.COMPLETED.value,
    ProjectStage.ARCHIVED.value,
    ProjectStage.CANCELLED.value,
)

# 다시 돌릴 수 없는 상태 — 취소는 여기 없다. 취소한 런은 직전 단계(config.cancelled_from)
# 부터 이어서 재개한다. 개요 화면이 취소된 프로젝트에 '다시 시작' 버튼을 띄우는데
# 가드가 막아 422가 나던 문제(2026-08-10).
_UNRUNNABLE_STATUSES = (
    ProjectStage.COMPLETED.value,
    ProjectStage.ARCHIVED.value,
)


@router.post("/{project_id}/cancel", status_code=status.HTTP_202_ACCEPTED)
async def cancel_project(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> dict[str, str]:
    """진행 중인 실행을 취소한다(협조적 — 단계·절 경계에서 멈춘다).

    - 실행 중: 취소 신호만 보내고 즉시 반환(status="cancelling"). 러너가 다음 경계에서
      관측해 CANCELLED로 마무리하고 WS로 알린다.
    - 게이트 대기 등 비실행 상태: 즉시 CANCELLED로 확정하고 대기 게이트를 해소한다.
    """
    project = await _get_authorized_project(project_id, session, current_user)
    if project.status in _TERMINAL_STATUSES:
        raise ValidationError(
            message=f"이미 종료된 프로젝트입니다(현재: {project.status})",
            code="PROJECT_NOT_CANCELLABLE",
        )
    if project.status == ProjectStage.CREATED.value:
        raise ValidationError(
            message="아직 시작하지 않은 프로젝트입니다", code="PROJECT_NOT_RUNNING"
        )

    if is_running(project.id):
        # 실행 중 — 협조적 취소 신호. 러너가 CANCELLED 확정 + WS 통지.
        cancel.request(project.id)
        return {"project_id": str(project.id), "status": "cancelling"}

    # 비실행(게이트 대기 등) — 즉시 확정. 대기 게이트는 취소로 해소.
    # 재개 지점을 남겨야 '다시 시작'이 처음부터가 아니라 이어서 돈다.
    project.config = {**(project.config or {}), "cancelled_from": project.status}
    project.status = ProjectStage.CANCELLED.value
    await session.execute(
        update(ReviewPoint)
        .where(ReviewPoint.project_id == project.id, ReviewPoint.status == "pending")
        .values(status="resolved", resolved_at=clock_now(), decision={"outcome": "cancelled"})
    )
    await session.flush()
    emit_error(project.id, "cancelled", "실행을 취소했습니다")
    return {"project_id": str(project.id), "status": "cancelled"}


# 순수 생성 시간 계산의 '멈춤' 판정 간격. 이보다 긴 공백은 사람 검토 대기·중단·크래시로
# 보고 합계에서 뺀다(2026-08-09: 게이트 대기 9시간이 경과 시간에 그대로 들어가 22시간으로
# 표시돼 실제 생성 시간을 알 수 없었다).
_IDLE_GAP_SECONDS = 600


async def _active_seconds(session: AsyncSession, project_id: UUID) -> int:
    """LLM 호출 타임스탬프에서 '실제로 돌던 시간'만 합산한다.

    연속 호출 간격이 _IDLE_GAP_SECONDS 이하면 그 사이는 작업 중으로 보고 더한다.
    게이트 대기·정지 구간은 간격이 크므로 자연히 제외된다.
    """
    rows = (
        (
            await session.execute(
                select(TokenUsage.created_at)
                .where(TokenUsage.project_id == project_id)
                .order_by(TokenUsage.created_at)
            )
        )
        .scalars()
        .all()
    )
    total = 0.0
    for prev, cur in zip(rows, rows[1:], strict=False):
        gap = (cur - prev).total_seconds()
        if 0 <= gap <= _IDLE_GAP_SECONDS:
            total += gap
    return int(total)


class DesignBriefRead(BaseModel):
    """설계 브리프 기록 — 게이트가 닫힌 뒤에도 '무엇을 승인했는가'를 볼 수 있어야 한다.

    payload=AI 원안(게이트가 보여준 것), decision=사람의 결정(수정본 포함). 커밋된
    작성 계약은 decision의 ai_plan이 payload보다 우선한다(runner._commit_design_plan).
    """

    status: str  # pending | resolved
    payload: dict[str, Any]
    decision: dict[str, Any] | None
    created_at: datetime
    resolved_at: datetime | None


@router.get("/{project_id}/design-brief", response_model=DesignBriefRead)
async def get_design_brief(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> DesignBriefRead:
    """최신 설계 브리프(대기 중이든 확정이든) — 확정 후 사후 열람용.

    승인하고 나면 게이트 payload는 progress에서 사라지는데, 브리프 화면이 그때
    빈 화면이 되면 '내가 무엇을 승인했는지'를 다시 볼 길이 없다(2026-08-15 지적).
    """
    project = await _get_authorized_project(project_id, session, current_user)
    row = (
        await session.execute(
            select(ReviewPoint)
            .where(
                ReviewPoint.project_id == project.id,
                ReviewPoint.gate == ReviewGate.DESIGN_BRIEF.value,
            )
            .order_by(ReviewPoint.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFoundError(message="설계 브리프가 아직 없습니다", code="DESIGN_BRIEF_NOT_FOUND")
    return DesignBriefRead(
        status=row.status,
        payload=row.payload or {},
        decision=row.decision,
        created_at=row.created_at,
        resolved_at=row.resolved_at,
    )


# 부분 작업 종류 — services/jobs의 공용 실행대가 (프로젝트, 종류)로 하나만 돌게 한다.
PM_VERIFY_JOB = "pm_verify"


class DriftSectionRead(BaseModel):
    """설계 변경이 아직 본문에 닿지 않은 절 1개 — 화면 용어는 "미반영"."""

    section_id: str
    label: str
    # plan_changed(목차 수정) | source_excluded(자료 제외) | missing(본문 없음)
    reasons: list[str]
    excluded_sources: list[dict[str, str]] = []
    # 잠긴 절은 미반영이어도 다시 쓸 수 없다 - 화면이 고르지 못하게 막고 이유를 보인다.
    locked: bool = False
    # 근거 충분성(검색 리허설) — {band, found, needed, floor, missing_types, gap}. 지금
    # 계획 기준의 판정이 있을 때만 싣는다(없거나 낡았으면 None). 목차를 고친 직후
    # 설계 재계산이 낡은 절만 다시 재어 채운다 — 사람이 쓰기 전에 "자료가 모자란
    # 절"을 알아야 '자료 더 찾기'로 갈 수 있다(2026-09-16).
    evidence: dict[str, Any] | None = None


class DriftRelatedRead(BaseModel):
    """미반영 절을 이어받는 절 — 미반영은 아니지만 전제가 바뀔 수 있어 함께 보인다."""

    section_id: str
    label: str
    # 어느 미반영 절을 이어받는가 — 화면이 "왜 여기 떴는지"를 말할 수 있게.
    via: list[str]
    locked: bool = False


class DriftRead(BaseModel):
    """미반영 현황. 실행은 하지 않는다 — 무엇이 왜 미반영인지만 알려주고 사람이 고른다.

    자동 재작성을 안 하는 이유는 값이다: 절 하나 재작성이 실측 $0.67, 전체가 $15.5다.
    목차 한 줄 고쳤다고 자동으로 돌면 사고다. related도 같은 철학 — 이어받는 절은
    후보로만 보이고 기본 미선택이다(2026-08-28 지시: "선택은 사람의 몫").
    """

    sections: list[DriftSectionRead]
    related: list[DriftRelatedRead] = []
    n_plan_changed: int
    n_source_excluded: int
    n_missing: int
    # 본문을 쓴 뒤 채택 자료에 청크가 새로 생긴 절 수(새 자료 미반영).
    n_sources_added: int = 0
    # 근거가 없거나 모자란(또는 요구 종류가 빠진) 미반영 절 수 — 카드의 '자료 더 찾기' 근거.
    n_evidence_gap: int = 0


@router.get("/{project_id}/drift", response_model=DriftRead)
async def get_drift(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> DriftRead:
    """목차 정본과 저장된 본문을 대조해 미반영 절을 돌려준다."""
    project = await _get_authorized_project(project_id, session, current_user)
    return await _drift_for(session, project)


async def _drift_for(session: AsyncSession, project: Project) -> DriftRead:
    """미반영 판정 본체 — GET /drift와 '목차대로 갱신'(rewrite-batch mode=outline)이 공유한다.

    계획은 **지금 목차**에서 파생한다(planner.effective_plan). 정본(_section_plan)만 보면
    목차에 새로 넣은 절이 정본에 없을 때 '본문 없음'으로 뜨지 않아, 사람이 그 절을 쓸
    방법이 없었다(2026-09-15 운영: 새 절 4개가 목록에 없어 기존 절만 세 번 다시 씀).
    """
    from src.services.generation.planner import effective_plan
    from src.services.sections.drift import SectionSnapshot, detect_drift

    plans = effective_plan(project.config)
    if not plans:
        return DriftRead(sections=[], n_plan_changed=0, n_source_excluded=0, n_missing=0)

    rows = (
        await session.execute(
            select(
                Section.id,
                Section.content,
                Section.plan_hash,
                Section.source_ids,
                Section.locked,
                # 무시한 자료 제외를 기억하는 자리(meta["drift_dismissed_sources"]).
                Section.meta,
                # 번호도 함께 — 절 안정 id 이전 보고서의 위치 폴백에 쓴다.
                Section.chapter_number,
                Section.section_number,
                # 마지막 저장 시각 — 그 뒤 생긴 청크가 있으면 '새 자료 미반영'.
                Section.updated_at,
            ).where(Section.project_id == project.id)
        )
    ).all()
    # 채택 자료의 가장 최근 청크 생성 시각 — 추가 검색·업로드·다시 색인이 전부 여기 잡힌다.
    # 본문을 쓴 뒤에 생긴 청크는 그 절이 본 적 없는 근거다(2026-09-16: 자료 10건·청크
    # 660개를 넣었는데 미반영 사유가 없어 어느 화면도 다시 쓰라고 안 했다).
    from sqlalchemy import func as _func

    latest_chunk_at = (
        await session.execute(
            select(_func.max(Chunk.created_at))
            .join(ProjectSource, ProjectSource.id == Chunk.source_id)
            .where(Chunk.project_id == project.id, ProjectSource.is_included.is_(True))
        )
    ).scalar_one_or_none()

    def _seen_chunks_at(meta: dict | None) -> datetime | None:
        raw = (meta or {}).get("drift_seen_chunks_at")
        try:
            return datetime.fromisoformat(raw) if raw else None
        except (TypeError, ValueError):
            return None

    # sections.source_ids는 이름과 달리 **청크 id**다 — 자료 채택 여부를 보려면
    # 청크→자료로 한 번 접어야 한다. 제외된 자료만 실어 오면 되므로 조인 한 번.
    dropped = {
        cid: (sid, title)
        for cid, sid, title in (
            await session.execute(
                select(Chunk.id, Chunk.source_id, ProjectSource.title)
                .join(ProjectSource, ProjectSource.id == Chunk.source_id)
                .where(
                    Chunk.project_id == project.id,
                    ProjectSource.is_included.is_(False),
                )
            )
        ).all()
    }

    def _snap(row, section_id: UUID, plan_hash: str) -> SectionSnapshot:
        # "이 제외는 괜찮다"고 사람이 넘긴 자료는 다시 묻지 않는다(무시). 뒤에 **다른**
        # 자료가 빠지면 그건 새 사실이라 다시 뜬다 - 무시가 영구 침묵이 되지 않게.
        seen = {str(x) for x in (row.meta or {}).get("drift_dismissed_sources", [])}
        # 새 자료 판정의 기준 시각 = 마지막 저장과 마지막 '이대로 두기' 중 늦은 쪽.
        marks = [t for t in (row.updated_at, _seen_chunks_at(row.meta)) if t is not None]
        baseline = max(marks) if marks else None
        has_content = bool((row.content or "").strip())
        return SectionSnapshot(
            section_id=section_id,
            has_content=has_content,
            plan_hash=plan_hash,
            excluded_source_ids=tuple(
                dict.fromkeys(
                    dropped[cid][0]
                    for cid in (row.source_ids or [])
                    if cid in dropped and str(dropped[cid][0]) not in seen
                )
            ),
            sources_added=bool(
                has_content
                and latest_chunk_at is not None
                and baseline is not None
                and latest_chunk_at > baseline
            ),
        )

    snapshots = {r.id: _snap(r, r.id, r.plan_hash or "") for r in rows}
    locked_by_id: dict[UUID, bool] = {r.id: bool(r.locked) for r in rows}
    # 절 안정 id(0043) 이전에 만들어진 보고서는 plan의 section_id와 행 id가 어긋날 수
    # 있다. 그대로 두면 **본문이 멀쩡한 절이 전부 '본문 없음'으로** 뜨고, 사람이
    # "전체 다시 쓰기"를 누르면 실측 $13를 태우고 멀쩡한 본문을 덮어쓴다(2026-08-26
    # 실측: v5c-2 20절 전부 본문 있는데 id 일치 0). 번호로 한 번 더 찾아 준다 —
    # sync_rows_to_plan이 번호를 목차에 맞춰 두므로 위치는 믿을 수 있다.
    by_pos = {(r.chapter_number, r.section_number): r for r in rows}
    for plan in plans:
        if plan.section_id in snapshots:
            continue
        fallback = by_pos.get((plan.chapter_number, plan.section_number))
        if fallback is not None:
            locked_by_id[plan.section_id] = bool(fallback.locked)
            # 지문은 빈 값으로 둔다 — id가 어긋난 행의 지문은 이 절의 것이라 단정할 수
            # 없다. 판정에서 빠지므로 거짓 미반영도, 거짓 안심도 만들지 않는다.
            snapshots[plan.section_id] = _snap(fallback, plan.section_id, "")
    titles = {sid: title for sid, title in dropped.values()}
    items = detect_drift(plans, snapshots)
    from src.services.sections.drift import related_sections

    related = related_sections(plans, items)
    evidence = await _drift_evidence(project, plans, [d.section_id for d in items])
    return DriftRead(
        sections=[
            DriftSectionRead(
                section_id=str(d.section_id),
                label=d.label,
                reasons=list(d.reasons),
                excluded_sources=[
                    {"id": str(sid), "title": titles.get(sid) or "(제목 없음)"}
                    for sid in d.excluded_source_ids
                ],
                locked=locked_by_id.get(d.section_id, False),
                evidence=evidence.get(d.section_id),
            )
            for d in items
        ],
        n_evidence_gap=sum(1 for d in items if (evidence.get(d.section_id) or {}).get("gap")),
        related=[
            DriftRelatedRead(
                section_id=str(r.section_id),
                label=r.label,
                via=list(r.via),
                locked=locked_by_id.get(r.section_id, False),
            )
            for r in related
        ],
        n_plan_changed=sum(1 for d in items if "plan_changed" in d.reasons),
        n_source_excluded=sum(1 for d in items if "source_excluded" in d.reasons),
        n_missing=sum(1 for d in items if "missing" in d.reasons),
        n_sources_added=sum(1 for d in items if "sources_added" in d.reasons),
    )


async def _drift_evidence(
    project: Project, plans: list[SectionPlan], section_ids: list[UUID]
) -> dict[UUID, dict[str, Any]]:
    """미반영 절의 근거 충분성 — 지금 계획 지문과 맞는 리허설 행만 믿는다.

    낡은 행(목차 고치기 전 판정)을 실으면 "근거 충분"이 거짓 안심이 된다. 지문이 다르면
    판정 없음(None)으로 두고, 설계 재계산이 곧 채운다(runner._rehearse_after_refresh).
    """
    from src.services.retrieval.rehearsal import (
        BAND_EMPTY,
        BAND_HYDE,
        current_index_version,
        empty_floor,
        load_rehearsal_bands,
        plan_fingerprint,
    )
    from src.services.retrieval.requirements import describe

    if not section_ids:
        return {}
    try:
        rows = await load_rehearsal_bands(project.id, await current_index_version(project.id))
    except Exception:
        logger.warning("drift.evidence_failed", project_id=str(project.id), exc_info=True)
        return {}
    plan_by_id = {p.section_id: p for p in plans}
    out: dict[UUID, dict[str, Any]] = {}
    for sid in section_ids:
        row, plan = rows.get(sid), plan_by_id.get(sid)
        if row is None or plan is None or row.get("plan_hash") != plan_fingerprint(plan):
            continue
        warnings = row.get("warnings") or {}
        missing = [str(t) for t in (warnings.get("missing_types") or [])]
        band = str(row.get("band") or "")
        needed = int(row.get("needed") or 0)
        out[sid] = {
            "band": band,
            "found": int(row.get("floor_passed") or 0),
            "needed": needed,
            "floor": empty_floor(needed) if needed else 0,
            "missing_types": [describe([t]) for t in missing],
            "gap": band in (BAND_EMPTY, BAND_HYDE) or bool(missing),
        }
    return out


class CostBasisRead(BaseModel):
    """절 하나에 얼마나 드는가 — 이 보고서 실측이 정본.

    per_section_usd=None은 "아직 모른다"다(한 번도 안 쓴 보고서). 화면은 지어낸 숫자
    대신 모른다고 말한다 — 예상 $2가 실제 $7이 되는 화면은 없느니만 못하다.
    """

    per_section_usd: float | None = None
    n_sections_measured: int = 0
    # project(이 보고서 실측) | model(같은 등급 다른 보고서 평균) | none(표본 없음)
    basis: str = "none"
    spent_usd: float = 0.0


@router.get("/{project_id}/cost-basis", response_model=CostBasisRead)
async def get_cost_basis(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> CostBasisRead:
    """절당 비용 실측 — 화면이 "선택 3개 다시 쓰기 · 예상 $2.1"을 만들 재료.

    개수를 곱하는 것은 화면이 한다. 서버가 단가만 주면 고르는 절이 바뀔 때마다 요청을
    다시 보낼 필요가 없다.
    """
    from src.services.stats.cost_basis import measure_cost_basis

    project = await _get_authorized_project(project_id, session, current_user)
    basis = await measure_cost_basis(session, project)
    return CostBasisRead(
        per_section_usd=basis.per_section_usd,
        n_sections_measured=basis.n_sections_measured,
        basis=basis.basis,
        spent_usd=basis.spent_usd,
    )


class ImpactedSectionRead(BaseModel):
    section_id: str
    label: str
    n_citations: int
    # 이 자료를 빼면 이 절의 근거가 0이 된다 — 가장 아픈 경우.
    sole: bool = False
    locked: bool = False


class SourceImpactRead(BaseModel):
    """이 자료를 빼면 무엇이 무너지나 — 누르기 전에 답한다."""

    n_sections: int = 0
    n_citations: int = 0
    n_sole: int = 0
    sections: list[ImpactedSectionRead] = []


@router.get("/{project_id}/sources/{source_id}/impact", response_model=SourceImpactRead)
async def get_source_impact(
    project_id: UUID,
    source_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> SourceImpactRead:
    """자료 제외의 영향 미리보기.

    제외는 조용한 파괴다 — 누르는 순간 인용이 다시 매겨지고 그 자료를 근거로 쓴 절은
    근거를 잃는다. 되돌리려면 다시 채택하고 그 절들을 다시 써야 하는데, 절당 실측
    $0.4~$1.3짜리 되돌리기다. 그래서 누르기 전에 보여 준다.
    """
    from src.services.stats.source_impact import measure_source_impact

    project = await _get_authorized_project(project_id, session, current_user)
    impact = await measure_source_impact(session, project.id, source_id)
    return SourceImpactRead(
        n_sections=impact.n_sections,
        n_citations=impact.n_citations,
        n_sole=impact.n_sole,
        sections=[
            ImpactedSectionRead(
                section_id=str(s.section_id),
                label=s.label,
                n_citations=s.n_citations,
                sole=s.sole,
                locked=s.locked,
            )
            for s in impact.sections
        ],
    )


class DriftDismissRequest(BaseModel):
    """미반영 무시 - "이 절은 이대로 둔다"는 사람의 선언."""

    section_ids: list[UUID] = Field(min_length=1, max_length=200)


@router.post("/{project_id}/drift/dismiss")
async def dismiss_drift(
    project_id: UUID,
    data: DriftDismissRequest,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> dict[str, Any]:
    """고른 절의 미반영 표시를 지운다 - 본문은 건드리지 않는다.

    **왜 필요한가**: 미반영은 "다시 써야 한다"가 아니라 "계약이 바뀌었다"는 사실이다.
    오탈자를 고치거나 핵심 포인트 하나를 다듬은 뒤라면, 본문은 이미 새 계약대로인
    경우가 많다. 그때 표시가 계속 남아 있으면 배지가 소음이 되고, 소음이 된 배지는
    진짜 미반영도 못 보게 만든다 - 결국 $0.67짜리 재작성을 눌러 확인하게 된다.

    지우는 방법은 **지금 계획의 지문을 그대로 찍는 것**이다. "이 본문은 지금 계획을
    이미 담고 있다"는 선언이라, 다음에 계획이 또 바뀌면 저절로 다시 뜬다. 영구 침묵이
    아니라 지금 것만 넘기는 것이다.

    본문이 없는 절(missing)은 무시할 수 없다 - 없는 것을 있다고 선언할 수는 없다.
    """
    from src.core.section_plan import plan_from_config

    project = await _get_authorized_project(project_id, session, current_user)
    plans = {p.section_id: p for p in plan_from_config(project.config)}
    rows = (
        (
            await session.execute(
                select(Section).where(
                    Section.project_id == project.id, Section.id.in_(data.section_ids)
                )
            )
        )
        .scalars()
        .all()
    )
    excluded = {
        cid: sid
        for cid, sid in (
            await session.execute(
                select(Chunk.id, Chunk.source_id)
                .join(ProjectSource, ProjectSource.id == Chunk.source_id)
                .where(Chunk.project_id == project.id, ProjectSource.is_included.is_(False))
            )
        ).all()
    }

    dismissed: list[str] = []
    skipped: list[str] = []
    for row in rows:
        label = f"{row.chapter_number}.{row.section_number} {row.title}"
        if not (row.content or "").strip():
            skipped.append(label)
            continue
        plan = plans.get(row.id)
        if plan is not None:
            row.plan_hash = content_fingerprint(plan)
        # 지금 빠져 있는 자료만 기억한다 - 나중에 다른 자료가 빠지면 그건 새 사실이다.
        seen = {str(x) for x in (row.meta or {}).get("drift_dismissed_sources", [])}
        seen |= {str(excluded[cid]) for cid in (row.source_ids or []) if cid in excluded}
        row.meta = {
            **(row.meta or {}),
            "drift_dismissed_sources": sorted(seen),
            # 지금까지 생긴 새 자료는 봤다 - 이 뒤에 또 생기면 그건 새 사실이라 다시 뜬다.
            "drift_seen_chunks_at": clock_now().isoformat(),
        }
        dismissed.append(label)
    await session.commit()
    logger.info(
        "drift.dismissed",
        project_id=str(project.id),
        n_dismissed=len(dismissed),
        n_skipped=len(skipped),
    )
    return {"dismissed": dismissed, "skipped": skipped}


async def _apply_section_rewrite(
    session: AsyncSession,
    project: Project,
    row: Section,
    plan,
    draft,
    *,
    created_by: UUID | None,
) -> None:
    """재작성 결과를 절 행에 반영한다 — 절 1개 경로와 묶음 경로가 **함께 쓴다**.

    묶음 재작성을 따로 짰다가 여기 있는 것들을 통째로 빠뜨렸었다(2026-08-26 자문):
    전역 인용 번호 재매핑을 안 하면 그 절만 절-로컬 번호로 남아 문서·출처장과
    어긋나고, meta를 안 채우면 근거 추적이 반쪽이 되며, 버전을 안 얼리면 되돌릴
    지점이 없다. 두 경로가 갈라지지 않게 한 곳에 모은다.
    """
    content = draft.content
    # 근거 추적 기록 — 재작성은 작성 루프 밖 경로라 그냥 두면 이 절만 추적이 반쪽이 된다
    # (실린 근거 수를 모르고, 마커→청크 대응도 복원할 수 없다).
    meta = {**(row.meta or {}), "pool_chunk_ids": [str(c) for c in draft.pool_chunk_ids]}
    # 절을 통째로 다시 썼으면 "근거를 잃은 문단" 자국은 의미를 잃는다 — 그 문단 자체가
    # 사라졌다. 안 지우면 없는 자리를 계속 짚어 배지가 거짓말이 된다.
    meta.pop("evidence_lost", None)
    meta["plan_failed"] = draft.split_fallback
    # 재작성이 새 근거로 목표를 채웠으면 '자료 부족' 배지를 내린다 — 안 갱신하면
    # 자료를 추가해 다시 써도 배지가 남는다(재업로드 워크플로우의 마감 신호).
    meta["volume_scaled"] = draft.volume_scaled
    if draft.pool_chunk_ids:
        meta["evidence_count"] = len(draft.pool_chunk_ids)
    # 저장 직전 결정층 감사 기록 — 없으면 걷는다(옛 기록이 새 본문의 판정처럼 보이면 안 됨).
    if draft.repair_log:
        meta["citation_repair"] = draft.repair_log
    else:
        meta.pop("citation_repair", None)
    try:
        # 재작성 결과도 전역 번호로 재매핑 — 문서의 나머지 절·출처장과 번호 체계 유지.
        from src.services.sections.renumber import (
            build_chunk_to_global,
            citation_chunk_map,
            renumber_content,
        )

        mapping = await build_chunk_to_global(project.id, set(draft.cited_chunk_ids))
        cited = list(draft.cited_chunk_ids)
        # 매핑은 재작성 전(절-로컬 번호) 본문 기준으로만 뜰 수 있다 — 순서 주의.
        marker_map = citation_chunk_map(draft.content, cited, mapping)
        if marker_map:
            meta["citation_chunks"] = {
                str(g): [str(c) for c in cids] for g, cids in sorted(marker_map.items())
            }
        content = renumber_content(draft.content, cited, mapping)
    except Exception:
        logger.warning("rewrite.renumber_failed", project_id=str(project.id), exc_info=True)
    # 사실 대장 재적립 — 이 절을 이어받는 절이 다음 재작성에서 **새 값**을 받게.
    # 안 하면 상류를 다시 써도 대장은 옛 값이라 주입이 낡는다(2026-08-28 흐름 추적).
    try:
        from src.services.ledger import extract_entries

        meta["ledger_entries"] = extract_entries(
            draft.content,
            f"{row.chapter_number}.{row.section_number}",
            list(meta.get("pool_chunk_ids") or []),
        )
    except Exception:
        logger.warning("rewrite.ledger_extract_failed", project_id=str(project.id), exc_info=True)
    # 덮어쓰기 전에 원본을 한 번 얼린다 - 버전이 없는 문서는 이 수정이 원본을 지운다
    # (2026-08-27 실측 18건 중 10건이 본문은 있는데 버전이 0이었다).
    from src.services.sections.versions import ensure_baseline_version

    await ensure_baseline_version(session, project.id, created_by=created_by)
    row.content = content
    row.meta = meta
    row.source_ids = list(draft.cited_chunk_ids)
    # 이 본문이 어떤 계약으로 쓰였는지 다시 찍는다 — 안 찍으면 미반영 절을 재작성해도
    # 배지가 그대로 남아 루프가 닫히지 않는다(0047과 한 세트). 블록 재작성은 계획을
    # 다시 읽지 않으므로 여기에 해당하지 않는다.
    row.plan_hash = content_fingerprint(plan)
    row.status = "completed"
    row.qa_status = "passed"
    project.updated_at = clock_now()
    await session.flush()
    # 진화형 작성(2026-08-24): 재작성은 이전 본문을 덮어쓰는 유일한 경로 중 하나라
    # 성공 직후를 버전으로 얼린다 — "고치기 전"은 직전 버전이 이미 들고 있다.
    from src.services.sections.versions import snapshot_report

    await snapshot_report(
        session,
        project.id,
        reason=f"rewrite:{row.chapter_number}.{row.section_number}",
        created_by=created_by,
    )


async def persist_instruction(
    session: AsyncSession, project: Project, row: Section, instruction: str
) -> bool:
    """편집 지시를 그 절의 작성 방향에 붙여 저장 — 다음부터는 계약이 된다.

    지시 칸은 원래 1회용이라 같은 요구("수치를 더 촘촘히")를 재작성할 때마다 다시
    타이핑해야 했고, 목차의 작성 방향과 검토 화면의 지시가 서로를 몰랐다. 토글을 켜면
    두 진입점이 같은 문장을 보게 병합한다(2026-09-08 일원화). 계획 정본(_section_plan)과
    목차(outline) 둘 다 고쳐야 다음 목차 편집이 옛 문장으로 되돌리지 않는다.
    """
    text = instruction.strip()
    if not text:
        return False
    config = copy.deepcopy(dict(project.config or {}))
    changed = False

    def _merge(current: str) -> str | None:
        cur = (current or "").strip()
        if text in cur:
            return None  # 같은 지시를 두 번 저장하지 않는다
        return f"{cur} — {text}" if cur else text

    plan_items = config.get(SECTION_PLAN_KEY)
    if isinstance(plan_items, list):
        for item in plan_items:
            if isinstance(item, dict) and str(item.get("section_id")) == str(row.id):
                merged = _merge(str(item.get("direction") or ""))
                if merged is not None:
                    item["direction"] = merged
                    changed = True
    outline = config.get("outline")
    if isinstance(outline, dict):
        for chapter in outline.get("chapters") or []:
            for sec in (chapter or {}).get("sections") or []:
                if isinstance(sec, dict) and str(sec.get("id")) == str(row.id):
                    merged = _merge(str(sec.get("direction") or ""))
                    if merged is not None:
                        sec["direction"] = merged
                        changed = True
    if not changed:
        return False
    project.config = config
    await session.flush()
    logger.info(
        "rewrite.instruction_saved",
        project_id=str(project.id),
        section=f"{row.chapter_number}.{row.section_number}",
    )
    return True


class CollectMoreRequest(BaseModel):
    """추가 검색의 겨냥 — 비우면 종전대로(자료 0건 절 자동), 주면 그 절 제목만 겨냥한다.

    미반영 카드의 '자료 더 찾기'가 근거 부족 절을 넘긴다(2026-09-16).
    """

    section_ids: list[UUID] = Field(default_factory=list, max_length=60)


class RewriteBatchRequest(BaseModel):
    """미반영 절을 골라 다시 쓰기 — 대상은 사람이 고른다(자동 재작성은 안 한다).

    mode="outline"은 '목차대로 갱신' - 서버가 미반영 판정(본문 없음·설계 변경·자료 제외)
    을 그대로 대상으로 삼아 문서 순서로 돌린다. section_ids는 비워도 된다(주면 그 안에서만).
    """

    section_ids: list[UUID] = Field(default_factory=list, max_length=60)
    instruction: str = Field(default="", max_length=500)
    # 켜면 지시를 그 절의 작성 방향에 병합해 저장한다(다음 재작성에도 적용).
    save_instruction: bool = False
    mode: Literal["sections", "outline"] = "sections"


REWRITE_JOB = "rewrite_batch"


def _design_is_stale(config: dict | None, targets: list[UUID]) -> bool:
    """재작성 전에 설계를 다시 뽑아야 하는가 - 정본이 목차와 어긋났거나 대상 절 분담이 없을 때.

    2026-09-16 운영: 정본을 목차에서 파생해 재작성 계약은 바로잡혔는데, 소재 분담
    (_design_plan)은 옛 것(4.1이 SWOT+GTM+BM+로드맵)이 그대로 주입될 수 있었다. 분담은
    작성기의 '이 절이 정본으로 쓸 토픽'이라 낡으면 새 절의 소재를 기존 절이 삼킨다.
    """
    from src.services.generation.planner import plan_is_stale

    if plan_is_stale(config):
        return True
    notes = (config or {}).get("_design_plan") if isinstance(config, dict) else None
    if not isinstance(notes, dict):
        return True
    return any(str(sid) not in notes for sid in targets)


async def _rewrite_batch_body(
    project_id: UUID,
    instruction: str,
    job,
    *,
    created_by: UUID | None = None,
    save_instruction: bool = False,
    refresh_plan_first: bool = False,
):
    """절을 하나씩 다시 쓴다 — 한 절이 실패해도 나머지는 계속 간다.

    대상은 job.queue에서 꺼낸다 - 도는 중에 들어온 요청(빈 절의 'AI로 이 절 작성',
    미반영 카드의 추가 선택)이 뒤에 붙으므로 목록을 미리 고정하지 않는다.
    절당 실측 4~8분(누적 문맥·분할 생성)이라 요청 안에서 돌리면 프론트가 타임아웃으로
    읽는다. 병렬로 돌리지 않는 것은 비용이 큰 작업이라 사람이 중간에 멈출 여지를 남기고,
    같은 프로젝트 인덱스를 동시에 때리지 않기 위해서다.
    """
    if refresh_plan_first:
        # '목차대로 갱신'은 설계(계획 정본·소재 분담)부터 새 목차로 맞춘다 - 옛 분담이
        # 남아 있으면 새 절의 소재를 기존 절이 삼킨다(2026-09-15 운영: 'SWOT 분석' 절이
        # 옛 분담대로 GTM·인허가·로드맵까지 써서 비어 있던 뒤 절 내용을 흡수). LLM 1콜.
        from src.workflows.runner import refresh_design_plan

        job.current = "설계 다시 계산"
        await refresh_design_plan(project_id)
    while True:
        sid = job.take()
        if sid is None:
            return
        # 멈춤은 대상 경계에서만 본다 — 재작성 도중에 끊으면 절이 반쪽으로 저장된다.
        if job.cancelled:
            logger.info(
                "rewrite_batch.cancelled",
                project_id=str(project_id),
                done=job.done,
                total=job.total,
            )
            return
        label = str(sid)[:8]
        try:
            async with open_session() as session:
                project = await session.get(Project, project_id)
                if project is None:
                    return
                row = await _get_section(session, project_id, sid)
                label = f"{row.chapter_number}.{row.section_number} {row.title}"
                if row.locked:
                    # 고른 뒤 잠근 절 - 실패가 아니라 존중이다. 조용히 넘긴다.
                    logger.info(
                        "rewrite_batch.skipped_locked",
                        project_id=str(project_id),
                        section_id=str(sid),
                    )
                    continue
                job.current = label
                if save_instruction:
                    # 저장이 먼저다 — 그래야 이번 재작성부터 새 방향으로 쓰고, 저장한
                    # 계약과 본문의 plan_hash가 어긋나 '미반영'이 뜨는 일도 없다.
                    await persist_instruction(session, project, row, instruction)
                plan = _plan_for_row(project, row)
                draft = await _section_rewriter(project, plan, instruction)
                if draft.incomplete_reason or not draft.content.strip():
                    job.failures[label] = "재작성 결과가 완결되지 않음"
                    continue
                await _apply_section_rewrite(
                    session, project, row, plan, draft, created_by=created_by
                )
                await session.commit()
        except Exception as exc:  # 한 절의 실패가 묶음을 죽이지 않는다
            job.failures[label] = str(exc)[:200]
            logger.warning(
                "rewrite_batch.section_failed",
                project_id=str(project_id),
                section_id=str(sid),
                exc_info=True,
            )
        finally:
            job.done += 1


COLLECT_MORE_JOB = "collect_more"


@router.post("/{project_id}/collect-more", status_code=status.HTTP_202_ACCEPTED)
async def collect_more(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
    data: CollectMoreRequest | None = None,
) -> dict[str, Any]:
    """자료를 더 모은다 — 게이트와 무관하게 **언제든**.

    예전엔 이 요청이 게이트 결정 API(/decide {action: collect_more})를 통해 나갔다.
    그래서 ①게이트가 없으면 보낼 통로가 없어 버튼이 사라지고 ②누르는 순간 검토
    상태가 함께 소비됐다 — "자료 10건 더"라는 요청과 "검토를 마쳤다"는 선언이 한 몸
    이었다. 행동은 행동의 엔드포인트를 갖는다(2026-08-26 행동·게이트 분리).

    첫 런의 자료 검토 중이면 종전대로 게이트를 다시 열어 판단을 기다리고, 그 밖에는
    보충만 한다 — 완주한 보고서가 난데없이 '검토 대기'로 바뀌지 않게.
    """
    from src.clients.llm.quota_gate import check_user_quota
    from src.services.generation.planner import effective_plan
    from src.services.jobs import start_job
    from src.workflows.runner import _spawn_collect_more

    project = await _get_authorized_project(project_id, session, current_user)
    await check_user_quota(project.owner_id)
    pending = await get_pending_gate(session, project.id)
    reopen_gate = bool(pending and pending["gate"] == ReviewGate.SOURCE_POOL.value)
    # 겨냥 절 — 지금 목차에서 제목을 찾는다(수집은 절 제목으로 절을 가리킨다).
    wanted = {sid for sid in (data.section_ids if data else [])}
    focus_titles = [p.title for p in effective_plan(project.config) if p.section_id in wanted]

    async def _body(_job) -> None:
        _spawn_collect_more(project.id, reopen_gate=reopen_gate, focus_titles=focus_titles or None)

    started = start_job(project.id, COLLECT_MORE_JOB, _body)
    if started is None:
        return {"started": False, "running": True}
    logger.info(
        "collect_more.started",
        project_id=str(project.id),
        reopen_gate=reopen_gate,
        n_focus=len(focus_titles),
    )
    return {
        "started": True,
        "running": True,
        "reopen_gate": reopen_gate,
        "n_focus": len(focus_titles),
    }


REINDEX_JOB = "reindex"


@router.post("/{project_id}/sources/reindex", status_code=status.HTTP_202_ACCEPTED)
async def reindex_sources(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> dict[str, Any]:
    """본문은 있는데 색인이 안 된 채택 자료를 다시 색인한다 — 완료된 보고서에도.

    2026-09-16 운영 전수 조사: 8/10~8/12 프로젝트 셋에서 회수된 웹 자료 33건·업로드 2건이
    0청크로 남아 작성기가 본 적이 없었다(당시 색인 크래시 사고 잔재). '다시 열기' 없이
    색인만 채운다 — 리허설·작성·재조립은 안 돈다. 새 근거는 미반영 카드가 잡아
    '목차대로 갱신'으로 이어진다. 같은 프로젝트에 이미 돌고 있으면 거절(started=false).
    """
    from src.services.jobs import start_job
    from src.workflows.stages import index_missing_sources

    project = await _get_authorized_project(project_id, session, current_user)

    async def _body(job) -> None:
        job.current = "색인 안 된 자료 확인 중"
        result = await index_missing_sources(project.id)
        job.done = int(result.get("indexed", 0))
        job.total = job.done + int(result.get("remaining", 0))
        job.current = f"색인 {job.done}건 완료"
        if result.get("remaining"):
            job.failures["remaining"] = f"본문은 있는데 여전히 0청크인 자료 {result['remaining']}건"

    started = start_job(project.id, REINDEX_JOB, _body)
    if started is None:
        return {"started": False, "running": True}
    logger.info("reindex.started", project_id=str(project.id))
    return {"started": True, "running": True}


@router.get("/{project_id}/sources/reindex")
async def reindex_status(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> dict[str, Any]:
    """다시 색인 작업의 진행 — 화면이 돌고 있는 동안 폴링한다."""
    from src.services.jobs import get_job

    project = await _get_authorized_project(project_id, session, current_user)
    job = get_job(project.id, REINDEX_JOB)
    if job is None:
        return {"kind": REINDEX_JOB, "running": False, "total": 0, "done": 0, "current": ""}
    return job.as_dict()


@router.post("/{project_id}/rewrite-batch", status_code=status.HTTP_202_ACCEPTED)
async def rewrite_batch(
    project_id: UUID,
    data: RewriteBatchRequest,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> dict[str, Any]:
    """고른 절을 백그라운드로 다시 쓴다 — 미반영 목록에서 바로 거는 경로.

    이미 돌고 있으면 **거절하지 않고 대기열에 붙인다**(started=false, queued=n). 종전엔
    "다른 재작성이 진행 중"으로 튕겨, 빈 절을 열어 누른 사람에게는 안 쓰는 것으로 보였다.
    """
    from src.clients.llm.quota_gate import check_user_quota
    from src.services.jobs import enqueue, start_job

    project = await _get_authorized_project(project_id, session, current_user)
    await check_user_quota(project.owner_id)
    ids = list(dict.fromkeys(data.section_ids))
    if data.mode == "outline":
        # 목차대로 갱신 - 미반영 판정 그대로. 고른 id가 있으면 그 안으로 좁힌다.
        drift = await _drift_for(session, project)
        drifted = [UUID(d.section_id) for d in drift.sections if not d.locked]
        ids = [sid for sid in drifted if not ids or sid in set(ids)]
        if not ids:
            raise ValidationError(
                message="목차와 어긋난 절이 없습니다 - 본문이 이미 목차를 담고 있습니다",
                code="NOTHING_TO_SYNC",
            )
    if not ids:
        raise ValidationError(message="다시 쓸 절을 고르세요", code="NO_SECTIONS")
    # 잠긴 절은 **요청 시점에** 덜어낸다 - 실행 중에 걸러 내면 진행률 분모가 부풀어
    # "40절 중 12절"처럼 끝나 사람이 실패로 읽는다. 무엇이 빠졌는지도 그 자리에서 준다.
    locked = set(
        (
            await session.execute(
                select(Section.id).where(
                    Section.project_id == project.id,
                    Section.id.in_(ids),
                    Section.locked.is_(True),
                )
            )
        )
        .scalars()
        .all()
    )
    targets = [sid for sid in ids if sid not in locked]
    if not targets:
        raise ValidationError(
            message="고른 절이 모두 잠겨 있습니다 - 먼저 잠금을 푸세요",
            code="ALL_SECTIONS_LOCKED",
        )
    # 의존 순서 정렬 — 클릭 순서대로 돌리면 이어받는 절이 상류보다 먼저 재작성돼
    # 옛 전제를 받은 채 끝난다(2026-08-28 흐름 추적). 배치 안 의존만 상류 먼저.
    # 누적 문맥에서는 문서 순서가 곧 의존이라 effective_plan(지금 목차) 순서로 돈다.
    from src.services.generation.planner import effective_plan
    from src.services.sections.drift import rewrite_order

    ordered = rewrite_order(effective_plan(project.config), set(targets))
    if ordered != targets:
        logger.info(
            "rewrite_batch.reordered",
            project_id=str(project.id),
            n=len(targets),
        )
        targets = ordered
    queued = enqueue(project.id, REWRITE_JOB, targets)
    if queued or job_running(project.id, REWRITE_JOB):
        logger.info(
            "rewrite_batch.queued",
            project_id=str(project.id),
            n_queued=queued,
            n_requested=len(targets),
        )
        return {
            "started": False,
            "running": True,
            "queued": queued,
            "total": len(targets),
            "skipped_locked": [str(sid) for sid in ids if sid in locked],
        }
    job = start_job(
        project.id,
        REWRITE_JOB,
        lambda j: _rewrite_batch_body(
            project.id,
            data.instruction,
            j,
            created_by=current_user.id,
            save_instruction=data.save_instruction,
            # 설계(계획 정본·소재 분담)가 목차와 어긋났거나 대상 절의 분담이 없으면 어느
            # 모드든 먼저 다시 뽑는다 - 옛 분담이 주입되면 절이 남의 소재를 삼킨다.
            refresh_plan_first=data.mode == "outline" or _design_is_stale(project.config, targets),
        ),
        total=len(targets),
        queue=targets,
    )
    if job is None:
        return {"started": False, "running": True, "queued": 0}
    logger.info(
        "rewrite_batch.started",
        project_id=str(project.id),
        n_sections=len(targets),
        n_locked=len(locked),
        mode=data.mode,
    )
    return {
        "started": True,
        "running": True,
        "queued": 0,
        "total": len(targets),
        "skipped_locked": [str(sid) for sid in ids if sid in locked],
    }


@router.delete("/{project_id}/rewrite-batch")
async def cancel_rewrite_batch(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> dict[str, bool]:
    """묶음 재작성 멈춤 — 돌던 절 하나는 끝까지 마치고 다음으로 넘어가지 않는다.

    도중에 끊으면 절이 반쪽으로 저장된다. 비용이 큰 작업이라 '남은 것만 아끼는' 멈춤이
    맞는 계약이다.
    """
    from src.services.jobs import cancel_job

    project = await _get_authorized_project(project_id, session, current_user)
    return {"cancelled": cancel_job(project.id, REWRITE_JOB)}


@router.get("/{project_id}/rewrite-batch")
async def rewrite_batch_status(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> dict[str, Any]:
    """묶음 재작성 진행 상황 — 화면이 폴링을 멈출 시점과 부분 실패를 안다."""
    from src.services.jobs import get_job

    project = await _get_authorized_project(project_id, session, current_user)
    job = get_job(project.id, REWRITE_JOB)
    if job is None:
        return {"running": False, "total": 0, "done": 0, "current": "", "failures": {}}
    return job.as_dict()


@router.get("/{project_id}/progress", response_model=ProgressResponse)
async def get_progress(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> ProgressResponse:
    project = await _get_authorized_project(project_id, session, current_user)
    active_seconds = await _active_seconds(session, project.id)
    usage = (
        await session.execute(
            select(
                func.coalesce(func.sum(TokenUsage.input_tokens + TokenUsage.output_tokens), 0),
                func.coalesce(func.sum(TokenUsage.cost_usd), 0),
                # 실행 시작·마지막 활동 근사 — 첫/마지막 LLM 콜 시각 (경과 시간 표시용)
                func.min(TokenUsage.created_at),
                func.max(TokenUsage.created_at),
            ).where(TokenUsage.project_id == project.id)
        )
    ).one()
    # 진행 스냅샷은 화면이 7초마다 묻는 자리다 - 여기서도 단계를 되짚어 새긴다.
    # 안 그러면 한 번도 열어 보지 않은 프로젝트가 폴링 내내 옛 단계를 답한다.
    alive = is_running(project.id)
    await sync_project_stage(session, project, running=alive)
    percent = _STAGE_PERCENT.get(project.status, 0)
    if project.status == ProjectStage.WRITING.value:
        # 작성이 벽시계의 몸통(~35분)인데 단계 고정값이면 내내 60%에 멈춰 보인다
        # (2026-08-20 지적). 완성 절 수로 60→85 구간을 보간한다 — 분모는 확정 목차,
        # 분자는 본문이 실제로 채워진 절(draft_store가 절 완료 즉시 영속).
        outline = (project.config or {}).get("outline") or {}
        total = sum(len(ch.get("sections") or []) for ch in outline.get("chapters") or [])
        if total > 0:
            done = (
                await session.execute(
                    select(func.count())
                    .select_from(Section)
                    .where(Section.project_id == project.id, func.length(Section.content) > 100)
                )
            ).scalar_one()
            percent = 60 + round(min(int(done), total) / total * 25)
    return ProgressResponse(
        project_id=str(project.id),
        status=ProjectStage(project.status),
        pending_gate=await get_pending_gate(session, project.id),
        percent=percent,
        tokens_used=int(usage[0]),
        cost_usd=float(usage[1]),
        # 첫 LLM 콜이 끝나기 전(token_usage 0행)엔 상태 전이 시각(updated_at)으로 폴백 —
        # created→researching 직후 구간에서도 경과 시간이 새로고침에 초기화되지 않게.
        started_at=usage[2] or (project.updated_at if project.status != "created" else None),
        last_activity_at=usage[3],
        queue_position=(queue_status(project.id) or {}).get("position"),
        active_step=_active_step_label(project.status, project.id),
        active_steps=_active_step_labels(project.status, project.id),
        active_seconds=active_seconds,
        source_target=settings.research_min_sources,
        runner_alive=alive,
        last_event_at=last_event_at(project.id),
    )


def _active_step_label(status: str, project_id: UUID) -> str | None:
    """실행 중 프로젝트의 최근 세부 단계 라벨 — 스테퍼 서브라벨용(인메모리, 단일 워커)."""
    if status not in ("researching", "indexing", "writing", "reviewing"):
        return None
    event = last_step(project_id)
    if event is None or event.get("status") != "started":
        return None
    return str(event.get("step") or "") or None


def _active_step_labels(status: str, project_id: UUID) -> list[str] | None:
    """진행 중 세부 단계 전부 — 병렬 작성(세마포어 4)의 절 4개가 다 보이게.

    마지막 하나만 보여주면 "2.5만 돌고 2.2~2.4는 멈췄나"로 읽힌다(2026-08-15 지적).
    """
    if status not in ("planning", "researching", "indexing", "writing", "reviewing"):
        return None
    labels = active_steps(project_id)
    return labels or None


# 설정을 못 고치는 상태 — 보관본만이다. 취소·실패는 재개 대상이라 얼리지 않는다.
# 완료(COMPLETED)는 2026-08-25에 풀었다: 보고서는 완성 순간이 끝이 아니라 품질을 보고
# 계속 손보는 대상이고, 이제 고친 내용이 본문에 닿았는지를 "미반영"으로 표시할 수 있다
# (services/sections/drift). 예전엔 그 표시가 없어 "저장해도 아무 일 없는 시늉"이라
# 막아 두었고, 그래서 재개(reopen)가 유일한 문이 되어 있었다.
_CONFIG_FROZEN_STATUSES = (ProjectStage.ARCHIVED.value,)


@router.patch("/{project_id}/config", response_model=ProjectRead)
async def update_project_config(
    project_id: UUID,
    data: ConfigUpdateRequest,
    background: BackgroundTasks,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> Project:
    """진행 중 프로젝트의 옵션(config) 전체 교체.

    다음 단계부터 반영된다(이미 지나간 단계는 재실행하지 않음). 제목·주제는
    생성 후 변경 불가(프론트 edit 모드도 readonly).

    **완료·보관된 프로젝트는 거부한다.** 다음 단계가 없으므로 저장은 아무 일도 못 하는
    시늉이다(재개(reopen) 경로가 이 동결을 푸는 유일한 문이 된다).

    목차가 바뀌면: plan 정본을 절 id 기준으로 병합 재생성하고(merge_config_update),
    이미 저장된 절 행의 번호·제목도 새 목차에 맞춰 재정렬한다(sync_rows_to_plan) —
    절 정체성은 outline의 안정 id가 지키므로 삽입·삭제·이동이 다른 절의 계획·본문을
    건드리지 않는다(2026-08-21 절 정체성 수술).
    """
    project = await _get_authorized_project(project_id, session, current_user)
    if project.status in _CONFIG_FROZEN_STATUSES:
        raise ValidationError(
            message="보관된 보고서의 설정은 바꿀 수 없습니다",
            code="PROJECT_CONFIG_FROZEN",
        )
    # 소유자 스코프로 검증한다 — config에 실린 개인 규칙·개인 에이전트는 **프로젝트
    # 소유자**의 것이지 편집자의 것이 아니다. 편집자 기준으로 보면 관리자가 남의
    # 프로젝트를 열 수는 있는데(_get_authorized_project) 저장은 "내 작성 규칙이
    # 아닙니다"로 막히는 비대칭이 생긴다 — 게다가 편집 모드에서 규칙 칸은 이미
    # 읽기 전용이라, 못 바꾸는 값이 저장을 막았다(2026-08-25 실사고: 관리자가 빈
    # 절을 고치려고 목차를 저장하려다 422 UNKNOWN_RULE로 전원 차단).
    # 편집자가 소유자면 값이 같으므로 소유자 자신의 계약은 그대로다.
    normalized_config = _validate_outline_config(
        data.config, await _known_analyst_names(session, project.owner_id)
    )
    await _validate_rules_config(session, project.owner_id, normalized_config)
    outline_changed = normalized_config.get("outline") != (project.config or {}).get("outline")
    # 옵션 교체가 파이프라인이 남긴 내부 키까지 지우면 안 된다 - 취소 복귀 지점과
    # 검증 경고 완료 표시·모델 스냅샷은 사용자가 폼에서 만지는 값이 아니다.
    project.config = merge_config_update(project.config, normalized_config)
    if outline_changed:
        from src.services.sections.store import sync_rows_to_plan

        plan = plan_from_config(project.config)
        if plan:
            await sync_rows_to_plan(session, project.id, plan)
    await session.flush()
    if outline_changed:
        # 목차 수정은 절 행을 재정렬하고(삭제된 절은 사라진다) 미반영을 만든다 —
        # 되돌릴 지점이 있어야 마음 놓고 고친다.
        from src.services.sections.versions import snapshot_report

        await snapshot_report(session, project.id, reason="outline", created_by=current_user.id)
    await session.refresh(project)
    if outline_changed and not is_running(project.id):
        # 설계(브리프·소재 분담)를 새 목차로 다시 뽑는다 - 목차에서 파생되는 값이고
        # LLM 1콜(≈$0.01)이라 사람에게 물을 이유가 없다. **수집·작성은 따라 돌지
        # 않는다**(절당 실측 $0.4~1.3) - 그건 '미반영'으로 표시하고 사람이 고른다.
        #
        # 응답이 나간 **뒤**(BackgroundTasks)에 띄운다 - 요청 세션의 커밋은 응답 직전에
        # 일어나므로, 여기서 바로 띄우면 재계산이 커밋 전의 옛 계획을 읽고 LLM 50초 뒤
        # 그 옛 계획을 되써 방금 병합한 정본을 덮었다(2026-09-15 운영: 8절 목차에
        # 4절짜리 8/12 계획이 굳어 새 절이 미반영 목록에 안 뜸).
        from src.workflows.runner import spawn_design_refresh_async

        background.add_task(spawn_design_refresh_async, project.id)
    return project


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> None:
    """프로젝트 영구 삭제 — 파이프라인이 실제 실행 중인 순간만 막는다.

    (2026-08-03 완화: 이전엔 완료·보관만 허용했으나, 게이트 대기·실패 잔류
    프로젝트를 지울 수 없어 실험 잔재가 쌓였다.) 하위 데이터(sources·chunks·
    raptor·consistency·review_points·sections)는 DB FK CASCADE로 함께 삭제되고,
    token_usage는 SET NULL이라 사용량·비용 기록은 남는다. 디스크의 완성본
    (<export_dir>/<id>.hwpx)도 함께 지운다 — 같은 id로 재조립될 일이 없어
    남겨두면 라이브러리 '완성본' 뷰에 유령 파일로 남는다.
    """
    project = await _get_authorized_project(project_id, session, current_user)
    if is_running(project.id):
        raise ValidationError(
            message="실행 중인 프로젝트는 삭제할 수 없습니다 - 게이트 도달 후 다시 시도하세요",
            code="PROJECT_RUNNING",
        )
    # 부분 작업 기록도 함께 정리한다 — 지운 프로젝트의 '도는 중'이 메모리에 남으면
    # 안 된다. 돌고 있던 작업은 프로젝트를 못 찾고 스스로 빠져나온다.
    from src.services.jobs import cancel_job, clear_job

    for kind in (REWRITE_JOB, PM_VERIFY_JOB):
        cancel_job(project.id, kind)
        clear_job(project.id, kind)
    # ORM 관계는 lazy="raise"라 session.delete()의 관계 로딩을 피하고
    # DB FK CASCADE에 맡기는 Core DELETE를 쓴다.
    await session.execute(delete(Project).where(Project.id == project.id))
    # 렌더 버전이 파일명에 붙으므로 남은 버전을 전부 훑어 지운다(옛 버전 잔재 포함).
    try:
        export_dir = Path(settings.export_dir)
        for stale in export_dir.glob(export_file_pattern(project.id)):
            stale.unlink(missing_ok=True)
    except OSError:
        # 파일 잠금 등으로 못 지워도 삭제 자체는 성공 처리(다음 삭제/정리 때 재시도)
        logger.warning("project.export_cleanup_failed", project_id=str(project.id))
    _purge_project_uploads(project.id)


def _purge_project_uploads(project_id: UUID) -> None:
    """프로젝트 전용 업로드 폴더와 그 파일들의 해석 캐시를 지운다(실패 비치명).

    종전엔 DB 행과 완성본만 지워서 업로드 원본(project_sources/<id>/)과 해석된
    전문(cache/parsed)이 디스크에 남았다 - 지웠다고 믿은 문서가 서버에 남는 문제
    (2026-12-02 보안 점검). 라이브러리 자료는 프로젝트 소유가 아니라 건드리지 않는다.
    """
    from src.clients.parser import ParseCache

    upload_dir = Path(settings.library_dir) / "project_sources" / str(project_id)
    try:
        # 링크는 따라가지 않는다 - 링크를 재귀 삭제하면 원본이 지워진다.
        if not upload_dir.is_dir() or upload_dir.is_symlink():
            return
        cache = ParseCache()
        for item in upload_dir.iterdir():
            if item.is_file() and not item.is_symlink():
                cache.evict(item)  # 키가 경로+수정시각이라 파일을 지우기 전에
                item.unlink(missing_ok=True)
        upload_dir.rmdir()  # 비었을 때만 지워진다 - 예상 밖의 내용물은 남긴다
    except OSError:
        logger.warning("project.upload_cleanup_failed", project_id=str(project_id))


MAX_SOURCE_UPLOAD_BYTES = settings.max_upload_bytes  # 단일 진실 = config(2026-09-03 통일)
_FILE_SOURCE_LABEL = {"upload": "업로드 파일", "library": "라이브러리 자료"}


def _to_source_item(row: ProjectSource, *, n_chunks: int | None = None) -> SourceItemRead:
    """project_sources 행 → 자료 검토 페이지용 항목.

    web_search는 수집 원문(metadata.content_md) 발췌를 미리보기로, 파일 소스(upload·library)는
    색인된 조각 수를 근거(has_content)로 삼는다 — 파일은 파싱·청킹돼 chunks에만 저장되고
    metadata엔 원문을 두지 않는다.

    n_chunks: 웹·특허 자료의 실제 청크 수(목록 조회가 chunks를 세어 넘긴다). None이면
    미상 — 본문이 있는데 0이면 '색인 안 됨'이라 화면이 다시 색인을 권한다(2026-09-16
    전수 조사: 회수는 됐는데 색인이 안 된 자료가 세 프로젝트에 35건, 화면엔 정상으로 보였다).
    """
    from src.core.source_roles import role_of_meta
    from src.workflows.stages import _source_preview, has_usable_content, relevance_excerpt

    meta = row.metadata_ or {}
    if row.source_type in _FILE_SOURCE_LABEL:
        chunks = int(meta.get("chunks") or 0)
        label = _FILE_SOURCE_LABEL[row.source_type]
        indexing = bool(meta.get("indexing"))
        deferred = bool(meta.get("index_deferred"))
        index_error = meta.get("index_error")
        if indexing:
            preview = f"{label} · 색인 중… (수백 페이지 PDF는 몇 분 걸립니다)"
        elif index_error:
            preview = f"{label} · 색인 실패"
        elif deferred and not chunks:
            preview = f"{label} · 실행 시 색인됩니다"
        else:
            preview = f"{label} · {chunks}개 조각으로 색인됨" if chunks else f"{label} · 색인 대기"
        return SourceItemRead(
            id=row.id,
            source_type=row.source_type,
            title=row.title,
            url=row.url,
            reliability=row.reliability,
            is_included=row.is_included,
            preview=preview,
            has_content=chunks > 0,
            library_node_id=row.library_node_id,
            indexing=indexing,
            index_deferred=deferred,
            index_error=index_error,
            size_bytes=meta.get("size_bytes"),
            page_count=meta.get("page_count"),
            n_chunks=chunks,
            created_at=row.created_at,
            published_year=meta.get("published_year"),
            role=role_of_meta(meta),
            role_auto=bool(meta.get("role_auto")),
        )
    content_md = meta.get("content_md") or ""
    usable = has_usable_content(content_md)
    matched = list(meta.get("matched_sections") or [])
    return SourceItemRead(
        id=row.id,
        source_type=row.source_type,
        title=row.title,
        url=row.url,
        reliability=row.reliability,
        is_included=row.is_included,
        matched_sections=matched,
        page_age=meta.get("page_age"),
        # 관련 절 키워드 주변 발췌 우선(관련성 근거), 없으면 본문 앞부분
        preview=(relevance_excerpt(content_md, matched) or _source_preview(content_md))
        if usable
        else None,
        has_content=usable,
        n_chunks=n_chunks,
        created_at=row.created_at,
        # 웹은 색인 전에도 수집이 준 page_age에서 연도를 파생해 보여준다(2026-08-17)
        published_year=meta.get("published_year") or year_from_page_age(meta.get("page_age")),
    )


@router.get("/{project_id}/sources", response_model=list[SourceItemRead])
async def list_project_sources(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> list[SourceItemRead]:
    """자료 검토 페이지용 자료 풀 — project_sources 행 + metadata 신호.

    수집(collect)이 스테이징한 전 출처 + 사용자가 추가한 파일 소스를 돌려준다
    (제외분 포함 — is_included로 구분).
    """
    from sqlalchemy import func

    from src.db.models.chunk import Chunk

    project = await _get_authorized_project(project_id, session, current_user)
    rows = (
        (
            await session.execute(
                select(ProjectSource)
                .where(ProjectSource.project_id == project.id)
                .order_by(ProjectSource.created_at)
            )
        )
        .scalars()
        .all()
    )
    # 자료별 실제 청크 수 — 웹·특허는 metadata에 조각 수가 없어 '회수됐는데 색인 안 됨'을
    # 화면이 가를 수 없었다. 한 번의 group by로 센다.
    counted = dict(
        (
            await session.execute(
                select(Chunk.source_id, func.count())
                .where(Chunk.project_id == project.id, Chunk.track == "content")
                .group_by(Chunk.source_id)
            )
        ).all()
    )
    return [_to_source_item(row, n_chunks=int(counted.get(row.id, 0))) for row in rows]


@router.patch("/{project_id}/sources/{source_id}", response_model=SourceItemRead)
async def update_project_source(
    project_id: UUID,
    source_id: UUID,
    data: SourceIncludeUpdate,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> SourceItemRead:
    """자료 채택/제외 토글 — 제외분은 색인(index)·검색 근거에서 빠진다."""
    project = await _get_authorized_project(project_id, session, current_user)
    row = (
        await session.execute(
            select(ProjectSource).where(
                ProjectSource.project_id == project.id, ProjectSource.id == source_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFoundError(message="자료를 찾을 수 없습니다", code="SOURCE_NOT_FOUND")
    if data.role is not None:
        from src.core.source_roles import SOURCE_ROLES

        if data.role not in SOURCE_ROLES:
            raise ValidationError(message="알 수 없는 자료 역할", code="SOURCE_ROLE_INVALID")
        # 역할 지정은 사람의 판정이다 — 자동 제안 표시(role_auto)를 지운다. 검색 결과
        # 자체는 안 바뀌고(같은 청크) 작성이 다르게 다루므로 리허설 캐시는 그대로 둔다.
        meta = dict(row.metadata_ or {})
        meta["role"] = data.role
        meta.pop("role_auto", None)
        row.metadata_ = meta
    changed = data.is_included is not None and row.is_included != data.is_included
    if data.is_included is not None:
        row.is_included = data.is_included
    await session.flush()
    if changed:
        # 채택 토글은 검색 결과를 바꾼다(검색 SQL이 제외분을 거른다) — 리허설 캐시
        # 무효화. 색인 전 토글에는 캐시가 아직 없지만 +1은 무해하다(값 자체 무의미).
        from src.services.retrieval.rehearsal import bump_index_version
        from src.services.sections.renumber import rebase_global_numbers

        await bump_index_version(project.id)
        # 전역 인용 번호는 채택 자료의 수집 순서다 — 하나를 빼면 그 뒤가 통째로
        # 당겨지는데 본문 마커는 그대로라 문서 전체 인용이 어긋난다(참고문헌만
        # 다시 매겨지고 본문은 안 매겨져서다). 순수 코드라 비용이 없으니 여기서
        # 바로 맞춘다 — 다운로드 시점으로 미루면 화면의 인용도 틀린 채로 남는다.
        if await rebase_global_numbers(session, project.id):
            # 재번호가 본문을 실제로 고쳤다 — 흔적을 남긴다(번호가 그대로면 조용하다).
            from src.services.sections.versions import snapshot_report

            await snapshot_report(session, project.id, reason="sources", created_by=current_user.id)
    return _to_source_item(row)


@router.delete(
    "/{project_id}/sources/{source_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_project_source(
    project_id: UUID,
    source_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> None:
    """업로드·라이브러리 자료 삭제 — 행과 색인 청크(FK CASCADE)를 함께 제거한다.

    웹 수집 자료는 수집 이력이 검토 감사 근거라 삭제 대신 제외(is_included)로만
    다룬다. 본문 작성이 시작된 뒤에는 인용([n]→chunk)이 청크를 참조하므로 삭제를
    금지한다 — 색인 중(indexing)도 청크 생성과 경합하므로 잠근다.
    """
    project = await _get_authorized_project(project_id, session, current_user)
    if project.status not in ("created", "researching"):
        raise ValidationError(
            message="본문 작성 단계 이후에는 자료를 삭제할 수 없습니다 - 제외로 전환해 주세요.",
            code="SOURCE_DELETE_LOCKED",
        )
    row = (
        await session.execute(
            select(ProjectSource).where(
                ProjectSource.id == source_id, ProjectSource.project_id == project.id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFoundError(message="자료를 찾을 수 없습니다", code="SOURCE_NOT_FOUND")
    if row.source_type not in ("upload", "library"):
        raise ValidationError(
            message="웹 수집 자료는 삭제할 수 없습니다 - 제외로 처리해 주세요.",
            code="SOURCE_NOT_DELETABLE",
        )
    # 업로드 원본 파일 정리(라이브러리 원본은 라이브러리 소유 — 건드리지 않는다).
    # 파일 정리 실패는 삭제를 막지 않는다 — 행·청크 제거가 본질이고 파일은 흔적일 뿐.
    if row.source_type == "upload" and row.upload_path:
        try:
            Path(row.upload_path).unlink(missing_ok=True)
        except OSError:
            logger.warning("source.upload_file_cleanup_failed", path=row.upload_path)
    await session.delete(row)
    await session.flush()
    # 리허설 재개방으로 RESEARCHING에 돌아온 프로젝트는 이미 청크가 있다 — 삭제가
    # CASCADE로 청크를 지우므로 리허설 캐시를 무효화한다(색인 전 삭제엔 무해한 +1).
    from src.services.retrieval.rehearsal import bump_index_version

    await bump_index_version(project.id)


# 색인 백그라운드 태스크 참조 — GC로 사라지지 않게 붙잡아 둔다.
_INDEX_TASKS: set[asyncio.Task] = set()


async def _isolated_bg(kind: str, project_id: UUID, coro: Awaitable[None]) -> None:
    """요청에서 spawn되는 백그라운드를 Sentry 격리 스코프 안에서 돌린다.

    create_task는 요청의 컨텍스트를 복사한다 — 격리하지 않으면 동시에 도는 업로드
    색인들이 스코프를 공유하고, 이미 응답이 끝난 요청의 태그(엔드포인트 등)를 계속
    달고 다닌다. workflows.runner._execute와 같은 패턴이다.

    예산(core.sentry_budget)은 **리셋하지 않는다** — 태스크마다 리셋하면 자료 단위
    상한이 매번 풀려 무의미해진다. 런 밖 경로는 공용 예산을 그대로 쓴다.

    실행에는 관여하지 않는다: coro를 그대로 await하고 예외도 그대로 전파한다.
    """
    with sentry_sdk.isolation_scope() as scope:
        scope.set_tag("bg_task", kind)
        scope.set_tag("task_id", str(uuid4()))
        scope.set_tag("project_id", str(project_id))
        await coro


# 동시 색인 상한. PDF 파싱(docling 레이아웃 모델)은 파일당 수 GB를 쓴다 — 여러 건을
# 한꺼번에 돌리면 메모리가 터지고 **조용히 저품질 파서로 폴백**한다. 2026-08-20 실측:
# 13건을 한 번에 올렸더니 9건이 OSError 1455(페이징 파일 부족)로 docling에 실패해
# pymupdf4llm으로 떨어졌다 — 표 구조가 빠져 수치 근거가 통째로 약해진다(v2 업로드
# 청크의 11.8%가 표였다). 실패가 예외가 아니라 폴백이라 화면에는 정상으로 보였다.
# 1로 두는 이유: 순차면 각 파일이 메모리를 다 쓸 수 있어 docling이 성공한다. 총 시간은
# 늘지만 색인은 백그라운드라 사용자를 막지 않는다.
_INDEX_SEMAPHORE = asyncio.Semaphore(1)

# 색인 유예 상태 — 아직 런의 색인 단계가 앞에 남아 있어 업로드 파싱·임베딩을 거기로
# 미룬다. indexing(단계 진행 중)·완성 이후는 즉시 색인(자료 보강 경로는 런을 안 돈다).
_INDEX_DEFER_STATUSES = ("created", "planning", "researching")


async def _title_in_background(source_id: UUID, file_path: Path, error_context: str) -> None:
    """색인 유예 업로드의 표제 선추출 — 자료 검토 게이트가 실제 문서 제목을 보게 한다.

    파싱은 원격 GPU(폴백 사슬)라 앱 부담이 작고, 결과는 파스 캐시로 남아 런 색인이
    재사용한다. 실패해도 파일명 표시로 남을 뿐이라 경고만 남긴다. _INDEX_SEMAPHORE를
    같이 쓴다 — 로컬 docling 폴백일 때 동시 파싱 폭주를 막는다(29GB 실사고 계보).
    """
    from src.services.indexing.vector import extract_and_apply_doc_title

    try:
        async with _INDEX_SEMAPHORE:
            await extract_and_apply_doc_title(source_id, file_path)
    except Exception:
        logger.warning("source.title_extract_failed_bg", context=error_context, exc_info=True)
        # 파일명 표시로 남을 뿐 흐름은 그대로 — 다만 자료 검토 게이트가 실제 문서
        # 제목 대신 파일명을 보게 된다. 문서 내용·경로는 싣지 않는다.
        with sentry_sdk.new_scope() as scope:
            scope.set_tag("bg_failure", "title_extract")
            scope.set_tag("source_id", str(source_id))
            scope.set_extra("filename", file_path.name)
            sentry_sdk.capture_exception()


async def _index_in_background(source: SourceInput, error_context: str) -> None:
    """업로드/라이브러리 자료를 요청 밖에서 색인하고 결과를 행 메타에 남긴다.

    수백 페이지 PDF는 파싱·임베딩에 수 분이 걸린다. 요청 안에서 처리하면 프론트
    타임아웃에 걸려 '실패'로 보이지만 실제로는 뒤에서 끝나 있었다(2026-08-10 지적).
    placeholder 행을 먼저 만들고 여기서 채우므로 화면은 '색인 중'을 보여줄 수 있다.

    동시 실행은 _INDEX_SEMAPHORE로 1건씩 직렬화한다(위 주석의 메모리 폭주 실측).
    """
    from src.services.indexing.vector import build_vector_indexing_service

    error: str | None = None
    indexed: object | None = None
    try:
        async with _INDEX_SEMAPHORE:
            indexed = await build_vector_indexing_service().index_source(source)
    except Exception as exc:
        error = _index_error_message(exc)
        logger.warning("source.index_failed_bg", context=error_context, exc_info=True)
        # 수백 페이지 PDF가 조용히 색인에 실패하는 지점 — 화면엔 index_error로만
        # 남는다. 자료 본문은 싣지 않고 프로젝트·자료 종류 메타만 붙인다.
        capture_budgeted(
            "index_source",
            exc,
            tags={
                "project_id": str(source.project_id),
                "source_type": source.source_type,
            },
        )
    async with open_session() as session:
        row = (
            await session.execute(
                select(ProjectSource).where(
                    ProjectSource.project_id == source.project_id,
                    ProjectSource.upload_path == source.upload_path
                    if source.upload_path
                    else ProjectSource.library_node_id == source.library_node_id,
                )
            )
        ).scalar_one_or_none()
        if row is not None:
            meta = dict(row.metadata_ or {})
            meta["indexing"] = False
            if indexed is not None:
                meta.update(_index_meta(source, indexed))
            if error:
                meta["index_error"] = error
            else:
                meta.pop("index_error", None)
            row.metadata_ = meta
            # 결과 객체가 아니라 DB 청크 수로 판정 — 파싱 실패(indexed=None) 재색인은
            # 기존 청크를 지우지 않아, 이전에 성공한 자료를 오인 제외하면 안 된다.
            n_chunks = (
                await session.execute(
                    select(func.count()).select_from(Chunk).where(Chunk.source_id == row.id)
                )
            ).scalar_one()
            apply_index_outcome(row, int(n_chunks))
            await session.commit()


def _index_error_message(exc: BaseException) -> str:
    """색인 실패를 사람이 읽을 수 있는 한 줄로(원인 코드는 노출하지 않는다)."""
    from src.clients.parser import UnsupportedFormatError

    if isinstance(exc, UnsupportedFormatError):
        return "지원하지 않는 파일 형식입니다(PDF·HWPX·DOCX·MD·TXT만 색인할 수 있습니다)."
    if isinstance(exc, BadZipFile):
        return (
            "HWPX/DOCX 형식이 아닙니다. 확장자만 바꾼 구형 .hwp 파일일 수 있습니다 — "
            "한컴오피스에서 열어 '다른 이름으로 저장 → HWPX(*.hwpx)'로 변환해 주세요."
        )
    return "자료를 색인하지 못했습니다. 파일이 손상되지 않았는지 확인해 주세요."


async def _placeholder_source(session: AsyncSession, source: SourceInput) -> ProjectSource:
    """색인 전 자리 행 — 화면이 즉시 목록에 띄우고 '색인 중'을 표시한다."""
    row = (
        await session.execute(
            select(ProjectSource).where(
                ProjectSource.project_id == source.project_id,
                ProjectSource.upload_path == source.upload_path
                if source.upload_path
                else ProjectSource.library_node_id == source.library_node_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = ProjectSource(
            project_id=source.project_id,
            library_node_id=source.library_node_id,
            upload_path=source.upload_path,
            source_type=source.source_type,
            title=source.title,
            url=source.url,
            reliability=source.reliability,
        )
        session.add(row)
    row.metadata_ = {**(row.metadata_ or {}), "indexing": True, "index_error": None}
    row.metadata_.pop("index_error")
    await session.flush()
    await session.refresh(row)
    return row


def _index_meta(source: SourceInput, result: object) -> dict:
    """색인 결과에서 자료 메타를 만든다 — 라이브러리 목록의 크기·페이지 열이 이걸 읽는다.

    업로드 자료는 본문(content_md)이 없고 디스크에 파일로 있어, 크기를 여기서
    재두지 않으면 목록에 0 B로 뜬다(상위 폴더 합계도 0). 페이지 수는 파서만 안다.
    """
    meta: dict = {
        "origin": source.source_type,
        "chunks": getattr(result, "chunks_created", 0),
    }
    pages = getattr(result, "page_count", None)
    if pages:
        meta["page_count"] = pages
    # 발간연도 — 자료 검토 게이트·통계의 연도 배지가 자료 단위 값을 읽는다(2026-08-17).
    year = getattr(result, "published_year", None)
    if year:
        meta["published_year"] = year
    # 파서 정체·경고 — 전에는 로그에만 남아 pymupdf 폴백(표가 평문으로 뭉개진 자료)이
    # 화면에서 정상으로 보였다(2026-08-20 실사고). 이제 목록이 저품질 파싱을 표시할
    # 수 있다. 경고가 없으면 키 자체를 만들지 않아 메타를 어지럽히지 않는다.
    parser_name = getattr(result, "parser_name", "")
    if parser_name:
        meta["parser_name"] = parser_name
    parse_warnings = getattr(result, "parse_warnings", None)
    if parse_warnings:
        meta["parse_warnings"] = list(parse_warnings)
    try:
        meta["size_bytes"] = Path(source.file_path).stat().st_size
    except OSError:
        pass
    return meta


@router.post(
    "/{project_id}/sources/upload",
    response_model=SourceItemRead,
    status_code=status.HTTP_201_CREATED,
)
async def upload_project_source(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
    file: Annotated[UploadFile, File()],
) -> SourceItemRead:
    """직접 업로드 자료 — 파일 저장 후 즉시 색인(청킹·임베딩).

    채택(is_included) 기본 참. 나중에 제외하면 검색 시점에 자동으로 근거에서 빠진다.
    """
    project = await _get_authorized_project(project_id, session, current_user)
    # 빈 파일 검사는 read_validated_upload가 한다(라이브러리 업로드와 같은 검증을 쓰려고
    # 공용 검증기로 올렸다 - 한쪽에만 있어서 0바이트 파일이 라이브러리로 들어왔다).
    safe_name, content = await read_validated_upload(file, max_bytes=MAX_SOURCE_UPLOAD_BYTES)
    dest_dir = Path(settings.library_dir) / "project_sources" / str(project.id)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{uuid4()}_{safe_name}"
    dest.write_bytes(content)
    source = SourceInput(
        project_id=project.id,
        source_type="upload",
        file_path=dest,
        upload_path=str(dest),
        title=safe_name,
    )
    # 수백 페이지 PDF는 파싱·임베딩이 수 분이다 — 요청 안에서 처리하면 프론트
    # 타임아웃에 걸려 '실패'로 보인다(실제로는 뒤에서 끝나 있었다). 자리 행을 먼저
    # 돌려주고 색인은 뒤에서 돈다.
    row = await _placeholder_source(session, source)
    # 자료 역할 자동 제안 — 파일명에 '의견서'·'v1'·'수정본'이 있으면 검토 의견서·이전 판
    # 보고서로 표시한다(사람이 화면에서 바꾼다). 1차 자료와 같은 등급으로 들어가면 보고서가
    # 자기 이전 판을 인용한다(2026-09-16 실측 38%).
    from src.core.source_roles import infer_role_from_filename

    inferred = infer_role_from_filename(safe_name)
    if inferred is not None:
        meta = dict(row.metadata_ or {})
        meta["role"] = inferred
        meta["role_auto"] = True
        row.metadata_ = meta
    if project.status in _INDEX_DEFER_STATUSES:
        # 실행 전 업로드는 색인을 런의 색인 단계로 미룬다(2026-08-20 사용자 결정 —
        # 색인의 소유자를 한 곳으로). 업로드는 파일 저장만으로 즉시 끝나고, 파싱·
        # 임베딩은 자료 게이트 승인 뒤 확정된 자료에만 비용을 쓴다. 완성 후
        # 자료 보강 업로드는 런이 색인 단계를 다시 밟지 않으므로 종전대로 즉시 색인.
        meta = dict(row.metadata_ or {})
        meta["indexing"] = False
        meta["index_deferred"] = True
        row.metadata_ = meta
        await session.commit()
        # 색인은 미루지만 표제 선추출은 지금 한다(2026-08-21 사용자 요청) — 자료 검토
        # 게이트가 "A38B4BB2CA_….pdf" 대신 실제 문서 제목을 보게. 파스 캐시가 남아
        # 런 색인이 재사용하므로 이중 비용이 없다.
        title_task = asyncio.create_task(
            _isolated_bg(
                "title_extract",
                project.id,
                _title_in_background(row.id, dest, f"upload-title:{project.id}:{safe_name}"),
            )
        )
        _INDEX_TASKS.add(title_task)
        title_task.add_done_callback(_INDEX_TASKS.discard)
        return _to_source_item(row)
    await session.commit()
    task = asyncio.create_task(
        _isolated_bg(
            "index_source",
            project.id,
            _index_in_background(source, f"upload:{project.id}:{safe_name}"),
        )
    )
    _INDEX_TASKS.add(task)
    task.add_done_callback(_INDEX_TASKS.discard)
    return _to_source_item(row)


@router.post(
    "/{project_id}/sources/library",
    response_model=SourceItemRead,
    status_code=status.HTTP_201_CREATED,
)
async def attach_library_source(
    project_id: UUID,
    data: LibraryAttachRequest,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> SourceItemRead:
    """라이브러리 파일을 프로젝트 자료로 불러오기 — 원본 파일을 색인해 근거로 편입.

    개인 자료는 소유자·관리자만, 회사 공유 자료는 누구나 불러올 수 있다. 같은 파일을
    다시 불러오면 재색인된다(부분 UNIQUE 키로 중복 행이 생기지 않음).
    """
    project = await _get_authorized_project(project_id, session, current_user)
    node = await session.get(LibraryNode, data.library_node_id)
    if node is None or node.type != "file":
        raise NotFoundError(
            message="라이브러리 파일을 찾을 수 없습니다.", code="LIBRARY_FILE_NOT_FOUND"
        )
    # 개인 소유뿐 아니라 회사 공유 자료의 역할/사용자 가시성 제한(visible_to_roles/users)까지
    # 검사한다. 다운로드 경로와 동일한 규칙을 재사용해 첨부로 우회되지 않게 한다.
    from src.api.routers.library import _can_view

    if not _can_view(node, current_user):
        raise AuthorizationError(message="이 자료에 접근할 수 없습니다.", code="FORBIDDEN")
    if not node.file_path or not Path(node.file_path).is_file():
        raise ValidationError(
            message="원본 파일이 없어 불러올 수 없습니다(수집 원문만 있는 자료일 수 있습니다).",
            code="LIBRARY_FILE_MISSING",
        )
    source = SourceInput(
        project_id=project.id,
        source_type="library",
        file_path=Path(node.file_path),
        library_node_id=node.id,
        title=node.name,
    )
    # 업로드와 같은 패턴으로 백그라운드 색인한다(2026-08-20 사용자 결정). 전에는
    # 요청 안에서 동기 색인했는데 두 가지가 문제였다: (1) _INDEX_SEMAPHORE 밖이라
    # 업로드 색인과 docling이 **동시에** 돌 수 있었다 - 정확히 메모리 폭주 사고의
    # 재현 조건. (2) 수백 페이지 PDF는 프론트 타임아웃에 걸려 실패로 보였다.
    # 프론트는 이미 indexing/index_error 메타를 읽고 4초 폴링하므로 그대로 동작한다.
    # 형식 오류(UnsupportedFormat 등)도 _index_error_message가 메타로 변환한다.
    row = await _placeholder_source(session, source)
    if project.status in _INDEX_DEFER_STATUSES:
        # 업로드 경로와 같은 유예 규칙(비대칭 수리 2026-08-21) — 실행 전 첨부는 색인을
        # 런의 색인 단계로 미룬다. 여기만 즉시 색인하면 자료 게이트 전에 임베딩 비용이
        # 나가고, 게이트에서 제외해도 청크가 이미 만들어져 있었다.
        meta = dict(row.metadata_ or {})
        meta["indexing"] = False
        meta["index_deferred"] = True
        row.metadata_ = meta
        await session.commit()
        return _to_source_item(row)
    await session.commit()
    task = asyncio.create_task(
        _isolated_bg(
            "index_source",
            project.id,
            _index_in_background(source, f"library:{project.id}:{node.id}"),
        )
    )
    _INDEX_TASKS.add(task)
    task.add_done_callback(_INDEX_TASKS.discard)
    return _to_source_item(row)


@router.get("/{project_id}/verify-report", response_model=list[VerifyFindingRead])
async def get_verify_report(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> list[VerifyFindingRead]:
    """PM 검증 경고 리포트 — assemble 직후 챕터당 1콜 pm_verify의 결과.

    차단이 아닌 참고용: 절 간 수치 충돌, 용어 표기 혼용, 법령 시점 상충(critical)
    등 문서 횡단 문제를 사람이 편집기에서 판단한다.
    아직 검증 전이거나 경고가 없으면 빈 배열.
    """
    project = await _get_authorized_project(project_id, session, current_user)
    rows = (
        await session.execute(
            select(VerifyFinding)
            .where(VerifyFinding.project_id == project.id)
            .order_by(VerifyFinding.chapter_number, VerifyFinding.created_at)
        )
    ).scalars()
    resolved = _resolved_keys(project)
    return [_to_finding_read(row, resolved) for row in rows]


def _finding_key(chapter: int, category: str, section_ref: str | None, detail: str) -> str:
    """경고의 지문 - 재검증이 행을 전량 교체해도 '완료 표시'가 살아남게 하는 열쇠.

    id는 매번 새로 생기므로 쓸 수 없다. 내용이 같으면 같은 경고로 본다.
    """
    raw = f"{chapter}|{category}|{section_ref or ''}|{detail}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _resolved_keys(project: Project) -> set[str]:
    raw = (project.config or {}).get("verify_resolved")
    return {str(k) for k in raw} if isinstance(raw, list) else set()


def _to_finding_read(row: VerifyFinding, resolved: set[str]) -> VerifyFindingRead:
    key = _finding_key(row.chapter_number, row.category, row.section_ref, row.detail)
    return VerifyFindingRead(
        id=row.id,
        chapter_number=row.chapter_number,
        severity=row.severity,
        category=row.category,
        section_ref=row.section_ref,
        section_id=row.section_id,
        detail=row.detail,
        created_at=row.created_at,
        key=key,
        resolved=key in resolved,
    )


async def _reverify_in_background(project_id: UUID) -> None:
    """저장된 본문으로 PM 검증을 다시 돌린다(요청 밖).

    챕터당 1콜이라 35절 보고서는 수십 초~수 분이 걸린다 - 요청 안에서 처리하면
    프론트가 타임아웃으로 실패로 읽는다(업로드 색인에서 겪은 것과 같은 문제).
    """
    from src.services.qa.pm_verify import run_pm_verify
    from src.workflows.stages import _models_for

    async with open_session() as session:
        project = await session.get(Project, project_id)
        if project is None:
            return
        rows = await _load_sections(session, project_id)
    if not rows:
        return
    state = _state_for_export(project, rows)
    try:
        await run_pm_verify(state, model=_models_for(state)["verify"])
    except Exception:
        # 재검증 실패 — 사용자는 옛 경고를 계속 보게 된다(고친 게 반영 안 됨).
        # dev가 이 경로를 잡(start_job) 기반으로 바꿔 _VERIFYING 셋은 사라졌다 —
        # 캡처 후 재던져 잡 상태에도 실패로 남긴다(머지 결합, 2026-09-04).
        with sentry_sdk.new_scope() as scope:
            scope.set_tag("bg_failure", "verify_rerun")
            scope.set_tag("project_id", str(project_id))
            sentry_sdk.capture_exception()
        raise


@router.post("/{project_id}/verify-report", status_code=status.HTTP_202_ACCEPTED)
async def rerun_verify_report(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> dict[str, bool]:
    """PM 검증 다시 실행 - 편집으로 고친 뒤 남은 경고를 다시 보기 위한 경로.

    검증은 조립 때 한 번만 돌아서, 지적을 고쳐도 경고가 그대로 남아 있었다.
    """
    from src.services.jobs import start_job

    project = await _get_authorized_project(project_id, session, current_user)
    started = start_job(
        project.id,
        PM_VERIFY_JOB,
        lambda _job: _isolated_bg("verify_rerun", project.id, _reverify_in_background(project.id)),
    )
    return {"started": started is not None, "running": True}


@router.get("/{project_id}/verify-report/status")
async def verify_report_status(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> dict[str, Any]:
    """재검증이 도는 중인지 + **지금 경고가 지금 본문에 대한 것인지**.

    검증은 조립 때와 사람이 누를 때만 돈다. 그 사이에 절을 고치거나 되돌리면 남아
    있는 경고는 옛 본문에 대한 판정인데, 화면에는 그 사실이 어디에도 없었다
    (2026-08-27). 판정 시점 지문(_verify_stamp)과 현재 본문 지문을 대조해 알려준다.

    지문이 없으면(옛 프로젝트·검증 전) stale=false — 모르는 것을 낡았다고 하지 않는다.
    """
    from src.services.sections.versions import sections_fingerprint

    project = await _get_authorized_project(project_id, session, current_user)
    stamp = (project.config or {}).get("_verify_stamp")
    stale = False
    verified_at = None
    if isinstance(stamp, dict) and stamp.get("hash"):
        verified_at = stamp.get("at")
        stale = await sections_fingerprint(session, project.id) != stamp["hash"]
    return {
        "running": job_running(project.id, PM_VERIFY_JOB),
        "stale": stale,
        "verified_at": verified_at,
    }


@router.patch("/{project_id}/verify-report/{finding_id}", response_model=VerifyFindingRead)
async def resolve_verify_finding(
    project_id: UUID,
    finding_id: UUID,
    data: VerifyFindingResolve,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> VerifyFindingRead:
    """경고 하나를 '처리함'으로 표시(또는 해제).

    표시는 행이 아니라 지문에 붙인다 - 재검증은 행을 전량 교체하므로 id에 붙이면
    다시 돌리는 순간 사라진다. 같은 내용의 경고가 다시 나오면 표시도 따라온다.
    """
    project = await _get_authorized_project(project_id, session, current_user)
    row = await session.get(VerifyFinding, finding_id)
    if row is None or row.project_id != project.id:
        raise NotFoundError(message="검증 경고를 찾을 수 없습니다", code="FINDING_NOT_FOUND")
    key = _finding_key(row.chapter_number, row.category, row.section_ref, row.detail)
    keys = _resolved_keys(project)
    if data.resolved:
        keys.add(key)
    else:
        keys.discard(key)
    project.config = {**(project.config or {}), "verify_resolved": sorted(keys)}
    await session.flush()
    return _to_finding_read(row, keys)


def _state_for_export(project: Project, rows: list[Section], author: str = "") -> ProjectState:
    """sections 테이블의 확정 본문 → export_report가 먹는 최소 상태.

    후보/선택 구조를 절당 1후보로 재구성한다 — 편집된 최신 본문이 곧 선택본.
    """
    # 절 계획의 부수 정보(장 제목·방향·에이전트)는 config 정본에서 가져온다 — 제목만
    # 담아 만들면 렌더가 장 맥락을 잃는다. 정본이 없는 옛 프로젝트는 행 값으로 채운다.
    canonical = {p.section_id: p for p in plan_from_config(project.config)}
    plans: list[SectionPlan] = []
    sets: list[SectionCandidateSet] = []
    selections: dict[UUID, UUID] = {}
    for row in rows:
        plan = canonical.get(row.id) or SectionPlan(
            section_id=row.id,
            chapter_number=row.chapter_number,
            section_number=row.section_number,
            title=row.title,
            chapter_title=row.chapter_title or "",
        )
        # 인용 청크를 실어 준다 — 그림 자리표시자가 업로드 자료의 쪽 번호를 붙이려면
        # 그 절이 어느 청크를 봤는지 알아야 한다(2026-08-25). sections.source_ids가
        # 곧 인용 청크 id다.
        draft = SectionDraft(
            section_id=row.id,
            content=row.content or "",
            cited_chunk_ids=list(row.source_ids or []),
            pool_chunk_ids=[
                UUID(str(c)) for c in ((row.meta or {}).get("pool_chunk_ids") or []) if c
            ],
        )
        candidate = SectionCandidate(draft=draft)
        plans.append(plan)
        sets.append(SectionCandidateSet(section_id=row.id, candidates=[candidate]))
        selections[row.id] = candidate.candidate_id
    return ProjectState(
        project_id=project.id,
        user_id=project.owner_id,
        topic=project.topic,
        title=project.title,
        author=author,
        # 표지 작성일 — 프로젝트 생성 시각(기본값 now()로 두면 다운로드 날짜가 찍힌다)
        created_at=project.created_at,
        preset=project.preset,
        section_plan=plans,
        section_candidates=sets,
        section_selections=selections,
        options=project.config or {},
    )


def _export_is_stale(path: Path, project: Project, rows: list[Section]) -> bool:
    """렌더된 파일이 최신 편집보다 오래됐는가 — 재렌더 여부의 유일한 판단.

    보수적으로 본다: 시각을 못 읽으면 오래된 것으로 쳐서 다시 만든다(낡은 파일을
    내주는 쪽이 느린 것보다 나쁘다).
    """
    try:
        rendered_at = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
    except OSError:
        return True
    stamps = [project.updated_at, *(r.updated_at for r in rows if r.updated_at is not None)]
    latest = max((t for t in stamps if t is not None), default=None)
    if latest is None:
        return True
    if latest.tzinfo is None:  # 방어: naive면 UTC로 간주(저장은 UTC 규약)
        latest = latest.replace(tzinfo=UTC)
    return latest > rendered_at


@router.get("/{project_id}/export")
async def download_export(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> FileResponse:
    """완성된 보고서 HWPX 다운로드 — 항상 최신 sections로 재렌더 후 서빙.

    조립 시점 파일만 서빙하면 미리보기·편집에서 고친 본문이 다운로드에 반영되지
    않는다(2026-08-04 지적). 렌더는 순수 코드(~1초)라 다운로드 시점 재렌더가
    가장 안전하다. 재렌더 실패 시 조립 시점 파일로 폴백, 그것도 없으면 404.
    """
    project = await _get_authorized_project(project_id, session, current_user)
    path = Path(settings.export_dir) / export_filename(project.id)
    rows = await _load_sections(session, project.id)
    # 이미 렌더된 파일이 마지막 편집보다 새것이면 다시 만들 이유가 없다. 35절 보고서
    # 재렌더는 수십 초라, 매번 돌리면 클릭 후 한참 아무 일도 안 일어나는 것처럼 보인다
    # (2026-08-10 지적). 편집·조립이 있으면 아래 재렌더 경로가 그대로 탄다.
    if rows and path.is_file() and not _export_is_stale(path, project, rows):
        return FileResponse(
            path,
            filename=f"{project.title}.hwpx",
            media_type="application/octet-stream",
        )
    if rows:
        try:
            from src.services.export.report import export_report

            owner = await session.get(User, project.owner_id)
            state = _state_for_export(project, rows, author=owner.name if owner else "")
            # 출처 최종장 — 채택 자료를 실어야 렌더된다(조립 경로와 동일 규칙).
            src_rows = (
                (
                    await session.execute(
                        select(ProjectSource)
                        .where(
                            ProjectSource.project_id == project.id,
                            ProjectSource.is_included.is_(True),
                        )
                        .order_by(ProjectSource.created_at)
                    )
                )
                .scalars()
                .all()
            )
            state = state.model_copy(
                update={
                    "sources": [
                        SourceRef(
                            id=r.id,
                            source_type=SourceType(r.source_type),
                            title=r.title or r.url or "(제목 없음)",
                            url=r.url,
                            reliability=r.reliability,
                        )
                        for r in src_rows
                    ]
                }
            )
            # 약어 설명은 조립 시 저장한 사전(projects.glossary)에서 — 재렌더는 순수 코드.
            path = export_report(state, glossary=project.glossary)
        except PermissionError:
            # 표준 경로가 잠겨 있다(사용자가 한컴에서 그 파일을 열어둔 경우 흔하다).
            # 폴백으로 옛 파일을 내주면 방금 고친 본문·표지가 반영 안 된 채 조용히
            # 내려간다(2026-08-10 실측: 새 표지가 안 나옴). 임시 경로에 렌더해 서빙한다.
            try:
                tmp_dir = Path(settings.export_dir) / "_locked"
                path = export_report(state, output_dir=tmp_dir, glossary=project.glossary)
                logger.warning(
                    "export.rerender_to_temp", project_id=str(project.id), path=str(path)
                )
            except Exception:
                logger.warning("export.rerender_failed", project_id=str(project.id), exc_info=True)
        except Exception:
            logger.warning("export.rerender_failed", project_id=str(project.id), exc_info=True)
    if not path.is_file():
        raise NotFoundError(
            message="보고서 파일이 아직 없습니다 (작성 미완료이거나 렌더되지 않음)",
            code="EXPORT_NOT_READY",
        )
    return FileResponse(
        path,
        filename=f"{project.title}.hwpx",
        media_type="application/octet-stream",
    )


@router.post("/{project_id}/decide", response_model=RunResponse)
async def decide_gate(
    project_id: UUID,
    data: DecideRequest,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> RunResponse:
    project = await _get_authorized_project(project_id, session, current_user)
    pending = await get_pending_gate(session, project.id)
    if pending is None:
        raise ValidationError(message="대기 중인 검토 게이트가 없습니다", code="NO_PENDING_GATE")
    # 브리프 게이트가 목차를 고쳐 보냈다면 생성 시점과 같은 잣대로 검증·정규화한다 —
    # 여기서 막지 않으면 잘못된 목차가 config에 커밋되고 수집 도중에야 터진다.
    # 정규화(안정 id·builds_on 토큰)를 거쳐야 재플래닝이 절 정체성을 보존한다.
    if pending["gate"] == ReviewGate.DESIGN_BRIEF.value and "outline" in data.decision:
        normalized = _validate_outline_config(
            # 소유자 스코프 — update_project_config와 같은 이유(관리자 대리 조작).
            {"outline": data.decision["outline"]},
            await _known_analyst_names(session, project.owner_id),
        )
        data.decision["outline"] = normalized["outline"]
    # 한도 사전 검사 — 재개 구간(색인·작성·추가 검색)도 LLM 비용이 크다.
    from src.clients.llm.quota_gate import check_user_quota

    await check_user_quota(project.owner_id)
    # 결정값으로 척추 재개 — 백그라운드. 게이트 다음 단계부터 이어서 진행된다.
    await resume_run(project.id, data.decision)
    # 재계산 라운드는 전진하지 않고 같은 게이트가 다시 열린다 — 응답 status도 그대로.
    replanning = (
        pending["gate"] == ReviewGate.DESIGN_BRIEF.value and data.decision.get("action") == "replan"
    )
    return RunResponse(
        project_id=str(project.id),
        status=ProjectStage.PLANNING if replanning else ProjectStage.RESEARCHING,
    )


# ═══════════════════════════════════════════════════════════════════════════
# 재개·버전 — report_versions(append-only 스냅샷)이 원천 (2026-08-21 설계).
# 시차 작성: 완료 보고서를 다시 열어 자료를 보강하고 빈 절·새 절을 이어 쓴다.
# ═══════════════════════════════════════════════════════════════════════════


async def _open_reopen_source_gate(session: AsyncSession, project: Project) -> UUID:
    """재개 시 자료 검토(SOURCE_POOL) 게이트를 pending으로 연다 — 같은 세션에서 커밋.

    payload는 정상 수집 뒤 게이트와 같은 모양(section_plan·sources·coverage)이라
    화면이 기존 계약을 그대로 탄다. message만 재개용으로 바꾸고 reopened=true를
    실어, 화면이 "검색이 덜 끝났다"가 아니라 "무엇을 할지 고르라"로 말하게 한다.

    결정(/decide)은 excluded_source_ids만 반영하므로(runner._apply_source_pool_exclusions)
    아무것도 제외하지 않고 승인하면 기존 채택은 그대로 남는다.
    """
    from src.core.section_plan import plan_from_config
    from src.workflows.pipeline import _source_pool_gate

    # 상태는 게이트가 실제로 읽는 두 가지(section_plan·sources)만 담아 직접 만든다.
    # runner._state_from_project를 쓰면 project.created_at 같은 서버 생성 칸을 건드려
    # 암묵적 지연 로드가 일어난다(MissingGreenlet — 2026-08-25 실측).
    # 채택 자료도 주입된 세션으로 읽는다 — stages._adopted_source_refs는 자체 세션을
    # 여는 백그라운드용이라 요청 안에서 부르면 커넥션이 어긋난다.
    rows = (
        (
            await session.execute(
                select(ProjectSource)
                .where(
                    ProjectSource.project_id == project.id,
                    ProjectSource.is_included.is_(True),
                )
                .order_by(ProjectSource.created_at)
            )
        )
        .scalars()
        .all()
    )
    sources = [
        SourceRef(
            id=r.id,
            source_type=SourceType(r.source_type),
            title=r.title or r.url or "(제목 없음)",
            url=r.url,
            reliability=r.reliability,
        )
        for r in rows
    ]
    state = ProjectState(
        user_id=project.owner_id,
        topic=project.topic,
        section_plan=plan_from_config(project.config),
        sources=sources,
    )
    review = _source_pool_gate(state)
    payload = dict(review.payload)
    payload["message"] = (
        "보고서를 다시 열었습니다 - 자료를 보강하거나 그대로 진행하세요. "
        "추가 검색은 선택이며, 파일 업로드만으로 이어서 써도 됩니다."
    )
    payload["reopened"] = True
    session.add(
        ReviewPoint(
            id=review.id,
            project_id=project.id,
            gate=review.gate.value,
            payload=payload,
            status="pending",
            created_at=review.created_at,
        )
    )
    await session.flush()
    return review.id


@router.post("/{project_id}/reopen", response_model=ProjectRead)
async def reopen_project(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> Project:
    """완료된 보고서를 다시 연다 — 완성본을 버전으로 얼리고 자료 검토 게이트를 다시 연다.

    되돌리는 지점이 RESEARCHING인 이유: 다음 실행이 색인 단계부터 밟아
    ① 새로 올린 자료의 잔여 색인(증분 — 이미 청크 있는 자료는 스킵)과
    ② 검색 리허설(새 절·빈 절의 근거 충분성 판정, 공백이면 자료 게이트 재개방)을
    거친 뒤 작성으로 간다. 작성은 본문 있는 절을 건너뛰므로(증분 재개) 완성된
    장은 다시 쓰지 않는다. 상태 전이만 하고 실행은 하지 않는다 — 사람이 자료를
    올리고 목차를 고친 뒤 직접 시작한다(재개 즉시 실행하면 보강할 틈이 없다).

    **게이트를 함께 여는 이유**(2026-08-25 사용자 보고): status만 RESEARCHING으로
    두면 그 값이 '수집 실행 중'의 표시 상태이기도 해서, 자료 화면이 status만 보고
    "AI가 자료를 검색하고 있습니다"를 스피너와 함께 띄운다 — 실제로는 아무것도
    안 도니 끝나지도 않는다. 게이트를 열면 화면이 검토 모드가 되어 사람이 할 일
    (업로드·제외·**선택적** 추가 검색·그대로 진행)이 그대로 나온다. 게이트 종류를
    새로 만들지 않고 SOURCE_POOL을 다시 여는 것은 리허설 재개방과 같은 판단이다
    (pipeline._rehearsal_gate).

    completed_at 해제는 상태 전이 리스너가 처리한다(db/models/project.py).
    """
    project = await _get_authorized_project(project_id, session, current_user)
    if project.status != ProjectStage.COMPLETED.value:
        raise ValidationError(
            message="완료된 보고서만 다시 열 수 있습니다",
            code="PROJECT_NOT_REOPENABLE",
        )
    from src.services.sections.versions import snapshot_report

    # 재개 직전 보존 — 완료 후 수동 편집분까지 잡는 마지막 기회. 조립 직후 그대로면
    # 내용 지문이 같아 새 버전은 생기지 않는다.
    await snapshot_report(session, project.id, reason="reopen", created_by=current_user.id)
    # 단계는 정하지 않고 **되짚는다** - 본문이 있으니 파생값은 REVIEWING이 된다.
    # 예전엔 RESEARCHING을 박아 넣어 화면이 "수집 실행 중"으로 읽었고, 그걸 게이트를
    # 함께 여는 것으로 덮었다(아래 주석). 이제 값 자체가 정직하다.
    project.completed_at = None
    # 파이프라인 재개 지점을 따로 적어 둔다 - status는 이제 산출물에서 되짚은 진척이라
    # (파생값 REVIEWING) 그대로 쓰면 '이어서 진행'이 조립로 직행해 **새로 올린 자료의
    # 색인·작성을 건너뛴다**. 다시 열기는 "자료부터 다시"라는 뜻이다(2026-08-27).
    project.config = {**(project.config or {}), "resume_from": ProjectStage.RESEARCHING.value}
    await session.flush()
    await sync_project_stage(session, project)
    review_id = await _open_reopen_source_gate(session, project)
    await session.refresh(project)
    logger.info(
        "project.reopened",
        project_id=str(project.id),
        user_id=str(current_user.id),
        review_point_id=str(review_id),
    )
    return project


@router.post("/{project_id}/finalize", response_model=ProjectRead)
async def finalize_project(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> Project:
    """납품 확정 선언 — 파이프라인 완주(completed)는 '사이클 완료'일 뿐이다.

    진화형 작성(2026-08-24)에서 보고서는 확정 전까지 "검토 중"으로 살아 있고,
    사람이 이 버튼을 눌러야 확정본이 된다. 확정 시점의 본문을 버전으로 얼려
    "확정된 그 내용"을 언제든 되찾을 수 있게 한다(마지막 버전과 같으면 재사용).
    재개(reopen)하면 상태 리스너가 선언을 함께 해제한다(models/project.py).
    """
    project = await _get_authorized_project(project_id, session, current_user)
    if project.status != ProjectStage.COMPLETED.value:
        raise ValidationError(
            message="완료된 보고서만 확정할 수 있습니다",
            code="PROJECT_NOT_FINALIZABLE",
        )
    if project.finalized_at is None:
        from src.services.sections.versions import snapshot_report

        await snapshot_report(session, project.id, reason="finalize", created_by=current_user.id)
        project.finalized_at = clock_now()
        await session.flush()
        logger.info("project.finalized", project_id=str(project.id), user_id=str(current_user.id))
    await session.refresh(project)
    return project


@router.delete("/{project_id}/finalize", response_model=ProjectRead)
async def unfinalize_project(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> Project:
    """확정 해제 — 실수로 누른 선언을 재개(자료 단계 복귀) 없이 되돌린다.

    본문·버전은 건드리지 않는다. 내용을 고치려는 게 아니라 표식만 내리는 경로라
    completed 상태를 유지한다(고치려면 reopen이 맞는 문이다).
    """
    project = await _get_authorized_project(project_id, session, current_user)
    if project.finalized_at is not None:
        project.finalized_at = None
        await session.flush()
        logger.info("project.unfinalized", project_id=str(project.id), user_id=str(current_user.id))
    await session.refresh(project)
    return project


@router.post("/{project_id}/versions", response_model=ManualVersionResponse)
async def save_manual_version(
    project_id: UUID,
    data: ManualVersionRequest,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> ManualVersionResponse:
    """수동 버전 저장 — "이 상태를 남겨두고 계속 고치겠다"는 체크포인트.

    자동 트리거(조립·재개·재작성·확정) 사이의 수동 편집 구간을 보존하는 유일한
    수단이다. 내용이 마지막 버전과 같으면 새 버전을 만들지 않고 그 번호를 돌려준다.
    """
    project = await _get_authorized_project(project_id, session, current_user)
    from src.services.sections.versions import latest_version_no, snapshot_report

    before = await latest_version_no(session, project.id)
    reason = f"manual:{data.note}" if data.note else "manual"
    version_no = await snapshot_report(
        session, project.id, reason=reason, created_by=current_user.id
    )
    if version_no is None:
        raise ValidationError(
            message="저장할 본문이 없습니다 - 작성된 절이 있어야 버전을 만들 수 있습니다",
            code="NOTHING_TO_SNAPSHOT",
        )
    return ManualVersionResponse(version_no=version_no, created=version_no > before)


def _version_read(
    row: Any,
    *,
    author: str | None = None,
    prev: Any = None,
    current_hash: str | None = None,
) -> ReportVersionRead:
    """버전 1행 → 목록 항목. prev(번호가 하나 작은 버전)가 있으면 변화량까지 센다."""
    sections = row.sections or []
    total = sum(len(s.get("content") or "") for s in sections)
    delta = None
    n_changed = None
    if prev is not None:
        prev_sections = prev.sections or []
        delta = total - sum(len(s.get("content") or "") for s in prev_sections)
        # 절 안정 id로 맞춘다 — 번호가 밀린 것을 '바뀐 절'로 세지 않는다(diff와 같은 규칙).
        before = {str(s.get("section_id")): s for s in prev_sections}
        n_changed = 0
        for cur in sections:
            was = before.pop(str(cur.get("section_id")), None)
            if was is None or (was.get("content") or "") != (cur.get("content") or ""):
                n_changed += 1
        n_changed += len(before)  # 그 사이 사라진 절
    return ReportVersionRead(
        version_no=row.version_no,
        reason=row.reason,
        created_at=row.created_at,
        n_sections=len(sections),
        total_chars=total,
        created_by_name=author,
        delta_chars=delta,
        n_changed_sections=n_changed,
        is_current=bool(current_hash) and row.content_hash == current_hash,
    )


@router.get("/{project_id}/versions", response_model=list[ReportVersionRead])
async def list_report_versions(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> list[ReportVersionRead]:
    """버전 히스토리 — 최신부터. 커밋 로그처럼 사유·시각·규모·누가·변화량만 싣는다.

    본문은 상세(/versions/{n})로. 변화량은 저장하지 않고 인접 버전을 견줘 계산한다 —
    스냅샷이 이미 전량이라 추가 비용이 없고, 저장하면 옛 행에는 없는 값이 된다.
    """
    project = await _get_authorized_project(project_id, session, current_user)
    from src.db.models.report_version import ReportVersion

    rows = (
        (
            await session.execute(
                select(ReportVersion)
                .where(ReportVersion.project_id == project.id)
                .order_by(ReportVersion.version_no.desc())
            )
        )
        .scalars()
        .all()
    )
    # 지금 본문의 지문을 한 번만 뜬다 - 어느 버전이 지금 원고와 같은지 표시용.
    from src.services.sections.versions import sections_fingerprint

    current_hash = await sections_fingerprint(session, project.id) if rows else None
    author_ids = {r.created_by for r in rows if r.created_by is not None}
    names: dict[UUID, str] = {}
    if author_ids:
        for u in (
            (await session.execute(select(User).where(User.id.in_(author_ids)))).scalars().all()
        ):
            names[u.id] = u.name
    # rows는 내림차순이라 뒤 항목이 곧 직전 버전이다.
    return [
        _version_read(
            r,
            author=names.get(r.created_by) if r.created_by else None,
            prev=rows[i + 1] if i + 1 < len(rows) else None,
            current_hash=current_hash,
        )
        for i, r in enumerate(rows)
    ]


async def _get_version(session: AsyncSession, project_id: UUID, version_no: int):
    from src.db.models.report_version import ReportVersion

    row = (
        await session.execute(
            select(ReportVersion).where(
                ReportVersion.project_id == project_id,
                ReportVersion.version_no == version_no,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFoundError(message="해당 버전이 없습니다", code="VERSION_NOT_FOUND")
    return row


@router.get("/{project_id}/versions/diff", response_model=VersionDiffResponse)
async def diff_report_versions(
    project_id: UUID,
    base: int,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
    target: int | None = None,
) -> VersionDiffResponse:
    """버전 간 절 단위 비교 — target 생략 시 현재 작업 사본과 비교.

    매칭은 절 안정 id(정체성 수술 2026-08-21) — 번호가 밀려도 '수정'과 '이동'을
    오판하지 않는다. 문단 안 단어 색칠은 프론트 몫: 서버는 판정과 양쪽 본문만.
    """
    project = await _get_authorized_project(project_id, session, current_user)
    from src.services.sections.versions import current_sections_snapshot, diff_sections

    base_row = await _get_version(session, project.id, base)
    if target is not None:
        target_sections = (await _get_version(session, project.id, target)).sections or []
    else:
        target_sections = await current_sections_snapshot(session, project.id)
    entries = diff_sections(base_row.sections or [], target_sections)
    counts = {"added": 0, "removed": 0, "modified": 0, "unchanged": 0}
    for e in entries:
        counts[e["status"]] = counts.get(e["status"], 0) + 1
    return VersionDiffResponse(
        base_version=base,
        target_version=target,
        n_added=counts["added"],
        n_removed=counts["removed"],
        n_modified=counts["modified"],
        n_unchanged=counts["unchanged"],
        entries=[VersionDiffEntry.model_validate(e) for e in entries],
    )


@router.get("/{project_id}/versions/{version_no}", response_model=ReportVersionDetail)
async def get_report_version(
    project_id: UUID,
    version_no: int,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> ReportVersionDetail:
    """버전 상세 — 스냅샷 절 전량(읽기 전용 열람용)."""
    project = await _get_authorized_project(project_id, session, current_user)
    row = await _get_version(session, project.id, version_no)
    head = _version_read(row)
    return ReportVersionDetail(
        **head.model_dump(),
        sections=[VersionSection.model_validate(s) for s in row.sections or []],
    )


@router.get("/{project_id}/sections/{section_id}/history", response_model=SectionHistoryResponse)
async def get_section_history(
    project_id: UUID,
    section_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> SectionHistoryResponse:
    """이 절 하나의 이력 — 버전 기록을 절 쪽에서 들어가는 문.

    실제 동선이 "이 절, 예전 게 나았는데"인데 그전에는 버전 기록 → 비교 → 그 절
    찾기로 거꾸로 가야 했다(2026-08-27). 여기서는 바로 이 절이 달라진 시점만 본다.

    같은 내용이 이어지는 구간은 한 칸으로 접는다 — 버전은 어느 절을 고쳐도 하나씩
    생겨서, 접지 않으면 20절 보고서에서 한 절의 이력이 '안 바뀐 기록'으로 가득 찬다.
    """
    from src.db.models.report_version import ReportVersion
    from src.services.sections.versions import section_timeline

    project = await _get_authorized_project(project_id, session, current_user)
    row = await _get_section(session, project.id, section_id)
    versions = (
        await session.execute(
            select(
                ReportVersion.version_no,
                ReportVersion.reason,
                ReportVersion.created_at,
                ReportVersion.sections,
            )
            .where(ReportVersion.project_id == project.id)
            .order_by(ReportVersion.version_no)
        )
    ).all()
    entries = section_timeline([(v[0], v[1], v[2], v[3]) for v in versions], section_id)
    current = row.content or ""
    for e in entries:
        e["is_current"] = e["content"] == current
    # 최신부터 읽는다(목록·비교와 같은 방향).
    entries.reverse()
    return SectionHistoryResponse(
        section_id=str(section_id),
        entries=[SectionHistoryEntry.model_validate(e) for e in entries],
    )


@router.post("/{project_id}/versions/{version_no}/restore/{section_id}")
async def restore_section_from_version(
    project_id: UUID,
    version_no: int,
    section_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> dict[str, Any]:
    """한 절을 그 버전의 내용으로 되돌린다.

    **전체 롤백이 아닌 이유**: 보고서는 여러 번에 걸쳐 고쳐진다. 3.2가 마음에 안 들어
    되돌리려는데 전체를 롤백하면 그 사이 손본 다른 절의 개선까지 함께 사라진다.

    되돌리기도 덮어쓰기라 직후를 버전으로 얼린다 - 되돌린 것을 다시 되돌릴 수 있어야
    사람이 마음 놓고 누른다.
    """
    from src.services.sections.versions import restore_section, snapshot_report

    project = await _get_authorized_project(project_id, session, current_user)
    snap = await restore_section(session, project.id, version_no, section_id)
    if snap is None:
        raise NotFoundError(message="그 버전에 이 절이 없습니다", code="VERSION_SECTION_NOT_FOUND")
    project.updated_at = clock_now()
    await session.flush()
    label = f"{snap.get('chapter_number')}.{snap.get('section_number')}"
    await snapshot_report(
        session, project.id, reason=f"restore:{label}", created_by=current_user.id
    )
    logger.info(
        "section.restore_api",
        project_id=str(project.id),
        section=label,
        from_version=version_no,
    )
    return {"restored": True, "section": label, "from_version": version_no}


@router.get("/{project_id}/versions/{version_no}/download")
async def download_report_version(
    project_id: UUID,
    version_no: int,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> FileResponse:
    """버전 스냅샷을 HWPX로 렌더해 다운로드 — 파일은 보관하지 않고 내용에서 재생한다.

    버전 내용은 불변이라 렌더 결과를 버전별 폴더에 캐시한다(파일이 있으면 그대로
    서빙 — 렌더러 버전이 바뀌면 파일명이 갈려 자연히 재렌더). 출처 최종장은 현재
    채택 자료 목록으로 싣는다 — 재개 후 자료가 늘었으면 스냅샷 시점보다 넉넉한
    목록이 붙는 근사이고, 본문 인용 번호는 스냅샷 시점 값 그대로다.
    """
    project = await _get_authorized_project(project_id, session, current_user)
    row = await _get_version(session, project.id, version_no)
    out_dir = Path(settings.export_dir) / "_versions" / f"{project.id}.v{version_no}"
    path = out_dir / export_filename(project.id)
    filename = f"{project.title}.v{version_no}.hwpx"
    if path.is_file():
        return FileResponse(path, filename=filename, media_type="application/octet-stream")
    pseudo_rows = [
        Section(
            id=UUID(str(s["section_id"])),
            project_id=project.id,
            chapter_number=int(s["chapter_number"]),
            section_number=int(s["section_number"]),
            chapter_title=str(s.get("chapter_title") or ""),
            title=str(s.get("title") or ""),
            level=2,
            content=str(s.get("content") or ""),
            source_ids=[],
            meta={},
            qa_status="passed",
            status="completed",
        )
        for s in row.sections or []
    ]
    from src.services.export.report import export_report

    owner = await session.get(User, project.owner_id)
    state = _state_for_export(project, pseudo_rows, author=owner.name if owner else "")
    src_rows = (
        (
            await session.execute(
                select(ProjectSource)
                .where(
                    ProjectSource.project_id == project.id,
                    ProjectSource.is_included.is_(True),
                )
                .order_by(ProjectSource.created_at)
            )
        )
        .scalars()
        .all()
    )
    state = state.model_copy(
        update={
            "sources": [
                SourceRef(
                    id=r.id,
                    source_type=SourceType(r.source_type),
                    title=r.title or r.url or "(제목 없음)",
                    url=r.url,
                    reliability=r.reliability,
                )
                for r in src_rows
            ]
        }
    )
    # 업로드 자료는 URL이 없어 그림 자리표시자에 쪽 번호를 붙인다 — 손에 있는 파일에서
    # 몇 쪽을 펴면 되는지가 링크만큼 쓸모 있다(2026-08-25 지시).
    chunk_meta = {
        cid: (source_id, (meta or {}).get("page") if isinstance(meta, dict) else None)
        for cid, source_id, meta in (
            await session.execute(
                select(Chunk.id, Chunk.source_id, Chunk.metadata_).where(
                    Chunk.project_id == project.id
                )
            )
        ).all()
        if source_id is not None
    }
    path = await asyncio.to_thread(
        export_report,
        state,
        output_dir=out_dir,
        glossary=project.glossary,
        chunk_meta=chunk_meta,
    )
    return FileResponse(path, filename=filename, media_type="application/octet-stream")


# ═══════════════════════════════════════════════════════════════════════════
# 섹션 조회·편집 — sections 테이블(assemble 시 영구 저장)이 원천.
# 프론트 미리보기/편집 화면 계약(web/src/api/sections.ts·types.ts)과 1:1.
# ═══════════════════════════════════════════════════════════════════════════


def _reduce_chapter_status(statuses: list[str]) -> str:
    """섹션 상태들 → 챕터 상태. 전부 완료면 completed, 하나라도 진행/완료면 writing,
    전부 실패면 failed, 그 외 pending."""
    if not statuses:
        return "pending"
    if all(s == "completed" for s in statuses):
        return "completed"
    if any(s in ("completed", "writing") for s in statuses):
        return "writing"
    if all(s == "failed" for s in statuses):
        return "failed"
    return "pending"


async def _load_sections(session: AsyncSession, project_id: UUID) -> list[Section]:
    stmt = (
        select(Section)
        .where(Section.project_id == project_id)
        .order_by(Section.chapter_number, Section.section_number)
    )
    return list((await session.execute(stmt)).scalars())


@router.get("/{project_id}/sections", response_model=SectionTreeResponse)
async def get_sections(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> SectionTreeResponse:
    """섹션 트리(장 → 절). 장 노드는 절들을 묶어 합성하고 상태는 하위에서 유도한다."""
    project = await _get_authorized_project(project_id, session, current_user)
    rows = await _load_sections(session, project.id)

    chapters: dict[int, ChapterNode] = {}
    chapter_statuses: dict[int, list[str]] = {}
    for row in rows:
        ch_id = f"ch-{row.chapter_number}"
        if row.chapter_number not in chapters:
            chapters[row.chapter_number] = ChapterNode(
                id=ch_id, title=row.chapter_title, level=1, status="pending", children=[]
            )
            chapter_statuses[row.chapter_number] = []
        chapters[row.chapter_number].children.append(
            SectionNode(
                id=str(row.id),
                title=row.title,
                level=row.level,
                status=row.status,
                parent_id=ch_id,
                evidence_scarce=_is_evidence_scarce(row.meta),
            )
        )
        chapter_statuses[row.chapter_number].append(row.status)

    tree = [chapters[n] for n in sorted(chapters)]
    for n, node in zip(sorted(chapters), tree, strict=True):
        node.status = _reduce_chapter_status(chapter_statuses[n])
    return SectionTreeResponse(tree=tree)


@router.get("/{project_id}/source-usage", response_model=SourceUsageResponse)
async def get_source_usage(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> SourceUsageResponse:
    """완성 보고서의 자료 사용 통계(전체/장/절) — 읽기 전용이라 뷰어도 본다.

    번호 해석이 조립 후 규약(전역 번호 = 채택 자료의 수집 순)이라, 조립 전에는
    통계가 성립하지 않아 제공하지 않는다(프론트도 완성 상태에서만 노출).
    """
    project = await _get_authorized_project(project_id, session, current_user)
    if not _is_renumbered(project):
        raise ValidationError(
            message="자료 사용 통계는 보고서가 완성된 뒤에 제공됩니다",
            code="REPORT_NOT_ASSEMBLED",
        )
    rows = await _load_sections(session, project.id)
    sources_ordered = (
        (
            await session.execute(
                select(ProjectSource)
                .where(
                    ProjectSource.project_id == project.id,
                    ProjectSource.is_included.is_(True),
                )
                .order_by(ProjectSource.created_at)
            )
        )
        .scalars()
        .all()
    )
    return build_source_usage(rows, list(sources_ordered))


# 서술 구성 캐시 — 판정이 절당 1~2초라(정렬+대목 벡터+무근거 사다리) 매 조회 계산은
# 첫 로드를 수십 초로 만든다. 본문 지문(절 수·최종 수정시각)이 같으면 재사용한다.
# 단일 워커 전제(인메모리) — events.py와 같은 제약.
_EVIDENCE_COMP_CACHE: dict[UUID, tuple[str, EvidenceCompositionResponse]] = {}


def _claim_tone(claim: "ClaimAlignmentRead") -> str:
    """근거 패널의 접기(claimTone, ClaimHoverCard.tsx)와 같은 기준 — 숫자가 화면과
    어긋나면 통계가 신뢰를 잃는다: 표기 없음 → 검사 걸림 → 대목 확인 → 나머지 순."""
    if claim.status == "uncited":
        return "uncited"
    if claim.ungrounded:
        return "defect"
    if claim.status == "aligned" and claim.span_text:
        return "confirmed"
    return "unconfirmed"


@router.get("/{project_id}/stats/evidence-composition", response_model=EvidenceCompositionResponse)
async def get_evidence_composition(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> EvidenceCompositionResponse:
    """서술 구성 통계 — 본문 문장이 어디까지 근거로 받쳐지는지 전체/장 단위 집계.

    자료 사용 통계와 같은 이유로 완성 보고서에서만 제공한다(번호 규약·본문 확정).
    완성 시 선계산분(config 영속)이 있으면 그대로 읽고, 지문이 어긋난 경우
    (사후 편집)에만 재계산한다.
    """
    project = await _get_authorized_project(project_id, session, current_user)
    if not _is_renumbered(project):
        raise ValidationError(
            message="서술 구성 통계는 보고서가 완성된 뒤에 제공됩니다",
            code="REPORT_NOT_ASSEMBLED",
        )
    return await _compute_evidence_composition(session, project)


# config 영속 키 — 프로세스 재시작에도 남고, 완성 시 선계산(runner)이 미리 채워
# 첫 조회가 즉시 뜬다(2026-08-28 지시: "미리 연산시켜서 띄울 수 없나"). 사후 편집로
# 지문이 어긋나면 그때만 재계산한다.
_EVIDENCE_COMP_KEY = "_evidence_composition"


async def _compute_evidence_composition(
    session: AsyncSession, project: Project
) -> EvidenceCompositionResponse:
    """서술 구성 집계 본체 — 지문 검사(메모리→config 영속)와 계산을 한 자리에서.

    절 근거 패널과 **같은 판정 파이프라인**(_section_evidence_payload)을 절마다 돌려
    합산한다 — 별도 약식 판정을 쓰면 패널 숫자와 어긋나 어느 쪽도 못 믿게 된다.
    """
    rows = [r for r in await _load_sections(session, project.id) if (r.content or "").strip()]
    # v2: crosslingual 필드 추가(2026-08-28) - 버전을 지문에 넣어 옛 저장분(필드 0)을
    # 그대로 믿지 않고 한 번 재계산하게 한다.
    fingerprint = f"v2:{len(rows)}:{max((r.updated_at.isoformat() for r in rows), default='')}"
    cached = _EVIDENCE_COMP_CACHE.get(project.id)
    if cached is not None and cached[0] == fingerprint:
        return cached[1]
    stored = (project.config or {}).get(_EVIDENCE_COMP_KEY)
    if isinstance(stored, dict) and stored.get("fingerprint") == fingerprint:
        try:
            result = EvidenceCompositionResponse.model_validate(stored.get("payload"))
            _EVIDENCE_COMP_CACHE[project.id] = (fingerprint, result)
            return result
        except Exception:
            logger.warning("evidence_composition.stored_invalid", project_id=str(project.id))

    total = EvidenceTally()
    by_chapter: dict[int, ChapterEvidenceComposition] = {}
    for row in rows:
        ev = await _section_evidence_payload(session, project, row)
        ch = by_chapter.setdefault(
            row.chapter_number,
            ChapterEvidenceComposition(chapter_number=row.chapter_number, title=row.chapter_title),
        )
        for bucket in (total, ch):
            bucket.claims += len(ev.claims)
            bucket.uncovered += len(ev.uncovered)
        for claim in ev.claims:
            tone = _claim_tone(claim)
            for bucket in (total, ch):
                setattr(bucket, tone, getattr(bucket, tone) + 1)
                # 외국어 근거는 확인 필요의 부분집합 - 번역 리스크 조감용 부가 지표.
                if claim.status == "crosslingual":
                    bucket.crosslingual += 1

    result = EvidenceCompositionResponse(
        total=total, chapters=[by_chapter[n] for n in sorted(by_chapter)]
    )
    _EVIDENCE_COMP_CACHE[project.id] = (fingerprint, result)
    # 영속 — 다음 프로세스(재배포·재시작)도 계산 없이 읽는다.
    project.config = {
        **(project.config or {}),
        _EVIDENCE_COMP_KEY: {"fingerprint": fingerprint, "payload": result.model_dump()},
    }
    await session.commit()
    return result


async def precompute_evidence_composition(project_id: UUID) -> None:
    """완성 직후 선계산 훅 — 러너가 fire-and-forget으로 부른다(실패해도 런과 무관).

    조회 시점 계산은 절당 1~2초 × 절 수라 첫 클릭이 수십 초 걸렸다. 완성 시점에
    한 번 계산해 config에 심으면 화면은 저장분을 읽기만 한다.
    """
    from src.db.session import async_session_maker

    try:
        async with async_session_maker() as session:
            project = await session.get(Project, project_id)
            if project is None or not _is_renumbered(project):
                return
            await _compute_evidence_composition(session, project)
        logger.info("evidence_composition.precomputed", project_id=str(project_id))
    except Exception:
        logger.warning(
            "evidence_composition.precompute_failed", project_id=str(project_id), exc_info=True
        )


async def _get_section(session: AsyncSession, project_id: UUID, section_id: UUID) -> Section:
    row = await session.get(Section, section_id)
    if row is None or row.project_id != project_id:
        raise NotFoundError(message="섹션을 찾을 수 없습니다", code="SECTION_NOT_FOUND")
    return row


# 검토 중(writing·reviewing) 편집도 허용한다 — 통합 검토 화면(2026-08-07)의 정식
# 경로. 편집 결과는 resume 시 overlay_working_copy가 payload 후보보다 우선 반영한다.


# config 안에서 폼이 건드리지 않는 내부 키 - 옵션 전체 교체 때 살려 둔다.
# models = 런 시작 시점 역할별 모델 스냅샷(러너 기록) - 표시 라벨의 진실.
_INTERNAL_CONFIG_KEYS = (
    "cancelled_from",
    "verify_resolved",
    # 서술 구성 통계의 완성 시 선계산분 — 폼이 지우면 첫 조회가 다시 수십 초가 된다.
    "_evidence_composition",
    # _verify_stamp = PM 검증이 판정한 본문의 지문·시각(pm_verify.persist_findings).
    # 폼이 config를 통째로 되돌려 보낼 때 지워지면 "낡은 경고" 표시가 조용히 꺼진다.
    "_verify_stamp",
    "models",
    # analysts = 런 시작 시점 DB 출신 에이전트 스냅샷(러너 기록) - 그 런이 실제로 쓴 페르소나.
    "analysts",
    SECTION_PLAN_KEY,
    "_design_plan",
    "_rehearsal_reopens",
)


def merge_config_update(current: dict[str, Any] | None, incoming: dict[str, Any]) -> dict[str, Any]:
    """옵션 전체 교체 + 내부 키 보존. 내부 키는 서버가 진실이라 클라이언트가
    같은 키를 되돌려 보내도(폼 round-trip) 서버 값이 이긴다.

    목차가 바뀌면 _section_plan을 **절 id 기준으로 병합 재생성**한다(2026-08-21) —
    같은 id의 절은 정체성(id·브리프 검색 질의)을 지키고 번호·방향·핵심 포인트는
    새 목차에서 다시 파생한다. 통째로 버리던 종전 방식은 collect가 옛 목차로
    실행하는 어긋남은 막았지만, 절 하나 고칠 때마다 전 절의 id가 리셋돼 리허설
    캐시·실행 계획·본문 행 연결이 전부 끊겼다. plan이 아직 없으면(브리프 전) 그대로
    없음 — 이후 단계가 outline의 안정 id로 만든다.

    _design_plan(소재 분담)은 통째로 버린다 - 절 번호를 문자열로 박아 두는 값이라
    번호가 밀리면 엉뚱한 절을 가리킨다. 버린 뒤 곧바로 다시 뽑는다(refresh_design_plan).
    리허설 재개방 예산도 새로 시작한다(절 구성이 달라지면 수집 공백 판단도 달라진다).
    """
    keep = {k: v for k, v in (current or {}).items() if k in _INTERNAL_CONFIG_KEYS}
    if incoming.get("outline") != (current or {}).get("outline"):
        old_plan = load_section_plan(keep.get(SECTION_PLAN_KEY))
        keep.pop(SECTION_PLAN_KEY, None)
        if old_plan:
            from src.services.generation.planner import merge_section_plan

            try:
                merged = merge_section_plan(old_plan, incoming.get("outline") or {})
                keep[SECTION_PLAN_KEY] = dump_section_plan(merged)
            except ValueError:
                # 빈 목차 등 — 검증이 먼저 막지만, 병합 실패가 저장을 죽이면 안 된다.
                merged = []
        # 소재 분담(_design_plan)은 **통째로 버린다**. 살아남은 절만 남기던 종전 방식은
        # 가장 나쁜 중간이었다: 분담 문구가 절 번호를 문자열로 박아 두는데
        # ("…는 1.2절 소관, 참조 한 문장으로 대체하라") 절을 끼워 넣으면 번호가 밀려
        # **엉뚱한 절을 가리키는 지시**가 남는다(2026-08-27 실측). 새로 생긴 절은 담당이
        # 없어 남의 소재를 또 쓴다. 없는 편이 틀린 것보다 낫고, 곧바로 다시 뽑는다.
        keep.pop("_design_plan", None)
        # 목차가 바뀌면 절 구성이 달라진다 — 리허설 재개방 예산도 새로 시작.
        keep.pop("_rehearsal_reopens", None)
    return {**incoming, **keep}


# 근거 추적 응답 상한 — 안 쓰인 근거는 풀 전체(수십 개)라 목록·본문 길이를 자른다.
_MAX_UNUSED_EVIDENCE = 40
_UNUSED_PREVIEW_CHARS = 400
_MAX_UNCITED_SAMPLES = 20


def _citation_numbers(content: str) -> list[int]:
    """본문의 출처 번호를 등장 순서대로 중복 없이 추출((출처 n)·[n] 모두).

    작성 시점 cited_chunk_ids(→sections.source_ids)가 바로 이 순서로 저장되므로
    (candidates._extract_cited_ids), 위치 대응이 곧 번호↔출처 매핑이다.
    """
    return numbers_in_order(content)


def _citations_from_numbers(
    numbers: list[int],
    sources_ordered: list[ProjectSource],
) -> list[SectionCitation]:
    """전역 번호 → 채택 자료 목록(수집 순서) 직해석 — 조립 후에만 성립.

    조립 시 renumber가 본문 번호를 이 순서로 재매핑하므로(출처 최종장과 동일),
    번호 n = sources_ordered[n-1]이다.
    """
    citations: list[SectionCitation] = []
    for n in sorted(numbers):
        if 1 <= n <= len(sources_ordered):
            r = sources_ordered[n - 1]
            citations.append(
                SectionCitation(
                    number=n,
                    title=r.title or r.url or "(제목 없음)",
                    url=r.url,
                    source_id=str(r.id),
                    reliability=r.reliability,
                )
            )
        else:
            citations.append(SectionCitation(number=n, title="(출처 불명 - 번호 범위 밖)"))
    return citations


async def _draft_citations(
    session: AsyncSession, row: Section, numbers: list[int]
) -> list[SectionCitation]:
    """조립 전(작성·검토 중) 라벨 — 로컬 번호를 인용 청크의 실제 자료로 푼다.

    조립 전의 [n]은 절-로컬 검색 풀 번호라 수집 순서 직해석이 틀린다 — 그렇게 풀면
    엉뚱한(이름만 비슷한) 자료가 라벨로 붙는다(2026-08-12 사용자 보고: 0청크 실패
    업로드가 색인된 웹 출처 라벨을 밀어냄). 작성 규약(candidates._extract_cited_ids:
    본문 고유 번호의 첫 등장 순서 = source_ids 저장 순서)으로 청크→자료를 직접 푼다.
    번호 자체는 조립 때 전역 번호로 바뀐다.
    """
    cited = list(row.source_ids or [])
    order = {n: i for i, n in enumerate(numbers)}  # 첫 등장 순서 = cited 인덱스
    src_by_chunk: dict[UUID, ProjectSource] = {}
    wanted = [cid for cid in cited[: len(numbers)] if cid]
    if wanted:
        pairs = (
            await session.execute(
                select(Chunk.id, ProjectSource)
                .join(ProjectSource, ProjectSource.id == Chunk.source_id)
                .where(Chunk.id.in_(wanted))
            )
        ).all()
        src_by_chunk = {cid: src for cid, src in pairs}
    citations: list[SectionCitation] = []
    for n in sorted(numbers):
        i = order[n]
        src = src_by_chunk.get(cited[i]) if i < len(cited) else None
        if src is None:
            # 요약(RAPTOR) 청크는 원 자료가 없고, 조립 때 마커가 제거된다.
            citations.append(SectionCitation(number=n, title="(조립 후 번호가 확정됩니다)"))
        else:
            citations.append(
                SectionCitation(
                    number=n,
                    title=src.title or src.url or "(제목 없음)",
                    url=src.url,
                    source_id=str(src.id),
                    reliability=src.reliability,
                )
            )
    return citations


def _is_renumbered(project: Project) -> bool:
    """본문 인용 번호가 출처장 기준으로 확정됐는가 — 조립(assemble)을 지났는가.

    renumber는 assemble 단계에서 돈다(workflows/stages.py). 그 전에는 절-로컬
    번호라 채택 자료 수를 넘을 수 있다.
    """
    return project.status in (ProjectStage.COMPLETED.value, ProjectStage.ARCHIVED.value)


async def _section_citations(
    session: AsyncSession, row: Section, *, renumbered: bool = True
) -> list[SectionCitation]:
    """본문의 인용 번호 [n]을 출처(제목·URL·신뢰도) 목록으로 푼다.

    조립 후: 번호 체계 = 채택 자료의 수집 순서(renumber·출처 최종장과 동일 단일 진실).
    조립 전: 번호가 절-로컬이라 그 직해석이 성립하지 않는다 — 청크 규약으로 푼다.
    """
    numbers = _citation_numbers(row.content or "")
    if not numbers:
        return []
    if not renumbered:
        return await _draft_citations(session, row, numbers)
    sources_ordered = (
        (
            await session.execute(
                select(ProjectSource)
                .where(
                    ProjectSource.project_id == row.project_id,
                    ProjectSource.is_included.is_(True),
                )
                .order_by(ProjectSource.created_at)
            )
        )
        .scalars()
        .all()
    )
    return _citations_from_numbers(numbers, list(sources_ordered))


def _is_evidence_scarce(meta: dict | None) -> bool:
    """'자료 부족' 배지 판정 — 분량이 깎였고(volume_scaled) 근거가 캡 미만일 때만.

    근거수가 검색 캡(retrieval_top_k)에 닿은 절은 자료가 부족한 게 아니라 상한에
    막힌 것이다 — 절당 근거 상한(24)×750자=18,000자보다 분량 목표가 크면 만점
    검색에도 기계적으로 깎여, 1~4장 전부에 배지가 떴다(2026-08-27 철강 런 실측:
    근거 24/24 절이 '자료 부족'으로 표시). 캡 도달은 배지 없이 지나간다.
    """
    m = meta or {}
    if not m.get("volume_scaled"):
        return False
    count = m.get("evidence_count")
    if isinstance(count, int) and count >= settings.retrieval_top_k:
        return False
    return True


def _evidence_info(row: Section) -> EvidenceInfo:
    """작성 시 기록한 절 지표(sections.meta) → 화면용 플래그. 옛 절은 기록이 없어 빈 값."""
    meta = row.meta or {}
    count = meta.get("evidence_count")
    return EvidenceInfo(
        count=count if isinstance(count, int) else None,
        scarce=_is_evidence_scarce(meta),
        plan_failed=bool(meta.get("plan_failed")),
        outputs_missing=_str_list(meta.get("outputs_missing"), limit=12),
    )


def _str_list(value: object, limit: int = 40) -> list[str]:
    """meta 목록 값을 화면용 문자열 목록으로 - 옛 절의 int 카운트(cross_dedup_removed)는 빈 목록."""
    if not isinstance(value, list):
        return []
    return [str(v) for v in value if isinstance(v, str) and v.strip()][:limit]


def _processing_info(row: Section) -> ProcessingInfo:
    """작성 뒤 결정층 처리 내역(sections.meta) → 화면용 - 지운 것은 실물까지 싣는다.

    citation_repair는 교정층 감사 요약(removed/fixed/held)이라 본문이 실제로 바뀐
    removed·fixed만 센다(held는 손대지 않은 것).
    """
    meta = row.meta or {}
    stacked = meta.get("cumulative_stacked")
    repair = meta.get("citation_repair")
    repairs = 0
    if isinstance(repair, dict):
        repairs = sum(
            len(v) for k, v in repair.items() if k in ("removed", "fixed") and isinstance(v, list)
        )
    conj = meta.get("conjunctions_tidied")
    parts = meta.get("part_artifacts_scrubbed")
    return ProcessingInfo(
        cumulative=isinstance(stacked, int),
        stacked=stacked if isinstance(stacked, int) else None,
        folded=_str_list(meta.get("cumulative_folded")),
        memo_scrubbed=_str_list(meta.get("memo_scrubbed")),
        cross_dedup_removed=_str_list(meta.get("cross_dedup_removed")),
        antecedent_restored=_str_list(meta.get("antecedent_restored")),
        table_dedup_removed=_str_list(meta.get("table_dedup_removed")),
        conjunctions_tidied=conj if isinstance(conj, int) else 0,
        part_artifacts_scrubbed=parts if isinstance(parts, int) else 0,
        citation_repairs=repairs,
    )


# 마크다운 표의 구분행("|---|---|") — 표 하나당 정확히 한 줄이라 표 수를 센다.
_TABLE_SEPARATOR_RE = re.compile(r"^\s*\|[\s:\-|]+\|\s*$", re.MULTILINE)


def _section_figures(row: Section, citations: list[SectionCitation]) -> list[FigurePlaceholder]:
    """이 절에 들어갈 그림 자리표시자 — 조립과 같은 규칙으로 미리 세어 보여준다.

    자리표시자는 조립 단계 산물이라 본문에는 없다. 그래서 검토자는 한글 파일을 열기
    전까지 어디에 그림이 들어갈지 몰랐다(2026-08-24 지적). 위치까지 재현하지는
    않는다 — 화면은 "이 절에 그림 N개, 이런 소재로, 원본은 여기"까지만 알린다.
    """
    from src.core.types import SectionPlan
    from src.services.export.report import _figure_placeholder, _figures_needed

    content = row.content or ""
    # 표 개수 = 마크다운 구분행(|---|) 수. 조립의 visual_count와 같은 눈금이다.
    tables = len(_TABLE_SEPARATOR_RE.findall(content))
    # 링크가 있는 자료를 먼저 — 눌러서 바로 열 수 있는 쪽이 쓸모 있다.
    ordered = sorted(citations, key=lambda c: (c.url is None, c.number or 0))
    hints = [f"{c.title} ({c.url})" if c.url else c.title for c in ordered if c.title][:2]
    plan = SectionPlan(
        chapter_number=row.chapter_number, section_number=row.section_number, title=row.title
    )
    return [
        FigurePlaceholder(
            caption=fig.caption, description=fig.description, source_hints=list(fig.source_hints)
        )
        for fig in (
            _figure_placeholder(plan, i, hints) for i in range(_figures_needed(content, tables))
        )
    ]


def _ensure_unlocked(row: Section) -> None:
    """잠긴 절에 AI를 못 대게 한다(0048).

    잠금은 "덮어쓰지 마라"는 뜻이지 "읽지 마라"가 아니다 - 사람의 직접 편집은 그대로
    통과시킨다. 잠근 사람이 그 사람이라, 고치려고 잠금을 풀었다 다시 거는 왕복은
    번거롭기만 하고 지켜 주는 게 없다.
    """
    if row.locked:
        raise ValidationError(
            message=(
                f"{row.chapter_number}.{row.section_number} 절은 잠겨 있습니다 - 먼저 잠금을 푸세요"
            ),
            code="SECTION_LOCKED",
        )


def _section_content(
    row: Section,
    citations: list[SectionCitation] | None = None,
) -> SectionContentResponse:
    cites = citations or []
    return SectionContentResponse(
        id=str(row.id),
        title=row.title,
        content=row.content,
        source_ids=[str(s) for s in row.source_ids],
        qa_status=row.qa_status,
        level=row.level,
        citations=cites,
        evidence=_evidence_info(row),
        processing=_processing_info(row),
        figures=_section_figures(row, cites),
        locked=row.locked,
        evidence_lost=[
            LostEvidenceBlock(text=str(p.get("text") or ""), n_markers=int(p.get("n_markers") or 0))
            for p in ((row.meta or {}).get("evidence_lost") or [])
            if isinstance(p, dict) and str(p.get("text") or "").strip()
        ],
    )


@router.get("/{project_id}/sections/{section_id}", response_model=SectionContentResponse)
async def get_section_content(
    project_id: UUID,
    section_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> SectionContentResponse:
    project = await _get_authorized_project(project_id, session, current_user)
    row = await _get_section(session, project.id, section_id)
    return _section_content(
        row,
        await _section_citations(session, row, renumbered=_is_renumbered(project)),
    )


def _is_uuid(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


@router.get("/{project_id}/sections/{section_id}/evidence", response_model=SectionEvidenceResponse)
async def get_section_evidence(
    project_id: UUID,
    section_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> SectionEvidenceResponse:
    """이 절의 문장이 어느 근거 원문에서 나왔는지 되짚는다.

    출처 표기(자료 단위)만으로는 검증이 안 된다 - 자료를 열어 사람이 다시 찾아야 한다.
    여기서는 작성 때 프롬프트에 실린 청크 원문을 그대로 돌려주고, 인용되지 않은 채
    실려 있던 근거도 함께 내려 "안 보고 쓴 주장"과 "보고도 안 쓴 근거"를 가른다.
    """
    project = await _get_authorized_project(project_id, session, current_user)
    row = await _get_section(session, project.id, section_id)
    return await _section_evidence_payload(session, project, row)


async def _section_evidence_payload(
    session: AsyncSession, project: Project, row: Section
) -> SectionEvidenceResponse:
    """근거 판정 본체 — 인증 없는 내부 진입점(통계 합산·완성 시 선계산이 공유)."""
    mapping, traceable = marker_chunk_ids(
        row.content or "", list(row.source_ids or []), row.meta, renumbered=_is_renumbered(project)
    )
    cited_order: list[UUID] = []
    number_of: dict[UUID, int] = {}
    for number in sorted(mapping):
        for cid in mapping[number]:
            if cid not in number_of:
                number_of[cid] = number
                cited_order.append(cid)
    if not traceable:
        # 번호 대응은 포기해도 "이 절이 인용한 근거가 무엇인가"는 정확히 남아 있다.
        # 번호 없이 목록만 보여준다 - 사람이 대조할 원문은 그대로 쓸모가 있다.
        cited_order = [UUID(str(s)) for s in (row.source_ids or []) if _is_uuid(str(s))]
    cited_set = set(cited_order)

    pool_raw = (row.meta or {}).get("pool_chunk_ids")
    pool = [UUID(s) for s in pool_raw if _is_uuid(str(s))] if isinstance(pool_raw, list) else []
    unused = [cid for cid in pool if cid not in cited_set][:_MAX_UNUSED_EVIDENCE]

    wanted = cited_order + unused
    if not wanted:
        units = uncited_units(row.content or "")
        return SectionEvidenceResponse(
            section_id=str(row.id),
            pool_size=len(pool),
            uncited_count=len(units),
            uncited_samples=units[:_MAX_UNCITED_SAMPLES],
            traceable=False,
        )

    chunk_rows = (
        await session.execute(
            select(
                Chunk.id, Chunk.content, Chunk.source_id, Chunk.chunk_index, Chunk.metadata_
            ).where(Chunk.id.in_(wanted))
        )
    ).all()
    by_id = {r[0]: r for r in chunk_rows}
    source_rows = (
        await session.execute(
            select(ProjectSource).where(
                ProjectSource.id.in_([r[2] for r in chunk_rows if r[2] is not None])
            )
        )
    ).scalars()
    sources = {s.id: s for s in source_rows}

    items: list[EvidenceChunk] = []
    for cid in wanted:
        found = by_id.get(cid)
        if found is None:
            continue  # 자료가 삭제된 경우 - 조용히 건너뛴다(본문 마커는 남아 있을 수 있다)
        _, content, source_id, chunk_index, meta = found
        src = sources.get(source_id) if source_id else None
        is_cited = cid in cited_set
        header = (meta or {}).get("header_path")
        page = (meta or {}).get("page")
        items.append(
            EvidenceChunk(
                number=number_of.get(cid),
                chunk_id=str(cid),
                # 인용된 근거는 원문 그대로(대조가 목적), 안 쓰인 근거는 앞부분만.
                content=content if is_cited else content[:_UNUSED_PREVIEW_CHARS],
                cited=is_cited,
                source_id=str(source_id) if source_id else None,
                source_title=(src.title or src.url) if src else None,
                url=src.url if src else None,
                reliability=src.reliability if src else None,
                header_path=[str(h) for h in header] if isinstance(header, list) else [],
                chunk_index=chunk_index,
                page=page if isinstance(page, int) else None,
            )
        )

    units = uncited_units(row.content or "")
    _accounting = line_accounting(row.content or "")
    claims = await _claim_rows(
        row, mapping, traceable, {r[0]: r[1] for r in chunk_rows}, cited_order, session
    )
    return SectionEvidenceResponse(
        section_id=str(row.id),
        items=items,
        claims=claims,
        pool_size=len(pool),
        cited_count=sum(1 for i in items if i.cited),
        unused_count=sum(1 for i in items if not i.cited),
        uncited_count=len(units),
        uncited_samples=units[:_MAX_UNCITED_SAMPLES],
        uncovered=uncovered_units(row.content or ""),
        body_lines=_accounting.body_lines,
        counted_lines=_accounting.counted_lines,
        aligned_count=sum(1 for c in claims if c.status == "aligned"),
        weak_count=sum(1 for c in claims if c.status == "weak"),
        unmatched_count=sum(1 for c in claims if c.status == "unmatched"),
        traceable=traceable,
    )


async def _claim_rows(
    row: Section,
    mapping: dict[int, list[UUID]],
    traceable: bool,
    chunk_texts: dict[UUID, str],
    cited_order: list[UUID],
    session: AsyncSession,
) -> list[ClaimAlignmentRead]:
    """문장별 근거 대조 - 마커가 청크까지 안 풀리는 옛 절은 인용 근거 전체를 후보로 둔다.

    후보가 넓어지면 "어느 마커의 근거인지"는 못 말해도 "이 절의 근거 중 이 대목이
    가장 가깝다"는 말할 수 있다. 되짚기를 포기하는 것보다 사람에게 쓸모가 있다.

    어휘가 원리적으로 0점을 주는 교차언어 문장은 임베딩으로 한 번 더 본다
    (services/qa/dense_align) - 한글 대 한글은 건드리지 않는다.
    """
    numbers = _citation_numbers(row.content or "")
    marker_chunks = mapping if traceable else {n: cited_order for n in numbers}
    aligned = align_section(row.content or "", chunk_texts, marker_chunks)
    from src.services.qa.dense_align import refine_crosslingual

    await refine_crosslingual(aligned, chunk_texts, session=session)
    from src.services.qa.evidence_findings import (
        absorb_same_source_numbers,
        claim_injections,
        elsewhere_numbers,
    )

    # 순서가 계약이다: 같은 자료 흡수가 먼저다 - 자료 표에 있는 수치가 무근거로
    # 남은 채 주입 검사로 가면 "코퍼스에 있으나 연도 곁 아님" 같은 헛경고가 붙는다.
    await absorb_same_source_numbers(row.project_id, aligned)
    injections = await claim_injections(row.project_id, aligned)
    # 주입 의심으로 이미 말한 수치는 절 밖 탐색에서 뺀다 - 같은 수치에 두 줄이 붙으면
    # 사람이 어느 쪽을 믿을지 헷갈린다(주입 줄이 연도 맥락까지 더 말해준다).
    from src.services.qa.gate import normalize_number as _norm

    injected_norms = {i: {_norm(t) for t, _title in rows} for i, rows in injections.items()}
    elsewhere = await elsewhere_numbers(row.project_id, aligned, skip=injected_norms)
    out: list[ClaimAlignmentRead] = []
    for i, a in enumerate(aligned):
        span = a.span
        out.append(
            ClaimAlignmentRead(
                claim=a.claim,
                numbers=a.numbers,
                status=a.status,
                chunk_id=str(span.chunk_id) if span else None,
                span_start=span.start if span else None,
                span_end=span.end if span else None,
                span_text=span.text if span else None,
                score=span.score if span else 0.0,
                # 이미 대목이 확정된 문장에는 후보를 안 싣는다(응답도 화면도 가벼워진다).
                candidates=[]
                if a.status == "aligned"
                else [
                    SpanCandidateRead(
                        chunk_id=str(c.chunk_id),
                        start=c.start,
                        end=c.end,
                        text=c.text,
                        score=c.score,
                        dense_score=c.dense_score,
                    )
                    for c in a.candidates
                ],
                ungrounded=a.ungrounded,
                relocations=[
                    NumberRelocationRead(token=r.token, number=r.number, chunk_id=str(r.chunk_id))
                    for r in a.relocations
                ],
                injections=[
                    InjectionSuspectRead(token=t, located_title=title)
                    for t, title in injections.get(i, [])
                ],
                elsewhere=[
                    ElsewhereNumberRead(
                        token=t,
                        source_id=str(sid),
                        source_title=title,
                        chunk_id=str(cid),
                        start=st,
                        end=en,
                    )
                    for t, sid, title, cid, st, en in elsewhere.get(i, [])
                ],
                grounded=[
                    GroundedNumberRead(
                        token=g.token,
                        chunk_id=str(g.chunk_id),
                        start=g.start,
                        end=g.end,
                        # 표 행이면 수백 자다 - 점프는 오프셋으로 하니 표시용만 남긴다
                        text=g.text[:200],
                    )
                    for g in a.grounded
                ],
            )
        )
    return out


@router.get("/{project_id}/sources/{source_id}/document", response_model=SourceDocumentResponse)
async def get_source_document(
    project_id: UUID,
    source_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> SourceDocumentResponse:
    """자료의 색인 본문을 원문 순서 청크로 반환 - 근거 패널의 원문 뷰어용.

    파일 재파싱 없이(PDF는 수십 초) 색인 청크를 이어 붙인다. 근거 추적의 span
    오프셋이 청크 기준이라 청크 경계를 살려 내려야 화면이 대목으로 점프한다.
    라이브러리의 content_md 뷰어(owner 한정·웹 전용)와 달리 프로젝트 열람 권한
    기준이고 업로드·라이브러리 자료도 다룬다.
    """
    project = await _get_authorized_project(project_id, session, current_user)
    src = (
        await session.execute(
            select(ProjectSource).where(
                ProjectSource.id == source_id, ProjectSource.project_id == project.id
            )
        )
    ).scalar_one_or_none()
    if src is None:
        raise NotFoundError(message="자료를 찾을 수 없습니다", code="SOURCE_NOT_FOUND")
    rows = (
        await session.execute(
            select(Chunk.id, Chunk.content, Chunk.chunk_index, Chunk.metadata_)
            .where(Chunk.source_id == src.id, Chunk.track == "content")
            .order_by(Chunk.chunk_index.asc().nulls_last())
        )
    ).all()
    chunks: list[SourceChunkRead] = []
    for cid, content, idx, meta in rows:
        header = (meta or {}).get("header_path")
        page = (meta or {}).get("page")
        chunks.append(
            SourceChunkRead(
                chunk_id=str(cid),
                content=content,
                chunk_index=idx,
                header_path=[str(h) for h in header] if isinstance(header, list) else [],
                page=page if isinstance(page, int) else None,
            )
        )
    return SourceDocumentResponse(
        source_id=str(src.id),
        title=src.title,
        url=src.url,
        source_type=src.source_type,
        chunks=chunks,
    )


@router.get("/{project_id}/sources/{source_id}/file")
async def get_source_file(
    project_id: UUID,
    source_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> FileResponse:
    """자료의 원본 파일을 브라우저에서 열게 서빙 - "PDF 원본 p.N 열기"의 대상.

    쿠키 인증(access_token)이 있어 새 탭 <a href>로 바로 연다. filename을 주지
    않아 Content-Disposition이 attachment가 되지 않게 한다(다운로드가 아니라
    브라우저 PDF 뷰어로 열려야 #page=N 프래그먼트가 동작한다).
    """
    project = await _get_authorized_project(project_id, session, current_user)
    src = (
        await session.execute(
            select(ProjectSource).where(
                ProjectSource.id == source_id, ProjectSource.project_id == project.id
            )
        )
    ).scalar_one_or_none()
    if src is None:
        raise NotFoundError(message="자료를 찾을 수 없습니다", code="SOURCE_NOT_FOUND")
    path: Path | None = None
    if src.upload_path:
        path = Path(src.upload_path)
    elif src.library_node_id is not None:
        node = await session.get(LibraryNode, src.library_node_id)
        if node is not None and node.file_path:
            path = Path(node.file_path)
    if path is None or not path.is_file():
        raise NotFoundError(
            message="원본 파일이 없습니다(웹 수집 자료이거나 파일이 정리됨)",
            code="SOURCE_FILE_MISSING",
        )
    media_type = "application/pdf" if path.suffix.lower() == ".pdf" else None
    return FileResponse(path, media_type=media_type or "application/octet-stream")


@router.patch("/{project_id}/sections/{section_id}", response_model=SectionContentResponse)
async def update_section_content(
    project_id: UUID,
    section_id: UUID,
    data: SectionContentUpdate,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> SectionContentResponse:
    """수동 편집 저장 — 본문 교체. 상태를 completed로 확정한다."""
    project = await _get_authorized_project(project_id, session, current_user)
    row = await _get_section(session, project.id, section_id)
    # 덮어쓰기 전에 원본을 한 번 얼린다 - 버전이 없는 문서는 이 수정이 원본을 지운다
    # (2026-08-27 실측 18건 중 10건이 본문은 있는데 버전이 0이었다).
    from src.services.sections.versions import ensure_baseline_version

    await ensure_baseline_version(session, project.id, created_by=current_user.id)
    row.content = data.content
    row.status = "completed"
    # 본문 편집도 '최근 수정'에 반영 — 다운로드 재렌더(HWPX)와 함께 편집의
    # 흔적이 프로젝트 레벨에서 보이게 한다.
    project.updated_at = clock_now()
    await session.flush()
    # 사람이 고친 것도 버전으로 남긴다 — 종전에는 **AI가 고치면 남고 사람이 고치면
    # 안 남았다**(재작성·블록 재작성만 스냅샷). 되돌리고 싶은 순간은 오히려 손으로
    # 고친 쪽이 많다. 내용 지문이 같으면 새 버전을 안 만드므로 무해한 저장은 조용하다.
    from src.services.sections.versions import snapshot_report

    await snapshot_report(
        session,
        project.id,
        reason=f"edit:{row.chapter_number}.{row.section_number}",
        created_by=current_user.id,
    )
    await session.refresh(row)
    return _section_content(
        row,
        await _section_citations(session, row, renumbered=_is_renumbered(project)),
    )


def _plan_for_row(project: Project, row: Section) -> SectionPlan:
    """저장된 절 → 작성 계획. **절 id로** 계획 정본(_section_plan)에서 되살린다.

    제목만 담아 넘기면 재작성이 페르소나도 분량 목표도 없이 쓴다 - 같은 절인데 처음
    작성한 글과 성격이 달라진다. 종전에는 목차 배열 **위치**로 찾아서, 절을 더하거나
    지우면 그 뒤 절들이 다른 절의 계획으로 재작성됐다(경고 없이) — 안정 id 수술로
    이 계열이 소거됐다(2026-08-21). 정본이 없으면 outline(안정 id)에서 파생하고,
    그래도 못 찾으면 행이 가진 값만으로 쓴다(장 맥락은 검색 질의가 쓴다).
    """
    from src.services.generation.planner import effective_plan

    # 지금 목차에서 파생한 계획 - 정본이 목차와 어긋난 보고서(옛 계획이 굳은 것)에서
    # 정본을 먼저 보면 사람이 고친 제목·담당이 아니라 옛 계약으로 다시 쓴다
    # (2026-09-15 운영: 'SWOT 분석'으로 고친 절이 '사업성 분석' 계약으로 쓰였다).
    for candidate in effective_plan(project.config):
        if candidate.section_id == row.id:
            if not candidate.chapter_title and row.chapter_title:
                return candidate.model_copy(update={"chapter_title": row.chapter_title})
            return candidate
    return SectionPlan(
        section_id=row.id,
        chapter_number=row.chapter_number,
        section_number=row.section_number,
        title=row.title,
        chapter_title=row.chapter_title or "",
    )


async def _ledger_for_rewrite(project_id: UUID, plan: SectionPlan) -> tuple[list, list]:
    """재작성용 사실 대장 주입 재료 — 작성 루프와 같은 계약(2026-08-28 흐름 추적).

    적립분은 각 절 행의 meta["ledger_entries"]에 있다(작성 루프·재작성 재적립이 채움).
    builds_on이 없으면 조용히 빈손 — 주입이 재작성을 막으면 안 된다.
    """
    if not plan.builds_on:
        return [], []
    try:
        from src.db.session import async_session_maker
        from src.services.ledger import select_for_refs
        from src.workflows.stages import _chunk_loader

        async with async_session_maker() as session:
            rows = (
                await session.execute(select(Section.meta).where(Section.project_id == project_id))
            ).all()
        ledger_by_label: dict[str, list[dict]] = {}
        for (meta,) in rows:
            for e in (meta or {}).get("ledger_entries") or []:
                ref = e.get("section_ref")
                if ref:
                    ledger_by_label.setdefault(str(ref), []).append(e)
        entries, warns = select_for_refs(list(plan.builds_on), ledger_by_label)
        if warns:
            logger.info("rewrite.ledger_warnings", project_id=str(project_id), warnings=warns[:5])
        if not entries:
            return [], []
        need = list(dict.fromkeys(cid for e in entries for cid in e.get("chunk_ids", [])))
        chunks = await _chunk_loader([UUID(str(c)) for c in need])
        return entries, chunks
    except Exception:
        logger.warning("rewrite.ledger_load_failed", project_id=str(project_id), exc_info=True)
        return [], []


async def _default_section_rewriter(
    project: Project, plan: SectionPlan, instruction: str
) -> SectionDraft:
    """실검색+실LLM으로 한 섹션 재작성 — **첫 작성과 같은 루프를 1절로** 돌린다.

    종전에는 별도 엔진(sections/edit.regenerate_section)이었다. 검색·생성은 같은
    함수를 썼지만 작성 루프에만 있는 것이 계속 늘어(페르소나·분량 2026-08-11, 차트,
    정규화, 설계 계획…) 매번 한 항목씩 뒤따라 붙이는 일이 반복됐고, 누적 문맥이
    기본이 된 뒤로는 다시 쓴 절만 앞 절 전문을 못 보고 쓰게 됐다. 엔진을 하나로
    합쳐 그 격차를 구조적으로 없앤다(2026-09-08).
    """
    from src.services.sections.rewrite_run import rewrite_section_via_loop

    return await rewrite_section_via_loop(project, plan, instruction)


# 주입 지점 — 테스트는 이 전역을 fake로 교체한다(실검색·실LLM 회피).
_section_rewriter = _default_section_rewriter


class SectionLockRequest(BaseModel):
    """절 잠금 토글 - 켜면 AI 재작성 경로가 막힌다."""

    locked: bool


VARIANTS_JOB = "section_variants"
_MAX_VARIANTS = 4


class SectionVariantsRequest(BaseModel):
    """한 절을 서로 다른 안으로 여러 벌 뽑는다 - 골라 쓰기 위해."""

    # 기본 1 - 지금 본문 + 새 안 1의 1:1 비교(2026-09-06 사용자 지시: 3안 나란히
    # 출력 제거). 값이 안 수에 곱해지기도 한다. 상한은 유지 - 필요하면 더 뽑는다.
    n: int = Field(1, ge=1, le=_MAX_VARIANTS)
    instruction: str = Field(default="", max_length=2000)


class SectionVariantRead(BaseModel):
    """안 1개. 본문 전체를 실어 화면이 바로 견줄 수 있게 한다(비교가 목적이다)."""

    id: str
    content: str
    n_chars: int
    n_markers: int
    evidence_count: int
    # 재료가 모자라 분량 목표를 내렸는가 - 짧은 이유를 사람이 알아야 고를 수 있다.
    volume_scaled: bool = False


class SectionVariantsRead(BaseModel):
    running: bool = False
    total: int = 0
    done: int = 0
    failures: dict[str, str] = {}
    variants: list[SectionVariantRead] = []


def _variant_reads(row: Section) -> list[SectionVariantRead]:
    out: list[SectionVariantRead] = []
    for v in (row.meta or {}).get("variants") or []:
        if not isinstance(v, dict) or not str(v.get("content") or "").strip():
            continue
        content = str(v["content"])
        out.append(
            SectionVariantRead(
                id=str(v.get("id") or ""),
                content=content,
                n_chars=len(content),
                n_markers=len(numbers_in_order(content)),
                evidence_count=len(v.get("pool_chunk_ids") or []),
                volume_scaled=bool(v.get("volume_scaled")),
            )
        )
    return out


async def _variants_body(
    project_id: UUID,
    section_id: UUID,
    n: int,
    instruction: str,
    job,
    *,
    created_by: UUID | None = None,
):
    """안을 하나씩 뽑아 **완성되는 대로** 쌓는다 - 셋을 다 기다리지 않게.

    절 재작성과 **같은 경로**(_section_rewriter)로 뽑는다. 따로 짜면 페르소나·분량
    목표·분할 작성이 갈려, 고른 안이 평소 재작성과 다른 물건이 된다. 안끼리의 차이는
    모델의 표집과 지시문이 만든다.

    한 안이 실패해도 나머지는 계속 간다 - 셋 중 둘만 나와도 고를 수 있다.
    """
    for i in range(n):
        if job.cancelled:
            return
        job.current = f"{i + 1}번째 안"
        try:
            async with open_session() as session:
                project = await session.get(Project, project_id)
                if project is None:
                    return
                row = await _get_section(session, project_id, section_id)
                plan = _plan_for_row(project, row)
                draft = await _section_rewriter(project, plan, instruction)
                if draft.incomplete_reason or not draft.content.strip():
                    job.failures[f"{i + 1}번째 안"] = "결과가 완결되지 않음"
                    continue
                variants = [
                    v for v in ((row.meta or {}).get("variants") or []) if isinstance(v, dict)
                ]
                variants.append(
                    {
                        "id": str(uuid4()),
                        "content": draft.content,
                        "cited_chunk_ids": [str(c) for c in draft.cited_chunk_ids],
                        "pool_chunk_ids": [str(c) for c in draft.pool_chunk_ids],
                        "volume_scaled": bool(draft.volume_scaled),
                        "split_fallback": bool(draft.split_fallback),
                        "repair_log": dict(draft.repair_log or {}),
                        "created_at": clock_now().isoformat(),
                    }
                )
                row.meta = {**(row.meta or {}), "variants": variants}
                await session.commit()
        except Exception as exc:  # 한 안의 실패가 나머지를 죽이지 않는다
            job.failures[f"{i + 1}번째 안"] = str(exc)[:200]
            logger.warning(
                "section_variants.failed",
                project_id=str(project_id),
                section_id=str(section_id),
                exc_info=True,
            )
        finally:
            job.done += 1


@router.post("/{project_id}/sections/{section_id}/variants", status_code=status.HTTP_202_ACCEPTED)
async def start_section_variants(
    project_id: UUID,
    section_id: UUID,
    data: SectionVariantsRequest,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> dict[str, Any]:
    """이 절의 안을 n벌 뽑는다 - 적용하지 않고 쌓아 두고, 고르는 것은 사람이 한다.

    **왜 여러 벌인가**: 재작성은 한 번에 하나만 준다. 마음에 안 들면 다시 눌러야 하고,
    그러면 방금 것은 사라진다 - 둘을 나란히 놓고 고를 수가 없었다. 실제로 사람이 하는
    일은 "이게 나은가 저게 나은가"인데 화면이 그걸 못 하게 막고 있었다.

    **지금 본문은 그대로 둔다** - 새로 뽑은 안과 나란히 놓고 그중 하나를 고른다.
    그래서 기본 2벌이면 견줄 것이 셋이 된다(지금 본문 + 새 안 2).

    값은 안 개수에 곱해진다(절당 실측 $0.4~$1.3). 그래서 기본 2, 최대 4로 묶고
    화면이 누르기 전에 예상 비용을 보여 준다.
    """
    from src.clients.llm.quota_gate import check_user_quota
    from src.services.jobs import start_job

    project = await _get_authorized_project(project_id, session, current_user)
    row = await _get_section(session, project.id, section_id)
    _ensure_unlocked(row)
    await check_user_quota(project.owner_id)
    # 새로 뽑으면 이전 안은 버린다 - 두 벌이 섞이면 어느 것이 어느 지시의 결과인지 모른다.
    row.meta = {**(row.meta or {}), "variants": []}
    await session.commit()

    job = start_job(
        project.id,
        VARIANTS_JOB,
        lambda j: _variants_body(
            project.id, section_id, data.n, data.instruction, j, created_by=current_user.id
        ),
        total=data.n,
    )
    if job is None:
        return {"started": False, "running": True}
    logger.info(
        "section_variants.started",
        project_id=str(project.id),
        section_id=str(section_id),
        n=data.n,
    )
    return {"started": True, "running": True, "total": data.n}


@router.get("/{project_id}/sections/{section_id}/variants", response_model=SectionVariantsRead)
async def get_section_variants(
    project_id: UUID,
    section_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> SectionVariantsRead:
    """뽑힌 안들 + 진행 상황. 완성되는 대로 쌓이므로 도는 중에도 읽을 게 있다."""
    from src.services.jobs import get_job

    project = await _get_authorized_project(project_id, session, current_user)
    row = await _get_section(session, project.id, section_id)
    job = get_job(project.id, VARIANTS_JOB)
    return SectionVariantsRead(
        running=bool(job and job.running),
        total=job.total if job else 0,
        done=job.done if job else 0,
        failures=dict(job.failures) if job else {},
        variants=_variant_reads(row),
    )


@router.delete("/{project_id}/sections/{section_id}/variants")
async def discard_section_variants(
    project_id: UUID,
    section_id: UUID,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> dict[str, bool]:
    """안을 버린다 - 본문은 그대로. 도는 중이면 멈추기도 함께."""
    from src.services.jobs import cancel_job

    project = await _get_authorized_project(project_id, session, current_user)
    row = await _get_section(session, project.id, section_id)
    cancelled = cancel_job(project.id, VARIANTS_JOB)
    row.meta = {**(row.meta or {}), "variants": []}
    await session.commit()
    return {"discarded": True, "cancelled": cancelled}


@router.post(
    "/{project_id}/sections/{section_id}/variants/{variant_id}/adopt",
    response_model=SectionContentResponse,
)
async def adopt_section_variant(
    project_id: UUID,
    section_id: UUID,
    variant_id: str,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> SectionContentResponse:
    """고른 안을 본문으로 삼는다 - 재작성과 **같은 반영 경로**를 지난다.

    전역 인용 재매핑·근거 추적 meta·버전 스냅샷이 한 곳(_apply_section_rewrite)에
    모여 있다. 여기서 따로 저장하면 고른 안만 문서와 어긋난다(묶음 재작성이 실제로
    그랬다, 2026-08-26).
    """
    project = await _get_authorized_project(project_id, session, current_user)
    row = await _get_section(session, project.id, section_id)
    _ensure_unlocked(row)
    variants = [v for v in ((row.meta or {}).get("variants") or []) if isinstance(v, dict)]
    picked = next((v for v in variants if str(v.get("id")) == variant_id), None)
    if picked is None:
        raise NotFoundError(message="그 안을 찾을 수 없습니다", code="VARIANT_NOT_FOUND")

    draft = SectionDraft(
        section_id=row.id,
        content=str(picked.get("content") or ""),
        cited_chunk_ids=[UUID(c) for c in (picked.get("cited_chunk_ids") or [])],
        pool_chunk_ids=[UUID(c) for c in (picked.get("pool_chunk_ids") or [])],
        volume_scaled=bool(picked.get("volume_scaled")),
        split_fallback=bool(picked.get("split_fallback")),
        repair_log=dict(picked.get("repair_log") or {}),
    )
    plan = _plan_for_row(project, row)
    await _apply_section_rewrite(session, project, row, plan, draft, created_by=current_user.id)
    # 고르고 나면 나머지는 버린다 - 이미 본문이 된 안 옆에 후보가 남아 있으면
    # "아직 안 골랐다"로 읽힌다.
    row.meta = {**(row.meta or {}), "variants": []}
    await session.commit()
    await session.refresh(row)
    return _section_content(
        row,
        await _section_citations(session, row, renumbered=_is_renumbered(project)),
    )


@router.patch("/{project_id}/sections/{section_id}/lock", response_model=SectionContentResponse)
async def set_section_lock(
    project_id: UUID,
    section_id: UUID,
    data: SectionLockRequest,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> SectionContentResponse:
    """이 절을 AI가 못 건드리게 잠그거나 푼다.

    묶음 재작성은 수십 절을 한 번에 갈아엎는다(전체 실측 $15.5). 공들여 손본 절이
    거기 섞이면 그 손질이 통째로 사라진다 - 버전으로 되돌릴 수는 있어도 어느 절이
    덮였는지 찾는 건 사람 몫이다. 잠금은 그 사고를 **일어나기 전에** 막는다.

    잠금 자체는 본문을 바꾸지 않으므로 버전을 얼리지 않는다.
    """
    project = await _get_authorized_project(project_id, session, current_user)
    row = await _get_section(session, project.id, section_id)
    row.locked = data.locked
    await session.flush()
    logger.info(
        "section.lock",
        project_id=str(project.id),
        section_id=str(section_id),
        locked=data.locked,
    )
    await session.refresh(row)
    return _section_content(
        row,
        await _section_citations(session, row, renumbered=_is_renumbered(project)),
    )


@router.post("/{project_id}/sections/{section_id}/rewrite", response_model=SectionContentResponse)
async def rewrite_section(
    project_id: UUID,
    section_id: UUID,
    data: SectionRewriteRequest,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> SectionContentResponse:
    """AI 재작성 — 프로젝트 인덱스에서 근거를 검색해 이 섹션만 다시 쓴다.

    instruction으로 방향을 지시할 수 있다(빈 값이면 근거 기반 단순 재작성).
    결과는 sections 테이블에 저장되고 갱신된 본문을 반환한다.
    """
    project = await _get_authorized_project(project_id, session, current_user)
    row = await _get_section(session, project.id, section_id)
    _ensure_unlocked(row)
    if data.save_instruction:
        # 저장이 먼저다 — 이번 재작성부터 새 방향으로 쓰고 plan_hash도 그 계약으로 찍힌다.
        await persist_instruction(session, project, row, data.instruction)
    plan = _plan_for_row(project, row)
    from src.services.sections.rewrite_run import RewriteFailed

    try:
        draft = await _section_rewriter(project, plan, data.instruction)
    except RewriteFailed as exc:
        # 정적 게이트가 후보를 전부 떨어뜨렸다 — 기존 본문을 지키고 사유를 그대로 알린다.
        raise ValidationError(
            message=f"재작성 결과가 검사를 통과하지 못했습니다 - {exc}",
            code="REWRITE_INCOMPLETE",
        ) from exc
    if draft.incomplete_reason or not draft.content.strip():
        # 작성 루프의 완결 게이트(check_complete)와 같은 기준 — max_tokens 컷·refusal
        # 토막을 저장하면 기존 본문만 잃는다. 실패 절 복구 경로가 여기라 더 엄격해야 한다.
        raise ValidationError(
            message="재작성 결과가 완결되지 않았습니다 - 잠시 후 다시 시도하세요",
            code="REWRITE_INCOMPLETE",
        )
    await _apply_section_rewrite(session, project, row, plan, draft, created_by=current_user.id)
    await session.refresh(row)
    return _section_content(
        row,
        await _section_citations(session, row, renumbered=_is_renumbered(project)),
    )


async def _default_block_rewriter(project: Project, row: Section, data) -> str:
    """블록 국소 재작성 — 검색 없이 절 문맥+기존 인용 범위 안에서 LLM 1콜."""
    from src.services.sections.edit import rewrite_block

    return await rewrite_block(
        section_title=row.title,
        content=row.content,
        block=data.block,
        instruction=data.instruction,
        user_id=project.owner_id,
        project_id=project.id,
    )


# 주입 지점 — 테스트는 이 전역을 fake로 교체한다(실LLM 회피).
_block_rewriter = _default_block_rewriter


@router.post(
    "/{project_id}/sections/{section_id}/rewrite-block", response_model=SectionContentResponse
)
async def rewrite_section_block(
    project_id: UUID,
    section_id: UUID,
    data: SectionBlockRewriteRequest,
    session: Annotated[AsyncSession, Depends(get_async_session)],
    current_user: Annotated[User, Depends(require_writer)],
) -> SectionContentResponse:
    """블록 재작성 — 본문에서 지정 블록 하나만 지시에 따라 고쳐 치환 저장한다.

    통합 검토 화면의 블록 단위 편집용. 전체 재작성(rewrite)과 달리 검색을 다시
    돌리지 않고 기존 인용 범위 안에서만 고친다 — 인용 번호·출처 목록이 유지된다.
    """
    project = await _get_authorized_project(project_id, session, current_user)
    row = await _get_section(session, project.id, section_id)
    _ensure_unlocked(row)
    if data.block not in row.content:
        raise ValidationError(
            message="지정한 블록을 본문에서 찾을 수 없습니다(본문이 갱신됐을 수 있음)",
            code="BLOCK_NOT_FOUND",
        )
    if has_chart_fence(data.block):
        # 차트 펜스는 사람이 표를 보고 바꾼 것이고, 그 수치는 이미 근거에 매여 게이트를
        # 통과한 값이다. 모델에게 다시 쓰게 하면 값·계열을 지어내 근거와 끊긴다 —
        # 고칠 게 있으면 표로 되돌린 뒤 고치고 다시 바꾸는 경로만 연다.
        raise ValidationError(
            message="그래프 블록은 AI 재작성 대상이 아닙니다 - 표로 되돌린 뒤 수정하세요",
            code="BLOCK_IS_CHART",
        )
    new_block = await _block_rewriter(project, row, data)
    if not new_block.strip():
        raise ValidationError(message="재작성 결과가 비어 있습니다", code="BLOCK_REWRITE_EMPTY")
    # 첫 번째 일치만 치환 — 프론트가 보낸 블록은 화면의 특정 위치지만 동일 문단이
    # 중복될 수 있어, 원문 전체가 아니라 한 곳만 바꾼다.
    # 덮어쓰기 전에 원본을 한 번 얼린다 - 버전이 없는 문서는 이 수정이 원본을 지운다
    # (2026-08-27 실측 18건 중 10건이 본문은 있는데 버전이 0이었다).
    from src.services.sections.versions import ensure_baseline_version

    await ensure_baseline_version(session, project.id, created_by=current_user.id)
    row.content = row.content.replace(data.block, new_block, 1)
    # 고친 블록이 "근거를 잃은 문단"이었다면 그 자국을 지운다 — 고쳐 놓고도 배지가
    # 남으면 사람은 무엇을 더 해야 하는지 알 수 없다(미반영 지문과 같은 이유로 한 세트).
    lost = [p for p in ((row.meta or {}).get("evidence_lost") or []) if isinstance(p, dict)]
    if lost:
        kept = [p for p in lost if str(p.get("text") or "") not in data.block]
        if len(kept) != len(lost):
            row.meta = {**(row.meta or {}), "evidence_lost": kept}
    project.updated_at = clock_now()
    await session.flush()
    # 블록 재작성도 덮어쓰기다 — 절 재작성과 같은 이유로 성공 직후를 얼린다.
    from src.services.sections.versions import snapshot_report

    await snapshot_report(
        session,
        project.id,
        reason=f"block:{row.chapter_number}.{row.section_number}",
        created_by=current_user.id,
    )
    await session.refresh(row)
    return _section_content(
        row,
        await _section_citations(session, row, renumbered=_is_renumbered(project)),
    )

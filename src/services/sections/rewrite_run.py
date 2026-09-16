"""절 재작성 = **1절짜리 작성 루프**(2026-09-08 통합).

왜 통합하는가: 재작성은 지금까지 별도 엔진(sections/edit.regenerate_section)이었다.
검색·생성·정규화는 같은 함수를 썼지만 작성 루프에만 있는 것이 계속 늘어, 다시 쓴 절만
다른 조건으로 쓰이는 병리가 반복됐다(페르소나·분량 2026-08-11, 차트 d9167e9, 정규화
00ab990, 설계 계획 5a0d4b2 — 매번 한 항목씩 뒤따라 붙였다).

누적 문맥이 기본이 되면서(2026-09-08) 그 격차가 결정적이 됐다: 다시 쓴 절만 **앞 절
전문을 못 보고** 쓰고, 절 간 중복 소거의 비교군에서도 빠진다. 그래서 엔진을 하나로
합친다 — 증분 재개 계약(full_plan + resume_texts + 행 meta 시드)의 특수한 경우로,
"남은 절이 하나뿐인 재개 라운드"가 곧 절 재작성이다.

여기서 얻는 것(종전 재작성에 없던 것): 앞 절 전문 스택·요지 강등, 절 간 중복 소거와
선행사 보호, 표 재게재 참조화, 부정 목록, 정적 게이트(전멸 시 재생성 1회), 핵심 포인트
환송, 진행 이벤트(emit_step). 종전대로 유지되는 것: 검색·사실 대장 주입·용어 규칙·
설계 계획 노트·분할 생성·차트·정규화.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

import structlog
from sqlalchemy import select

from src.core.state import ProjectState
from src.core.types import ProjectStage, SectionDraft, SectionPlan
from src.db.models.section import Section
from src.db.session import async_session_maker
from src.services.generation.cumulative import tag_global_markers

if TYPE_CHECKING:  # pragma: no cover - 순환 import 회피(라우터가 Project를 넘긴다)
    from src.db.models.project import Project

logger = structlog.get_logger(__name__)


class RewriteFailed(RuntimeError):
    """재작성이 후보를 하나도 못 남겼다 — 라우터가 422로 옮긴다."""


async def _other_sections(
    project_id: UUID, target_id: UUID, *, renumbered: bool
) -> tuple[dict[UUID, str], dict[UUID, dict]]:
    """대상 절을 뺀 나머지 절의 (본문, meta) — 누적 스택·절 간 소거·사실 대장의 재료.

    renumbered=True(조립을 지난 프로젝트)면 본문의 인용 번호가 이미 전역이다. 그대로
    실으면 스택의 마커 상속이 로컬로 오독해 다른 자료를 가리키므로 태그로 씌워 넘긴다.
    """
    async with async_session_maker() as session:
        rows = (
            (await session.execute(select(Section).where(Section.project_id == project_id)))
            .scalars()
            .all()
        )
    texts: dict[UUID, str] = {}
    metas: dict[UUID, dict] = {}
    for row in rows:
        if row.id == target_id:
            continue
        content = row.content or ""
        if content.strip():
            texts[row.id] = tag_global_markers(content) if renumbered else content
        if row.meta:
            metas[row.id] = dict(row.meta)
    return texts, metas


async def rewrite_section_via_loop(
    project: Project,
    plan: SectionPlan,
    instruction: str = "",
) -> SectionDraft:
    """절 1개를 작성 루프로 다시 쓴다 — 첫 작성과 같은 조건.

    다른 절의 본문·meta를 시드해 앞 절 전문 스택과 절 간 소거가 정상 작동하게 한다.
    저장은 호출부(라우터 _apply_section_rewrite)가 한다 — draft_store를 넘기지 않는다.
    """
    from functools import partial

    from src.services.generation.planner import effective_plan
    from src.workflows.stages import (
        _analyst_catalog,
        _chunk_loader,
        _chunk_to_global_for_write,
        _default_retriever_factory,
        _models_for,
        _rule_texts,
        _selected_rule_ids,
        _term_entries,
    )
    from src.workflows.write_loop import run_write_loop

    # 문서 순서는 **지금 목차**에서 - 정본이 목차와 어긋난 보고서(옛 계획이 굳은 것)에서
    # 정본을 쓰면 새 절이 순서에 없어 앞 절 전문을 못 받는다(2026-09-15).
    full_plan = effective_plan(project.config)
    if not any(p.section_id == plan.section_id for p in full_plan):
        # 목차에도 없는 절(행 폴백) — 그 절 하나로 문서 순서를 삼는다.
        full_plan = [plan]
    # 조립을 지난 프로젝트의 본문은 전역 번호다(renumber는 assemble에서 돈다).
    renumbered = project.status in (ProjectStage.COMPLETED.value, ProjectStage.ARCHIVED.value)
    texts, metas = await _other_sections(project.id, plan.section_id, renumbered=renumbered)

    state = ProjectState(
        project_id=project.id,
        user_id=project.owner_id,
        topic=project.topic,
        preset=project.preset,
        options=project.config,
        # 남은 절 = 대상 절 하나. 문서 전체 순서는 full_plan이 들고 간다.
        section_plan=[plan],
        section_meta=metas,
    )
    models = _models_for(state)
    result = await run_write_loop(
        state,
        retrieve=_default_retriever_factory(state),
        model=models["write"],
        plan_model=models["write_plan"],
        n=1,
        analyst_catalog=await _analyst_catalog(project.owner_id, state.options),
        rules=await _rule_texts(project.owner_id, _selected_rule_ids(state)),
        chunk_loader=_chunk_loader,
        term_entries=await _term_entries(project.id),
        chunk_to_global_fn=partial(_chunk_to_global_for_write, project.id),
        full_plan=full_plan,
        resume_texts=texts,
        instruction=instruction,
    )
    cset = next(
        (c for c in result.section_candidates if c.section_id == plan.section_id),
        None,
    )
    if cset is None or not cset.survivors:
        reason = ""
        if cset is not None and cset.candidates:
            reason = cset.candidates[0].draft.incomplete_reason
        logger.warning(
            "rewrite.no_survivor",
            project_id=str(project.id),
            section=f"{plan.chapter_number}.{plan.section_number}",
            reason=reason,
        )
        raise RewriteFailed(reason or "정적 게이트를 통과한 후보가 없습니다")
    draft = cset.survivors[0].draft
    meta = result.section_meta.get(plan.section_id) or {}
    # 루프가 절 meta에 남긴 근거 풀을 draft로 옮긴다 — 저장부(_apply_section_rewrite)가
    # draft.pool_chunk_ids로 근거 추적·자료 부족 배지를 갱신한다.
    pool = [UUID(str(c)) for c in (meta.get("pool_chunk_ids") or [])]
    if pool and not draft.pool_chunk_ids:
        draft = draft.model_copy(update={"pool_chunk_ids": pool})
    logger.info(
        "rewrite.loop_done",
        project_id=str(project.id),
        section=f"{plan.chapter_number}.{plan.section_number}",
        n_chars=len(draft.content),
        stacked=meta.get("cumulative_stacked"),
        cross_dedup=len(meta.get("cross_dedup_removed") or []),
    )
    return draft

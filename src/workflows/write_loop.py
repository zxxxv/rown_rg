"""write 루프 오케스트레이션 — 섹션별 검색→생성→게이트, 그리고 QA_SELECT 전후 순수 헬퍼.

파이프라인 척추(pipeline.py)와 runner가 이 함수들을 호출한다. 의존성(검색·생성)은
주입식이라 실검색/실LLM 없이 단위 테스트된다.

무한성 불변식: 후보 N은 상수(1회 fan-out), 게이트는 결정적(종료 보장), 최종 선택은 사람.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from typing import Any
from uuid import UUID

import structlog

from src.clients.llm.base import LLMClient, Message
from src.clients.llm.exceptions import LLMClientError
from src.core.builds_on import batches as builds_on_batches
from src.core.builds_on import parse_ref
from src.core.citations import numbers_in_order
from src.core.config import settings
from src.core.section_plan import dump_section_plan, load_section_plan
from src.core.sentry_budget import capture_budgeted
from src.core.source_roles import cap_prior_draft, partition_review_memos, review_memo_note
from src.core.state import ProjectState
from src.core.table_to_chart import convert_tables_to_charts
from src.core.types import (
    CheckSeverity,
    GateResult,
    RetrievedChunk,
    SectionCandidate,
    SectionCandidateSet,
    SectionDraft,
    SectionPlan,
)
from src.services.generation.candidates import (
    DEFAULT_MODEL,
    generate_section_candidates,
)
from src.services.generation.cumulative import (
    FOLDED_SOURCE_RULE,
    far_digest,
    handoff_note,
    inherit_markers,
    reserved_output_tokens,
    stack_char_budget,
    strip_avoidance_memos,
    tidy_conjunctions,
)
from src.services.generation.cumulative import prior_stack as build_prior_stack
from src.services.generation.narrative_chain import format_chain_injection, summarize_section
from src.services.generation.outputs import missing_outputs, outputs_for_section, outputs_note
from src.services.generation.split_writer import (
    _entities_introduced,
    _numbers_used,
    generate_section_split,
    part_goal_chars,
    plan_part_count,
)
from src.services.generation.term_rules import format_term_injection
from src.services.generation.writer_context import build_writer_context, scale_for_evidence
from src.services.ledger import extract_entries, format_injection, select_for_refs
from src.services.qa.gate import (
    DEFAULT_MAX_CHARS,
    DEFAULT_MIN_CHARS,
    check_structure_complete,
    gate_candidates,
)
from src.services.qa.heading_check import (
    fix_heading_numbers,
    normalize_marker_spacing,
    strip_title_reprint,
)
from src.services.qa.keypoints import RETRY_MIN_MISSED, missed_keypoints
from src.services.retrieval.section import SectionRetriever
from src.services.sections.antecedent import restore_antecedents
from src.services.sections.cross_dedup import dedup_across_sections
from src.services.sections.part_refs import scrub_part_artifacts
from src.services.sections.scrub import collapse_marker_memos
from src.services.sections.self_assessed import label_self_assessed_tables
from src.services.sections.table_dedup import dedup_tables_across
from src.workflows import cancel
from src.workflows.events import emit_step

logger = structlog.get_logger(__name__)

# 재생성 시 온도 — 같은 온도로 다시 부르면 같은 실패를 반복할 확률이 높다.
RETRY_TEMPERATURE = 1.0

# 절 완성 즉시 초안을 영속화하는 훅(미리보기 증분 표시) — None이면 생략.
# (state, plan, 생존 draft|None)을 받는다. 주입식이라 단위 테스트는 DB 없이 돈다.
DraftStore = Callable[[ProjectState, SectionPlan, SectionDraft | None], Awaitable[None]]

# 청크 id 목록 → RetrievedChunk. builds_on 주입이 앞 절 확정값의 원 청크를 의존 절
# 근거 풀에 덧붙일 때 쓴다 — 풀에 있어야 작성기가 (출처 n)으로 인용하고 그 마커가
# renumber를 거쳐 원 근거로 해소된다(인용 사슬 무결). None이면 주입은 값만 싣고
# 인용 번호 없이 나간다(테스트·미리보기 경로).
ChunkLoader = Callable[[list[UUID]], Awaitable[list[RetrievedChunk]]]
# 결정층 교정 후보로 싣는 앞 절 인용 청크 상한 — 가까운 절부터(받아 쓴 수치는 대개 바로 앞 절).
_PRIOR_POOL_CAP = 120


def design_writing_plan(state: ProjectState, section: SectionPlan) -> str:
    """이 절의 승인된 구성안(writing_plan)만 — 파트 소주제 계획의 입력. 없으면 빈 문자열."""
    return design_writing_plan_for(state.options, section)


def design_writing_plan_for(options: Any, section: SectionPlan) -> str:
    """options(config) 기준 — 재작성 경로처럼 ProjectState가 없는 호출부와 공유한다."""
    raw = options.get("_design_plan") if isinstance(options, dict) else None
    note = raw.get(str(section.section_id)) if isinstance(raw, dict) else None
    if not isinstance(note, dict):
        return ""
    return str(note.get("writing_plan") or "").strip()


def design_plan_note(state: ProjectState, section: SectionPlan) -> str:
    """이 절의 승인된 실행 계획 → 작성 guidance 블록. 없으면 빈 문자열.

    출처는 config["_design_plan"](설계 브리프 게이트에서 사람이 보고 승인한 계획).
    runner._commit_design_plan이 커밋하고, 목차가 바뀌면 함께 버려진다(어긋남 방지).
    """
    return design_plan_note_for(state.options, section)


def design_plan_note_for(options: Any, section: SectionPlan) -> str:
    """options(config) 기준 — 작성 루프와 재작성이 같은 문구를 받는다(2026-09-08 배선)."""
    raw = options.get("_design_plan") if isinstance(options, dict) else None
    if not isinstance(raw, dict):
        return ""
    note = raw.get(str(section.section_id))
    if not isinstance(note, dict):
        return ""
    labels = (("goal", "목표"), ("source_strategy", "자료 활용"), ("writing_plan", "구성"))
    lines = [f"- {label}: {note[key]}" for key, label in labels if str(note.get(key) or "").strip()]
    # 토픽 소유권 + 아크 한 줄 — 4차 실측(절 간 중복 463문장, 4장이 1장 재서술)의 처방.
    # 병렬 작성기는 다른 절이 뭘 쓰는지 모르므로, 경계(누가 정본인가)와 역할(무엇을
    # 세워 넘기는가)을 계획 시점에 선언해 내려보낸다. 값 인용 허용 단서는 builds_on
    # 주입("앞 절에서 확정된 값")과의 충돌을 막는 문장이다 — 값은 쓰되 서사는 참조로.
    owns = str(note.get("owns") or "").strip()
    if owns:
        lines.append(f"- 이 절이 정본으로 서술할 토픽: {owns} — 개요·수치·맥락을 여기서 완결하라")
    foreign = str(note.get("foreign_topics") or "").strip()
    if foreign:
        lines.append(
            f"- 타 절 소관 토픽(재서술 금지): {foreign} — 이 토픽들의 배경·개요·세부를 다시 쓰지"
            ' 마라. 필요하면 "(N.M절 참조)" 한 문장으로 접속하고 이 절의 고유한 몫만 전개하라.'
            " 앞 절에서 확정된 값으로 주입된 수치를 인용하는 것은 허용된다"
        )
    rcv = str(note.get("receives") or "").strip()
    if rcv:
        lines.append(
            f"- 이어받는 전제: {rcv} — 전제의 세부를 재서술하지 말고 한 문장으로 접속한 뒤 전개하라"
        )
    est = str(note.get("establishes") or "").strip()
    if est:
        lines.append(
            f"- 이 절이 세워 넘길 것: {est} — "
            "뒤 절이 그대로 받아 쓸 수 있게 본문에서 명시적으로 확정하라"
        )
    if not lines:
        return ""
    return "설계 검토에서 승인된 이 절의 실행 계획:\n" + "\n".join(lines)


async def run_write_loop(
    state: ProjectState,
    *,
    retrieve: SectionRetriever,
    client: LLMClient | None = None,
    n: int | None = None,
    model: str = DEFAULT_MODEL,
    plan_model: str | None = None,
    draft_store: DraftStore | None = None,
    analyst_catalog: dict[str, Any] | None = None,
    rules: list[str] | None = None,
    chunk_loader: ChunkLoader | None = None,
    term_entries: list[dict[str, Any]] | None = None,
    chunk_to_global_fn: Callable[[set[UUID]], Awaitable[dict[UUID, int]]] | None = None,
    full_plan: Sequence[SectionPlan] | None = None,
    resume_texts: dict[UUID, str] | None = None,
    instruction: str = "",
) -> ProjectState:
    """section_plan의 각 섹션을 검색→후보 생성→정적 게이트로 처리해 state에 적재.

    증분 재개(stages.write)는 section_plan을 남은 절만으로 줄여 부른다. 그때 full_plan은
    문서 전체 순서, resume_texts는 건너뛴 완성 절의 본문(절 id → 본문)이다 — 누적 전문
    스택과 절 간 소거가 앞 절을 알아야 하므로 이 둘이 없으면 재개 라운드의 첫 절이
    앞 절을 하나도 못 받는다(2026-09-08 E5 실사고: 크레딧 소진 뒤 재개 경로 점검).

    instruction은 사람이 그 자리에서 준 편집 지시다(절 재작성 경로). 작성 방향 위에
    "최우선"으로 얹고 검색 재채점 앵커에도 병합한다 — 프롬프트에만 넣으면 지시에 맞는
    청크가 근거 풀에 안 들어와 모델이 지시를 못 따르거나 근거 없이 쓴다(2026-08-14 결정).

    검색은 주입된 retrieve로, 생성은 generate_section_candidates(client 주입 가능)로.
    섹션별 WriterContext가 페르소나·방향·분량 목표를 프롬프트에 주입하고, 에이전트
    volume_target이 있으면 정적 게이트의 길이 경계도 그것을 따른다.
    게이트 판정까지 마친 SectionCandidateSet들을 state.section_candidates에 넣어 돌려준다.

    절 처리는 write_section_concurrency 상한의 병렬(2026-08-11) — 절끼리 의존성이
    없어서다. 결과 순서·내용은 직렬과 동일하고(타이밍만 다름), 절 내부 분할 파트는
    문맥 연결 때문에 직렬을 유지한다.
    """
    pid = state.project_id
    n = n if n is not None else settings.write_candidates_n
    # 완료 순서대로 채워지는 공유 dict — 단일 이벤트 루프라 태스크 간 mutation이 안전하다.
    section_meta: dict[UUID, dict] = {}

    # 사실 대장 — 절 라벨("4.1") → 이번 실행에서 적립된 엔트리. 증분 재개로 건너뛴
    # 완성 절의 몫은 행 meta에서 복원돼 state.section_meta로 들어온다(엔트리가
    # section_ref를 품고 있어 라벨 매핑이 자급된다).
    ledger_by_label: dict[str, list[dict]] = {}
    for kept in (state.section_meta or {}).values():
        for e in kept.get("ledger_entries") or []:
            ref = e.get("section_ref")
            if ref:
                ledger_by_label.setdefault(str(ref), []).append(e)

    # 서사 사슬(실험 C) — 장 번호 → 완료된 절들의 수치 금지 요약. 증분 재개 시
    # 완성 절의 몫은 meta["chain_summary"]에서 복원된다(사실 대장과 같은 패턴).
    chain_mode = str(settings.write_narrative_chain or "off")

    # 누적 전문(실험 E) — 절 라벨 → 완성된 절의 본문(차트 변환 전). 켜지면 스케줄이
    # 전면 순차가 되고, 각 절이 앞 절 전문을 캐시 스택으로 받는다. 증분 재개로 건너뛴
    # 완성 절은 resume_texts(행 본문)로 시드한다 — 없으면 재개 첫 절이 앞 절을 못 받는다.
    cumulative_on = bool(settings.write_cumulative_context)
    # 문서 전체 순서 — 재개 라운드의 section_plan은 남은 절뿐이라 앞 절 탐색은 이걸 쓴다.
    plan_order: list[SectionPlan] = list(full_plan) if full_plan else list(state.section_plan)
    label_by_id = {s.section_id: f"{s.chapter_number}.{s.section_number}" for s in plan_order}
    completed_full: dict[str, str] = {
        label_by_id[sid]: text
        for sid, text in (resume_texts or {}).items()
        if sid in label_by_id and text.strip()
    }
    # 건너뛴 완성 절의 meta(근거 풀 등)는 행에서 복원된 state.section_meta에 있다.
    kept_section_meta: dict[UUID, dict] = dict(state.section_meta or {})

    def _prev_meta(section_id: UUID) -> dict:
        return section_meta.get(section_id) or kept_section_meta.get(section_id) or {}

    async def _prior_cited_chunks(
        section: SectionPlan, chunks: Sequence[RetrievedChunk]
    ) -> list[RetrievedChunk]:
        """앞 절이 인용한 청크(이 절 근거팩 밖) — 결정층 교정 후보로만 쓴다(프롬프트엔 안 싣는다).

        누적 전문에서 받아 쓴 수치의 정답은 이 절 팩이 아니라 앞 절 청크에 있어, 팩만 보는
        교정은 보류로 끝났다('정답 풀 부재' 오귀속 — 2026-09-16 알츠하이머 정독: 320유로
        4건). 번호는 팩 뒤에 이어 붙는다 — 교정이 여기 청크를 가리키면 pool_chunk_ids를
        같은 순서로 늘린다(번호 = 풀 위치 규약). 가까운 절 우선으로 상한을 둔다.
        """
        if chunk_loader is None:
            return []
        have = {c.chunk_id for c in chunks}
        want: list[UUID] = []
        for prev in plan_order:
            if prev.section_id == section.section_id:
                break
            text = completed_full.get(label_by_id.get(prev.section_id, ""))
            pool = _prev_meta(prev.section_id).get("pool_chunk_ids") or []
            if not text or not pool:
                continue
            for n in numbers_in_order(text):
                if not 1 <= n <= len(pool):
                    continue
                try:
                    cid = UUID(str(pool[n - 1]))
                except (ValueError, TypeError):
                    continue
                if cid not in have and cid not in want:
                    want.append(cid)
        want = want[-_PRIOR_POOL_CAP:]
        if not want:
            return []
        try:
            loaded = await chunk_loader(want)
        except Exception:
            logger.warning("write_loop.prior_pool_failed", project_id=str(pid))
            return []
        return [c for c in loaded if not c.is_summary]

    # 순차 승계(실험 S) — 전문 노출 없이 순차 + 승계 지시만(E팔 정독의 분해 실험,
    # generation/cumulative.handoff_note). 누적(E)이 켜져 있으면 그쪽 인트로가 같은
    # 지시를 이미 담고 있어 노트는 겹치지 않게 생략한다.
    sequential_on = bool(settings.write_sequential_handoff) and not cumulative_on
    chain_by_chapter: dict[int, list[dict]] = {}
    if chain_mode != "off":
        for kept in (state.section_meta or {}).values():
            cs = kept.get("chain_summary")
            if isinstance(cs, dict) and cs.get("section"):
                try:
                    ch = int(str(cs["section"]).split(".")[0])
                except ValueError:
                    continue
                chain_by_chapter.setdefault(ch, []).append(cs)

    def _chain_prior(section: SectionPlan) -> list[dict]:
        """이 절보다 앞선 요약들 — chapter 모드는 같은 장만, full 모드는 전부."""
        if chain_mode == "full":
            pool = [e for entries in chain_by_chapter.values() for e in entries]
        else:
            pool = list(chain_by_chapter.get(section.chapter_number, []))

        def key(e: dict) -> tuple[int, int]:
            parts = str(e.get("section", "0.0")).split(".")
            try:
                return (int(parts[0]), int(parts[1]) if len(parts) > 1 else 0)
            except ValueError:
                return (0, 0)

        me = (section.chapter_number, section.section_number)
        return sorted((e for e in pool if key(e) < me), key=key)

    async def _ledger_injection(
        section: SectionPlan, chunks: list[RetrievedChunk]
    ) -> tuple[list[RetrievedChunk], str]:
        """builds_on 절의 근거 풀 확장 + 주입 블록 생성.

        확정값의 원 청크를 풀에 덧붙여야 작성기가 (출처 n)으로 인용하고 그 마커가
        renumber를 거쳐 원 근거로 해소된다(인용 사슬 무결 — 판정축 ③). 대상이 비어
        있어도 막지 않는다 — 빈 주입 + meta 경고로 진행(절 격리 원칙).
        """
        entries, warns = select_for_refs(list(section.builds_on), ledger_by_label)
        label = f"{section.chapter_number}.{section.section_number}"
        if warns:
            ledger_warns[section.section_id] = warns
            logger.warning(
                "write_loop.ledger_injection", project_id=str(pid), section=label, warnings=warns
            )
        if not entries:
            return chunks, ""
        have = {str(c.chunk_id) for c in chunks}
        need = [UUID(cid) for e in entries for cid in e.get("chunk_ids", []) if cid not in have]
        if need and chunk_loader is not None:
            try:
                extra = await chunk_loader(list(dict.fromkeys(need)))
            except Exception:
                # 청크 로드 실패가 절 작성을 막으면 안 된다 — 값은 그대로 싣되 인용
                # 번호 없이 나간다(작성기는 값을 쓰고 출처 표기는 생략하게 된다).
                logger.warning(
                    "write_loop.ledger_chunks_failed", project_id=str(pid), section=label
                )
                capture_budgeted("ledger_chunks", tags={"project_id": str(pid)})
                extra = []
            chunks = [*chunks, *extra]
        citable = [c for c in chunks if not c.is_summary]
        local_no = {str(c.chunk_id): i + 1 for i, c in enumerate(citable)}
        note = format_injection(entries, local_no)
        logger.info(
            "write_loop.ledger_injected",
            project_id=str(pid),
            section=label,
            n_entries=len(entries),
            n_extra_chunks=len(need),
        )
        return chunks, note

    # 주입 경고 임시 보관 — section_meta가 검색 뒤에야 만들어져 직접 못 적는다.
    ledger_warns: dict[UUID, list[str]] = {}

    # 순차 스케줄(누적 전달)에서는 진행 위치가 곧 남은 시간이라 라벨에 k/N을 싣는다 —
    # 병렬에서는 절 4개가 동시에 떠 있어 위치가 뜻이 없다.
    n_sections = len(plan_order)
    pos_by_id = {s.section_id: i + 1 for i, s in enumerate(plan_order)}

    def _step_label(section: SectionPlan) -> str:
        head = f"본문 작성 · {section.chapter_number}.{section.section_number} {section.title}"
        if cumulative_on or sequential_on:
            return f"{head} ({pos_by_id.get(section.section_id, 0)}/{n_sections})"
        return head

    async def _process_section(section: SectionPlan) -> SectionCandidateSet:
        # 절 단위 취소 지점 — 세마포어 대기 중이던 절도 시작 전에 여기서 멈춘다.
        cancel.raise_if_cancelled(pid)
        label = _step_label(section)
        emit_step(pid, "writing", label, "started")
        ctx = build_writer_context(section, analyst_catalog, rules)
        # 배정 에이전트의 필수 산출물 계약 — 파트 계획이 소주제를 두고, 작성 뒤 게이트가
        # 있는지 본다(2026-09-16: 페르소나의 "TOWS 표 (필수)"를 어느 단계도 확인하지 않았다).
        required_outputs = outputs_for_section(section, analyst_catalog)
        note = design_plan_note(state, section)
        if note:
            # 설계 검토에서 승인된 실행 계획 — 게이트가 보여준 계획대로 쓰게 하는 계약.
            # 이 주입이 없으면 계획은 화면 장식이고 작성기는 계획을 본 적 없는 채로 쓴다.
            ctx = replace(ctx, guidance="\n\n".join(x for x in (ctx.guidance, note) if x))
        # 사람이 준 편집 지시 — 계획 뒤에 얹어 "최우선"이 마지막에 남는다.
        search_plan = section
        if instruction.strip():
            extra = f"편집 지시(최우선 반영): {instruction.strip()}"
            ctx = replace(ctx, guidance="\n\n".join(x for x in (ctx.guidance, extra) if x))
            merged = " — ".join(p for p in (section.direction.strip(), instruction.strip()) if p)
            search_plan = section.model_copy(update={"direction": merged})
        if chain_mode != "off":
            # 서사 사슬 주입 — 스케줄러의 사슬 의존 때문에 이 시점엔 앞 절 요약이
            # 전부 적립돼 있다(요약 실패 절만 빠지고, 그 절은 없는 채로 진행).
            chain_note = format_chain_injection(_chain_prior(section))
            if chain_note:
                ctx = replace(ctx, guidance="\n\n".join(x for x in (ctx.guidance, chain_note) if x))
        chunks = await retrieve(search_plan)
        # 자료 역할(core/source_roles): 검토 의견서는 근거가 아니라 요구사항 — 근거팩에서
        # 빼고 지시로만 싣는다. 이전 판 보고서는 비중을 캡한다(자기 인용 38% 실측).
        chunks, memos = partition_review_memos(chunks)
        chunks = cap_prior_draft(chunks)
        if memos:
            memo_note = review_memo_note(memos)
            if memo_note:
                ctx = replace(ctx, guidance="\n\n".join(x for x in (ctx.guidance, memo_note) if x))
                section_meta_extra = {"review_memo_chunks": len(memos)}
            else:
                section_meta_extra = {}
        else:
            section_meta_extra = {}
        if section.builds_on:
            # 사실 대장 주입 — 앞 배치가 적립한 확정값을 구조화된 형태로 싣는다.
            # 서술 요약으로 잇는 실험은 무근거 +39% 순손해였다(services/ledger 참조).
            chunks, ledger_note = await _ledger_injection(section, chunks)
            if ledger_note:
                ctx = replace(
                    ctx,
                    guidance="\n\n".join(x for x in (ctx.guidance, ledger_note) if x),
                )
        term_keys: list[str] = []
        if term_entries:
            # 용어 규칙 주입 — 근거팩에 등장하는 용어만 골라 정의·표기를 싣는다.
            # 정의가 있는 자리와 쓰인 자리를 청킹이 갈라놓아 생기는 오역의 처방
            # (indexing/terms · generation/term_rules 참조).
            term_note, term_keys = format_term_injection(term_entries, chunks)
            if term_note:
                ctx = replace(
                    ctx,
                    guidance="\n\n".join(x for x in (ctx.guidance, term_note) if x),
                )
        # 재료가 목표에 못 미치면 목표를 내린다 — 검색 뒤라야 실제 근거 수를 안다.
        n_evidence = sum(1 for c in chunks if not c.is_summary)
        scaled = scale_for_evidence(ctx, n_evidence)
        # 부족 사실은 본문이 아니라 절 메타로 — 화면이 배지로 알리고 본문은 깨끗하게.
        section_meta[section.section_id] = {
            "evidence_count": n_evidence,
            "volume_scaled": scaled.min_chars != ctx.min_chars,
            "min_chars": scaled.min_chars,
            # 분량 목표 없이 기본 창으로 쓰인 절 — 대개 에이전트 미배정이다. 그 절만
            # 짧고 관점이 없는 이유를 나중에 사람이 되짚을 수 있어야 한다.
            **(
                {"volume_defaulted": True, "n_analysts": len(section.analysts)}
                if ctx.volume_defaulted
                else {}
            ),
            # builds_on 주입 흔적 — 화면·채점이 "이 절이 무엇을 받았나"를 본다.
            **(
                {"ledger_inject_warnings": ledger_warns[section.section_id]}
                if section.section_id in ledger_warns
                else {}
            ),
            # 용어 규칙 주입 흔적 — 어떤 용어의 정의·표기가 이 절에 실렸나.
            **({"term_rules": term_keys} if term_keys else {}),
            # 프롬프트에 실린 인용 가능 청크를 그 순서 그대로 남긴다(작성기의 [n] 번호 = 여기 i+1).
            # 인용된 것만 남기면 "봤는데 안 쓴 근거"와 "안 보고 쓴 주장"을 구분할 수 없다.
            "pool_chunk_ids": [str(c.chunk_id) for c in chunks if not c.is_summary],
            # 검토 의견서를 지시로 실었으면 그 흔적 — 근거팩엔 없으니 여기서만 보인다.
            **section_meta_extra,
        }
        ctx = scaled

        prior_msgs: list[Message] = []
        if cumulative_on:
            # 앞 절 전문 스택(실험 E) — 문서 순서의 앞 절만, 완성된 것만. 스케줄이
            # 전면 순차라 정상 경로에선 전부 있고, 빠졌다면 실패 절이거나 증분 재개로
            # 이 라운드에 본문이 없는 절이다(경고로 남겨 채점이 대조한다).
            priors: list[tuple[str, str]] = []
            missing: list[str] = []
            prev_by_label: dict[str, SectionPlan] = {}
            # 마커 상속(2026-09-08): 앞 절 본문의 로컬 마커를 전역 자료 태그로 바꿔 싣는다
            # — 베껴도 정답. 전역 번호는 주입된 매핑 함수로(테스트 경로는 None=원문 그대로).
            inherit_map: dict[UUID, int] = {}
            if chunk_to_global_fn is not None:
                pool_ids: set[UUID] = set()
                for prev in plan_order:
                    if prev.section_id == section.section_id:
                        break
                    prev_pool = _prev_meta(prev.section_id).get("pool_chunk_ids")
                    for raw in prev_pool or []:
                        try:
                            pool_ids.add(UUID(str(raw)))
                        except (ValueError, TypeError):
                            continue
                if pool_ids:
                    try:
                        inherit_map = await chunk_to_global_fn(pool_ids)
                    except Exception:
                        logger.warning("write_loop.inherit_map_failed", project_id=str(pid))
            for prev in plan_order:
                if prev.section_id == section.section_id:
                    break
                prev_label = f"{prev.chapter_number}.{prev.section_number}"
                prev_by_label[prev_label] = prev
                text = completed_full.get(prev_label)
                if text:
                    if inherit_map:
                        pool = _prev_meta(prev.section_id).get("pool_chunk_ids") or []
                        text = inherit_markers(text, [str(p) for p in pool], inherit_map)
                    priors.append((prev_label, text))
                else:
                    missing.append(prev_label)
            # 스택 예산 = 창 − 출력 예약(적응형) − 이번 콜의 실제 고정 입력(시스템·
            # 지시·근거팩). 정적 캡은 러프 필터로만 남긴다 — 옛 정적 16만 자는 창을
            # 넘는 장식이었고, 출력 예약도 재시도 최대치(32k) 상시 고정이면 4.2급
            # 절에서 캡이 주행 경로에서 발화한다(2026-09-07 검토). 재시도 확장의
            # 400 방어는 split_writer가 실측 사용량으로 따로 진다.
            fixed_chars = (
                len(ctx.system or "")
                + len(ctx.guidance or "")
                + sum(len(c.content or "") for c in chunks)
                + 2_000  # 파트 지시·헤더 여유
            )
            n_parts_est = plan_part_count(ctx.min_chars)
            budget = stack_char_budget(
                window_tokens=settings.write_context_window_tokens,
                reserved_output_tokens=reserved_output_tokens(
                    part_goal_chars(ctx.min_chars, n_parts_est)
                ),
                fixed_chars=fixed_chars,
            )
            cap = min(settings.write_cumulative_max_chars, budget)
            # 하이브리드 창(E3, 2026-09-07): 예산 안은 전문, 밖은 요지 강등. E2의 순수
            # 탈락은 비용이 실증됐다 — 4.2가 못 본 절(1.1·1.2)의 근거를 다시 쓰며
            # 출처가 뒤바뀌었다(정독 critical). 요지 몫을 먼저 떼고 전문을 최신 우선
            # 적재, 밀려난 절은 제목+브리프 요지 한 줄로 남긴다(far_digest).
            digest_reserve = 2_000 if priors else 0
            prior_msgs, n_stacked, folded = build_prior_stack(
                priors, max_chars=max(0, cap - digest_reserve)
            )
            if folded:
                plan_notes = (
                    state.options.get("_design_plan") if isinstance(state.options, dict) else None
                )

                def _plan_digest(label: str) -> str:
                    prev = prev_by_label.get(label)
                    raw = (
                        plan_notes.get(str(prev.section_id))
                        if prev is not None and isinstance(plan_notes, dict)
                        else None
                    )
                    bits = []
                    if isinstance(raw, dict):
                        owns = str(raw.get("owns") or "").strip()
                        est = str(raw.get("establishes") or "").strip()
                        if owns:
                            bits.append(f"다룬 것: {owns[:200]}")
                        if est:
                            bits.append(f"확정해 넘긴 것: {est[:200]}")
                    return " / ".join(bits)

                far_note = far_digest(
                    [
                        (
                            lab,
                            prev_by_label[lab].title if lab in prev_by_label else "",
                            _plan_digest(lab),
                        )
                        for lab in folded
                    ]
                )
                far_msg = Message(role="user", content=far_note)
                if prior_msgs:
                    prior_msgs = [prior_msgs[0], far_msg, *prior_msgs[1:]]
                else:
                    prior_msgs = [far_msg]
                # (A)형 오귀속 예방(2026-09-08): 요지만 받은 절의 내용엔 번호를 새로
                # 달지 않게 — 정답 청크가 이 절 풀에 없으면 번호를 지어낸다(출처 22 사건).
                ctx = replace(
                    ctx,
                    guidance="\n\n".join(
                        x
                        for x in (ctx.guidance, FOLDED_SOURCE_RULE.format(labels=", ".join(folded)))
                        if x
                    ),
                )
            meta_entry = section_meta[section.section_id]
            meta_entry["cumulative_stacked"] = n_stacked
            # 창 설계용 계측(2026-09-07) — 창 예산 재계산의 실측을 벌어 온다.
            meta_entry["cumulative_stack_chars"] = sum(
                len(t) for lab, t in priors if lab not in folded
            )
            meta_entry["cumulative_budget_chars"] = cap
            if folded:
                # 창 발화 기록 = 판정의 전제 조건 — 조용히 지나가면 안 된다.
                meta_entry["cumulative_folded"] = folded
                logger.warning(
                    "write_loop.stack_folded",
                    project_id=str(pid),
                    section=f"{section.chapter_number}.{section.section_number}",
                    folded=folded,
                    budget_chars=cap,
                )
            if n_stacked < len(priors):
                meta_entry["cumulative_truncated"] = True
            if prior_msgs:
                # 절 간 부정 목록(E3에서 축소·재편, 2026-09-07 사용자 결정) — 1차
                # 제약은 토픽 소유권 지시, 목록은 고유 토큰만 보조로. E2 실측: 맨
                # 2~3자리 숫자는 지표 문맥 없이 토큰만 금지라 다른 지표의 정당한
                # 사용과 충돌했고, 충돌마다 회피 판단이 교정 메모로 본문에 샜다
                # (정독 6건, 단일 최대 감점원). 값 주입 확정값은 계속 제외.
                kept_texts = [t for lab, t in priors if lab not in folded]
                injected_vals = {
                    str(e.get("value", ""))
                    for e in select_for_refs(list(section.builds_on), ledger_by_label)[0]
                }
                neg_numbers = [
                    t
                    for t in _numbers_used(kept_texts, limit=200)
                    if t not in injected_vals
                    and (sum(ch.isdigit() for ch in t) >= 4 or "." in t or "," in t)
                ][:30]
                neg_entities = _entities_introduced(kept_texts, limit=25)
                neg_lines = [
                    "앞 절이 이미 다룬 토픽의 재서술 금지가 1차 규칙이다 — 실행 계획의"
                    " '타 절 소관 토픽'·'이어받는 전제' 지시를 따르고, 겹치는 내용은"
                    ' "(해당 절 참조)" 한 문장으로 접속하라.'
                ]
                if neg_numbers or neg_entities:
                    neg_lines.append(
                        "아래는 앞 절에 이미 쓰인 고유 수치·소개 표기다. 다시 서술하지"
                        " 말라. 단 '앞 절에서 확정된 값' 블록의 값은 예외로 그대로"
                        " 인용한다. 목록과 겹친다고 문장을 비틀거나 회피하지 말고,"
                        " 겹치면 참조로 접속하라 — 회피·교정 사유를 본문에 적는 것은"
                        " 금지다:"
                    )
                    if neg_numbers:
                        neg_lines.append("- 이미 쓴 수치: " + ", ".join(neg_numbers))
                    if neg_entities:
                        # 회피 동기 제거(E3 정독: 이름 언급까지 피하려다 "이외에도 또한
                        # 보에스타핀" 비문 7곳) — 금지는 괄호 영문 병기의 재소개뿐이다.
                        neg_lines.append(
                            "- 이미 소개된 표기(괄호 영문 병기를 다시 달지 말라는 뜻이며,"
                            " 이름 자체는 자유롭게 써라): " + ", ".join(neg_entities)
                        )
                neg_note = "\n".join(neg_lines)
                ctx = replace(ctx, guidance="\n\n".join(x for x in (ctx.guidance, neg_note) if x))
                meta_entry["cross_negative"] = {
                    "numbers": len(neg_numbers),
                    "entities": len(neg_entities),
                    "chars": len(neg_note),
                }
            if missing:
                section_meta[section.section_id]["cumulative_missing"] = missing
                logger.warning(
                    "write_loop.cumulative_missing",
                    project_id=str(pid),
                    section=f"{section.chapter_number}.{section.section_number}",
                    missing=missing,
                )
        elif sequential_on:
            # 앞 절 제목·다룬 것 목록 + 승계 선언 지시 — 스케줄이 순차라 목록의 절은
            # 실제로 완성돼 있다(지시가 거짓이 되지 않는 전제이자 이 실험의 본체).
            # 다룬 것 한 줄은 설계 브리프의 절별 계획에서 결정적으로 조립한다 —
            # LLM 요약 채널을 다시 여는 게 아니다(요약 경유 수치는 출처를 잃는다).
            plan_notes = (
                state.options.get("_design_plan") if isinstance(state.options, dict) else None
            )
            prior_titles = []
            for prev in state.section_plan:
                if prev.section_id == section.section_id:
                    break
                raw_note = (
                    plan_notes.get(str(prev.section_id)) if isinstance(plan_notes, dict) else None
                )
                digest_bits = []
                if isinstance(raw_note, dict):
                    owns = str(raw_note.get("owns") or "").strip()
                    est = str(raw_note.get("establishes") or "").strip()
                    if owns:
                        digest_bits.append(f"다룬 것: {owns[:200]}")
                    if est:
                        digest_bits.append(f"확정해 넘긴 것: {est[:200]}")
                prior_titles.append(
                    (
                        f"{prev.chapter_number}.{prev.section_number}",
                        prev.title,
                        " / ".join(digest_bits),
                    )
                )
            note = handoff_note(prior_titles)
            if note:
                ctx = replace(ctx, guidance="\n\n".join(x for x in (ctx.guidance, note) if x))
                section_meta[section.section_id]["handoff_note"] = len(prior_titles)

        # 앞 절 인용 청크 — 결정층 교정 후보(누적 전문이 켜져 앞 절 본문이 흘러들 때만).
        repair_extra = await _prior_cited_chunks(section, chunks) if cumulative_on else []

        async def _generate(base_temperature: float = 0.7) -> list[SectionDraft]:
            # volume_target이 단일 호출 출력 한계(4~8천자 실측)를 넘으면 분할 생성.
            # 분할 실패(계획·배정 무너짐, 풀 빈약)는 비치명 — 단일 호출로 폴백한다.
            # 파트 간 문맥 연결 때문에 절 내부는 여전히 직렬이다(병렬은 절 사이만).
            n_parts = plan_part_count(ctx.min_chars)
            if n_parts > 1:
                split_draft = await generate_section_split(
                    section,
                    chunks,
                    n_parts=n_parts,
                    model=model,
                    plan_model=plan_model,
                    client=client,
                    context=ctx,
                    base_temperature=base_temperature,
                    user_id=state.user_id,
                    project_id=state.project_id,
                    # 설계 검토에서 본 구성안대로 파트를 나눈다 — 안 넘기면 파트 계획이
                    # 근거 미리보기만 보고 따로 정해 검토 화면과 결과가 어긋난다.
                    plan_hint=design_writing_plan(state, section),
                    prior_stack=prior_msgs,
                    repair_extra=repair_extra,
                    required_outputs=required_outputs,
                )
                if split_draft is not None:
                    return [split_draft]
                # 분할이 무너진 채 단일 호출로 간다 - 결과에 흔적을 남겨야 화면이 알린다.
                fell_back = True
            else:
                fell_back = False
            drafts = await generate_section_candidates(
                section,
                chunks,
                n=n,
                model=model,
                client=client,
                context=ctx,
                base_temperature=base_temperature,
                user_id=state.user_id,
                project_id=state.project_id,
                prior_stack=prior_msgs,
                repair_extra=repair_extra,
            )
            return [d.model_copy(update={"split_fallback": fell_back}) for d in drafts]

        drafts = await _generate()
        if repair_extra:
            extra_ids = {c.chunk_id for c in repair_extra}
            if any(cid in extra_ids for d in drafts for cid in d.cited_chunk_ids):
                # 교정이 앞 절 청크를 가리켰다 — 번호 = 풀 위치 규약이라 풀을 같은 순서로
                # 늘린다(마커 상속·소거 후 재규약·인용 해석 게이트가 전부 이 목록으로 읽는다).
                chunks = [*chunks, *repair_extra]
                section_meta[section.section_id]["pool_chunk_ids"] = [
                    str(c.chunk_id) for c in chunks if not c.is_summary
                ]
                section_meta[section.section_id]["pool_extended"] = len(repair_extra)

        # 생성 직후 결정적 정규화 사슬(v5c-2 정독 결함 계급 소거):
        # 제목 재출력 걷어내기(19/20절 실측) → 하위 헤딩 결번·고아 자동 수리(본문 참조
        # 동기) → 마커 표기 정규화(앞 공백·내부 한 칸).
        def _normalize(text: str) -> str:
            text = strip_title_reprint(text, section.title)
            text = fix_heading_numbers(text, section.chapter_number, section.section_number)
            # 작성기가 매긴 점수·등급 표에 '(자체 평가)' 표기 — 출처 자료의 값처럼 읽히지
            # 않게(2026-09-16 알츠하이머 4.3 RPN 매트릭스). 출처 마커가 붙은 표는 건드리지 않는다.
            text, n_self = label_self_assessed_tables(text)
            if n_self:
                section_meta[section.section_id]["self_assessed_labeled"] = (
                    section_meta[section.section_id].get("self_assessed_labeled", 0) + n_self
                )
            # 파트 번호 잔재(`###` 헤딩·유령 소절 참조) 세정 — E4 정독 3.3절 8회 회귀.
            text, n_parts = scrub_part_artifacts(text)
            if n_parts:
                section_meta[section.section_id]["part_artifacts_scrubbed"] = (
                    section_meta[section.section_id].get("part_artifacts_scrubbed", 0) + n_parts
                )
            # 마커 안 메모("(출처 24 → 출처 23)"·"(출처 48, 2.1절 참조)")는 재번호 전에 접어야
            # 번호가 로컬로 남지 않는다 — 조립 세정은 재번호 뒤라 늦다(E5 실측 5건).
            text, n_memos = collapse_marker_memos(text)
            if n_memos:
                section_meta[section.section_id]["marker_memos_collapsed"] = (
                    section_meta[section.section_id].get("marker_memos_collapsed", 0) + n_memos
                )
            if cumulative_on:
                # 부정 목록 회피 메모 소거(E3) — 자기회귀 생성은 지우기가 없어 중간
                # 교정이 주석으로 남는다(E2 정독 6건, 단일 최대 감점원). 지운 실물은
                # meta로 노출한다(조용한 삭제 금지 계약).
                text, memos = strip_avoidance_memos(text)
                if memos:
                    section_meta[section.section_id].setdefault("memo_scrubbed", []).extend(memos)
                    logger.info(
                        "write_loop.memo_scrubbed",
                        project_id=str(pid),
                        section=f"{section.chapter_number}.{section.section_number}",
                        n=len(memos),
                    )
                # 회피 '행동'의 비문(이중 접속·표 셀 선두 접속사) 잔존분 안전망.
                text, n_conj = tidy_conjunctions(text)
                if n_conj:
                    section_meta[section.section_id]["conjunctions_tidied"] = (
                        section_meta[section.section_id].get("conjunctions_tidied", 0) + n_conj
                    )
            return normalize_marker_spacing(text)

        drafts = [d.model_copy(update={"content": _normalize(d.content)}) for d in drafts]
        if drafts and drafts[0].split_fallback:
            section_meta[section.section_id]["plan_failed"] = True
        min_chars = ctx.min_chars if ctx.min_chars is not None else DEFAULT_MIN_CHARS
        max_chars = ctx.max_chars if ctx.max_chars is not None else DEFAULT_MAX_CHARS
        cset = gate_candidates(
            section.section_id, drafts, chunks, min_chars=min_chars, max_chars=max_chars
        )
        # HARD 전멸 시 1회만 재생성 — n=1의 안전망이다. 캡을 1회로 두어 무한성을
        # 유지하고, 재시도도 실패하면 그대로 넘겨 게이트가 all_excluded로 표면화한다.
        if not cset.survivors and settings.write_retry_on_empty:
            emit_step(pid, "writing", f"{label} (재생성)", "started")
            retry_drafts = await _generate(base_temperature=RETRY_TEMPERATURE)
            retry_set = gate_candidates(
                section.section_id, retry_drafts, chunks, min_chars=min_chars, max_chars=max_chars
            )
            emit_step(
                pid,
                "writing",
                f"{label} (재생성)",
                "completed" if retry_set.survivors else "failed",
            )
            if retry_set.survivors:
                cset = retry_set
        if cset.survivors and section.key_points:
            # 키포인트 커버리지 환송(결정적, 1회) — 목차 지시 미반영을 완성 후 PM 경고가
            # 아니라 생성 직후에 잡는다(v5c-2: 14건이 사후에야 표면화). 오환송 방지:
            # RETRY_MIN_MISSED(2건) 미만이면 그대로 두고, 재생성본이 덜 빠질 때만 교체.
            missed = missed_keypoints(cset.survivors[0].draft.content, list(section.key_points))
            if len(missed) >= RETRY_MIN_MISSED:
                emit_step(pid, "writing", f"{label} (핵심 포인트 보강)", "started")
                kp_note = (
                    "다음 핵심 포인트가 본문에 반영되지 않았다 — 각각을 대응하는 소제목이나"
                    " 문단으로 반드시 반영하라: " + " / ".join(missed)
                )
                ctx = replace(ctx, guidance="\n\n".join(x for x in (ctx.guidance, kp_note) if x))
                kp_drafts = [
                    d.model_copy(update={"content": _normalize(d.content)})
                    for d in await _generate(base_temperature=RETRY_TEMPERATURE)
                ]
                kp_set = gate_candidates(
                    section.section_id, kp_drafts, chunks, min_chars=min_chars, max_chars=max_chars
                )
                better = kp_set.survivors and len(
                    missed_keypoints(kp_set.survivors[0].draft.content, list(section.key_points))
                ) < len(missed)
                emit_step(
                    pid,
                    "writing",
                    f"{label} (핵심 포인트 보강)",
                    "completed" if better else "failed",
                )
                if better:
                    cset = kp_set
        if cset.survivors and required_outputs and settings.write_outputs_retry:
            # 필수 산출물 게이트(결정적, 1회) — 페르소나가 요구한 표·구조도·소결이 본문에
            # 없으면 그 이름을 지시로 얹어 다시 쓴다. 덜 빠진 쪽만 채택하고, 그래도 남으면
            # 절 meta에 남겨 화면이 알린다(2026-09-16 SWOT 절: TOWS·이슈 트리·소결 전부 누락).
            missed_out = missing_outputs(cset.survivors[0].draft.content, required_outputs)
            if missed_out:
                emit_step(pid, "writing", f"{label} (필수 산출물 보강)", "started")
                ctx = replace(
                    ctx,
                    guidance="\n\n".join(x for x in (ctx.guidance, outputs_note(missed_out)) if x),
                )
                out_drafts = [
                    d.model_copy(update={"content": _normalize(d.content)})
                    for d in await _generate(base_temperature=RETRY_TEMPERATURE)
                ]
                out_set = gate_candidates(
                    section.section_id, out_drafts, chunks, min_chars=min_chars, max_chars=max_chars
                )
                better = bool(out_set.survivors) and len(
                    missing_outputs(out_set.survivors[0].draft.content, required_outputs)
                ) < len(missed_out)
                emit_step(
                    pid,
                    "writing",
                    f"{label} (필수 산출물 보강)",
                    "completed" if better else "failed",
                )
                if better:
                    cset = out_set
                still = missing_outputs(cset.survivors[0].draft.content, required_outputs)
                section_meta[section.section_id]["outputs_retried"] = [o.name for o in missed_out]
                if still:
                    section_meta[section.section_id]["outputs_missing"] = [o.name for o in still]
                    logger.warning(
                        "write_loop.outputs_missing",
                        project_id=str(pid),
                        section=f"{section.chapter_number}.{section.section_number}",
                        missing=[o.name for o in still],
                    )
        if not cset.survivors:
            # 재시도까지 전멸 — 침묵하면 빈 절이 '완성' 뒤에 숨는다(2026-08-13 실사고:
            # 6.1 빈 절·7.1 토막이 completed로 마감). 실패 사실·사유를 절 meta에 남겨
            # 화면이 보여주게 하고, 완성 차단은 assemble의 structure 검사가 맡는다.
            meta = section_meta[section.section_id]
            meta["write_failed"] = True
            detail = next(
                (
                    r.detail
                    for cand in cset.candidates
                    for r in cand.report.results
                    if not r.passed and r.severity is CheckSeverity.HARD and r.detail
                ),
                None,
            )
            if detail:
                meta["fail_detail"] = detail
            logger.error(
                "write_loop.section_failed",
                project_id=str(pid),
                section=f"{section.chapter_number}.{section.section_number}",
                detail=detail,
            )
        if cset.survivors:
            # 사실 대장 적립 — 절이 확정한 값을 결정적으로 뽑아 meta에 남긴다.
            # 마커가 아직 로컬 번호인 이 시점이어야 chunk_id로 풀 수 있다(renumber 전).
            label_ref = f"{section.chapter_number}.{section.section_number}"
            entries = extract_entries(
                cset.survivors[0].draft.content,
                label_ref,
                section_meta[section.section_id].get("pool_chunk_ids", []),
            )
            section_meta[section.section_id]["ledger_entries"] = entries
            if entries:
                ledger_by_label[label_ref] = entries
            if cumulative_on:
                # 누적 전문 적립 — 차트 변환 전 원문(표 셀 값이 그대로 보이는 판).
                completed_full[label_ref] = cset.survivors[0].draft.content
            if chain_mode != "off":
                # 서사 사슬 적립 — 다음 절이 이 요약을 받는다. 실패는 None(사슬에서
                # 이 절만 빠진 채 진행 — 요약이 작성을 막으면 안 된다).
                chain_entry = await summarize_section(
                    label=label_ref,
                    title=section.title,
                    content=cset.survivors[0].draft.content,
                    user_id=state.user_id,
                    project_id=state.project_id,
                )
                if chain_entry is not None:
                    section_meta[section.section_id]["chain_summary"] = chain_entry
                    chain_by_chapter.setdefault(section.chapter_number, []).append(chain_entry)
            # 표 → 차트 — 사람이 없어도 그래프가 실리게. 값은 표 셀 그대로이고 원본 표는
            # 펜스 안에 남는다. 적립·요약을 끝낸 뒤에 바꾸는 이유는 그 둘이 표를 읽는
            # 쪽이기 때문이다 — 순서를 바꾸면 요약이 스펙 줄을 읽는다.
            chart_report = convert_tables_to_charts(cset.survivors[0].draft.content)
            if chart_report.converted:
                cset.survivors[0].draft.content = chart_report.content
                section_meta[section.section_id]["auto_charts"] = chart_report.types
                logger.info(
                    "write_loop.charts_converted",
                    project_id=str(pid),
                    section=label_ref,
                    types=chart_report.types,
                    skipped=chart_report.skipped,
                )
        if cset.survivors and cset.survivors[0].draft.repair_log:
            # 저장 직전 결정층의 감사 기록 — 층4(검증 카드)가 노출해야 결정적 삭제가
            # 조용히 틀리는 것을 사람이 발견한다(2026-09-01 검토: 지운 건 안 보인다).
            section_meta[section.section_id]["citation_repair"] = cset.survivors[0].draft.repair_log
        if draft_store is not None:
            # 절 완성 즉시 초안 영속화 — 편집기 미리보기가 진행 중에도 완성분을 보여준다
            survivor = cset.survivors[0].draft if cset.survivors else None
            # 지금까지 완료된 절들의 지표 스냅샷을 실어 넘긴다 — 작성 중 미리보기 배지용.
            # 스냅샷이어야 draft_store가 await하는 동안 다른 절의 mutation이 새지 않는다.
            await draft_store(state.with_section_meta(dict(section_meta)), section, survivor)
        emit_step(pid, "writing", label, "completed" if cset.survivors else "failed")
        return cset

    # 절끼리는 의존성이 없어(각자 검색→생성→게이트) 병렬이 안전하다. 상한은
    # LLM 레이트리밋 보호 — 어댑터의 429 백오프가 있지만 동시 폭주 자체를 줄인다.
    sem = asyncio.Semaphore(max(1, settings.write_section_concurrency))
    # 시스템 장애 판별 — 성공이 하나도 없는 채 연속 실패가 이 수에 닿으면 전체를 세운다.
    # (키·DB 전면 장애를 20절 내내 개별 실패로 갈아 넣지 않기 위한 하한)
    consecutive_failures = 0

    async def _fail_section(section: SectionPlan, exc: Exception, kind: str) -> SectionCandidateSet:
        """절 하나를 실패로 기록하고 나머지는 계속 — 죽은 절도 행으로 남겨 화면이 안다."""
        meta = section_meta.setdefault(section.section_id, {})
        meta["write_failed"] = True
        meta["fail_detail"] = f"{kind}: {exc}"
        emit_step(pid, "writing", _step_label(section), "failed")
        if draft_store is not None:
            # 실패 절도 행으로 남긴다(status=failed·빈 본문) — 미리보기가
            # '이 절은 비었음'을 정직하게 보여주고 재작성 진입점이 된다.
            await draft_store(state.with_section_meta(dict(section_meta)), section, None)
        return SectionCandidateSet(section_id=section.section_id)

    async def _bounded(section: SectionPlan) -> SectionCandidateSet:
        nonlocal consecutive_failures
        async with sem:
            try:
                result = await _process_section(section)
                consecutive_failures = 0
                return result
            except LLMClientError as exc:
                # 절 하나의 LLM 실패(어댑터 백오프 재시도 소진)가 나머지 절의 작업을
                # 통째로 버리게 하지 않는다 — 절만 실패로 기록하고 계속.
                logger.error(
                    "write_loop.section_llm_error",
                    project_id=str(pid),
                    section=f"{section.chapter_number}.{section.section_number}",
                    error=str(exc),
                )
                consecutive_failures += 1
                # 절 하나가 실패로 기록되고 나머지는 계속 간다 — 보고서에 구멍이
                # 나는 지점이라 이벤트로 올린다. 초안·출처 발췌는 싣지 않는다.
                # 35절이 띄엄띄엄 죽으면 절 수만큼 쌓이므로 런당 상한을 건다.
                capture_budgeted(
                    "section_llm_error",
                    exc,
                    tags={"project_id": str(pid)},
                    extras={
                        "section": f"{section.chapter_number}.{section.section_number}",
                        "consecutive_failures": consecutive_failures,
                    },
                )
                return await _fail_section(section, exc, "LLM 호출 실패")
            except cancel.RunCancelled:
                raise
            except Exception as exc:
                # 비-LLM 예외(검색·리랭커·저장 등)도 절 단위로 격리한다 — 전에는 그대로
                # 전파해 병렬 전체가 즉사했고, 트레이스백이 콘솔에만 남아 유실되면
                # 사인 불명이 됐다(2026-08-15 실측: 2장 작성 중 전체 사망, 6절 초안 유실
                # 위기). 단 연속 실패가 쌓이면 시스템 문제로 승격해 세운다.
                logger.exception(
                    "write_loop.section_error",
                    project_id=str(pid),
                    section=f"{section.chapter_number}.{section.section_number}",
                )
                consecutive_failures += 1
                capture_budgeted(
                    "section_error",
                    exc,
                    tags={"project_id": str(pid)},
                    extras={
                        "section": f"{section.chapter_number}.{section.section_number}",
                        "consecutive_failures": consecutive_failures,
                    },
                )
                if consecutive_failures >= 4:
                    # 성공 없이 4절 연속 실패 — 절 문제가 아니라 환경 문제다.
                    raise
                return await _fail_section(section, exc, "작성 중 오류")

    # builds_on 위상 정렬 — 레벨 0 배치가 전부 끝나야 레벨 1이 시작한다(의존 절이
    # 앞 절의 사실 대장을 받으려면 그 절이 완료·적립돼 있어야 한다). 의존이 하나도
    # 없으면 배치 1개 = 종전 평면 병렬 그대로다(코드 분기 없음, 조사분석 실측 0/0/0).
    # 누적 전문(실험 E)은 스케줄만 전면 순차(full)로 빌린다 — 요약·사슬 주입은
    # chain_mode 소관 그대로다(off면 요약 콜 없음).
    sched_mode = "full" if (cumulative_on or sequential_on) else chain_mode
    results_by_id: dict[UUID, SectionCandidateSet] = {}
    if sched_mode != "off":
        # 서사 사슬 스케줄러 — 절마다 의존(사슬 선행 절 + builds_on 대상)이 끝나기를
        # 기다렸다가 세마포어에 들어간다(대기 중엔 슬롯을 안 잡는다). 의존 간선은 전부
        # 문서 순서상 뒤→앞이라 순환이 구조적으로 불가능하다(앞을 가리키는 참조만 대기,
        # 뒤를 가리키는 builds_on은 종전처럼 빈 주입+경고로 진행).
        # - chapter: 같은 장의 직전 절만 사슬 의존 → 장 간 병렬(장 4개·세마포어 4면
        #   벽시계가 평면 병렬과 같다)
        # - full: 문서 순서 직전 절에 의존 → 전면 순차(누적 전달)
        order = list(state.section_plan)
        idx_by_id = {s.section_id: i for i, s in enumerate(order)}
        by_label = {(s.chapter_number, s.section_number): s.section_id for s in order}
        done_events = {s.section_id: asyncio.Event() for s in order}

        def _deps_of(s: SectionPlan) -> list[UUID]:
            deps: set[UUID] = set()
            i = idx_by_id[s.section_id]
            if sched_mode == "full":
                if i > 0:
                    deps.add(order[i - 1].section_id)
            else:
                prev = next(
                    (
                        t.section_id
                        for t in reversed(order[:i])
                        if t.chapter_number == s.chapter_number
                    ),
                    None,
                )
                if prev is not None:
                    deps.add(prev)
            # builds_on 대상 — 문서 순서상 앞인 것만 대기(뒤 참조는 대기하면 교착).
            for raw in s.builds_on:
                ref = parse_ref(raw)
                if ref is None:
                    continue
                targets = (
                    [t for t in order if t.chapter_number == ref.chapter]
                    if ref.section is None
                    else [
                        t for t in order if by_label.get((ref.chapter, ref.section)) == t.section_id
                    ]
                )
                deps.update(t.section_id for t in targets if idx_by_id[t.section_id] < i)
            return sorted(deps, key=lambda d: idx_by_id[d])

        async def _chained(s: SectionPlan) -> SectionCandidateSet:
            try:
                for d in _deps_of(s):
                    await done_events[d].wait()
                return await _bounded(s)
            finally:
                done_events[s.section_id].set()

        tasks = [asyncio.ensure_future(_chained(s)) for s in order]
        try:
            all_results = list(await asyncio.gather(*tasks))
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        for sec, res in zip(order, all_results, strict=True):
            results_by_id[sec.section_id] = res
    else:
        exec_batches, order_warnings = builds_on_batches(state.section_plan)
        for w in order_warnings:
            logger.warning("write_loop.builds_on_order", project_id=str(pid), detail=w)
        for batch in exec_batches:
            tasks = [asyncio.ensure_future(_bounded(s)) for s in batch]
            try:
                batch_results = list(await asyncio.gather(*tasks))
            except BaseException:
                # 취소(RunCancelled·CancelledError)든 한 절의 실제 예외든, 진행 중인
                # 나머지 절을 정리하고 전파한다 — 고아 태스크가 취소 후에도 LLM을
                # 계속 부르지 않게.
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                raise
            for sec, res in zip(batch, batch_results, strict=True):
                results_by_id[sec.section_id] = res
    # candidate_sets 순서 = section_plan 순서(배치가 섞어도 산출 순서는 직렬과 동일).
    candidate_sets = [results_by_id[s.section_id] for s in state.section_plan]

    # 절 간 중복 소거 — 병렬 작성이 남긴 복사 문장을 뒤 절에서 줄 단위로 걷는다. 검출
    # (qa/cross_section)만 있고 지우는 손이 없어 재작성 뒤에도 critical로 남았다
    # (2026-09-06 철강 4장: 내역사업 절 4개가 1.1·1.2 문장을 9~13건씩). 실패 절은 없다.
    # 건너뛴 완성 절(재개)은 참조로만 들어간다 — 뒤 절이 그 문장을 되풀이하면 걷되,
    # 그 절 자체는 이 라운드 결과가 아니라 손대지 않는다(아래 적용 루프가 남은 절만 돈다).
    def _labeled_texts() -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for s in plan_order:
            label = f"{s.chapter_number}.{s.section_number}"
            res = results_by_id.get(s.section_id)
            if res is not None:
                if res.survivors:
                    out.append((label, res.survivors[0].draft.content))
            elif label in completed_full:
                out.append((label, completed_full[label]))
        return out

    labeled = _labeled_texts()

    def _rebuild_cited(draft: SectionDraft, meta: dict) -> None:
        # 본문을 지웠으면 cited도 같이 재규약(2026-09-08 E3 실사고) — 첫 등장 순서
        # 규약을 쓰는 하위 소비자가 남아 있는 한, 줄 삭제 후 cited를 안 고치면
        # renumber가 절 전체를 한 칸 밀린 자료로 재귀속한다(2↔29 자리 맞바꿈).
        # 풀 기준으로 결정적으로 다시 만든다.
        pool = meta.get("pool_chunk_ids") or []
        if not pool:
            return
        rebuilt: list[UUID] = []
        for num in numbers_in_order(draft.content):
            if 1 <= num <= len(pool):
                cid = UUID(pool[num - 1])
                if cid not in rebuilt:
                    rebuilt.append(cid)
        draft.cited_chunk_ids = rebuilt

    if len(labeled) >= 2:
        original_by_label = dict(labeled)
        dedup = dedup_across_sections(labeled)
        for s in state.section_plan:
            label = f"{s.chapter_number}.{s.section_number}"
            if label in dedup.removed and results_by_id[s.section_id].survivors:
                draft = results_by_id[s.section_id].survivors[0].draft
                # 선행사 보호(E3 정독): 지운 줄 뒤가 지시어면 그 줄은 되살린다.
                content, restored = restore_antecedents(
                    original_by_label[label], dedup.contents[label], dedup.removed[label]
                )
                draft.content = content
                meta = section_meta.setdefault(s.section_id, {})
                meta["cross_dedup_removed"] = [r for r in dedup.removed[label] if r not in restored]
                if restored:
                    meta["antecedent_restored"] = restored
                _rebuild_cited(draft, meta)
        # 표 재게재 소거 — 문장 소거층이 못 보는 표 블록(E3 정독: 1.2 표가 4.3에 통째).
        new_tables, removed_tables = dedup_tables_across(_labeled_texts())
        for s in state.section_plan:
            label = f"{s.chapter_number}.{s.section_number}"
            if label in new_tables and results_by_id[s.section_id].survivors:
                draft = results_by_id[s.section_id].survivors[0].draft
                draft.content = new_tables[label]
                meta = section_meta.setdefault(s.section_id, {})
                meta["table_dedup_removed"] = removed_tables[label]
                _rebuild_cited(draft, meta)
        if dedup.n_removed:
            logger.info(
                "write_loop.cross_dedup",
                project_id=str(pid),
                n_removed=dedup.n_removed,
                by_section={k: len(v) for k, v in dedup.removed.items()},
                skipped=dedup.skipped,
            )
    # 완료 순서로 쌓인 meta를 절 순서로 재배열 — 직렬 버전과 동일한 산출을 보장한다.
    # 실패 절은 meta가 부분적일 수 있어 .get으로 읽는다(격리 경로에서 채우지만 방어).
    ordered_meta = {s.section_id: section_meta.get(s.section_id, {}) for s in state.section_plan}
    return state.with_section_candidates(candidate_sets).with_section_meta(ordered_meta)


def section_plan_payload(plan: Sequence[SectionPlan]) -> list[dict[str, object]]:
    """게이트 payload용 section_plan 직렬화 — 화면 표시용(SOURCE_POOL·QA_SELECT 공유).

    복원의 진실은 이제 projects.config["_section_plan"]이다(core.section_plan). 게이트
    payload는 사람이 그 시점에 본 것을 남기는 감사 이력이자 구버전 복원 폴백이라
    같은 모양을 유지한다.
    """
    return list(dump_section_plan(plan))


def plan_from_payload(payload: dict[str, Any]) -> list[SectionPlan]:
    """게이트 payload에서 section_plan 복원 — config 정본이 없는 옛 런의 폴백."""
    return load_section_plan(payload.get("section_plan", []))


def qa_select_payload(state: ProjectState) -> dict[str, object]:
    """QA_SELECT 게이트 payload — 섹션별 '살아남은'(HARD 통과) 후보 + soft 경고만 사람에게.

    HARD 실패 후보는 노출하지 않는다. survivors가 0이면 all_excluded=True로 표시 —
    사람이 재생성/수동편집을 결정할 신호.
    """
    sections: list[dict[str, object]] = []
    for cset in state.section_candidates:
        survivors: list[dict[str, object]] = [
            {
                "candidate_id": str(cand.candidate_id),
                "content": cand.draft.content,
                "cited_chunk_ids": [str(c) for c in cand.draft.cited_chunk_ids],
                "warnings": [{"check": w.check, "detail": w.detail} for w in cand.report.warnings],
            }
            for cand in cset.survivors
        ]
        sections.append(
            {
                "section_id": str(cset.section_id),
                "candidates": survivors,
                "all_excluded": not survivors,
            }
        )
    return {
        "message": "절별 생성 초안을 검토하세요. (정적검사 통과분만 표시 — 승인하면 조립 시작)",
        "section_plan": section_plan_payload(state.section_plan),
        "sections": sections,
    }


def rehydrate_from_payload(state: ProjectState, payload: dict[str, Any]) -> ProjectState:
    """QA_SELECT review payload에서 section_plan·section_candidates를 복원.

    resume는 별도 프로세스라 in-memory ProjectState가 사라진다 — 게이트 payload에
    실어둔 값으로 되살린다. 후보는 survivors만 복원되며(payload에 그것만 있음), 이는
    선택 대상과 일치한다. report는 이미 게이트를 통과한 값이라 빈 채로 둔다.
    """
    plan = plan_from_payload(payload)
    candidate_sets: list[SectionCandidateSet] = []
    for sec in payload.get("sections", []):
        section_id = UUID(sec["section_id"])
        candidates = [
            SectionCandidate(
                candidate_id=UUID(c["candidate_id"]),
                draft=SectionDraft(
                    section_id=section_id,
                    content=c["content"],
                    cited_chunk_ids=[UUID(x) for x in c["cited_chunk_ids"]],
                ),
            )
            for c in sec["candidates"]
        ]
        candidate_sets.append(SectionCandidateSet(section_id=section_id, candidates=candidates))
    return state.with_section_plan(plan).with_section_candidates(candidate_sets)


def auto_select_survivors(state: ProjectState) -> ProjectState:
    """절마다 첫 생존 후보를 자동 채택한다 — QA 게이트 제거(2026-08-07) 후의 기본 경로.

    n=1이라 '고르기'가 없고, 검토·수정은 통합 화면에서 완성 후에 한다. 전멸 절은
    선택 없이 남아 assemble의 structure 검사가 누락으로 표면화한다(기존 계약 유지).
    """
    updated = state
    for cset in state.section_candidates:
        if cset.survivors:
            updated = updated.record_selection(cset.section_id, cset.survivors[0].candidate_id)
    return updated


def overlay_working_copy(
    state: ProjectState,
    working: dict[UUID, tuple[str, list[UUID]] | tuple[str, list[UUID], dict]],
) -> ProjectState:
    """sections 행(작업 사본)을 후보 draft 위에 덮어쓴다 — 행 내용이 항상 우선.

    통합 검토 화면(2026-08-07)에서 사람은 직접 편집·AI 재작성으로 절을 고친다 —
    그 결과는 sections 테이블에만 있다. resume 시 행 내용이 인메모리/payload 후보보다
    우선해야 편집이 조립에 살아남는다. 편집이 없었으면 행 == 후보라 멱등이다.
    후보가 없는 절(전멸, 또는 QA 게이트 제거 후 크래시 복구로 후보 자체가 소실)에
    행 내용이 있으면 합성 후보로 승격+선택 기록해 조립에 포함시킨다 — plan 기준
    순회라 sections 행만으로도 조립 가능한 상태를 재구성할 수 있다.

    행에 meta가 딸려 오면(세 번째 원소) 이 라운드 메모리에 없는 절의 meta로 쓴다 —
    근거 풀·재번호 흔적(citation_chunks)이 있어야 조립이 그 절을 다시 재번호하지
    않고, 저장이 행 meta를 빈 값으로 덮지 않는다(2026-09-08 E5: 재개 조립이 1.1~2.2를
    세 번 재번호해 인용 12개→5개, 풀·대장·누적 지표 전부 유실).
    """
    if not working and not state.section_candidates:
        return state
    by_sec = {cs.section_id: cs for cs in state.section_candidates}
    updated = state
    new_sets: list[SectionCandidateSet] = []
    carried_meta: dict[UUID, dict] = {}
    for plan in state.section_plan:
        cset = by_sec.pop(plan.section_id, None)
        row = working.get(plan.section_id)
        if row is None or not row[0].strip():
            if cset is not None:
                new_sets.append(cset)
            continue
        content, cited = row[0], row[1]
        row_meta = row[2] if len(row) > 2 and isinstance(row[2], dict) else None
        if row_meta:
            # 행이 기억하는 것이 바닥, 이 라운드가 새로 안 것이 위.
            carried_meta[plan.section_id] = {
                **row_meta,
                **(state.section_meta.get(plan.section_id) or {}),
            }
        if cset is not None and cset.candidates:
            new_sets.append(
                cset.model_copy(
                    update={
                        "candidates": [
                            c.model_copy(
                                update={
                                    "draft": c.draft.model_copy(
                                        update={"content": content, "cited_chunk_ids": cited}
                                    )
                                }
                            )
                            for c in cset.candidates
                        ]
                    }
                )
            )
        else:
            cand = SectionCandidate(
                draft=SectionDraft(
                    section_id=plan.section_id, content=content, cited_chunk_ids=cited
                )
            )
            new_sets.append(SectionCandidateSet(section_id=plan.section_id, candidates=[cand]))
            updated = updated.record_selection(plan.section_id, cand.candidate_id)
    # plan 밖 후보는 그대로 유지(방어 — 정상 흐름에선 발생하지 않는다)
    new_sets.extend(by_sec.values())
    if carried_meta:
        updated = updated.with_section_meta(carried_meta)
    return updated.with_section_candidates(new_sets)


def apply_selection(state: ProjectState, selections: dict[str, str]) -> ProjectState:
    """사람 결정(section_id→candidate_id, JSON 문자열 UUID)을 state에 반영."""
    updated = state
    for section_id_str, candidate_id_str in selections.items():
        updated = updated.record_selection(UUID(section_id_str), UUID(candidate_id_str))
    return updated


def check_assembled(state: ProjectState) -> tuple[list[SectionDraft], GateResult]:
    """선택된 draft를 조립하고 보고서 레벨 정적검사(structure_complete)를 실행.

    누락 섹션이 있으면 GateResult.passed=False — 최종 게이트에서 사람에게 되돌릴 신호.
    """
    drafts = state.selected_drafts()
    result = check_structure_complete(drafts, state.section_plan)
    return drafts, result

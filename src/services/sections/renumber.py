"""인용 전역 번호화 — 절-로컬 번호를 문서 공통(출처장) 번호로 재매핑.

작성기는 절마다 검색 풀 인덱스로 1..k를 매긴다(절-로컬). 그대로 두면 본문 번호와
출처 최종장 번호가 어긋나 독자가 검증할 수 없다(2026-08-05 지적). 조립 시점에
결정적으로 재작성한다:

- 전역 번호 = 채택(is_included) 자료의 수집 순서(created_at) — 자료 검토 목록·
  출처 최종장과 동일한 순서라, 이후 편집·재렌더에도 흔들리지 않는다.
- 로컬 번호의 의미는 작성 규약(candidates._extract_cited_ids)에서 복원한다:
  본문에 등장한 서로 다른 번호의 첫 등장 순서 = cited_chunk_ids 저장 순서.
- 매핑이 안 되는 마커(범위 밖 환각, 요약 청크)는 제거한다(로컬 번호를 남기면 오독).

표기 문법((출처 n)·[n])은 src/core/citations.py가 단일 진실이다 — 이 모듈은 번호
체계만 다룬다.
"""

from __future__ import annotations

import re
from uuid import UUID

import structlog

from src.core.charts import renumber_chart_sources
from src.core.citations import numbers_in_order
from src.core.citations import renumber as renumber_marks
from src.core.state import ProjectState
from src.services.sections.scrub import scrub_leftovers

logger = structlog.get_logger(__name__)

# 마커 상속 태그 — 누적 스택에서 물려받은 전역 자료 번호(generation/cumulative.inherit_markers).
_GLOBAL_TAG_RE = re.compile(r"\(자료\s*G\d+(?:\s*,\s*G\d+)*\)")


def _tags_to_markers(text: str) -> str:
    return _GLOBAL_TAG_RE.sub(
        lambda m: "(출처 " + ", ".join(re.findall(r"G(\d+)", m.group(0))) + ")", text
    )


def _local_to_global(
    content: str,
    cited_chunk_ids: list[UUID],
    chunk_to_global: dict[UUID, int],
) -> dict[int, int]:
    """로컬 번호 → 전역 번호. 로컬 n의 첫 등장 순서가 cited_chunk_ids 순서라는 규약을 편다.

    ⚠구계약 폴백 전용(pool_chunk_ids 없는 옛 행). 이 규약은 본문 수정에 취약하다 —
    절 간 소거층이 첫 등장 마커가 든 줄을 지우면 그 뒤 전부가 한 칸씩 밀려 절
    전체 인용이 엉뚱한 자료로 재귀속된다(2026-09-08 E3 실사고: 2↔29 자리 맞바꿈,
    소거 7~10건 절에 오귀속 집중). 새 경로는 _local_to_global_pool을 쓴다.
    """
    mapping: dict[int, int] = {}
    for i, n in enumerate(numbers_in_order(content)):
        if i >= len(cited_chunk_ids):
            break
        g = chunk_to_global.get(cited_chunk_ids[i])
        if g is not None:
            mapping[n] = g
    return mapping


def _local_to_global_pool(
    content: str,
    pool_chunk_ids: list[str],
    chunk_to_global: dict[UUID, int],
) -> dict[int, int]:
    """로컬 번호 → 전역 번호, 프롬프트 풀 순서 기준(정본 경로).

    로컬 n의 진짜 의미는 "근거팩 n번째 청크"다(작성 프롬프트의 번호 매김 그 자체,
    meta.pool_chunk_ids로 절마다 보존됨). 본문에 몇 번이 몇 번째로 등장하든, 어떤
    결정층이 줄을 지우든 무관하게 결정적이다 — 첫 등장 순서 규약의 밀림 사고
    (2026-09-08)를 원천 차단한다. 풀 범위 밖 번호는 매핑에서 빠져 마커가 제거된다
    (환각 번호 처리, 종전과 동일).
    """
    mapping: dict[int, int] = {}
    for n in set(numbers_in_order(content)):
        if 1 <= n <= len(pool_chunk_ids):
            g = chunk_to_global.get(UUID(pool_chunk_ids[n - 1]))
            if g is not None:
                mapping[n] = g
    return mapping


def renumber_content(
    content: str,
    cited_chunk_ids: list[UUID],
    chunk_to_global: dict[UUID, int],
    pool_chunk_ids: list[str] | None = None,
) -> str:
    """본문 로컬 번호 → 전역 번호 재작성 (순수 함수).

    로컬 n(등장 순서 i번째 고유 번호) ↔ cited_chunk_ids[i] ↔ 전역 번호.
    표기 형태((출처 n)·[n])는 그대로 두고 번호만 바꾸며, 매핑 없는 마커는 제거한다.
    차트 펜스의 source 필드도 같은 매핑으로 바꾼다 — 마커만 바꾸면 차트에 로컬
    번호가 그대로 노출된다(2026-09-04 정독 실측 6건).
    """
    if pool_chunk_ids:
        mapping = _local_to_global_pool(content, pool_chunk_ids, chunk_to_global)
    else:
        mapping = _local_to_global(content, cited_chunk_ids, chunk_to_global)
    out = renumber_chart_sources(renumber_marks(content, mapping), mapping)
    # 마커 상속 태그("(자료 Gg)")는 이미 전역 번호다 — 로컬 재번호를 거치지 않고
    # 여기서 (출처 g)로 되돌린다.
    return _tags_to_markers(out)


def citation_chunk_map(
    content: str,
    cited_chunk_ids: list[UUID],
    chunk_to_global: dict[UUID, int],
    pool_chunk_ids: list[str] | None = None,
) -> dict[int, list[UUID]]:
    """전역 번호 → 그 번호가 실제로 가리킨 청크들 (순수 함수).

    전역 번호는 자료(source) 단위라 한 자료의 서로 다른 청크가 같은 번호로 합쳐진다.
    그러면 재작성된 본문만 봐서는 "이 문장이 원문 어느 대목에서 나왔는지"를 되짚을 수
    없다(로컬 번호는 사라지고, 못 푼 마커는 삭제된다). 재작성과 같은 자리에서 매핑을
    떠 절 meta에 남긴다 — 이게 근거 추적의 유일한 원천이다.
    """
    out: dict[int, list[UUID]] = {}
    if pool_chunk_ids:
        for n in set(numbers_in_order(content)):
            if 1 <= n <= len(pool_chunk_ids):
                cid = UUID(pool_chunk_ids[n - 1])
                g = chunk_to_global.get(cid)
                if g is None:
                    continue
                bucket = out.setdefault(g, [])
                if cid not in bucket:
                    bucket.append(cid)
        return out
    for i, _n in enumerate(numbers_in_order(content)):
        if i >= len(cited_chunk_ids):
            break
        cid = cited_chunk_ids[i]
        g = chunk_to_global.get(cid)
        if g is None:
            continue
        bucket = out.setdefault(g, [])
        if cid not in bucket:
            bucket.append(cid)
    return out


async def _adopted_source_order(project_id: UUID) -> dict[UUID, int]:
    """채택 자료 source_id → 전역 번호(1부터, created_at 순)."""
    from sqlalchemy import select

    from src.db.models.project_source import ProjectSource
    from src.db.session import async_session_maker

    async with async_session_maker() as session:
        rows = (
            (
                await session.execute(
                    select(ProjectSource.id)
                    .where(
                        ProjectSource.project_id == project_id,
                        ProjectSource.is_included.is_(True),
                    )
                    .order_by(ProjectSource.created_at)
                )
            )
            .scalars()
            .all()
        )
    return {sid: i for i, sid in enumerate(rows, start=1)}


async def _chunk_source_map(chunk_ids: set[UUID]) -> dict[UUID, UUID]:
    """인용 청크 id → 원본 자료 id (source 없는 청크는 제외)."""
    if not chunk_ids:
        return {}
    from sqlalchemy import select

    from src.db.models.chunk import Chunk
    from src.db.session import async_session_maker

    async with async_session_maker() as session:
        rows = (
            await session.execute(select(Chunk.id, Chunk.source_id).where(Chunk.id.in_(chunk_ids)))
        ).all()
    return {cid: sid for cid, sid in rows if sid is not None}


async def build_chunk_to_global(project_id: UUID, chunk_ids: set[UUID]) -> dict[UUID, int]:
    """청크 id → 전역 출처 번호 매핑(조립·재작성 공용)."""
    source_order = await _adopted_source_order(project_id)
    chunk_source = await _chunk_source_map(chunk_ids)
    return {cid: source_order[sid] for cid, sid in chunk_source.items() if sid in source_order}


async def renumber_state(state: ProjectState) -> ProjectState:
    """선택 확정 초안 전체를 전역 번호로 재작성한 state를 돌려준다(조립 진입점)."""
    drafts = state.selected_drafts()
    all_chunk_ids = {cid for d in drafts for cid in d.cited_chunk_ids}
    # 풀 기반 매핑(정본 경로)은 인용 여부와 무관하게 풀의 모든 청크 번호를 풀 수
    # 있어야 한다 — cited만 모으면 "본문엔 있는데 cited 추출이 놓친" 번호가 삭제된다.
    for m in (state.section_meta or {}).values():
        for cs in m.get("pool_chunk_ids") or []:
            try:
                all_chunk_ids.add(UUID(cs))
            except (ValueError, TypeError):
                continue
    chunk_to_global = await build_chunk_to_global(state.project_id, all_chunk_ids)
    if not chunk_to_global:
        return state

    new_sets = []
    meta: dict[UUID, dict] = {}
    n_skipped = 0
    for cset in state.section_candidates:
        chosen = state.section_selections.get(cset.section_id)
        new_cands = []
        for cand in cset.candidates:
            if cand.candidate_id == chosen:
                cited = list(cand.draft.cited_chunk_ids)
                prior = dict(state.section_meta.get(cset.section_id) or {})
                if prior.get("citation_chunks"):
                    # 이미 전역 번호다 — citation_chunks는 재번호가 남기는 유일한 흔적이라
                    # 이게 있으면 그 본문은 이 함수(또는 재작성 저장)를 한 번 거쳤다.
                    # 다시 돌리면 전역 번호를 로컬로 읽어 인용이 통째로 뒤바뀐다
                    # (2026-09-08 E5: 미완성 게이트 뒤 재개 조립이 완성 절을 세 번 재번호).
                    n_skipped += 1
                    meta[cset.section_id] = prior
                    new_cands.append(cand)
                    continue
                # 풀 기반 매핑(정본): 로컬 n = 근거팩 n번째. 첫 등장 순서 규약은
                # 소거층의 줄 삭제에 밀려 절 전체가 오귀속됐다(2026-09-08 E3 실사고).
                pool = prior.get("pool_chunk_ids") or None
                # 매핑은 재작성 전 본문(로컬 번호) 기준으로만 뜰 수 있다 — 순서 주의.
                mapping = citation_chunk_map(
                    cand.draft.content, cited, chunk_to_global, pool_chunk_ids=pool
                )
                prior["citation_chunks"] = {
                    str(g): [str(c) for c in cids] for g, cids in sorted(mapping.items())
                }
                meta[cset.section_id] = prior
                renumbered = renumber_content(
                    cand.draft.content, cited, chunk_to_global, pool_chunk_ids=pool
                )
                # 조립은 본문이 최종 확정되는 단일 지점 — 여기서 작성 잔재를 결정적으로
                # 세정한다(출처 배정 메모·오염 마커·기형 callout·'본 파트').
                # 검출만 하면 사람이 지워야 한다(2026-08-15 검증런: 메모 13건+ 노출).
                cleaned, scrub_notes = scrub_leftovers(renumbered)
                if scrub_notes:
                    logger.info(
                        "assemble.scrubbed",
                        project_id=str(state.project_id),
                        section_id=str(cset.section_id),
                        notes=scrub_notes,
                    )
                new_draft = cand.draft.model_copy(update={"content": cleaned})
                cand = cand.model_copy(update={"draft": new_draft})
            new_cands.append(cand)
        new_sets.append(cset.model_copy(update={"candidates": new_cands}))
    logger.info(
        "citations.renumbered",
        project_id=str(state.project_id),
        n_chunks=len(chunk_to_global),
        n_already_global=n_skipped,
    )
    return state.model_copy(update={"section_candidates": new_sets}).with_section_meta(meta)


def lost_evidence_paragraphs(before: str, after: str) -> list[dict[str, object]]:
    """마커가 지워진 문단들 — [{"text": 새 문단, "n_markers": 잃은 개수}].

    **왜 문단인가**: 자료를 빼면 그 자료를 가리키던 마커가 본문에서 사라진다(위 계약).
    그 자리의 문장은 주장을 그대로 하면서 근거만 잃는다. 절 전체를 다시 쓰면 실측
    $0.4~$1.3인데, 근거를 잃은 문단만 고치면 블록 재작성 1콜로 끝난다 — 십수 배 싸다.
    화면이 "어디를 고치면 되는지" 짚어 주려면 그 자리를 지금 기록해 둬야 한다. 나중에는
    알 수 없다: 지워진 마커는 흔적을 남기지 않는다.

    문단은 화면의 블록 나눔(빈 줄 기준)과 같은 단위다. 마커만 빠지므로 문단 수와 순서는
    그대로라 자리끼리 맞대면 된다 — 어긋나면(다른 편집이 겹쳤다) 아무것도 기록하지
    않는다. 틀린 자리를 짚느니 안 짚는 게 낫다.
    """
    sep = "\n\n"  # 빈 줄 = 화면의 블록 경계
    old_paras = before.split(sep)
    new_paras = after.split(sep)
    if len(old_paras) != len(new_paras):
        return []
    out: list[dict[str, object]] = []
    for old, new in zip(old_paras, new_paras, strict=True):
        lost = len(numbers_in_order(old)) - len(numbers_in_order(new))
        if lost > 0 and new.strip():
            out.append({"text": new.strip(), "n_markers": lost})
    return out


async def rebase_global_numbers(session, project_id: UUID) -> int:
    """저장된 본문의 전역 인용 번호를 **현재 채택 순서**에 다시 맞춘다.

    전역 번호는 채택(is_included) 자료의 수집 순서라, 자료를 채택에서 빼면 그 뒤
    번호가 통째로 당겨진다. 본문 마커는 그대로 남으므로 **문서 전체 인용이 한 칸씩
    어긋난다** — 참고문헌은 다운로드 시점에 다시 매겨지는데 본문은 안 매겨져서다.
    완료 보고서에서 자료를 뺄 수 있게 되면서(2026-08-26) 실제로 도달 가능해진 경로다.

    renumber_content(로컬→전역)와 다르다: 저장된 본문은 **이미 전역**이라 그 함수를
    다시 돌리면 전역 번호를 로컬로 오독해 망가진다. 여기서는 meta["citation_chunks"]
    (전역 번호 → 그 번호가 가리킨 청크들)를 열쇠로 **전역→전역** 재매핑을 한다.
    그래서 몇 번을 돌려도 결과가 같다.

    제외된 자료를 가리키던 마커는 매핑이 없어 사라진다(core.citations.renumber 계약)
    — 뺀 자료를 계속 인용하는 것보다 낫다.

    돌려주는 값은 실제로 본문이 바뀐 절 수.
    """
    from sqlalchemy import select

    from src.db.models.chunk import Chunk
    from src.db.models.project_source import ProjectSource
    from src.db.models.section import Section

    rows = (
        (await session.execute(select(Section).where(Section.project_id == project_id)))
        .scalars()
        .all()
    )
    marked = [(r, (r.meta or {}).get("citation_chunks") or {}) for r in rows]
    all_chunks = {UUID(c) for _r, m in marked for cids in m.values() for c in cids}
    if not all_chunks:
        return 0
    # 전역 번호는 **주입된 세션으로** 센다 — build_chunk_to_global은 자체 세션을 열어
    # 같은 트랜잭션의 미커밋 변경(방금 뒤집은 is_included)을 못 본다(2026-08-26 실측:
    # 제외 직후 호출인데 번호가 그대로였다).
    order = {
        sid: i
        for i, (sid,) in enumerate(
            (
                await session.execute(
                    select(ProjectSource.id)
                    .where(
                        ProjectSource.project_id == project_id,
                        ProjectSource.is_included.is_(True),
                    )
                    .order_by(ProjectSource.created_at)
                )
            ).all(),
            start=1,
        )
    }
    chunk_source = dict(
        (
            await session.execute(select(Chunk.id, Chunk.source_id).where(Chunk.id.in_(all_chunks)))
        ).all()
    )
    chunk_to_global = {cid: order[sid] for cid, sid in chunk_source.items() if sid in order}

    changed = 0
    for row, cmap in marked:
        if not cmap:
            continue
        old_to_new: dict[int, int] = {}
        new_cmap: dict[str, list[str]] = {}
        for old_g, cids in cmap.items():
            new_g = next(
                (chunk_to_global[UUID(c)] for c in cids if UUID(c) in chunk_to_global), None
            )
            if new_g is None:  # 그 자료가 채택에서 빠졌다 — 마커를 지운다
                continue
            old_to_new[int(old_g)] = new_g
            new_cmap[str(new_g)] = list(dict.fromkeys(cids + new_cmap.get(str(new_g), [])))
        if old_to_new == {int(k): int(k) for k in cmap}:
            continue  # 번호가 그대로다
        content = renumber_marks(row.content or "", old_to_new)
        if content == (row.content or ""):
            continue
        lost = lost_evidence_paragraphs(row.content or "", content)
        meta = {**(row.meta or {}), "citation_chunks": new_cmap}
        if lost:
            # 앞서 잃은 자리와 합친다 — 두 번째 제외가 첫 번째 기록을 지우면 안 된다.
            prev = [p for p in (meta.get("evidence_lost") or []) if isinstance(p, dict)]
            seen = {str(p.get("text")) for p in prev}
            meta["evidence_lost"] = prev + [p for p in lost if str(p["text"]) not in seen]
        row.content = content
        row.meta = meta
        changed += 1
    if changed:
        logger.info("citations.rebased", project_id=str(project_id), n_sections=changed)
    return changed

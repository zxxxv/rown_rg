"""목차 저장 직후 낡은 절만 다시 리허설 — 판정이 지금 계획 지문과 맞는 절은 건너뛴다.

리허설은 첫 실행의 색인 직후에만 돌아, 완주 뒤 목차를 고치면 새 절·바뀐 절의 근거
충분성을 아무도 재지 않았다(2026-09-16 알츠하이머 실측: section_rehearsals 0행).
"""

from __future__ import annotations

from uuid import UUID, uuid4

from src.core.state import ProjectState
from src.core.types import SectionPlan
from src.services.retrieval.rehearsal import plan_fingerprint
from src.workflows import stages


def _plan(n: int, title: str, direction: str = "") -> SectionPlan:
    return SectionPlan(
        section_id=uuid4(),
        chapter_number=1,
        section_number=n,
        title=title,
        chapter_title="1장",
        direction=direction,
    )


def _wire(monkeypatch, *, chunked: set[UUID], rows: dict[UUID, dict]):
    calls: list[list[str]] = []

    async def _chunked(_pid: UUID) -> set[UUID]:
        return set(chunked)

    async def _version(_pid: UUID) -> int:
        return 3

    async def _bands(_pid: UUID, _version: int) -> dict[UUID, dict]:
        return rows

    async def _rehearse(state: ProjectState, *, quiet: bool = False) -> ProjectState:
        assert quiet is True  # 실행 중인 런이 아니다 — 스테퍼에 단계가 떠선 안 된다
        calls.append([f"{s.chapter_number}.{s.section_number}" for s in state.section_plan])
        return state

    monkeypatch.setattr(stages, "_chunked_source_ids", _chunked)
    monkeypatch.setattr(stages, "_rehearse", _rehearse)
    monkeypatch.setattr("src.services.retrieval.rehearsal.current_index_version", _version)
    monkeypatch.setattr("src.services.retrieval.rehearsal.load_rehearsal_bands", _bands)
    return calls


async def test_only_stale_sections_are_rehearsed(monkeypatch) -> None:
    fresh, changed, new = _plan(1, "현황"), _plan(2, "과제", "옛 방향"), _plan(3, "새 절")
    rows = {
        fresh.section_id: {"band": "ok", "plan_hash": plan_fingerprint(fresh)},
        # 목차에서 방향을 고친 절 — 저장된 지문이 지금 계획과 다르다
        changed.section_id: {"band": "ok", "plan_hash": "stale-hash"},
    }
    calls = _wire(monkeypatch, chunked={uuid4()}, rows=rows)
    state = ProjectState(user_id=uuid4(), topic="주제", section_plan=[fresh, changed, new])

    rehearsed = await stages.rehearse_stale_sections(state)

    assert rehearsed == ["1.2", "1.3"]
    assert calls == [["1.2", "1.3"]]


async def test_nothing_stale_runs_nothing(monkeypatch) -> None:
    fresh = _plan(1, "현황")
    rows = {fresh.section_id: {"band": "ok", "plan_hash": plan_fingerprint(fresh)}}
    calls = _wire(monkeypatch, chunked={uuid4()}, rows=rows)
    state = ProjectState(user_id=uuid4(), topic="주제", section_plan=[fresh])

    assert await stages.rehearse_stale_sections(state) == []
    assert calls == []


async def test_project_without_chunks_is_skipped(monkeypatch) -> None:
    """첫 실행 전(청크 0)은 전부 공백으로 떠 소음이다 — 재지 않는다."""
    new = _plan(1, "새 절")
    calls = _wire(monkeypatch, chunked=set(), rows={})
    state = ProjectState(user_id=uuid4(), topic="주제", section_plan=[new])

    assert await stages.rehearse_stale_sections(state) == []
    assert calls == []

"""작성 루프의 필수 산출물 게이트 — 없으면 1회 보강 재생성, 덜 빠진 쪽만 채택, 남으면 meta.

2026-09-16 SWOT 절 실측: 페르소나가 요구한 TOWS 표·이슈 트리·소결이 전부 없었는데
어느 단계도 확인하지 않았다. 게이트는 키포인트 환송과 같은 모양(결정적, 1회)이다.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from src.clients.llm.base import CompletionRequest, CompletionResponse
from src.core.config import settings
from src.core.state import ProjectState
from src.core.types import RetrievedChunk, SectionPlan
from src.workflows.write_loop import run_write_loop

_FILLER = "혈액 기반 바이오마커 시장의 구조와 경쟁 환경을 근거와 함께 서술하는 본문 문장이다. "


class _SeqClient:
    """호출 순서대로 다른 본문을 돌려주는 가짜 LLM — 첫 본문은 산출물이 빠지고, 둘째는 채운다."""

    def __init__(self, texts: list[str]) -> None:
        self._texts = texts
        self.calls: list[CompletionRequest] = []

    async def complete(self, request: CompletionRequest) -> CompletionResponse:
        text = self._texts[min(len(self.calls), len(self._texts) - 1)]
        self.calls.append(request)
        return CompletionResponse(
            content=text, input_tokens=1, output_tokens=1, model=request.model, stop_reason="stop"
        )


def _without_outputs() -> str:
    return (
        "□ 기술 차별성 기반 강점\n- "
        + _FILLER * 12
        + "\n\n□ 임상 데이터 부재 약점\n- "
        + _FILLER * 12
        + "\n\n□ 시장 성장 기회\n- "
        + _FILLER * 12
        + "\n\n□ 경쟁 심화 위협\n- "
        + _FILLER * 12
        + "\n"
    )


def _with_outputs() -> str:
    return (
        _without_outputs()
        + "\n□ Cross-SWOT(TOWS) 교차 전략\n표: TOWS 전략 매트릭스\n"
        + "| SO | ST |\n|---|---|\n| a | b |\n"
        + "\n□ 핵심 이슈 트리\n- "
        + _FILLER * 4
        + "\n\n□ 소결\n- "
        + _FILLER * 4
        + "\n"
    )


@pytest.fixture(autouse=True)
def _flat(monkeypatch):
    monkeypatch.setattr(settings, "write_cumulative_context", False)
    monkeypatch.setattr(settings, "write_narrative_chain", "off")
    monkeypatch.setattr(settings, "write_outputs_retry", True)


def _plan() -> SectionPlan:
    return SectionPlan(
        chapter_number=4,
        section_number=1,
        title="SWOT 분석",
        chapter_title="4장",
        analysts=["SWOT분석"],
    )


async def _run(client: _SeqClient) -> tuple[SectionPlan, ProjectState]:
    plan = _plan()
    state = ProjectState(user_id=uuid4(), topic="주제", section_plan=[plan])

    async def retrieve(_section):
        return [
            RetrievedChunk(chunk_id=uuid4(), source_id=uuid4(), content="근거 " * 80, score=0.9)
        ]

    return plan, await run_write_loop(state, retrieve=retrieve, client=client, n=1)


async def test_missing_outputs_trigger_one_retry_and_the_better_draft_wins() -> None:
    client = _SeqClient([_without_outputs(), _with_outputs()])
    plan, result = await _run(client)
    draft = result.section_candidates[0].candidates[0].draft
    assert "TOWS" in draft.content and "소결" in draft.content
    meta = result.section_meta[plan.section_id]
    assert any("TOWS" in n for n in meta["outputs_retried"])
    assert "outputs_missing" not in meta
    # 보강 콜의 지시에 빠진 산출물 이름이 실린다
    joined = " ".join(m.content for m in client.calls[1].messages)
    assert "필수 산출물" in joined and "TOWS" in joined


async def test_still_missing_after_retry_is_recorded_not_hidden() -> None:
    client = _SeqClient([_without_outputs(), _without_outputs()])
    plan, result = await _run(client)
    meta = result.section_meta[plan.section_id]
    assert any("TOWS" in n for n in meta["outputs_missing"])
    assert len(client.calls) == 2  # 1회만 재시도


async def test_gate_off_when_disabled(monkeypatch) -> None:
    monkeypatch.setattr(settings, "write_outputs_retry", False)
    client = _SeqClient([_without_outputs(), _with_outputs()])
    plan, result = await _run(client)
    assert len(client.calls) == 1
    assert "outputs_missing" not in result.section_meta[plan.section_id]

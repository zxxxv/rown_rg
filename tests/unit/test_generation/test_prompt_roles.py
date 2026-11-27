"""근거 라벨의 자료 역할 표기 — 이전 판 보고서의 절 번호가 우리 목차로 옮겨 오지 않게."""

from __future__ import annotations

from uuid import uuid4

from src.core.types import RetrievedChunk, SectionPlan
from src.services.generation.candidates import _build_prompt, _source_label


def _chunk(role: str, title: str) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=uuid4(),
        source_id=uuid4(),
        content="4.1절 사업성 분석에 정량 근거가 부족하다",
        score=0.9,
        source_title=title,
        source_role=role,
    )


def test_prior_draft_label_warns_about_section_numbers() -> None:
    label = _source_label(_chunk("prior_draft", "보고서 v1"))
    assert "이전 판 보고서" in label and "절 번호" in label
    assert "이전 판" not in _source_label(_chunk("primary", "시장 보고서"))


def test_prompt_carries_the_role_note_per_chunk() -> None:
    plan = SectionPlan(chapter_number=4, section_number=1, title="SWOT 분석", chapter_title="4장")
    prompt = _build_prompt(plan, [_chunk("primary", "시장 보고서"), _chunk("prior_draft", "v1")])
    assert prompt.count("이전 판 보고서") == 1

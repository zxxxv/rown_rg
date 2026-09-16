"""자료 역할 — 이전 판 보고서·검토 의견서를 1차 자료와 갈라 쓴다(2026-09-16 자기 인용 38%)."""

from __future__ import annotations

from uuid import uuid4

from src.core.source_roles import (
    cap_prior_draft,
    infer_role_from_filename,
    partition_review_memos,
    prompt_note_for_role,
    review_memo_note,
    role_of_meta,
)
from src.core.types import RetrievedChunk


def _chunk(
    role: str = "primary", content: str = "본문", *, summary: bool = False
) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=uuid4(),
        source_id=uuid4(),
        content=content,
        score=0.9,
        source_role=role,
        is_summary=summary,
    )


class TestInfer:
    def test_review_memo_from_filename(self) -> None:
        assert infer_role_from_filename("260813 보고서_수정보완_의견서.docx") == "review_memo"
        assert infer_role_from_filename("Review comments on draft.pdf") == "review_memo"

    def test_prior_draft_from_version_markers(self) -> None:
        assert infer_role_from_filename("260813_혈장전사체_알츠하이머_보고서_v1_수정본.hwpx") == (
            "prior_draft"
        )
        assert infer_role_from_filename("사업계획 초안.pdf") == "prior_draft"

    def test_primary_sources_are_not_tagged(self) -> None:
        assert infer_role_from_filename("대한민국 치매현황 2024.pdf") is None
        assert infer_role_from_filename("RE100 Annual Report FY2024-25.pdf") is None
        # 'v'가 낱말 안에 있는 것은 판 표기가 아니다
        assert infer_role_from_filename("innovation_review_2024.pdf") == "review_memo"
        assert infer_role_from_filename("investment_2024.pdf") is None

    def test_role_of_meta_defaults_and_rejects_unknown(self) -> None:
        assert role_of_meta(None) == "primary"
        assert role_of_meta({"role": "prior_draft"}) == "prior_draft"
        assert role_of_meta({"role": "garbage"}) == "primary"


class TestPack:
    def test_review_memos_leave_the_pack_and_become_a_note(self) -> None:
        memo = _chunk("review_memo", "4.1절에 기술성 분석을 신규 구성하라")
        chunks = [_chunk(), memo, _chunk()]
        kept, memos = partition_review_memos(chunks)
        assert memos == [memo] and len(kept) == 2
        note = review_memo_note(memos)
        assert "인용 마커를 달지" in note and "기술성 분석" in note
        assert review_memo_note([]) == ""

    def test_prior_draft_is_capped_by_share_but_keeps_a_minimum(self) -> None:
        chunks = [_chunk("prior_draft") for _ in range(6)] + [_chunk() for _ in range(4)]
        kept = cap_prior_draft(chunks)  # 10건의 30% = 3
        assert sum(1 for c in kept if c.source_role == "prior_draft") == 3
        assert sum(1 for c in kept if c.source_role == "primary") == 4
        small = [_chunk("prior_draft"), _chunk("prior_draft"), _chunk("prior_draft"), _chunk()]
        assert sum(1 for c in cap_prior_draft(small) if c.source_role == "prior_draft") == 2

    def test_summaries_are_untouched(self) -> None:
        chunks = [_chunk("prior_draft", summary=True), _chunk("prior_draft"), _chunk()]
        kept = cap_prior_draft(chunks)
        assert any(c.is_summary for c in kept)

    def test_prompt_note(self) -> None:
        assert prompt_note_for_role("primary") == ""
        assert "절 번호" in prompt_note_for_role("prior_draft")

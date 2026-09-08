"""누적 전달(cumulative) 순수 부품 — 메모 소거·먼 절 요지·출력 예약."""

from __future__ import annotations

from src.services.generation.cumulative import (
    MAX_RESERVED_OUTPUT_TOKENS,
    MIN_RESERVED_OUTPUT_TOKENS,
    far_digest,
    reserved_output_tokens,
    strip_avoidance_memos,
)


class TestStripAvoidanceMemos:
    def test_removes_real_e2_memos(self):
        """E2 정독 실측 무늬 3종이 괄호째 지워지고 실물이 반환된다."""
        text = (
            "수요는 5건으로 집계됨(출처 7 미해당 — 출처 9 기준 서술은 아래 항목 참조). "
            "지원책이 병행됨(출처 12에 해당하지 않음 — 아래 항목으로 대체). "
            "인증 기반이 구축됨(출처 8 미포함, 산업 표준 기준)."
        )
        out, removed = strip_avoidance_memos(text)
        assert len(removed) == 3
        assert "미해당" not in out and "해당하지 않음" not in out and "미포함" not in out
        assert "수요는 5건으로 집계됨" in out and "인증 기반이 구축됨" in out

    def test_keeps_legit_parentheticals(self):
        """정상 괄호(출처 표기·병기·부연)는 손대지 않는다 - 정밀 우선."""
        text = (
            "조강 생산은 6,700만 톤임(출처 3). 고로(blast furnace)의 재라이닝 주기는"
            " 15~20년임(출처 5, 7). 스코프(Scope 3) 배출은 별도 집계됨."
        )
        out, removed = strip_avoidance_memos(text)
        assert removed == []
        assert out == text


class TestFarDigest:
    def test_lists_labels_with_digest(self):
        note = far_digest([("1.1", "현황", "다룬 것: CBAM 정량"), ("1.2", "과제", "")])
        assert "요지만 싣는다" in note
        assert "- 1.1 현황 — 다룬 것: CBAM 정량" in note
        assert "- 1.2 과제" in note and "- 1.2 과제 —" not in note

    def test_empty(self):
        assert far_digest([]) == ""


class TestReservedOutput:
    def test_clamped_between_floor_and_cap(self):
        assert reserved_output_tokens(0) == MIN_RESERVED_OUTPUT_TOKENS
        assert reserved_output_tokens(2_250) == MIN_RESERVED_OUTPUT_TOKENS  # 통상 파트 목표
        assert reserved_output_tokens(999_999) == MAX_RESERVED_OUTPUT_TOKENS


class TestInheritMarkers:
    def test_local_markers_become_global_tags(self):
        from uuid import uuid4

        from src.services.generation.cumulative import CUMULATIVE_INTRO, inherit_markers

        c1, c2 = uuid4(), uuid4()
        text = "고로 비중 68%(출처 2) 그리고 규정 서술[1]과 (출처 1, 2) 병기(출처 9)"
        out = inherit_markers(text, [str(c1), str(c2)], {c1: 7, c2: 31})
        assert "(자료 G31)" in out and "(자료 G7)" in out and "(자료 G7, G31)" in out
        assert "(출처" not in out and "[1]" not in out
        assert "(자료 Gn)" in CUMULATIVE_INTRO and "그대로 옮겨 적어라" in CUMULATIVE_INTRO

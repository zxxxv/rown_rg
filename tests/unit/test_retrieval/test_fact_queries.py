"""핵심 포인트 수치 사실 → 질의·커버리지(2026-09-06 철강 4장 실사고의 처방)."""

from __future__ import annotations

from uuid import uuid4

from src.core.types import RetrievedChunk, SectionPlan
from src.services.retrieval.fact_queries import (
    describe_uncovered,
    extract_facts,
    fact_queries,
    uncovered_facts,
)

POINT_STEEL = (
    "수소환원제철 전환기의 감축수단 공백 — HyREX 30만톤 실증설비 '30년 기술검증·"
    "'50년 고로 7기 전환, 광양 250만톤 전기로 '26.6 가동, "
    "당진 전기로-고로 복합공정 1단계 등 업계 전환 일정을 제시"
)
POINT_TRADE = (
    "통상 3중 압박의 동시 현실화 — CBAM 확정기 진입('26.1.1)과 첫 분기 인증서 가격 "
    "CO2톤당 75.36유로('26.4 확정), EU 철강 TRQ 시행('26.7.1, 30개 품목, "
    "무관세 3,382만톤→1,835만톤·46% 축소, 한국 국별쿼터 207.3만톤)"
)


def _chunk(text: str) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=uuid4(),
        source_id=uuid4(),
        content=text,
        score=0.5,
        source_title="s",
        chunk_index=0,
    )


class TestExtract:
    def test_numbers_with_units_become_facts_with_surrounding_words(self):
        queries = [f.query for f in extract_facts([POINT_STEEL])]
        assert any("고로 7기" in q for q in queries)
        assert any("30만톤" in q for q in queries)
        assert any("250만톤" in q for q in queries)

    def test_years_and_citation_markers_are_not_facts(self):
        assert extract_facts(["'26년 시행 예정(출처 12) 제23조에 따라 지정, '26.6 가동"]) == []

    def test_dedup_across_points(self):
        facts = extract_facts([POINT_TRADE, POINT_TRADE])
        keys = [f.key for f in facts]
        assert len(keys) == len(set(keys))
        assert any(f.number == "207.3" for f in facts)


class TestQueries:
    def test_specific_numbers_come_first_and_stay_short(self):
        qs = fact_queries([POINT_TRADE, POINT_STEEL])
        assert qs, "질의가 나와야 한다"
        assert "75.36유로" in qs[0] or "207.3만톤" in qs[0]
        assert all(len(q) <= 48 for q in qs)

    def test_limit(self):
        assert len(fact_queries([POINT_TRADE, POINT_STEEL], limit=2)) == 2

    def test_no_numbers_no_queries(self):
        assert fact_queries(["정책 방향과 법적 근거를 정리"]) == []


class TestCoverage:
    def _plan(self) -> SectionPlan:
        return SectionPlan(
            section_id=uuid4(),
            chapter_number=4,
            section_number=1,
            title="문제 정의",
            direction="",
            key_points=[POINT_STEEL],
        )

    def test_uncovered_when_pool_lacks_the_number(self):
        pool = [_chunk("현 고로 12기를 수소환원제철 15기로 전환할 예정이다.")]
        missing = uncovered_facts(self._plan(), pool)
        assert any(f.number == "7" and f.unit == "기" for f in missing)

    def test_covered_when_a_chunk_carries_the_number(self):
        pool = [
            _chunk("2050년까지 포항·광양의 기존 고로 7기를 모두 수소환원제철로 전환한다."),
            _chunk("연산 30만톤 규모의 HyREX 실증설비"),
        ]
        missing = uncovered_facts(self._plan(), pool)
        assert not any(f.number == "7" for f in missing)

    def test_describe(self):
        text = describe_uncovered(uncovered_facts(self._plan(), []))
        assert text.startswith("핵심 포인트의 수치")
        assert "고로 7기" in text

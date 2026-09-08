"""자료 요구 명세 — 요구 도출·충족 판정·편중 실측 단위 테스트.

철강 3대 병리(특허 0건·2026 수치 0건·코퍼스 86% 한 자료)가 개수 판정만으로는
전부 ok로 통과했다. 여기 테스트는 그 셋이 각각 잡히는지를 고정한다.
"""

from uuid import uuid4

from src.core.clock import now
from src.core.types import RetrievedChunk, SectionPlan
from src.services.retrieval.requirements import (
    TYPE_LAW,
    TYPE_PATENT,
    TYPE_RECENT,
    TYPE_STAT,
    concentration,
    missing_types,
    required_types,
    satisfied_types,
)


def _section(title="절", direction="", key_points=None, analysts=None) -> SectionPlan:
    return SectionPlan(
        section_id=uuid4(),
        chapter_number=4,
        section_number=3,
        chapter_title="기술 분석",
        title=title,
        direction=direction,
        key_points=key_points or [],
        analysts=analysts or [],
    )


def _chunk(content: str, *, source_id=None, is_summary=False, title="자료") -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=uuid4(),
        source_id=source_id or uuid4(),
        content=content,
        score=0.9,
        source_title=title,
        is_summary=is_summary,
    )


class TestRequiredTypes:
    def test_patent_analyst_requires_patent_data(self):
        """'특허분석'을 배정했다는 것은 특허 데이터가 있어야 한다는 뜻이다."""
        assert TYPE_PATENT in required_types(_section(analysts=["특허분석"]))

    def test_market_analyst_requires_stats_and_recency(self):
        wanted = required_types(_section(analysts=["시장분석"]))
        assert TYPE_STAT in wanted
        assert TYPE_RECENT in wanted  # 수치를 쓰는 절은 최신성도 요구된다

    def test_direction_text_triggers_requirement(self):
        wanted = required_types(_section(direction="국내 시장 규모와 성장 추이를 제시"))
        assert TYPE_STAT in wanted

    def test_law_keywords_require_legal_basis(self):
        assert TYPE_LAW in required_types(_section(title="관련 법령·제도 현황"))

    def test_plain_narrative_section_requires_nothing(self):
        assert required_types(_section(title="추진 배경", direction="문제의식을 정리")) == []


class TestSatisfiedTypes:
    def test_numbers_with_units_count_as_stats(self):
        chunks = [
            _chunk("조강 생산량은 6,800만 톤이다"),
            _chunk("점유율 12.4%"),
            _chunk("3조원 투자"),
        ]
        assert TYPE_STAT in satisfied_types(chunks)

    def test_bare_numbers_are_not_stats(self):
        """절 번호·목차 번호가 통계로 둔갑하면 안 된다."""
        chunks = [_chunk("4.3 기술 분석"), _chunk("제2절 참조"), _chunk("항목 5 참고")]
        assert TYPE_STAT not in satisfied_types(chunks)

    def test_patent_needs_both_vocabulary_and_numbers(self):
        with_data = [_chunk("특허 출원 1,240건"), _chunk("IPC C21B 기준 320건 등록")]
        assert TYPE_PATENT in satisfied_types(with_data)
        prose_only = [_chunk("특허 전략이 중요하다"), _chunk("지식재산 확보가 관건")]
        assert TYPE_PATENT not in satisfied_types(prose_only)

    def test_recent_requires_a_recent_year_with_a_number(self):
        year = now().year
        assert TYPE_RECENT in satisfied_types([_chunk(f"{year}년 생산량 900만 톤")])
        assert TYPE_RECENT not in satisfied_types([_chunk("2018년 생산량 900만 톤")])

    def test_law_detected_from_article_reference(self):
        assert TYPE_LAW in satisfied_types([_chunk("탄소중립기본법 제12조에 따라")])

    def test_summary_chunks_do_not_satisfy(self):
        """RAPTOR 요약은 인용 풀 밖이라 근거가 될 수 없다."""
        chunks = [_chunk("출원 1,240건", is_summary=True) for _ in range(4)]
        assert satisfied_types(chunks) == []


class TestMissingTypes:
    def test_patent_section_without_patent_data_is_caught(self):
        """철강 4.3 재현 — 근거는 많은데 특허 통계가 0건인 특허분석 절."""
        section = _section(analysts=["특허분석"])
        chunks = [_chunk(f"수소환원제철 기술 개발이 진행 중이다 ({i})") for i in range(20)]
        assert TYPE_PATENT in missing_types(section, chunks)

    def test_satisfied_section_reports_nothing(self):
        year = now().year
        section = _section(analysts=["특허분석"])
        chunks = [
            _chunk(f"{year}년 특허 출원 1,240건"),
            _chunk("IPC 기준 등록 320건"),
            _chunk("투자 3조원"),
        ]
        assert missing_types(section, chunks) == []

    def test_stale_numbers_flag_recency_gap(self):
        """2024년 자료만 20청크 — 개수 판정은 통과하지만 최신성은 공백이다."""
        section = _section(direction="시장 규모 추이")
        chunks = [_chunk(f"2019년 매출 {i}억원") for i in range(20)]
        assert TYPE_RECENT in missing_types(section, chunks)


class TestConcentration:
    def test_single_source_dominance_is_flagged(self):
        """철강 4장 재현 — 코퍼스의 86%가 자료 1건."""
        dominant = uuid4()
        chunks = [_chunk("본문", source_id=dominant, title="예타 보고서") for _ in range(12)]
        chunks += [_chunk("본문", source_id=uuid4()) for _ in range(2)]
        result = concentration(chunks)
        assert result["concentrated"] is True
        assert result["share"] > 0.5
        assert result["top_title"] == "예타 보고서"

    def test_spread_pack_is_not_flagged(self):
        chunks = [_chunk("본문", source_id=uuid4()) for _ in range(12)]
        assert concentration(chunks)["concentrated"] is False

    def test_tiny_pack_is_not_judged(self):
        """자료 2건짜리 프로젝트의 편중 경고는 사실이지만 조치할 수 없다."""
        only = uuid4()
        chunks = [_chunk("본문", source_id=only) for _ in range(3)]
        assert concentration(chunks)["concentrated"] is False

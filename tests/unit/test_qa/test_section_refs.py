"""절 참조 정합성 — 옛 목차의 절 번호를 옮긴 문장을 잡고, 정상 참조는 건드리지 않는다."""

from __future__ import annotations

from src.services.qa.section_refs import outline_labels, section_ref_issues

_LABELS = {
    "1.1": "국내외 진단 시장성 분석",
    "2.1": "알츠하이머 치매 진단 시장 국내 현황",
    "3.1": "차세대 진단 기술 동향",
    "3.2": "글로벌 R&D 투자 방향 및 주요 최신 기술 이슈",
    "4.1": "SWOT 분석 (강점, 약점, 기회, 위협 요인)",
    "4.3": "리스크 요인 분석",
    "5.1": "단기/중장기 R&D 및 사업화 로드맵",
}


class TestMismatch:
    def test_old_outline_titles_are_flagged(self) -> None:
        text = (
            "- 국내 식약처 허가 현황 데이터는 4.1절이 수행할 사업성 분석(시장성·기술성·수익성) 및"
            " 5.1절이 검토할 해외 파트너링 대상 기업 선정의 기초 자료로 활용될 수 있음(출처 18)\n"
            "4.1절의 기술성 분석에서는 이 절에서 확인된 격차를 다룬다.\n"
        )
        issues = section_ref_issues(text, _LABELS)
        assert any(
            "4.1절 참조가 '이 수행할 사업성 분석'" in i or "사업성 분석" in i for i in issues
        )
        assert any("기술성 분석" in i for i in issues)
        assert not any("5.1" in i for i in issues)  # '검토할 해외 파트너링'은 주제구가 아니다

    def test_missing_section_is_flagged(self) -> None:
        assert section_ref_issues("자세한 내용은 6.2절 참조.", _LABELS) == [
            "6.2절 참조 — 지금 목차에 6.2절이 없음"
        ]

    def test_dedup_per_label_and_core(self) -> None:
        text = "4.1절 기술성 분석에 따르면… 다시 4.1절 기술성 분석은…"
        assert len(section_ref_issues(text, _LABELS)) == 1


class TestBenign:
    def test_matching_titles_pass(self) -> None:
        text = (
            "4.1절 약점 분석에서 확인된 바와 같이 리스크 관리 체계가 없다.\n"
            "4.3절 리스크 요인 분석은 세 축으로 나눈다. 5.1절 사업화 로드맵을 참조.\n"
            "1.1절 시장성 분석의 수치를 받는다."
        )
        assert section_ref_issues(text, _LABELS) == []

    def test_narrative_references_are_not_title_claims(self) -> None:
        text = (
            "□ 4.1절이 확인한 기술 차별성과 시장 성장 동인을 바탕으로 수익 모델을 검토한다.\n"
            "- 4.1절이 약점·위협 요인으로 식별한 임상 데이터 리스크는 이 절에서 다룬다.\n"
            "3.2절에서 정리한 정부 R&D 투자 방향은 4.1절 강점 근거가 된다."
        )
        assert section_ref_issues(text, _LABELS) == []

    def test_descriptions_of_a_sections_output_pass(self) -> None:
        """'N절이 정리한 …'처럼 절의 산출을 서술한 긴 구는 제목 인용이 아니다(실측 4건)."""
        text = (
            "2.1절이 정리한 경쟁사 제품 목록·규제 인증 현황과 3.1절이 도출한 차세대 기술 성숙도"
            " 평가를 받는다. 1.1절에서 확인한 바와 같이 글로벌 알츠하이머 진단 시장은 성장한다."
            " 4.3절이 확정한 리스크 매트릭스에서 신의료기술평가 장기화가 최상위다."
        )
        assert section_ref_issues(text, _LABELS) == []

    def test_decimal_numbers_are_not_references(self) -> None:
        assert section_ref_issues("성장률 4.1절대치가 아니라 4.1% 수준", _LABELS) == []


def test_outline_labels_are_positional() -> None:
    chapters = [
        {"title": "1장", "sections": [{"title": "가"}, {"title": "나"}]},
        {"title": "2장", "sections": [{"title": "다"}]},
    ]
    assert outline_labels(chapters) == {"1.1": "가", "1.2": "나", "2.1": "다"}

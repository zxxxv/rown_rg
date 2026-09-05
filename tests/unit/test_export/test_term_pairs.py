"""용어 병기 접기 — 문서 전체에서 첫 등장만 남긴다(2026-09-06 사용자 결정)."""

from __future__ import annotations

from src.services.export.term_pairs import collapse_term_pairs, count_pairs


class TestCollapse:
    def test_second_mention_across_sections_keeps_korean_only(self):
        a = "□ 탄소국경조정제도(CBAM)는 2026년 확정기에 들어감(출처 3)\n"
        b = "ㅇ 탄소국경조정제도(CBAM) 인증서 가격은 분기별로 공표됨(출처 5)\n"
        got = collapse_term_pairs([a, b])
        assert got[0] == a
        assert got[1] == "ㅇ 탄소국경조정제도 인증서 가격은 분기별로 공표됨(출처 5)\n"

    def test_second_mention_within_a_section_is_folded(self):
        text = "ㅇ 수소환원제철(HyREX) 실증\n\nㅇ 수소환원제철(HyREX) 상용화는 '50년\n"
        got = collapse_term_pairs([text])[0]
        assert got.count("(HyREX)") == 1
        assert "수소환원제철 상용화" in got

    def test_different_original_for_same_korean_is_kept(self):
        # 표기 요동의 증거는 지우지 않는다 — 대조 검사가 본다.
        text = "ㅇ 에너지속성인증서(EAC)\n\nㅇ 에너지속성인증서(Energy Attribute Certificate)\n"
        assert count_pairs(collapse_term_pairs([text])) == 2

    def test_table_header_and_heading_are_left_alone_but_count_as_seen(self):
        text = (
            "## 배출권거래제(ETS) 현황\n\n"
            "| 구분 | 배출권거래제(ETS) |\n|---|---|\n| 한국 | 배출권거래제(ETS) 4기 |\n\n"
            "ㅇ 배출권거래제(ETS)의 무상할당 비율\n"
        )
        got = collapse_term_pairs([text])[0]
        assert got.startswith("## 배출권거래제(ETS) 현황")
        assert "| 구분 | 배출권거래제(ETS) |" in got
        assert "| 한국 | 배출권거래제 4기 |" in got
        assert "ㅇ 배출권거래제의 무상할당 비율" in got

    def test_chart_fence_is_untouched(self):
        text = (
            "ㅇ 탄소국경조정제도(CBAM) 개요\n\n"
            "```chart\ntype: bar\ntable: |\n  | 항목 | 탄소국경조정제도(CBAM) |\n```\n"
        )
        got = collapse_term_pairs([text])[0]
        assert got.count("(CBAM)") == 2

    def test_citations_and_units_are_not_pairs(self):
        text = "ㅇ 부담액 3,400억 원(출처 3)\n(단위: 백만 원)\n소요예산(안)\n"
        assert collapse_term_pairs([text])[0] == text


class TestKeyNormalization:
    """실측: 채굴 문법의 ko가 앞말을 물고 와 문장마다 키가 달라졌다(9회 중 1회만 접힘)."""

    def test_leading_words_do_not_change_the_key(self):
        a = "ㅇ 목표 기술성숙도(Technology Readiness Level, TRL) 7 수준\n"
        b = "- 수요조사에서 확인된 제안은 기술성숙도(Technology Readiness Level, TRL) 3~5 수준\n"
        got = collapse_term_pairs([a, b])
        assert got[1] == "- 수요조사에서 확인된 제안은 기술성숙도 3~5 수준\n"

    def test_abbreviation_after_full_form_is_folded(self):
        a = "ㅇ 기술성숙도(Technology Readiness Level, TRL) 정의\n"
        b = "ㅇ 목표 기술성숙도(TRL)는 7\n"
        assert collapse_term_pairs([a, b])[1] == "ㅇ 목표 기술성숙도는 7\n"

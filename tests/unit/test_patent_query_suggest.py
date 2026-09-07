"""특허 검색어 도출 — 보고서 제목이 검색을 죽이는 문제의 방어선.

2026-09-06 실호출 실측(KIPRIS 자유검색, 2024년 출원):

    수소환원제철                       266건
    탄소중립 철강                      139건
    철강산업 탄소중립 대응 방안 연구      10건
    수소환원제철 기술개발 동향 분석        0건   ← 보고서 제목을 그대로 쓰면 전멸

자유검색이 단어를 AND로 묶기 때문이다. 그래서 제목이 아니라 **핵심 기술 용어**를
뽑아야 하고, LLM이 지시를 어겨도 코드가 잘라낸다.
"""

from src.services.research.patents.cpc import (
    MAX_KEYWORD_TOKENS,
    keyword_from_topic,
    normalize_keyword,
    parse_cpc_codes,
)


class TestNormalizeKeyword:
    def test_strips_report_vocabulary(self):
        assert normalize_keyword("수소환원제철 기술개발 동향 분석") == "수소환원제철"

    def test_caps_token_count(self):
        """3단어부터 AND 매칭이 0으로 수렴한다 — 상한을 코드가 강제한다."""
        assert len(normalize_keyword("가나 다라 마바 사아").split()) <= MAX_KEYWORD_TOKENS

    def test_keeps_two_word_technical_terms(self):
        assert normalize_keyword("탄소중립 철강") == "탄소중립 철강"

    def test_all_report_words_falls_back_to_original(self):
        """전부 걸러지면 빈 문자열을 주는 대신 원문에서 상한만큼 남긴다."""
        assert normalize_keyword("동향 분석") != ""


class TestKeywordFromTopic:
    def test_picks_longest_technical_token(self):
        """한국어 기술 용어는 합성어라 길수록 구체적이다."""
        assert keyword_from_topic("수소환원제철 기술개발 동향 분석") == "수소환원제철"

    def test_drops_report_words_before_choosing(self):
        assert keyword_from_topic("철강산업 탄소중립 대응 방안 연구") in {"철강산업", "탄소중립"}

    def test_handles_punctuation_and_empty(self):
        assert keyword_from_topic("EU CBAM 대응 방안") == "CBAM"
        assert keyword_from_topic("") == ""


class TestCpcParsing:
    def test_extracts_valid_subclasses_only(self):
        assert parse_cpc_codes('{"cpc": ["C21B", "H01M"], "keyword": "수소환원제철"}') == [
            "C21B",
            "H01M",
        ]

    def test_garbage_returns_empty(self):
        assert parse_cpc_codes("잘 모르겠습니다") == []

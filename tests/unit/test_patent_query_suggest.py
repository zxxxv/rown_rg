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
    _clean_expression,
    _is_balanced,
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


class TestSearchExpressions:
    """연산자를 쓴 검색식은 자르지 않는다(2026-09-07 실측).

    KIPRIS는 `*`(AND) `+`(OR) `!`(NOT) `()` 절단 `""`를 받는다. 담당자가 짠 검색식을
    2토큰으로 자르면 괄호가 깨진 채로 API에 간다.
    """

    def test_expression_survives_untouched(self):
        expr = "(수소환원제철+수소환원)*철강"
        assert normalize_keyword(expr) == expr

    def test_spaced_expression_is_not_truncated(self):
        """공백이 섞여도 연산자가 보이면 손대지 않는다 - 자르면 식이 깨진다."""
        expr = "수소환원제철 + 수소환원 * 철강"
        assert normalize_keyword(expr) == expr

    def test_report_words_are_kept_inside_an_expression(self):
        """검색식 안의 말은 사람이 고른 것이라 어휘 필터를 적용하지 않는다."""
        assert normalize_keyword('"기술개발"*수소환원제철') == '"기술개발"*수소환원제철'

    def test_truncation_suffix_is_kept(self):
        assert normalize_keyword("수소환원*") == "수소환원*"

    def test_plain_keywords_are_still_capped(self):
        """연산자가 없으면 종전대로 - AND 나열은 3단어부터 0건으로 수렴한다."""
        assert normalize_keyword("수소환원제철 기술개발 동향 분석") == "수소환원제철"


class TestExpressionCleaning:
    """LLM이 준 검색식은 **자르지 말고 버린다**(2026-09-07 실측).

    깨진 식은 KIPRIS에서 오류가 아니라 0건으로 돌아온다. 80자에서 잘린
    `...*("semiconductor desig`가 그대로 던져져 "특허가 없다"는 거짓 표가 나왔다.
    """

    def test_balanced_expression_passes(self):
        expr = '("hydrogen reduction"+"direct reduction")*ironmaking'
        assert _clean_expression(expr) == expr

    def test_unbalanced_paren_is_dropped(self):
        assert _clean_expression('("AI accelerator"+"AI processor")*("semiconductor desig') == ""

    def test_unclosed_quote_is_dropped(self):
        assert _clean_expression('"hydrogen reduction*ironmaking') == ""

    def test_overlong_expression_is_dropped_not_cut(self):
        assert _clean_expression("(" + "가" * 300 + ")") == ""

    def test_whitespace_is_collapsed(self):
        assert _clean_expression("  수소환원제철   기술개발  동향 ") == "수소환원제철"

    def test_closing_before_opening_is_dropped(self):
        assert _clean_expression(")수소환원제철(") == ""


class TestBalanceCheck:
    def test_plain_text_is_balanced(self):
        assert _is_balanced("수소환원제철")

    def test_nested_groups(self):
        assert _is_balanced("((a+b)*c)")

    def test_paired_quotes(self):
        assert _is_balanced('"a"*"b"')
        assert not _is_balanced('"a"*"b')


class TestKiprisFieldSyntax:
    """KIPRIS 화면에서 쓰던 식을 그대로 붙여 넣는다(2026-09-07 사용자 지시·실측).

    `word`/`free` 파라미터가 필드 지정과 근접 연산자를 그대로 받는다(국내·해외 동일):
    자유 266 / `TL=[수소환원제철]` 1 / `CL=[수소환원제철]` 10 / `IPC=[C21B]` 164 /
    `TL=[수소환원]*IPC=[C21B]` 2 (전부 2024년 출원, resultCode 00).
    """

    def test_field_qualified_term_is_left_alone(self):
        assert normalize_keyword("TL=[수소환원제철]") == "TL=[수소환원제철]"

    def test_field_and_ipc_combination_survives(self):
        expr = "TL=[수소환원]*IPC=[C21B]"
        assert _clean_expression(expr) == expr

    def test_multiple_fields_are_not_capped_to_two_tokens(self):
        """`TL=[a] AB=[b] CL=[c]`는 3토큰이지만 잘리면 조건 하나가 사라진다."""
        expr = "TL=[수소환원] AB=[철강] CL=[환원로]"
        assert _clean_expression(expr) == expr

    def test_proximity_operator_survives(self):
        assert _clean_expression("수소^2제철") == "수소^2제철"

    def test_unclosed_bracket_is_dropped(self):
        """필드 지정이 열린 채 끝나면 KIPRIS는 오류가 아니라 0건을 준다."""
        assert _clean_expression("TL=[수소환원제철") == ""

    def test_mismatched_bracket_kind_is_dropped(self):
        assert _clean_expression("TL=[수소환원제철)") == ""

"""질의 실행 대장 — 발화 질의 캡처와 필수 검색어 대조 단위 테스트.

계약 두 개:
1. 어댑터가 서버 도구 블록에서 **실제로 던진 질의**를 순서대로 캡처한다(중첩 무관).
2. 필수 검색어 중 어느 발화로도 안 덮인 것을 골라낸다(토큰 겹침 판정).

두 계약이 깨지면 "특허 통계를 검색하긴 했나"를 다시 사후 추론으로만 알 수 있게 된다
(철강 사고의 재발 조건).
"""

from src.clients.llm.adapters.anthropic import AnthropicAdapter, _extract_queries
from src.services.research.web_research import unfired_queries


class TestExtractQueries:
    def test_finds_query_in_flat_tool_input(self):
        block = {"type": "server_tool_use", "name": "web_search", "input": {"query": "철강 특허"}}
        assert _extract_queries(block) == ["철강 특허"]

    def test_finds_query_at_any_nesting_depth(self):
        """고정 경로가 아니라 값으로 판정한다 — 동적 웹도구는 중첩이 다르다."""
        block = {
            "type": "server_tool_use",
            "input": {"container": {"calls": [{"tool": "web_search", "query": "steel patents"}]}},
        }
        assert _extract_queries(block) == ["steel patents"]

    def test_preserves_order_and_skips_blanks(self):
        block = {"a": {"query": "first"}, "b": [{"query": "  "}, {"query": "second"}]}
        assert _extract_queries(block) == ["first", "second"]

    def test_no_query_returns_empty(self):
        assert _extract_queries({"type": "text", "text": "설명"}) == []


class TestCollectQueries:
    def test_dedups_across_turns_preserving_order(self):
        queries: list[str] = []
        turn1 = [
            {"type": "server_tool_use", "input": {"query": "수소환원제철 특허"}},
            {"type": "text", "text": "검색했다"},
        ]
        turn2 = [
            {"type": "server_tool_use", "input": {"query": "수소환원제철 특허"}},
            {"type": "server_tool_use", "input": {"query": "steel patent trends"}},
        ]
        AnthropicAdapter._collect_queries(turn1, queries)
        AnthropicAdapter._collect_queries(turn2, queries)
        assert queries == ["수소환원제철 특허", "steel patent trends"]

    def test_skips_fetch_result_blocks(self):
        """회수 결과는 본문이 커서 순회 대상이 아니다 — 질의도 거기 없다."""
        queries: list[str] = []
        blocks = [{"type": "web_fetch_tool_result", "content": {"query": "본문 속 우연한 필드"}}]
        AnthropicAdapter._collect_queries(blocks, queries)
        assert queries == []


class TestUnfiredQueries:
    def test_exact_match_counts_as_fired(self):
        assert unfired_queries(["철강 특허 동향"], ["철강 특허 동향"]) == []

    def test_rephrased_query_counts_as_fired(self):
        """모델은 지시한 문자열을 그대로 안 던진다 — 토큰 겹침으로 인정한다."""
        required = ["수소환원제철 특허 출원 통계"]
        issued = ["수소환원제철 특허 출원 건수 통계 2026"]
        assert unfired_queries(required, issued) == []

    def test_unrelated_search_leaves_query_unfired(self):
        required = ["수소환원제철 특허 출원 통계"]
        issued = ["철강 산업 탄소중립 정책 동향"]
        assert unfired_queries(required, issued) == ["수소환원제철 특허 출원 통계"]

    def test_split_across_two_queries_is_not_fired(self):
        """절반씩 흩어진 것은 그 검색을 한 게 아니다."""
        required = ["수소환원제철 특허 출원 통계"]
        issued = ["수소환원제철 기술", "특허 출원"]
        assert unfired_queries(required, issued) == ["수소환원제철 특허 출원 통계"]

    def test_stopwords_do_not_manufacture_coverage(self):
        """'동향·분석' 같은 흔한 토큰만 겹치는 것으로는 덮였다고 보지 않는다."""
        required = ["반도체 소재 국산화 특허 분석"]
        issued = ["에너지 정책 동향 분석"]
        assert unfired_queries(required, issued) == ["반도체 소재 국산화 특허 분석"]

    def test_no_queries_issued_means_all_missing(self):
        required = ["a 특허 통계", "b 시장 규모"]
        assert unfired_queries(required, []) == required

    def test_empty_required_is_empty(self):
        assert unfired_queries([], ["아무 검색"]) == []

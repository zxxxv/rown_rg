"""국문 검색식 → 영문 검색식 번역(2026-09-14: 사람은 국문만 적는다).

번역 결과는 브리프에 보이고 방법론 절에 인쇄되므로, 깨진 식은 자르지 말고 버려야 한다
(KIPRIS는 깨진 식에 오류 대신 0건을 준다). 영문에는 국문의 2단어 상한을 걸지 않는다.
"""

from __future__ import annotations

from src.clients.llm.base import CompletionRequest, CompletionResponse
from src.services.research.patents.cpc import _validate_expression, translate_patent_keyword


class _Client:
    def __init__(self, text: str, *, fail: bool = False) -> None:
        self._text = text
        self._fail = fail
        self.calls: list[CompletionRequest] = []

    async def complete(self, request: CompletionRequest) -> CompletionResponse:
        self.calls.append(request)
        if self._fail:
            raise RuntimeError("down")
        return CompletionResponse(
            content=self._text,
            input_tokens=1,
            output_tokens=1,
            model=request.model,
            stop_reason="stop",
        )


async def test_translation_keeps_operators_and_is_not_token_capped():
    client = _Client(
        '{"keyword_en": "(\\"hydrogen reduction\\"+\\"direct reduction\\")*ironmaking"}'
    )
    out = await translate_patent_keyword("(수소환원제철+수소환원)*철강", client=client)
    assert out == '("hydrogen reduction"+"direct reduction")*ironmaking'
    assert client.calls[0].messages[0].content == "(수소환원제철+수소환원)*철강"


async def test_three_plain_words_survive():
    """국문 상한(2단어)은 영문에 없다 - 'hydrogen reduction ironmaking'은 US 307건이다."""
    out = await translate_patent_keyword(
        "수소환원제철", client=_Client('{"keyword_en": "hydrogen reduction ironmaking"}')
    )
    assert out == "hydrogen reduction ironmaking"


async def test_unbalanced_expression_is_dropped_not_truncated():
    out = await translate_patent_keyword(
        "수소환원제철", client=_Client('{"keyword_en": "(\\"hydrogen reduction\\"+direct"}')
    )
    assert out == ""


async def test_llm_failure_or_garbage_yields_empty():
    assert await translate_patent_keyword("수소환원제철", client=_Client("", fail=True)) == ""
    assert await translate_patent_keyword("수소환원제철", client=_Client("no json here")) == ""
    assert await translate_patent_keyword("   ", client=_Client('{"keyword_en": "x"}')) == ""


def test_validate_expression_normalizes_whitespace_only():
    assert _validate_expression("  hydrogen   reduction ") == "hydrogen reduction"
    assert _validate_expression("a" * 300) == ""

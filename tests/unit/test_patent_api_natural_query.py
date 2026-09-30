from __future__ import annotations

from src.clients.llm.base import CompletionResponse
from src.services.patents.natural_query import (
    interpret_patent_request,
    normalize_natural_patent_query,
)


class FakeLLM:
    async def complete(self, request):
        return CompletionResponse(
            content=(
                '{"cpc":["H01L"],'
                '"keyword":"반도체*(AI+인공지능+머신러닝)",'
                '"keyword_en":"semiconductor*(AI+\\"machine learning\\")"}'
            ),
            input_tokens=10,
            output_tokens=20,
            model=request.model,
            stop_reason="stop",
        )


class FailingLLM:
    async def complete(self, request):
        raise RuntimeError("offline")


def test_normalize_conversational_request() -> None:
    assert (
        normalize_natural_patent_query("반도체에 사용되는 AI에 관한 특허가 필요해") == "반도체 AI"
    )


async def test_interpret_uses_existing_patent_query_llm() -> None:
    result = await interpret_patent_request(
        "반도체에 사용되는 AI에 관한 특허가 필요해",
        client=FakeLLM(),  # type: ignore[arg-type]
    )

    assert result.original_query == "반도체에 사용되는 AI에 관한 특허가 필요해"
    assert result.normalized_topic == "반도체 AI"
    assert result.keyword == "반도체*(AI+인공지능+머신러닝)"
    assert result.keyword_en
    assert result.cpc_prefixes == ["H01L"]
    assert result.used_fallback is False


async def test_interpret_has_useful_offline_fallback() -> None:
    result = await interpret_patent_request(
        "반도체에 사용되는 AI에 관한 특허가 필요해",
        client=FailingLLM(),  # type: ignore[arg-type]
    )

    assert result.normalized_topic == "반도체 AI"
    assert result.keyword == "반도체*(AI+인공지능+머신러닝+딥러닝)"
    assert result.used_fallback is True

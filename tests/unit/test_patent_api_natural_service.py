from __future__ import annotations

from uuid import uuid4
from xml.etree import ElementTree

from src.clients.llm.base import CompletionResponse
from src.db.models.patent_search import PatentSearch
from src.services.patents.patent_service import PatentService

SEARCH_XML = """
<response>
  <header><resultCode>00</resultCode><successYN>Y</successYN></header>
  <body>
    <count><totalCount>1</totalCount><pageNo>1</pageNo><numOfRows>20</numOfRows></count>
    <items>
      <item>
        <applicationNumber>10-2026-0000001</applicationNumber>
        <inventionTitle>AI 반도체 검사 장치</inventionTitle>
      </item>
    </items>
  </body>
</response>
"""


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


class FakeKiprisClient:
    available = True

    def __init__(self) -> None:
        self.search_params = None

    async def search(self, params):
        self.search_params = params
        return ElementTree.fromstring(SEARCH_XML)


class FakeSession:
    def __init__(self) -> None:
        self.added = []

    def add(self, instance) -> None:
        self.added.append(instance)

    async def flush(self) -> None:
        for instance in self.added:
            if getattr(instance, "id", None) is None:
                instance.id = uuid4()

    async def refresh(self, instance) -> None:
        if getattr(instance, "created_at", None) is None:
            # 이 테스트는 created_at을 읽지 않으므로 DB server default를 흉내낼 필요가 없다.
            pass


async def test_natural_search_converts_prompt_then_calls_kipris() -> None:
    session = FakeSession()
    kipris = FakeKiprisClient()
    service = PatentService(
        session,  # type: ignore[arg-type]
        client=kipris,  # type: ignore[arg-type]
        llm_client=FakeLLM(),  # type: ignore[arg-type]
    )

    row, interpreted = await service.search_natural(
        project_id=uuid4(),
        created_by=uuid4(),
        text="반도체에 사용되는 AI에 관한 특허가 필요해",
    )

    assert isinstance(row, PatentSearch)
    assert row.query_text == "반도체에 사용되는 AI에 관한 특허가 필요해"
    assert interpreted.keyword == "반도체*(AI+인공지능+머신러닝)"
    assert kipris.search_params["word"] == interpreted.keyword
    assert row.kipris_params["word"] == interpreted.keyword
    assert row.total_count == 1

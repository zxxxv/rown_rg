from __future__ import annotations

from xml.etree import ElementTree

import pytest

from src.services.patents import kipris_client
from src.services.patents.kipris_client import KiprisClient, KiprisClientError

SUCCESS_XML = b"""
<response>
  <header>
    <resultCode>00</resultCode>
    <successYN>Y</successYN>
  </header>
  <body>
    <items>
      <item>
        <applicationNumber>10-2026-0000001</applicationNumber>
      </item>
    </items>
  </body>
</response>
"""

SERVICE_ERROR_XML = b"""
<response>
  <header>
    <resultCode>99</resultCode>
    <resultMsg>invalid request</resultMsg>
    <successYN>N</successYN>
  </header>
</response>
"""


class FakeResponse:
    def __init__(self, content: bytes) -> None:
        self.content = content

    def raise_for_status(self) -> None:
        return None


class FakeAsyncClient:
    response_content = SUCCESS_XML
    calls: list[tuple[str, dict[str, str | int]]] = []

    def __init__(self, *, timeout: float) -> None:
        self.timeout = timeout

    async def __aenter__(self) -> FakeAsyncClient:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def get(
        self,
        url: str,
        *,
        params: dict[str, str | int],
    ) -> FakeResponse:
        type(self).calls.append((url, params))
        return FakeResponse(type(self).response_content)


@pytest.fixture(autouse=True)
def _reset_fake_http() -> None:
    FakeAsyncClient.response_content = SUCCESS_XML
    FakeAsyncClient.calls = []


@pytest.fixture
def configured_client(monkeypatch: pytest.MonkeyPatch) -> KiprisClient:
    monkeypatch.setattr(kipris_client.httpx, "AsyncClient", FakeAsyncClient)

    # 테스트에서는 전역 Settings나 .env에 의존하지 않는다.
    monkeypatch.setattr(
        KiprisClient,
        "available",
        property(lambda self: bool(self._key)),
    )
    return KiprisClient(service_key="test-service-key", max_calls=3)


@pytest.mark.asyncio
async def test_search_adds_service_key_and_returns_xml(
    configured_client: KiprisClient,
) -> None:
    root = await configured_client.search(
        {
            "word": "반도체",
            "pageNo": 1,
            "numOfRows": 20,
        }
    )

    assert isinstance(root, ElementTree.Element)
    assert root.findtext(".//applicationNumber") == "10-2026-0000001"
    assert configured_client.calls_used == 1

    assert len(FakeAsyncClient.calls) == 1
    _, params = FakeAsyncClient.calls[0]
    assert params["word"] == "반도체"
    assert params["ServiceKey"] == "test-service-key"


@pytest.mark.asyncio
async def test_service_error_is_converted_to_client_error(
    configured_client: KiprisClient,
) -> None:
    FakeAsyncClient.response_content = SERVICE_ERROR_XML

    with pytest.raises(KiprisClientError, match="KIPRIS 서비스 오류"):
        await configured_client.search({"word": "반도체"})


@pytest.mark.asyncio
async def test_invalid_xml_is_converted_to_client_error(
    configured_client: KiprisClient,
) -> None:
    FakeAsyncClient.response_content = b"<broken"

    with pytest.raises(KiprisClientError, match="KIPRIS 응답을 가져오지 못했습니다"):
        await configured_client.search({"word": "반도체"})


@pytest.mark.asyncio
async def test_call_budget_blocks_extra_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(kipris_client.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(
        KiprisClient,
        "available",
        property(lambda self: bool(self._key)),
    )

    client = KiprisClient(service_key="test-service-key", max_calls=1)

    await client.search({"word": "첫번째"})

    with pytest.raises(KiprisClientError, match="호출 예산"):
        await client.search({"word": "두번째"})

    assert client.calls_used == 1
    assert len(FakeAsyncClient.calls) == 1

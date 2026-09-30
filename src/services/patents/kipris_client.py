"""프로젝트 특허 검색 UI용 KIPRIS Plus 클라이언트.

기존 `services.research.patents.kipris`는 자동 보고서 수집용 집계 클라이언트다.
이 모듈은 사용자가 검색 결과를 직접 확인하고 선택하는 API 흐름을 담당한다. 엔드포인트와
호출 예산 상수는 기존 클라이언트에서 공유해 두 구현이 다른 KIPRIS 규격을 보지 않게 한다.
"""

from __future__ import annotations

from xml.etree import ElementTree

import httpx
import structlog

from src.core.config import settings
from src.services.research.patents.kipris import (
    DEFAULT_TIMEOUT_S,
    DETAIL_URL,
    MAX_CALLS_PER_RUN,
    SEARCH_URL,
)

logger = structlog.get_logger(__name__)


class KiprisClientError(RuntimeError):
    pass


class KiprisClient:
    def __init__(
        self,
        service_key: str = "",
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_calls: int = MAX_CALLS_PER_RUN,
    ) -> None:
        self._key = service_key or settings.kipris_service_key
        self._timeout_s = timeout_s
        self._max_calls = max_calls
        self._calls = 0

    @property
    def available(self) -> bool:
        return bool(settings.patent_connector_enabled and self._key)

    @property
    def calls_used(self) -> int:
        return self._calls

    async def _request(
        self,
        url: str,
        params: dict[str, str | int],
    ) -> ElementTree.Element:
        if not self.available:
            raise KiprisClientError("KIPRIS 특허 커넥터가 설정되지 않았습니다")
        if self._calls >= self._max_calls:
            raise KiprisClientError("KIPRIS 호출 예산을 초과했습니다")

        self._calls += 1
        try:
            async with httpx.AsyncClient(timeout=self._timeout_s) as client:
                response = await client.get(url, params={**params, "ServiceKey": self._key})
                response.raise_for_status()
            root = ElementTree.fromstring(response.content)
        except (httpx.HTTPError, ElementTree.ParseError) as exc:
            logger.warning("patents.api.request_failed", error=str(exc))
            raise KiprisClientError("KIPRIS 응답을 가져오지 못했습니다") from exc

        result_code = (root.findtext(".//resultCode") or "").strip()
        success_yn = (root.findtext(".//successYN") or "").strip()
        if success_yn == "N" or (result_code and result_code != "00"):
            result_msg = (root.findtext(".//resultMsg") or "").strip()
            logger.warning(
                "patents.api.service_error",
                result_code=result_code,
                result_msg=result_msg,
            )
            raise KiprisClientError(f"KIPRIS 서비스 오류: {result_msg or result_code or 'unknown'}")
        return root

    async def search(self, params: dict[str, str | int]) -> ElementTree.Element:
        return await self._request(SEARCH_URL, params)

    async def detail(self, application_number: str) -> ElementTree.Element:
        return await self._request(
            DETAIL_URL,
            {"applicationNumber": application_number},
        )

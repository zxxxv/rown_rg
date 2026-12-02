"""KIPRIS Plus 해외특허 — 국가별 출원 비교. BigQuery를 대체한다.

BigQuery(Google Patents)를 붙였던 유일한 이유가 **출원국 축**이었는데, KIPRIS가
그것도 준다는 것이 2026-09-06 실호출로 확인됐다. 그러면 GCP 프로젝트·서비스계정·
추가 라이브러리가 전부 불필요하고, 특허 커넥터가 자료원 하나로 수렴한다.

실측(검색어 `hydrogen reduction ironmaking`): US 305 / WO 211 / CN 153 / EP 145 / JP 8.

## 국내 API와 다른 점 (같은 키인데 계열이 다르다)

같은 KIPRIS Plus 계정·같은 키인데 호출 규격이 다르다 — 국내(`/kipo-api/kipi/...`)와
달리 여기는 `/openapi/rest/...`이고:

- 인증 파라미터가 `ServiceKey`가 아니라 **`accessKey`**다. 틀리면 HTTP 200에
  `resultCode=30 Invalid AccessKey Error`가 온다.
- **정상 응답의 `resultCode`가 빈 값**이다(국내는 "00"). 오류일 때만 값이 찬다.
- 국가는 `collectionValues`로 **하나씩만** 넘긴다 — 그래서 국가 수만큼 콜이 든다.
- 출원일 범위 파라미터가 없다. 연도는 응답의 `applicationDate`를 클라이언트에서 센다.
- 경로의 'Advenced' 오타는 KIPRIS 실제 경로 그대로다 — 고치면 404다.

## 검색어는 영문이어야 한다

한글 검색어는 0건이 온다(2026-09-06 실측, 9/14 재확인: '수소환원제철' US 0·EP 0·
JP 3·CN 0 vs 영문 307·145·8·153). 사람은 국문만 적고(2026-09-14 결정) 영문 검색식은
`cpc.translate_patent_keyword`가 국문에서 번역한다 — 설계 브리프가 그 식을 수집 전에
보여 주고, 자료의 방법론 절에 그대로 인쇄된다.
"""

from __future__ import annotations

import html
import re
from collections import Counter
from dataclasses import dataclass, field
from xml.etree import ElementTree

import httpx
import structlog

from src.core.config import settings
from src.services.research.patents.query import DEFAULT_COUNTRIES

logger = structlog.get_logger(__name__)

SEARCH_URL = "https://plus.kipris.or.kr/openapi/rest/ForeignPatentAdvencedSearchService/freeSearch"
DEFAULT_TIMEOUT_S = 30.0
# 국가당 콜 수. 총 건수(totalSearchCount)는 1콜로 정확히 나오고, 출원인·연도는 그
# 1콜에 딸려 온 30건 표본으로 센다 — 국가 수만큼 곱해지는 자리라 늘리면 예산이 빠르게 준다.
PAGES_PER_COUNTRY = 1
TOP_APPLICANTS = 10


@dataclass
class ForeignCountryStat:
    country: str
    total: int = 0
    sampled: int = 0
    applicants: list[tuple[str, int]] = field(default_factory=list)
    years: list[tuple[int, int]] = field(default_factory=list)


@dataclass
class ForeignStats:
    term: str = ""
    countries: list[ForeignCountryStat] = field(default_factory=list)

    @property
    def total(self) -> int:
        return sum(c.total for c in self.countries)

    @property
    def has_data(self) -> bool:
        return any(c.total for c in self.countries)


def _text(node: ElementTree.Element, tag: str) -> str:
    found = node.find(tag)
    if found is None or not found.text:
        return ""
    # 이 API는 응답이 **이중 이스케이프**돼 온다 — XML 파서가 한 겹 풀어도
    # "SCIENCE &amp; TECHNOLOGY"가 그대로 남는다(2026-09-06 실호출 육안 확인).
    return html.unescape(found.text).strip()


def _merge_key(name: str) -> str:
    """출원인 병합 키 — 대소문자·구두점·공백 차이를 지운다.

    실호출에서 같은 회사가 표기 차이로 순위를 나눠 가졌다: "Carbon Technology
    Holdings, LLC"(15건)와 "CARBON TECHNOLOGY HOLDINGS, LLC"(8건)가 1위와 2위로
    따로 섰다. 관청마다 표기 규칙이 달라서 생기는 일이라 병합이 필요하다.

    한계: 음차 표기는 못 묶는다("ハイブリット ディベロップメント アーベー" =
    HYBRIT Development AB). 그건 번역이지 정규화가 아니라 여기서 손대지 않는다 —
    표에 따로 서면 사람이 알아본다.
    """
    return re.sub(r"[^0-9A-Z가-힣]+", "", name.upper())


class ForeignPatentClient:
    """해외특허 조회. 키가 없거나 해당 데이터셋 미신청이면 조용히 비활성."""

    def __init__(self, access_key: str = "") -> None:
        self._key = access_key or settings.kipris_service_key
        self._calls = 0

    @property
    def available(self) -> bool:
        return bool(self._key)

    @property
    def calls_used(self) -> int:
        return self._calls

    async def _get(
        self, client: httpx.AsyncClient, params: dict[str, str | int]
    ) -> ElementTree.Element | None:
        self._calls += 1
        try:
            resp = await client.get(SEARCH_URL, params={**params, "accessKey": self._key})
            resp.raise_for_status()
            root = ElementTree.fromstring(resp.content)
        except (httpx.HTTPError, ElementTree.ParseError) as exc:
            # httpx 오류 문구에는 요청 URL 전체(= 질의에 실린 인증 키)가 들어간다 - 가려서 남긴다.
            logger.warning(
                "patents.foreign.request_failed",
                error_type=type(exc).__name__,
                error=str(exc).replace(self._key, "***") if self._key else str(exc),
            )
            return None
        # 이 계열은 **정상일 때 resultCode가 빈 값**이다 — 값이 차 있으면 오류다
        # (예: 30 Invalid AccessKey Error). 국내와 규칙이 반대라 따로 본다.
        code = _text(root, ".//resultCode")
        if code:
            logger.warning(
                "patents.foreign.service_error",
                result_code=code,
                result_msg=_text(root, ".//resultMsg"),
            )
            return None
        return root

    async def country_stats(
        self, term: str, countries: tuple[str, ...] = DEFAULT_COUNTRIES
    ) -> ForeignStats:
        """국가별 출원 건수 + 표본 기반 출원인·연도 분포. 국가당 1콜."""
        if not self.available or not term.strip():
            return ForeignStats()
        out: list[ForeignCountryStat] = []
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT_S, follow_redirects=True) as client:
            for country in countries:
                stat = ForeignCountryStat(country=country)
                for page in range(1, PAGES_PER_COUNTRY + 1):
                    root = await self._get(
                        client,
                        {"free": term, "collectionValues": country, "currentPage": page},
                    )
                    if root is None:
                        break
                    if page == 1:
                        total = _text(root, ".//totalSearchCount")
                        stat.total = int(total) if total.isdigit() else 0
                    items = root.findall(".//searchResult")
                    if not items:
                        break
                    # 병합 키로 세되 표시는 가장 흔한 원문 표기를 쓴다.
                    counts: Counter[str] = Counter()
                    labels: dict[str, Counter[str]] = {}
                    years: Counter[int] = Counter()
                    for item in items:
                        stat.sampled += 1
                        for raw in _text(item, "applicant").split("|"):
                            name = raw.strip()
                            if not name:
                                continue
                            key = _merge_key(name)
                            counts[key] += 1
                            labels.setdefault(key, Counter())[name] += 1
                        date = _text(item, "applicationDate")
                        if len(date) >= 4 and date[:4].isdigit():
                            years[int(date[:4])] += 1
                    stat.applicants = [
                        (labels[key].most_common(1)[0][0], n)
                        for key, n in counts.most_common(TOP_APPLICANTS)
                    ]
                    stat.years = sorted(years.items())
                out.append(stat)
        logger.info(
            "patents.foreign.stats_done",
            term=term,
            totals={s.country: s.total for s in out},
            calls=self._calls,
        )
        return ForeignStats(term=term, countries=out)

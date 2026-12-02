"""KIPRIS Plus — 특허 커넥터의 **주력 자료원**.

초판은 BigQuery를 주력으로, 여기를 '국내 상세' 보조로 뒀다. 2026-09-06 실측이 그
배치를 뒤집었다 — a05(특허분석)가 요구하는 것 대부분을 KIPRIS가 **더 깊게** 준다:

| a05 요구 | KIPRIS | BigQuery |
|---|---|---|
| 연도별 출원 추이 | O | O |
| 상위 출원인·집중도(HHI) | O (검색 1콜을 클라이언트 집계) | O |
| IPC 분포 | O (같은 콜) | O |
| **청구항 전문** | O | X |
| **국가연구개발사업 귀속** | O | X |
| **심사관 인용 선행문헌** | O | X |
| 출원국별 비교(US·JP·CN·EP 관청) | X | O |

즉 BigQuery가 유일하게 더 주는 축은 **출원국** 하나뿐이고, 청구항·국가R&D·심사관
인용은 거기 아예 없다. 그래서 KIPRIS 단독으로 특허 절이 성립하고, BigQuery는 국제
출원 비교가 보고서 요구사항일 때만 켜는 선택 기능이다.

덤: 한국에 출원한 해외 기업이 그대로 잡혀 주요 플레이어의 상당 부분이 국내 집계에서
보인다(실측 '수소환원제철': 포스코홀딩스·JFE 스틸·포스코·RIST·현대제철·닛폰세이테츠).

## 호출 예산 (설계의 핵심 제약)

**월 1,000회 무료**다. 전 건을 페이징하면 한 주제에 수백 콜이 나가 한 달 예산이
하루에 사라진다. 그래서:

- 연도별 건수는 **`totalCount`만 읽는다** — 연도당 1콜(`numOfRows=1`). 10년이면 10콜.
- 출원인·IPC 집계는 페이지당 500건으로 최대 3콜(통상 1콜로 전수를 덮는다).
- 대표 문헌 1콜 + 서지상세 3콜.
- 응답은 XML이다(JSON 제공 안 함) — stdlib ElementTree로 파싱한다(새 의존성 없음).

## 주소·키가 포털이 아니다

data.go.kr 목록의 **API 유형이 LINK**라 포털은 연결만 하고 중계하지 않는다(그래서
그 화면에는 활용신청 버튼도 없다). 키는 `plus.kipris.or.kr`의 데이터 신청 →
Open API에서 받고, 호출도 그 도메인으로 직접 나간다. 인증 파라미터는 `ServiceKey`다.

키가 없으면 조용히 비활성이다 — 커넥터가 없어도 수집은 평소대로 돈다.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass, field
from xml.etree import ElementTree

import httpx
import structlog

from src.core.config import settings

logger = structlog.get_logger(__name__)

# KIPRIS Plus 전체검색(getAdvancedSearch) 엔드포인트.
#
# ⚠️ data.go.kr의 해당 목록은 **API 유형이 LINK**다 — 포털이 중계(apis.data.go.kr)하지
# 않고 제공기관 서비스로 연결만 한다. 호출 주소는 포털이 아니라 KIPRIS Plus 자체
# 도메인이다(2026-09-06 공식 규격 확인. 초기 구현이 중계 주소로 잘못 짚었다).
# 경로의 'Sevice' 오타는 KIPRIS 실제 경로 그대로다 — 고치면 404다.
#
# getWordSearch가 아니라 getAdvancedSearch를 쓰는 이유: 이쪽이 `applicationDate`를
# `YYYYMMDD~YYYYMMDD` 범위로 받는다. 연도별 건수는 출원일 범위로 자르는 게 정확하고,
# 그 해의 totalCount 하나만 읽으면 되므로 연도당 1콜로 끝난다.
SEARCH_URL = "https://plus.kipris.or.kr/kipo-api/kipi/patUtiModInfoSearchSevice/getAdvancedSearch"
# 서지상세 — 출원번호 1건당 1콜. **청구항 전문이 텍스트로 온다**(claimInfoArray).
# 전문 PDF(getPubFullTextInfoSearch)를 쓸 이유가 여기서 사라진다: PDF는 내려받아
# 파싱해야 하고 수백 페이지가 청킹돼 코퍼스를 지배하지만(편중 병리 재생산), 이쪽은
# 청구항·초록·서지·국가R&D 정보가 이미 구조화된 텍스트다.
DETAIL_URL = (
    "https://plus.kipris.or.kr/kipo-api/kipi/patUtiModInfoSearchSevice/"
    "getBibliographyDetailInfoSearch"
)
DEFAULT_TIMEOUT_S = 20.0
# 한 프로젝트가 태울 수 있는 콜 상한 — 월 1,000회 예산의 안전 마진.
# 10년 집계(10) + 대표문헌 검색(1) + 출원인·IPC 집계(1~3) + 상세(기본 3) = 15~17이
# 통상 사용량.
MAX_CALLS_PER_RUN = 24
# 대표 특허 상세를 받을 건수 기본값. 늘릴수록 콜과 분량이 함께 는다.
DEFAULT_DETAILS = 3
# 청구항은 독립항이 길다 — 절 근거로 쓸 만큼만 남기고 자른다. 전문이 필요하면
# 그건 특허 명세서 분석이지 보고서 절의 근거가 아니다.
MAX_CLAIMS = 3
MAX_CLAIM_CHARS = 600
MAX_ABSTRACT_CHARS = 600
# 출원인·IPC 집계용 페이지 크기와 페이지 상한(규격 최대 500).
# 500×3 = 1,500건이면 통상 주제의 전수를 덮는다(실측: '수소환원제철' 10년치 1,293건).
# 못 덮으면 표본이라는 사실을 방법론에 밝힌다 — 조용히 자르지 않는다.
STATS_PAGE_SIZE = 500
STATS_MAX_PAGES = 3
# 표에 싣는 상위 출원인·IPC 수.
TOP_APPLICANTS = 10
TOP_IPC = 10


@dataclass
class KiprisStats:
    """출원인·IPC 집계 — a05의 경쟁 포트폴리오·기술 집중도 원재료.

    BigQuery 없이도 이 둘이 나온다는 것이 2026-09-06 실측으로 확인됐다: 검색 1콜
    (numOfRows=500)에 문헌 500건이 오고 그 안의 `applicantName`·`ipcNumber`를
    클라이언트에서 세면 된다. BigQuery가 유일하게 더 주는 축은 **출원국**뿐이다.

    ``total``은 검색이 보고한 전체 건수, ``covered``는 실제로 세어 본 건수다. 둘이
    다르면 표는 표본 기반이고, 그 사실이 방법론에 실려야 한다.
    """

    applicants: list[tuple[str, int]] = field(default_factory=list)
    ipc: list[tuple[str, int]] = field(default_factory=list)
    total: int = 0
    covered: int = 0

    @property
    def is_sample(self) -> bool:
        return self.covered < self.total


@dataclass
class KiprisYearCount:
    year: int
    count: int


@dataclass
class KiprisRecord:
    title: str
    applicant: str
    application_number: str
    application_date: str
    ipc: str
    # 초록 — 검색 응답에 **추가 콜 없이** 딸려 온다(astrtCont). 전문 PDF
    # (getPubFullTextInfoSearch)는 건당 1콜이라 월 1,000회 예산에서 비싸고,
    # 우리가 필요한 정성 재료는 초록 수준이면 충분하다.
    abstract: str = ""


def _text(node: ElementTree.Element, tag: str) -> str:
    found = node.find(tag)
    return (found.text or "").strip() if found is not None and found.text else ""


class KiprisClient:
    """KIPRIS Plus 조회 클라이언트. 서비스키가 없으면 ``available``이 False."""

    def __init__(self, service_key: str = "") -> None:
        self._key = service_key or settings.kipris_service_key
        self._calls = 0

    @property
    def available(self) -> bool:
        return bool(self._key)

    @property
    def calls_used(self) -> int:
        return self._calls

    async def _get(
        self,
        client: httpx.AsyncClient,
        params: dict[str, str | int],
        url: str = SEARCH_URL,
    ) -> ElementTree.Element | None:
        if self._calls >= MAX_CALLS_PER_RUN:
            logger.warning("patents.kipris.call_budget_exhausted", used=self._calls)
            return None
        self._calls += 1
        try:
            resp = await client.get(url, params={**params, "ServiceKey": self._key})
            resp.raise_for_status()
            root = ElementTree.fromstring(resp.content)
        except (httpx.HTTPError, ElementTree.ParseError) as exc:
            # httpx 오류 문구에는 요청 URL 전체(= 질의에 실린 인증 키)가 들어간다 - 가려서 남긴다.
            logger.warning(
                "patents.kipris.request_failed",
                error_type=type(exc).__name__,
                error=str(exc).replace(self._key, "***") if self._key else str(exc),
            )
            return None
        # KIPRIS는 인증 실패·한도 초과도 HTTP 200으로 돌려준다 — 헤더를 안 보면
        # 그게 '검색 결과 0건'으로 위장돼 원인을 못 찾는다.
        #
        # 두 필드를 함께 본다. successYN은 **정상 응답에서도 빈 값으로 오는 오퍼레이션이
        # 있어서**(공식 샘플의 getPubFullTextInfoSearch) 그것만 보면 판정이 새고,
        # resultCode는 정상이 "00"이라 빈 값이 아닌 다른 값이면 실패로 본다.
        code = _text(root, ".//resultCode")
        if _text(root, ".//successYN") == "N" or (code and code != "00"):
            logger.warning(
                "patents.kipris.service_error",
                result_code=code,
                result_msg=_text(root, ".//resultMsg"),
            )
            return None
        return root

    async def yearly_counts(self, keyword: str, years: list[int]) -> list[KiprisYearCount]:
        """연도별 국내 출원 건수 — 연도당 1콜로 totalCount만 읽는다.

        건수 자체가 목적이라 문헌을 받아 올 이유가 없다. numOfRows=1이 예산 규율이다.
        """
        if not self.available or not years:
            return []
        out: list[KiprisYearCount] = []
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT_S) as client:
            for year in years:
                # 출원일 범위로 그 해를 자르고 totalCount만 읽는다. 문헌 자체는
                # 필요 없으므로 numOfRows=1 — 그게 월 1,000회 예산의 규율이다.
                # patent·utility를 켜지 않으면 결과가 비어 온다.
                root = await self._get(
                    client,
                    {
                        "word": keyword,
                        "applicationDate": f"{year}0101~{year}1231",
                        "patent": "true",
                        "utility": "true",
                        "numOfRows": 1,
                        "pageNo": 1,
                    },
                )
                if root is None:
                    continue
                # totalCount는 body 안이 아니라 response/count 아래다(공식 샘플).
                total = _text(root, ".//count/totalCount") or _text(root, ".//totalCount")
                if total.isdigit():
                    out.append(KiprisYearCount(year=year, count=int(total)))
        logger.info("patents.kipris.yearly_done", keyword=keyword, n_years=len(out))
        return out

    async def sample_records(self, keyword: str, limit: int = 10) -> list[KiprisRecord]:
        """대표 문헌 1콜 — 국문 발명의 명칭·출원인 실명(본문 서술의 재료)."""
        if not self.available:
            return []
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT_S) as client:
            root = await self._get(
                client,
                # **정렬을 지정하지 않는다.** 출원일 최신순(sortSpec=AD·descSort)을
                # 넣었더니 심사도 안 끝난 키워드 나열형 출원("팩, 커피, 기저귀,
                # 불가사리…")이 상위를 먹었다(2026-09-06 실호출 실측). 기본 정렬
                # (관련도순)이 실제로 그 주제의 대표 문헌을 올린다.
                {
                    "word": keyword,
                    "patent": "true",
                    "utility": "true",
                    "numOfRows": limit,
                    "pageNo": 1,
                },
            )
        if root is None:
            return []
        records: list[KiprisRecord] = []
        for item in root.iter("item"):
            title = _text(item, "inventionTitle")
            if not title:
                continue
            records.append(
                KiprisRecord(
                    title=title,
                    applicant=_text(item, "applicantName"),
                    application_number=_text(item, "applicationNumber"),
                    application_date=_text(item, "applicationDate"),
                    # IPC는 복수값이 '|'로 이어져 온다 — 대표 1개만 표에 싣는다.
                    ipc=_text(item, "ipcNumber").split("|")[0].strip(),
                    abstract=" ".join(_text(item, "astrtCont").split())[:400],
                )
            )
        logger.info("patents.kipris.sample_done", keyword=keyword, n=len(records))
        return records

    async def stats(self, keyword: str, year_from: int, year_to: int) -> KiprisStats:
        """상위 출원인·IPC 분포 — 검색 결과를 페이지째 받아 클라이언트에서 센다.

        출원인명은 공동출원이 `|`로 이어져 오므로 쪼개서 각각 1건으로 센다
        (실측: '오영미|박성하|박상유'). IPC도 같은 구분자를 쓰는데, 여기서는
        **대표 1개만** 센다 — 부여된 모든 코드를 세면 다중분류 특허가 분포를
        부풀린다.
        """
        if not self.available or not keyword:
            return KiprisStats()
        applicants: Counter[str] = Counter()
        ipc: Counter[str] = Counter()
        total = covered = 0
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT_S) as client:
            for page in range(1, STATS_MAX_PAGES + 1):
                root = await self._get(
                    client,
                    {
                        "word": keyword,
                        "applicationDate": f"{year_from}0101~{year_to}1231",
                        "patent": "true",
                        "utility": "true",
                        "numOfRows": STATS_PAGE_SIZE,
                        "pageNo": page,
                    },
                )
                if root is None:
                    break
                if page == 1:
                    reported = _text(root, ".//count/totalCount")
                    total = int(reported) if reported.isdigit() else 0
                items = list(root.iter("item"))
                if not items:
                    break
                for item in items:
                    covered += 1
                    for name in _text(item, "applicantName").split("|"):
                        if name.strip():
                            applicants[name.strip()] += 1
                    codes = _text(item, "ipcNumber").split("|")
                    if codes and codes[0].strip():
                        ipc[codes[0].strip()] += 1
                if len(items) < STATS_PAGE_SIZE or covered >= total:
                    break
        logger.info(
            "patents.kipris.stats_done",
            keyword=keyword,
            total=total,
            covered=covered,
            n_applicants=len(applicants),
        )
        return KiprisStats(
            applicants=applicants.most_common(TOP_APPLICANTS),
            ipc=ipc.most_common(TOP_IPC),
            total=total,
            covered=covered,
        )

    async def details(self, application_numbers: list[str]) -> list[KiprisDetail]:
        """대표 특허의 서지상세 — 건당 1콜로 **청구항 전문까지** 텍스트로 받는다.

        전문 PDF 경로를 안 쓰는 이유가 여기 있다. PDF는 내려받아 파싱해야 하고
        수백 페이지가 청킹돼 코퍼스를 한 자료가 지배하는 편중을 만든다(철강 4장의
        86% 병리와 같은 형태). 이쪽은 청구항·초록·심사결과·선행문헌·국가R&D가
        이미 구조화된 텍스트라 그 위험이 없다.
        """
        if not self.available or not application_numbers:
            return []
        out: list[KiprisDetail] = []
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT_S) as client:
            for number in application_numbers[:DEFAULT_DETAILS]:
                root = await self._get(client, {"applicationNumber": number}, url=DETAIL_URL)
                if root is None:
                    continue
                detail = _detail_from_xml(root)
                if detail is not None:
                    out.append(detail)
        logger.info("patents.kipris.details_done", requested=len(application_numbers), n=len(out))
        return out


@dataclass
class KiprisRnd:
    """국가연구개발사업 정보 — 이 특허가 어느 부처·사업·과제에서 나왔는가.

    예타·성과분석 보고서에서 "사업의 특허 성과"를 쓰려면 이게 있어야 한다. 특허
    건수만으로는 그 특허가 우리 사업의 결과인지 알 수 없다.
    """

    department: str = ""  # 연구부처명
    project: str = ""  # 연구사업명
    task: str = ""  # 연구과제명
    task_number: str = ""  # 연구개발과제번호
    institute: str = ""  # 주관기관명


@dataclass
class KiprisDetail:
    """서지상세 1건 — 청구항·심사 결과·선행문헌·국가R&D까지."""

    application_number: str
    title: str
    applicants: list[str] = field(default_factory=list)
    ipc: list[str] = field(default_factory=list)
    abstract: str = ""
    claims: list[str] = field(default_factory=list)
    claim_count: str = ""
    register_status: str = ""  # 공개·등록·거절·무효·소멸·취하·포기
    final_disposal: str = ""  # 등록결정(일반)·거절결정 등
    register_date: str = ""
    # 심사관이 인용한 선행기술문헌 번호 — 인용 분석(CPP 계열)의 국내 재료.
    examiner_cited: list[str] = field(default_factory=list)
    rnd: KiprisRnd | None = None


def _detail_from_xml(root: ElementTree.Element) -> KiprisDetail | None:
    """서지상세 응답 → KiprisDetail. 구조는 item 아래 *InfoArray 중첩이다."""
    summary = root.find(".//biblioSummaryInfo")
    if summary is None:
        return None
    number = _text(summary, "applicationNumber")
    title = _text(summary, "inventionTitle")
    if not number and not title:
        return None
    claims: list[str] = []
    for node in root.iter("claim"):
        claim = " ".join((node.text or "").split())
        # '3. 삭제'처럼 번호만 남은 항은 근거가 못 된다.
        if not claim or claim.split(maxsplit=1)[-1].strip() == "삭제":
            continue
        claims.append(claim[:MAX_CLAIM_CHARS])
        if len(claims) >= MAX_CLAIMS:
            break
    # Element는 자식이 없으면 falsy다 — `or`로 폴백하면 초록 노드가 있는데도
    # 엉뚱한 노드를 읽는다(2026-09-06 DeprecationWarning이 잡아낸 잠복 버그).
    abstract_node = root.find(".//abstractInfo")
    abstract = " ".join(
        _text(abstract_node if abstract_node is not None else summary, "astrtCont").split()
    )[:MAX_ABSTRACT_CHARS]
    rnd_node = root.find(".//rndInfo")
    rnd = None
    if rnd_node is not None and _text(rnd_node, "rndTaskName"):
        rnd = KiprisRnd(
            department=_text(rnd_node, "rndDepartmentName"),
            project=_text(rnd_node, "rndProjectName"),
            task=_text(rnd_node, "rndTaskName"),
            task_number=_text(rnd_node, "rndTaskNumber"),
            institute=_text(rnd_node, "rndManagingInstituteName"),
        )
    return KiprisDetail(
        application_number=number,
        title=title,
        applicants=[
            name for node in root.findall(".//applicantInfo") if (name := _text(node, "name"))
        ],
        ipc=[code for node in root.findall(".//ipcInfo") if (code := _text(node, "ipcNumber"))],
        abstract=abstract,
        claims=claims,
        claim_count=_text(summary, "claimCount"),
        register_status=_text(summary, "registerStatus"),
        final_disposal=_text(summary, "finalDisposal"),
        register_date=_text(summary, "registerDate"),
        examiner_cited=[
            num
            for node in root.findall(".//priorArtDocumentsInfo")
            if _text(node, "examinerQuotationFlag") == "Y"
            and (num := _text(node, "documentsNumber"))
        ],
        rnd=rnd,
    )


async def gather_domestic(
    keyword: str, years: list[int], *, client: KiprisClient | None = None
) -> tuple[list[KiprisYearCount], list[KiprisRecord]]:
    """연도별 건수 + 대표 문헌을 한 번에. 실패는 빈 목록으로 흡수한다."""
    kipris = client or KiprisClient()
    if not kipris.available:
        return [], []
    counts, records = await asyncio.gather(
        kipris.yearly_counts(keyword, years),
        kipris.sample_records(keyword),
    )
    return counts, records

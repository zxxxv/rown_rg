"""KIPRIS Plus 응답 파싱 — 공식 규격 샘플로 고정한 단위 테스트.

초기 구현이 세 군데 틀렸다(2026-09-06, 공식 규격 대조로 발견):
1. 호출 주소를 data.go.kr 중계(apis.data.go.kr)로 짚었다 — 실제로는 API 유형이
   LINK라 plus.kipris.or.kr로 직접 나간다.
2. `totalCount`가 body 안인 줄 알았는데 `response/count` 아래다(형제 노드).
3. 헤더(successYN·resultCode)를 안 봐서 인증 실패가 '검색 0건'으로 위장됐다.

세 번째가 특히 위험했다 — 키가 틀려도 "자료가 없네요"로 보였을 것이다.
그래서 여기 테스트는 **실제 응답 XML**을 그대로 쓴다.
"""

import httpx
import pytest

from src.core.config import settings
from src.services.research.patents.kipris import SEARCH_URL, KiprisClient

# 공식 규격의 출력값 샘플(항목 2건으로 축약, 구조·필드명은 그대로).
SEARCH_XML = """<?xml version="1.0" encoding="UTF-8"?>
<response>
  <header>
    <requestMsgID/><responseTime>2017-02-10 13:12:16.1216</responseTime>
    <responseMsgID/><successYN>Y</successYN>
    <resultCode>00</resultCode><resultMsg>NORMAL SERVICE.</resultMsg>
  </header>
  <body>
    <items>
      <item>
        <applicantName>한국전자통신연구원</applicantName>
        <applicationDate>20060616</applicationDate>
        <applicationNumber>1020060054155</applicationNumber>
        <astrtCont>본 발명은 유비쿼터스 센서 네트워크에서의
        원격제어용 센서 노드에 관한 것임.</astrtCont>
        <indexNo>1</indexNo>
        <inventionTitle>원격제어용 센서 노드</inventionTitle>
        <ipcNumber>H04Q 9/00 | G06K 17/00 | H04W 40/02</ipcNumber>
        <registerStatus>소멸</registerStatus>
      </item>
      <item>
        <applicantName>재단법인 포항산업과학연구원</applicantName>
        <applicationDate>20040902</applicationDate>
        <applicationNumber>1020040069905</applicationNumber>
        <astrtCont>다공성 실리콘 층을 이용한 습도 감지용 센서.</astrtCont>
        <indexNo>2</indexNo>
        <inventionTitle>습도 감지용 센서의 제조 방법</inventionTitle>
        <ipcNumber>G01N 27/12</ipcNumber>
        <registerStatus>소멸</registerStatus>
      </item>
    </items>
  </body>
  <count>
    <numOfRows>20</numOfRows><pageNo>1</pageNo><totalCount>22251</totalCount>
  </count>
</response>
"""

# 인증 실패류 — HTTP는 200이고 헤더만 실패를 말한다.
ERROR_XML = """<?xml version="1.0" encoding="UTF-8"?>
<response>
  <header>
    <successYN>N</successYN>
    <resultCode>101</resultCode>
    <resultMsg>SERVICE KEY IS NOT REGISTERED ERROR.</resultMsg>
  </header>
  <body/>
</response>
"""


@pytest.fixture
def mock_httpx(monkeypatch):
    """httpx.AsyncClient를 MockTransport로 갈아끼운다."""

    def _install(xml: str, captured: dict | None = None):
        def handler(request: httpx.Request) -> httpx.Response:
            if captured is not None:
                captured.update(dict(request.url.params))
                captured["_url"] = str(request.url).split("?")[0]
            return httpx.Response(200, content=xml.encode("utf-8"))

        transport = httpx.MockTransport(handler)
        original_init = httpx.AsyncClient.__init__

        def patched_init(self, **kwargs):
            kwargs.setdefault("transport", transport)
            original_init(self, **kwargs)

        monkeypatch.setattr(httpx.AsyncClient, "__init__", patched_init)

    return _install


class TestEndpoint:
    def test_calls_advanced_search_on_kipris_domain(self):
        """포털 중계가 아니라 KIPRIS 자체 도메인의 getAdvancedSearch다."""
        assert SEARCH_URL.startswith("https://plus.kipris.or.kr/")
        assert SEARCH_URL.endswith("/getAdvancedSearch")
        # 경로의 'Sevice' 오타는 KIPRIS 실제 경로 그대로다 — 고치면 404다.
        assert "patUtiModInfoSearchSevice" in SEARCH_URL


class TestYearlyCounts:
    async def test_reads_total_count_from_count_node(self, mock_httpx):
        """totalCount는 body가 아니라 response/count 아래에 있다."""
        mock_httpx(SEARCH_XML)
        counts = await KiprisClient(service_key="k").yearly_counts("센서", [2024])
        assert len(counts) == 1
        assert counts[0].year == 2024
        assert counts[0].count == 22251

    async def test_sends_application_date_range_and_type_flags(self, mock_httpx):
        """연도는 출원일 범위로 자르고, patent·utility를 켜야 결과가 온다."""
        captured: dict = {}
        mock_httpx(SEARCH_XML, captured)
        await KiprisClient(service_key="k").yearly_counts("수소환원제철", [2024])
        assert captured["applicationDate"] == "20240101~20241231"
        assert captured["patent"] == "true"
        assert captured["utility"] == "true"
        assert captured["numOfRows"] == "1"  # 건수만 필요하다 — 예산 규율
        assert captured["ServiceKey"] == "k"

    async def test_one_call_per_year(self, mock_httpx):
        """10년이면 10콜 — 월 1,000회 예산의 근거."""
        mock_httpx(SEARCH_XML)
        client = KiprisClient(service_key="k")
        await client.yearly_counts("센서", list(range(2016, 2026)))
        assert client.calls_used == 10


class TestSampleRecords:
    async def test_parses_official_field_names(self, mock_httpx):
        mock_httpx(SEARCH_XML)
        records = await KiprisClient(service_key="k").sample_records("센서", limit=2)
        assert len(records) == 2
        first = records[0]
        assert first.title == "원격제어용 센서 노드"
        assert first.applicant == "한국전자통신연구원"
        assert first.application_number == "1020060054155"
        assert first.application_date == "20060616"

    async def test_does_not_sort_by_application_date(self, mock_httpx):
        """정렬을 지정하지 않는다 — 기본(관련도순)이 대표 문헌을 올린다.

        2026-09-06 실호출: sortSpec=AD·descSort=true를 넣었더니 '수소환원제철'
        검색에 "팩, 커피, 기저귀, 불가사리…" 같은 키워드 나열형 최신 출원이
        상위를 먹었다. 정렬을 빼자 포항산업과학연구원·포스코홀딩스가 올라왔다.
        """
        captured: dict = {}
        mock_httpx(SEARCH_XML, captured)
        await KiprisClient(service_key="k").sample_records("수소환원제철")
        assert "sortSpec" not in captured
        assert "descSort" not in captured

    async def test_takes_first_ipc_of_pipe_separated_list(self, mock_httpx):
        """ipcNumber는 복수값이 '|'로 이어져 온다 — 표에는 대표 1개만."""
        mock_httpx(SEARCH_XML)
        records = await KiprisClient(service_key="k").sample_records("센서")
        assert records[0].ipc == "H04Q 9/00"

    async def test_abstract_comes_free_with_search(self, mock_httpx):
        """초록은 추가 콜 없이 검색 응답에 딸려 온다 — 유일한 공짜 정성 재료."""
        mock_httpx(SEARCH_XML)
        records = await KiprisClient(service_key="k").sample_records("센서")
        assert "유비쿼터스 센서 네트워크" in records[0].abstract
        assert "\n" not in records[0].abstract  # 공백 정리됨


class TestHeaderErrors:
    async def test_service_key_error_is_not_mistaken_for_empty_result(self, mock_httpx):
        """인증 실패는 HTTP 200으로 온다 — 헤더를 안 보면 '자료 없음'으로 위장된다."""
        mock_httpx(ERROR_XML)
        client = KiprisClient(service_key="wrong")
        assert await client.sample_records("센서") == []
        assert await client.yearly_counts("센서", [2024]) == []

    async def test_missing_key_skips_call_entirely(self, monkeypatch):
        """키가 없으면 콜을 아예 안 쓴다.

        settings를 반드시 비워야 한다 — 클라이언트가 인자 없으면 설정값으로
        폴백하므로, 실제 .env에 키가 들어온 순간 이 테스트가 조용히 무의미해진다
        (2026-09-06 실키 투입 때 발견).
        """
        monkeypatch.setattr(settings, "kipris_service_key", "")
        client = KiprisClient(service_key="")
        assert client.available is False
        assert await client.sample_records("센서") == []
        assert client.calls_used == 0


# 서지상세 공식 샘플(청구항·국가R&D·선행문헌 구조는 그대로, 항목만 축약).
DETAIL_XML = """<?xml version="1.0" encoding="UTF-8"?>
<response>
  <header><successYN>Y</successYN><resultCode>00</resultCode>
  <resultMsg>NORMAL SERVICE.</resultMsg></header>
  <body>
    <item>
      <biblioSummaryInfoArray><biblioSummaryInfo>
        <applicationDate>2005.06.10</applicationDate>
        <applicationNumber>10-2005-0050026</applicationNumber>
        <claimCount>4</claimCount>
        <finalDisposal>등록결정(일반)</finalDisposal>
        <inventionTitle>휴대용 단말기 및 그의 음향분석방법</inventionTitle>
        <registerDate>2012.01.02</registerDate>
        <registerNumber>10-1104063-0000</registerNumber>
        <registerStatus>소멸</registerStatus>
      </biblioSummaryInfo></biblioSummaryInfoArray>
      <ipcInfoArray>
        <ipcInfo><ipcNumber>H04M 1/60</ipcNumber></ipcInfo>
        <ipcInfo><ipcNumber>H04R 1/08</ipcNumber></ipcInfo>
      </ipcInfoArray>
      <abstractInfoArray><abstractInfo>
        <astrtCont> 본 발명은 휴대용 단말기에 관한 것으로, 특히 다단 마이크를
        통해서 음향기기의 사운드를 최적화할 수 있도록 한 장치이다. </astrtCont>
      </abstractInfo></abstractInfoArray>
      <claimInfoArray>
        <claimInfo><claim>1. 음향기기에서 출력되는 오디오신호를 입력받는
        복수개의 마이크와; 가산기와; 비교기로 구성된 휴대용 단말기.</claim></claimInfo>
        <claimInfo><claim>3. 삭제</claim></claimInfo>
        <claimInfo><claim>4. 제1 항에 있어서, 상기 복수개의 마이크는 다수의
        지향성 마이크로 구비되는 것을 특징으로 하는 휴대용 단말기.</claim></claimInfo>
      </claimInfoArray>
      <applicantInfoArray><applicantInfo>
        <name>엘지전자 주식회사</name><engName>LG Electronics Inc.</engName>
      </applicantInfo></applicantInfoArray>
      <priorArtDocumentsInfoArray>
        <priorArtDocumentsInfo>
          <documentsNumber>KR1020050003220 A</documentsNumber>
          <examinerQuotationFlag>Y</examinerQuotationFlag>
        </priorArtDocumentsInfo>
        <priorArtDocumentsInfo>
          <documentsNumber>KR1020050017068 A</documentsNumber>
          <examinerQuotationFlag>N</examinerQuotationFlag>
        </priorArtDocumentsInfo>
      </priorArtDocumentsInfoArray>
      <rndInfoArray><rndInfo>
        <rndDepartmentName>산업통상자원부</rndDepartmentName>
        <rndProjectName>소재부품기술개발사업</rndProjectName>
        <rndTaskName>고효율 음향처리 모듈 개발</rndTaskName>
        <rndTaskNumber>10012345</rndTaskNumber>
        <rndManagingInstituteName>한국산업기술평가관리원</rndManagingInstituteName>
      </rndInfo></rndInfoArray>
    </item>
  </body>
  <count><totalCount>1</totalCount></count>
</response>
"""


class TestDetail:
    async def test_claims_come_as_text_so_no_pdf_is_needed(self, mock_httpx):
        """청구항이 텍스트로 온다 — 전문 PDF를 받을 이유가 사라지는 지점."""
        mock_httpx(DETAIL_XML)
        details = await KiprisClient(service_key="k").details(["1020050050026"])
        assert len(details) == 1
        assert details[0].claims[0].startswith("1. 음향기기에서")

    async def test_deleted_claims_are_dropped(self, mock_httpx):
        """'3. 삭제'는 번호만 남은 항이라 근거가 못 된다."""
        mock_httpx(DETAIL_XML)
        details = await KiprisClient(service_key="k").details(["x"])
        assert all("삭제" not in c for c in details[0].claims)
        assert len(details[0].claims) == 2

    async def test_examination_outcome_and_status(self, mock_httpx):
        mock_httpx(DETAIL_XML)
        d = (await KiprisClient(service_key="k").details(["x"]))[0]
        assert d.final_disposal == "등록결정(일반)"
        assert d.register_status == "소멸"
        assert d.claim_count == "4"

    async def test_only_examiner_cited_prior_art_is_kept(self, mock_httpx):
        """심사관 인용(Y)만 인용 분석의 재료다 — N은 뺀다."""
        mock_httpx(DETAIL_XML)
        d = (await KiprisClient(service_key="k").details(["x"]))[0]
        assert d.examiner_cited == ["KR1020050003220 A"]

    async def test_national_rnd_attribution_is_captured(self, mock_httpx):
        """예타·성과분석에서 '이 특허가 우리 사업의 성과인가'를 가르는 근거."""
        mock_httpx(DETAIL_XML)
        d = (await KiprisClient(service_key="k").details(["x"]))[0]
        assert d.rnd is not None
        assert d.rnd.department == "산업통상자원부"
        assert d.rnd.task_number == "10012345"

    async def test_applicant_and_ipc_lists(self, mock_httpx):
        mock_httpx(DETAIL_XML)
        d = (await KiprisClient(service_key="k").details(["x"]))[0]
        assert d.applicants == ["엘지전자 주식회사"]
        assert d.ipc == ["H04M 1/60", "H04R 1/08"]

    async def test_detail_calls_are_capped(self, mock_httpx):
        """건당 1콜이라 상한이 곧 예산이다."""
        mock_httpx(DETAIL_XML)
        client = KiprisClient(service_key="k")
        await client.details([f"num{i}" for i in range(10)])
        assert client.calls_used == 3  # DEFAULT_DETAILS


class TestForeignNormalization:
    """해외 응답의 표기 흔들림 정리 — 실호출 육안 검사에서 나온 결함 둘."""

    def test_applicant_variants_merge_by_key(self):
        """같은 회사가 관청마다 다른 표기로 와 순위를 나눠 가졌다(실측)."""
        from src.services.research.patents.foreign import _merge_key

        assert _merge_key("Carbon Technology Holdings, LLC") == _merge_key(
            "CARBON TECHNOLOGY HOLDINGS, LLC"
        )
        assert _merge_key("HYBRIT Development AB") == _merge_key("HYBRIT DEVELOPMENT AB")

    def test_different_companies_do_not_merge(self):
        from src.services.research.patents.foreign import _merge_key

        assert _merge_key("NIPPON STEEL") != _merge_key("JFE STEEL")

    def test_transliterated_names_stay_separate(self):
        """음차는 못 묶는다 - 번역이지 정규화가 아니다(문서화된 한계)."""
        from src.services.research.patents.foreign import _merge_key

        assert _merge_key("ハイブリット ディベロップメント アーベー") != _merge_key(
            "HYBRIT Development AB"
        )

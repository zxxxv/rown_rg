from __future__ import annotations

from uuid import UUID, uuid4
from xml.etree import ElementTree

import pytest

from src.core.exceptions import ValidationError
from src.db.models.patent_document import PatentDocument
from src.db.models.patent_search import PatentSearch
from src.db.models.project_source import ProjectSource
from src.services.patents.kipris_client import KiprisClientError
from src.services.patents.patent_service import PatentService
from src.services.patents.query_builder import PatentSearchCriteria

SEARCH_XML = """
<response>
  <header>
    <resultCode>00</resultCode>
    <successYN>Y</successYN>
  </header>
  <body>
    <count>
      <totalCount>1</totalCount>
      <pageNo>1</pageNo>
      <numOfRows>20</numOfRows>
    </count>
    <items>
      <item>
        <applicationNumber>10-2026-0000001</applicationNumber>
        <inventionTitle>AI 반도체 검사 장치</inventionTitle>
        <applicantName>테스트전자</applicantName>
        <applicationDate>20260901</applicationDate>
        <registerStatus>등록</registerStatus>
        <ipcNumber>H01L</ipcNumber>
        <astrtCont>반도체 검사에 관한 발명</astrtCont>
      </item>
    </items>
  </body>
</response>
"""

DETAIL_XML = """
<response>
  <header>
    <resultCode>00</resultCode>
    <successYN>Y</successYN>
  </header>
  <body>
    <biblioSummaryInfo>
      <applicationNumber>10-2026-0000001</applicationNumber>
      <inventionTitle>AI 반도체 검사 장치</inventionTitle>
      <applicationDate>20260901</applicationDate>
      <registerStatus>등록</registerStatus>
      <registerNumber>10-9999999</registerNumber>
      <registerDate>20260920</registerDate>
      <claimCount>1</claimCount>
    </biblioSummaryInfo>
    <applicantInfo>
      <name>테스트전자</name>
    </applicantInfo>
    <inventorInfo>
      <name>홍길동</name>
    </inventorInfo>
    <ipcInfo>
      <ipcNumber>H01L</ipcNumber>
    </ipcInfo>
    <abstractInfo>
      <astrtCont>AI를 이용해 반도체 상태를 검사한다.</astrtCont>
    </abstractInfo>
    <claimsInfo>
      <claim>청구항 1. AI 기반 반도체 검사 장치.</claim>
    </claimsInfo>
  </body>
</response>
"""


class ScalarResult:
    def __init__(self, value: object | None) -> None:
        self._value = value

    def scalar_one_or_none(self) -> object | None:
        return self._value


class FakeSession:
    """PatentService가 사용하는 최소 AsyncSession 인터페이스만 구현."""

    def __init__(self, execute_values: list[object | None] | None = None) -> None:
        self.execute_values = list(execute_values or [])
        self.added: list[object] = []
        self.flush_count = 0
        self.refresh_count = 0

    def add(self, instance: object) -> None:
        self.added.append(instance)

    async def flush(self) -> None:
        self.flush_count += 1

        # 실제 DB에서는 server_default(gen_random_uuid())가 ID를 만든다.
        # 단위 테스트에서는 DB가 없으므로 FakeSession이 대신 UUID를 부여한다.
        for instance in self.added:
            if hasattr(instance, "id") and getattr(instance, "id", None) is None:
                setattr(instance, "id", uuid4())

    async def refresh(self, instance: object) -> None:
        self.refresh_count += 1

    async def execute(self, statement: object) -> ScalarResult:
        if not self.execute_values:
            raise AssertionError("예상하지 않은 session.execute() 호출")
        return ScalarResult(self.execute_values.pop(0))

    async def commit(self) -> None:
        raise AssertionError("PatentService는 request session에서 commit()하면 안 됩니다")

    async def rollback(self) -> None:
        raise AssertionError("PatentService는 happy path에서 rollback()하면 안 됩니다")


class FakeKiprisClient:
    available = True

    def __init__(self) -> None:
        self.search_params: dict[str, str | int] | None = None
        self.detail_calls: list[str] = []
        self.fail_detail_for: set[str] = set()

    async def search(
        self,
        params: dict[str, str | int],
    ) -> ElementTree.Element:
        self.search_params = params
        return ElementTree.fromstring(SEARCH_XML)

    async def detail(self, application_number: str) -> ElementTree.Element:
        self.detail_calls.append(application_number)
        if application_number in self.fail_detail_for:
            raise KiprisClientError("detail failed")
        return ElementTree.fromstring(DETAIL_XML)


def make_search_row(
    *,
    project_id: UUID,
    search_id: UUID,
    application_numbers: list[str],
) -> PatentSearch:
    return PatentSearch(
        id=search_id,
        project_id=project_id,
        created_by=uuid4(),
        query_text="반도체",
        search_expression="FREE=[반도체] AND RIGHT=[특허]",
        kipris_params={
            "word": "반도체",
            "patent": "true",
            "utility": "false",
            "pageNo": 1,
            "numOfRows": 20,
        },
        results=[
            {
                "application_number": number,
                "invention_title": f"특허 {number}",
            }
            for number in application_numbers
        ],
        total_count=len(application_numbers),
        page_no=1,
        num_of_rows=20,
    )


@pytest.mark.asyncio
async def test_search_saves_candidate_snapshot_only() -> None:
    project_id = uuid4()
    user_id = uuid4()
    session = FakeSession()
    client = FakeKiprisClient()
    service = PatentService(session, client=client)  # type: ignore[arg-type]

    row = await service.search(
        project_id=project_id,
        created_by=user_id,
        criteria=PatentSearchCriteria(
            query="반도체",
            ipc="H01L",
            page_no=1,
            num_of_rows=20,
        ),
    )

    assert row.id is not None
    assert row.project_id == project_id
    assert row.total_count == 1
    assert row.results[0]["application_number"] == "10-2026-0000001"

    assert client.search_params is not None
    assert client.search_params["word"] == "반도체"
    assert client.search_params["ipcNumber"] == "H01L"

    # 검색만 했을 때는 후보 스냅샷만 저장해야 한다.
    assert len([x for x in session.added if isinstance(x, PatentSearch)]) == 1
    assert not any(isinstance(x, ProjectSource) for x in session.added)
    assert not any(isinstance(x, PatentDocument) for x in session.added)


@pytest.mark.asyncio
async def test_import_selected_creates_source_and_document_only_for_selection() -> None:
    project_id = uuid4()
    user_id = uuid4()
    search_id = uuid4()
    application_number = "10-2026-0000001"

    search_row = make_search_row(
        project_id=project_id,
        search_id=search_id,
        application_numbers=[application_number],
    )

    # execute #1: get_search(), execute #2: duplicate lookup -> 없음
    session = FakeSession([search_row, None])
    client = FakeKiprisClient()
    service = PatentService(session, client=client)  # type: ignore[arg-type]

    results = await service.import_selected(
        project_id=project_id,
        search_id=search_id,
        selected_by=user_id,
        application_numbers=[application_number],
    )

    assert len(results) == 1
    assert results[0].status == "imported"
    assert results[0].application_number == application_number

    sources = [x for x in session.added if isinstance(x, ProjectSource)]
    documents = [x for x in session.added if isinstance(x, PatentDocument)]

    assert len(sources) == 1
    assert len(documents) == 1

    source = sources[0]
    document = documents[0]

    assert source.source_type == "patent"
    assert source.project_id == project_id
    assert source.metadata_["application_number"] == application_number
    assert "# AI 반도체 검사 장치" in source.metadata_["content_md"]

    assert document.project_id == project_id
    assert document.project_source_id == source.id
    assert document.search_id == search_id
    assert document.selected_by == user_id
    assert document.application_number == application_number
    assert document.title == "AI 반도체 검사 장치"
    assert document.claims == ["청구항 1. AI 기반 반도체 검사 장치."]

    assert client.detail_calls == [application_number]


@pytest.mark.asyncio
async def test_import_rejects_application_number_not_in_search_snapshot() -> None:
    project_id = uuid4()
    search_id = uuid4()

    search_row = make_search_row(
        project_id=project_id,
        search_id=search_id,
        application_numbers=["10-2026-0000001"],
    )
    session = FakeSession([search_row])
    client = FakeKiprisClient()
    service = PatentService(session, client=client)  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        await service.import_selected(
            project_id=project_id,
            search_id=search_id,
            selected_by=uuid4(),
            application_numbers=["10-2026-9999999"],
        )

    assert client.detail_calls == []
    assert not any(isinstance(x, ProjectSource) for x in session.added)
    assert not any(isinstance(x, PatentDocument) for x in session.added)


@pytest.mark.asyncio
async def test_duplicate_import_is_reported_without_calling_detail() -> None:
    project_id = uuid4()
    search_id = uuid4()
    application_number = "10-2026-0000001"
    existing_source_id = uuid4()

    search_row = make_search_row(
        project_id=project_id,
        search_id=search_id,
        application_numbers=[application_number],
    )
    existing = PatentDocument(
        id=uuid4(),
        project_id=project_id,
        project_source_id=existing_source_id,
        search_id=search_id,
        selected_by=uuid4(),
        application_number=application_number,
        title="기존 저장 특허",
        applicant_names=[],
        inventor_names=[],
        application_date="",
        register_status="",
        register_number="",
        register_date="",
        open_number="",
        open_date="",
        publication_number="",
        publication_date="",
        ipc_codes=[],
        abstract="",
        claims=[],
        claim_count="",
        final_disposal="",
        examiner_cited=[],
        rnd_info={},
        content_md="# 기존 저장 특허\n",
        raw_data={},
    )

    # execute #1: search 조회, execute #2: duplicate 조회
    session = FakeSession([search_row, existing])
    client = FakeKiprisClient()
    service = PatentService(session, client=client)  # type: ignore[arg-type]

    results = await service.import_selected(
        project_id=project_id,
        search_id=search_id,
        selected_by=uuid4(),
        application_numbers=[application_number],
    )

    assert len(results) == 1
    assert results[0].status == "already_imported"
    assert results[0].document_id == existing.id
    assert results[0].source_id == existing_source_id
    assert client.detail_calls == []

    assert not any(isinstance(x, ProjectSource) for x in session.added)
    assert not any(isinstance(x, PatentDocument) for x in session.added)


@pytest.mark.asyncio
async def test_detail_failure_returns_partial_failure_without_db_insert() -> None:
    project_id = uuid4()
    search_id = uuid4()
    application_number = "10-2026-0000001"

    search_row = make_search_row(
        project_id=project_id,
        search_id=search_id,
        application_numbers=[application_number],
    )

    session = FakeSession([search_row, None])
    client = FakeKiprisClient()
    client.fail_detail_for.add(application_number)
    service = PatentService(session, client=client)  # type: ignore[arg-type]

    results = await service.import_selected(
        project_id=project_id,
        search_id=search_id,
        selected_by=uuid4(),
        application_numbers=[application_number],
    )

    assert len(results) == 1
    assert results[0].status == "failed"
    assert results[0].error == "detail failed"

    assert not any(isinstance(x, ProjectSource) for x in session.added)
    assert not any(isinstance(x, PatentDocument) for x in session.added)

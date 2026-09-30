from xml.etree import ElementTree

import pytest

from src.services.patents.parser import (
    build_content_markdown,
    parse_detail_response,
    parse_search_response,
)


@pytest.mark.unit
def test_parse_search_response() -> None:
    root = ElementTree.fromstring(
        """
        <response>
          <header><resultCode>00</resultCode></header>
          <body>
            <items>
              <item>
                <applicantName>삼성전자</applicantName>
                <applicationDate>2025/01/02 00:00:00</applicationDate>
                <applicationNumber>1020250000001</applicationNumber>
                <astrtCont>반도체 센서 초록</astrtCont>
                <drawing>thumb.jpg</drawing>
                <bigDrawing>large.jpg</bigDrawing>
                <inventionTitle>반도체 센서</inventionTitle>
                <ipcNumber>H01L 21/00 | G01N 1/00</ipcNumber>
                <openDate>2026/01/01 00:00:00</openDate>
                <openNumber>1020260000001</openNumber>
                <publicationDate>2026/02/01 00:00:00</publicationDate>
                <publicationNumber>1020260001000</publicationNumber>
                <registerDate>2026/03/01 00:00:00</registerDate>
                <registerNumber>1000000000001</registerNumber>
                <registerStatus>등록</registerStatus>
              </item>
            </items>
          </body>
          <count>
            <numOfRows>20</numOfRows>
            <pageNo>1</pageNo>
            <totalCount>17</totalCount>
          </count>
        </response>
        """
    )

    parsed = parse_search_response(root)

    assert parsed.total_count == 17
    assert parsed.page_no == 1
    assert parsed.num_of_rows == 20
    assert len(parsed.items) == 1
    assert parsed.items[0].application_number == "1020250000001"
    assert parsed.items[0].register_status == "등록"
    assert parsed.items[0].big_drawing_url == "large.jpg"


@pytest.mark.unit
def test_parse_detail_response_and_build_markdown() -> None:
    root = ElementTree.fromstring(
        """
        <response>
          <body>
            <item>
              <biblioSummaryInfo>
                <applicationNumber>1020250000001</applicationNumber>
                <applicationDate>2025/01/02</applicationDate>
                <inventionTitle>반도체 센서</inventionTitle>
                <registerStatus>등록</registerStatus>
                <registerNumber>1000000000001</registerNumber>
                <registerDate>2026/03/01</registerDate>
                <openNumber>1020260000001</openNumber>
                <openDate>2026/01/01</openDate>
                <publicationNumber>1020260001000</publicationNumber>
                <publicationDate>2026/02/01</publicationDate>
                <claimCount>2</claimCount>
                <finalDisposal>등록결정(일반)</finalDisposal>
              </biblioSummaryInfo>
              <applicantInfoArray>
                <applicantInfo><name>삼성전자</name></applicantInfo>
              </applicantInfoArray>
              <inventorInfoArray>
                <inventorInfo><name>홍길동</name></inventorInfo>
              </inventorInfoArray>
              <ipcInfoArray>
                <ipcInfo><ipcNumber>H01L 21/00</ipcNumber></ipcInfo>
              </ipcInfoArray>
              <abstractInfoArray>
                <abstractInfo><astrtCont>센서의 상세 초록입니다.</astrtCont></abstractInfo>
              </abstractInfoArray>
              <claimInfoArray>
                <claimInfo><claim>1. 반도체 센서를 포함하는 장치.</claim></claimInfo>
                <claimInfo><claim>2. 제1항에 따른 장치.</claim></claimInfo>
              </claimInfoArray>
              <priorArtDocumentsInfoArray>
                <priorArtDocumentsInfo>
                  <examinerQuotationFlag>Y</examinerQuotationFlag>
                  <documentsNumber>KR1020200000001</documentsNumber>
                </priorArtDocumentsInfo>
              </priorArtDocumentsInfoArray>
              <rndInfoArray>
                <rndInfo>
                  <rndDepartmentName>산업통상자원부</rndDepartmentName>
                  <rndProjectName>반도체 사업</rndProjectName>
                  <rndTaskName>센서 개발</rndTaskName>
                  <rndTaskNumber>RND-1</rndTaskNumber>
                  <rndManagingInstituteName>충북대학교</rndManagingInstituteName>
                </rndInfo>
              </rndInfoArray>
            </item>
          </body>
        </response>
        """
    )

    detail = parse_detail_response(root)

    assert detail is not None
    assert detail.application_number == "1020250000001"
    assert detail.applicants == ["삼성전자"]
    assert detail.inventors == ["홍길동"]
    assert len(detail.claims) == 2
    assert detail.examiner_cited == ["KR1020200000001"]
    assert detail.rnd["task"] == "센서 개발"

    markdown = build_content_markdown(detail)
    assert "# 반도체 센서" in markdown
    assert "## 청구항" in markdown
    assert "KR1020200000001" in markdown

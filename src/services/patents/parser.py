"""KIPRIS XML 응답을 API/DB에서 쓰는 내부 DTO로 정규화."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any
from xml.etree import ElementTree


@dataclass(frozen=True)
class PatentCandidate:
    application_number: str
    invention_title: str
    applicant_name: str = ""
    application_date: str = ""
    register_status: str = ""
    register_number: str = ""
    register_date: str = ""
    open_number: str = ""
    open_date: str = ""
    publication_number: str = ""
    publication_date: str = ""
    ipc_number: str = ""
    abstract: str = ""
    drawing_url: str = ""
    big_drawing_url: str = ""

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class PatentSearchPage:
    total_count: int
    page_no: int
    num_of_rows: int
    items: list[PatentCandidate] = field(default_factory=list)


@dataclass(frozen=True)
class PatentDetail:
    application_number: str
    title: str
    applicants: list[str] = field(default_factory=list)
    inventors: list[str] = field(default_factory=list)
    application_date: str = ""
    register_status: str = ""
    register_number: str = ""
    register_date: str = ""
    open_number: str = ""
    open_date: str = ""
    publication_number: str = ""
    publication_date: str = ""
    ipc: list[str] = field(default_factory=list)
    abstract: str = ""
    claims: list[str] = field(default_factory=list)
    claim_count: str = ""
    final_disposal: str = ""
    examiner_cited: list[str] = field(default_factory=list)
    rnd: dict[str, str] = field(default_factory=dict)
    raw_data: dict[str, Any] = field(default_factory=dict)


def _text(node: ElementTree.Element | None, tag: str) -> str:
    if node is None:
        return ""
    found = node.find(tag)
    return " ".join((found.text or "").split()) if found is not None and found.text else ""


def _split_pipe(value: str) -> list[str]:
    return [part.strip() for part in value.split("|") if part.strip()]


def _int_text(root: ElementTree.Element, path: str, default: int) -> int:
    value = root.findtext(path, "")
    return int(value) if value.isdigit() else default


def _element_to_data(node: ElementTree.Element) -> Any:
    """ElementTree를 JSONB에 저장 가능한 dict/list/scalar로 바꾼다."""
    children = list(node)
    if not children:
        return " ".join((node.text or "").split())

    out: dict[str, Any] = {}
    for child in children:
        value = _element_to_data(child)
        current = out.get(child.tag)
        if current is None:
            out[child.tag] = value
        elif isinstance(current, list):
            current.append(value)
        else:
            out[child.tag] = [current, value]
    return out


def parse_search_response(root: ElementTree.Element) -> PatentSearchPage:
    items: list[PatentCandidate] = []
    for item in root.findall(".//items/item"):
        application_number = _text(item, "applicationNumber")
        title = _text(item, "inventionTitle")
        # 출원번호가 없는 행은 import 키가 될 수 없으므로 후보에서 제외한다.
        if not application_number:
            continue
        items.append(
            PatentCandidate(
                application_number=application_number,
                invention_title=title,
                applicant_name=_text(item, "applicantName"),
                application_date=_text(item, "applicationDate"),
                register_status=_text(item, "registerStatus"),
                register_number=_text(item, "registerNumber"),
                register_date=_text(item, "registerDate"),
                open_number=_text(item, "openNumber"),
                open_date=_text(item, "openDate"),
                publication_number=_text(item, "publicationNumber"),
                publication_date=_text(item, "publicationDate"),
                ipc_number=_text(item, "ipcNumber"),
                abstract=_text(item, "astrtCont"),
                drawing_url=_text(item, "drawing"),
                big_drawing_url=_text(item, "bigDrawing"),
            )
        )

    return PatentSearchPage(
        total_count=_int_text(root, ".//count/totalCount", len(items)),
        page_no=_int_text(root, ".//count/pageNo", 1),
        num_of_rows=_int_text(root, ".//count/numOfRows", len(items)),
        items=items,
    )


def parse_detail_response(root: ElementTree.Element) -> PatentDetail | None:
    summary = root.find(".//biblioSummaryInfo")
    if summary is None:
        return None

    application_number = _text(summary, "applicationNumber")
    title = _text(summary, "inventionTitle")
    if not application_number and not title:
        return None

    applicants = [
        name for node in root.findall(".//applicantInfo") if (name := _text(node, "name"))
    ]
    inventors = [name for node in root.findall(".//inventorInfo") if (name := _text(node, "name"))]
    ipc = [code for node in root.findall(".//ipcInfo") if (code := _text(node, "ipcNumber"))]

    abstract_node = root.find(".//abstractInfo")
    abstract = _text(abstract_node if abstract_node is not None else summary, "astrtCont")

    claims: list[str] = []
    for node in root.iter("claim"):
        claim = " ".join((node.text or "").split())
        if not claim or claim.split(maxsplit=1)[-1].strip() == "삭제":
            continue
        claims.append(claim)

    examiner_cited = [
        number
        for node in root.findall(".//priorArtDocumentsInfo")
        if _text(node, "examinerQuotationFlag") == "Y"
        and (number := _text(node, "documentsNumber"))
    ]

    rnd_node = root.find(".//rndInfo")
    rnd: dict[str, str] = {}
    if rnd_node is not None and _text(rnd_node, "rndTaskName"):
        rnd = {
            "department": _text(rnd_node, "rndDepartmentName"),
            "project": _text(rnd_node, "rndProjectName"),
            "task": _text(rnd_node, "rndTaskName"),
            "task_number": _text(rnd_node, "rndTaskNumber"),
            "institute": _text(rnd_node, "rndManagingInstituteName"),
        }

    return PatentDetail(
        application_number=application_number,
        title=title,
        applicants=applicants,
        inventors=inventors,
        application_date=_text(summary, "applicationDate"),
        register_status=_text(summary, "registerStatus"),
        register_number=_text(summary, "registerNumber"),
        register_date=_text(summary, "registerDate"),
        open_number=_text(summary, "openNumber"),
        open_date=_text(summary, "openDate"),
        publication_number=_text(summary, "publicationNumber"),
        publication_date=_text(summary, "publicationDate"),
        ipc=ipc,
        abstract=abstract,
        claims=claims,
        claim_count=_text(summary, "claimCount"),
        final_disposal=_text(summary, "finalDisposal"),
        examiner_cited=examiner_cited,
        rnd=rnd,
        raw_data=_element_to_data(root),
    )


def build_content_markdown(detail: PatentDetail) -> str:
    """ProjectSource.metadata.content_md에 넣을 검색·인용용 정규화 본문."""
    lines = [
        f"# {detail.title or detail.application_number}",
        "",
        f"- 출원번호: {detail.application_number}",
        f"- 출원일: {detail.application_date or '-'}",
        f"- 출원인: {', '.join(detail.applicants) or '-'}",
        f"- 발명자: {', '.join(detail.inventors) or '-'}",
        f"- IPC: {', '.join(detail.ipc) or '-'}",
        f"- 권리상태: {detail.register_status or '-'}",
        f"- 등록번호: {detail.register_number or '-'}",
        f"- 등록일: {detail.register_date or '-'}",
        f"- 공개번호: {detail.open_number or '-'}",
        f"- 공고번호: {detail.publication_number or '-'}",
        "",
        "## 초록",
        "",
        detail.abstract or "초록 없음",
    ]

    if detail.claims:
        lines.extend(["", "## 청구항", ""])
        lines.extend(f"{index}. {claim}" for index, claim in enumerate(detail.claims, start=1))

    if detail.examiner_cited:
        lines.extend(
            [
                "",
                "## 심사관 인용 선행문헌",
                "",
                *[f"- {number}" for number in detail.examiner_cited],
            ]
        )

    if detail.rnd:
        lines.extend(
            [
                "",
                "## 국가연구개발사업 정보",
                "",
                f"- 연구부처: {detail.rnd.get('department') or '-'}",
                f"- 연구사업: {detail.rnd.get('project') or '-'}",
                f"- 연구과제: {detail.rnd.get('task') or '-'}",
                f"- 과제번호: {detail.rnd.get('task_number') or '-'}",
                f"- 주관기관: {detail.rnd.get('institute') or '-'}",
            ]
        )

    return "\n".join(lines).strip() + "\n"

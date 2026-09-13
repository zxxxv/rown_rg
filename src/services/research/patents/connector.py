"""특허 커넥터 — 집계 결과를 **자료 1건**으로 만들어 기존 수집 경로에 태운다.

설계의 핵심은 산출물의 형태다. 검색 결과 목록이 아니라 표·검색식·방법론을 담은
마크다운 **문서**를 만들어 `CollectedSource`로 흘려보낸다. 그러면 청킹·색인·검색·
인용·참고문헌이 전부 기존 경로를 그대로 탄다 — 새 검색 경로도, 새 인용 규칙도
필요 없다.

두 가지가 여기서 결정된다:

1. **수치는 LLM을 거치지 않는다.** SQL/API가 센 값이 표로 직행하므로 특허 통계에
   대한 환각이 구조적으로 0이다.
2. **방법론이 자료 안에 있다.** a05(특허분석)가 요구하는 "검색 프로세스 및 유효
   데이터 도출 흐름도"는 검색식·기간·DB·수집일이 본문에 실려야 성립한다. 본문에
   싣지 않으면 그 절은 방법론을 지어낸다.

자격증명이 하나도 없으면 ``build_patent_source``는 None을 돌려준다 — 수집은 그대로
계속된다(커넥터 실패가 런을 죽이지 않는다는 챕터 격리와 같은 원칙).
"""

from __future__ import annotations

import re

import structlog

from src.core.clock import now
from src.services.research.patents.foreign import (
    ForeignPatentClient,
    ForeignStats,
    _merge_key,
)
from src.services.research.patents.kipris import (
    KiprisClient,
    KiprisDetail,
    KiprisRecord,
    KiprisStats,
    KiprisYearCount,
)
from src.services.research.patents.query import PatentQuery, countries_phrase, country_label
from src.services.research.web_research import CollectedSource

logger = structlog.get_logger(__name__)

# KIPRIS 검색식의 필드 지정(`TL=[...]` 명칭 · `AB=[]` 초록 · `CL=[]` 청구범위 ·
# `IPC=[]` 분류). 담당자가 KIPRIS 화면에서 쓰던 식을 그대로 붙여 넣으므로 여기까지
# 온다 — 방법론 절의 범위 설명이 이 여부에 따라 갈린다.
_FIELD_QUALIFIED = re.compile(r"[A-Za-z]{2,4}\s*=\s*\[")

# 이 자료의 참고문헌 표기용 식별자 — URL이 아니라 DB 이름이 출처다.
KIPRIS_SOURCE_URL = "https://plus.kipris.or.kr/"


def _table(headers: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return ""
    head = "| " + " | ".join(headers) + " |"
    sep = "| " + " | ".join("---" for _ in headers) + " |"
    body = "\n".join("| " + " | ".join(r) + " |" for r in rows)
    return f"{head}\n{sep}\n{body}"


def _domestic_section(
    counts: list[KiprisYearCount],
    records: list[KiprisRecord],
    details: list[KiprisDetail] | None = None,
) -> str:
    # 전 연도가 0이면 표를 싣지 않는다 — 0으로 채운 표는 "조사했더니 없었다"가
    # 아니라 "검색어가 안 맞았다"일 가능성이 크고, 0 행렬은 근거로 못 쓴다.
    counts = [c for c in counts if c.count > 0] if any(c.count for c in counts) else []
    if not counts and not records:
        return ""
    out = ["## 국내 출원 현황(KIPRIS)\n"]
    if counts:
        rows = [[str(c.year), f"{c.count:,}"] for c in counts]
        out.append(
            "### 표. 연도별 국내 특허 출원 건수\n\n"
            f"{_table(['출원연도', '출원 건수'], rows)}\n\n"
            "출처: KIPRIS Plus 특허·실용 서지정보 검색 API\n"
        )
    if records:
        rows = [
            [r.application_date or "-", r.title[:50], r.applicant[:30] or "-", r.ipc[:20] or "-"]
            for r in records
        ]
        out.append(
            # '최근'이라 쓰면 안 된다 — 정렬을 관련도순으로 되돌렸기 때문에 목록에
            # 2011년 건도 섞인다(2026-09-06 실호출). 제목이 정렬을 거짓으로 말하면
            # 독자가 시계열로 읽는다.
            "### 표. 주요 국내 출원 문헌(관련도순)\n\n"
            f"{_table(['출원일', '발명의 명칭', '출원인', 'IPC'], rows)}\n\n"
            "출처: KIPRIS Plus 특허·실용 서지정보 검색 API\n"
        )
        # 서지상세를 못 받았을 때(콜 예산 소진·오류)의 정성 재료 폴백. 검색 응답의
        # 초록은 추가 콜 없이 이미 손에 있는데, 안 쓰면 그 절은 표만 남는다.
        if not details:
            for r in records[:3]:
                if r.abstract:
                    out.append(f"**{r.title[:60]}** — {r.abstract}\n")
    return "\n".join(out)


def _domestic_stats_section(stats: KiprisStats) -> str:
    """국내 상위 출원인·IPC 분포 — BigQuery 없이 나오는 경쟁 구도·기술 집중도.

    HHI는 **상위권 내부 점유율**로 낸 근사다. 전수 기준이 아니라는 사실을 표 밑에
    같이 적는다 — 지수는 기준이 안 보이면 과대 해석되는 대표적인 숫자다.
    """
    if not stats.applicants and not stats.ipc:
        return ""
    out = ["## 국내 경쟁 구도·기술 분포(KIPRIS)\n"]
    scope = (
        f"전체 {stats.total:,}건 중 상위 {stats.covered:,}건 표본"
        if stats.is_sample
        else f"전체 {stats.total:,}건 전수"
    )
    if stats.applicants:
        top_total = sum(n for _, n in stats.applicants)
        rows = [
            [str(i), name[:40], f"{n:,}", f"{n / top_total * 100:.1f}%"]
            for i, (name, n) in enumerate(stats.applicants, start=1)
        ]
        hhi = sum((n / top_total * 100) ** 2 for _, n in stats.applicants) if top_total else 0.0
        out.append(
            "### 표. 국내 상위 출원인\n\n"
            f"{_table(['순위', '출원인', '출원 건수', '상위권 내 점유율'], rows)}\n\n"
            f"상위 {len(stats.applicants)}개 출원인 내부 기준 허핀달-허쉬만 지수(HHI)는 "
            f"{hhi:,.0f}이다(전수 기준이 아니라 상위권 내부 점유율로 산출한 근사값).\n\n"
            # 자유검색 전수 집계라 초록에 용어를 대량 나열한 출원이 함께 잡힌다.
            # 2026-09-07 실측: '수소환원제철' 국내 1위가 그런 출원사(165건)로 나왔다.
            # 대표 문헌 표는 관련도순이라 이 왜곡이 없으므로, 독자를 그쪽으로 보낸다.
            "이 순위는 자유검색 결과의 전수 집계라 **초록에 다수 용어를 나열한 출원**이 "
            "함께 잡힌다 — 해당 기술의 주력 주체를 가릴 때는 대표 문헌 표(관련도순)를 "
            "함께 보아야 한다.\n\n"
            f"출처: KIPRIS Plus 특허·실용 검색({scope} 집계)\n"
        )
    if stats.ipc:
        rows = [[code, f"{n:,}"] for code, n in stats.ipc]
        out.append(
            "### 표. IPC 분류별 출원 분포(대표 분류 기준)\n\n"
            f"{_table(['IPC', '출원 건수'], rows)}\n\n"
            f"출처: KIPRIS Plus 특허·실용 검색({scope} 집계)\n"
        )
    return "\n".join(out)


def _detail_section(details: list[KiprisDetail]) -> str:
    """대표 특허 상세 — 청구항·심사결과·국가R&D. 특허 절의 **정성** 재료다.

    표(집계)만으로는 "무엇에 대한 특허인가"를 못 쓴다. 반대로 전문 PDF를 넣으면
    수백 청크가 코퍼스를 지배한다. 청구항 상위 몇 개 + 초록이 그 사이의 답이다.
    """
    if not details:
        return ""
    out = ["## 대표 특허 상세(KIPRIS 서지상세)"]
    for d in details:
        head = f"### {d.title}"
        out.append(head)
        meta = [f"출원번호 {d.application_number}"]
        if d.applicants:
            meta.append("출원인 " + ", ".join(d.applicants[:3]))
        if d.ipc:
            meta.append("IPC " + ", ".join(d.ipc[:3]))
        if d.register_status:
            meta.append(f"상태 {d.register_status}")
        if d.final_disposal:
            meta.append(f"최종처분 {d.final_disposal}")
        if d.claim_count:
            meta.append(f"청구항 {d.claim_count}개")
        out.append("- " + " / ".join(meta))
        if d.rnd is not None:
            # 국가R&D 정보는 예타·성과분석에서 "이 특허가 우리 사업의 성과인가"를
            # 가르는 유일한 근거다. 건수만으로는 귀속을 알 수 없다.
            rnd = [x for x in (d.rnd.department, d.rnd.project, d.rnd.task) if x]
            if d.rnd.task_number:
                rnd.append(f"과제번호 {d.rnd.task_number}")
            out.append("- 국가연구개발사업: " + " / ".join(rnd))
        if d.examiner_cited:
            out.append("- 심사관 인용 선행문헌: " + ", ".join(d.examiner_cited[:5]))
        if d.abstract:
            out.append("")
            out.append(d.abstract)
        for i, claim in enumerate(d.claims, start=1):
            # 인용부호로 감싸 본문 문장과 섞이지 않게 — 청구항은 법적 문언이라
            # 요약·윤문 대상이 아니고 그대로 인용되어야 한다.
            out.append(f"> 청구항 {i}: {claim}")
        out.append("")
    out.append("출처: KIPRIS Plus 서지상세정보(getBibliographyDetailInfoSearch)")
    return "\n".join(out) + "\n"


def _foreign_section(stats: ForeignStats, query: PatentQuery) -> str:
    """국가별 출원 비교 — a05의 '국가별 점유율·활동도'. BigQuery가 맡던 축이다.

    총 건수는 각 관청 검색의 `totalSearchCount`라 **정확**하고, 출원인은 그 콜에
    딸려 온 첫 페이지 표본이라 **표본**이다. 둘의 근거가 다르므로 표를 나누고
    각각 무엇에 기반했는지 밝힌다.
    """
    if not stats.has_data:
        return ""
    total = stats.total
    rows = [
        [
            country_label(c.country),
            f"{c.total:,}",
            f"{c.total / total * 100:.1f}%" if total else "-",
        ]
        for c in sorted(stats.countries, key=lambda x: -x.total)
    ]
    # WO는 대상국에 들어 있을 때만 설명한다 — 표에 없는 축을 해설하면 독자가 찾게 된다.
    wo_note = (
        "WO는 국가가 아니라 PCT 국제출원이다. "
        if any(c.country == "WO" for c in stats.countries)
        else ""
    )
    out = [
        "## 국가별 출원 비교(KIPRIS 해외특허)\n",
        "### 표. 관청별 출원 건수와 점유율\n\n"
        f"{_table(['관청', '출원 건수', '점유율'], rows)}\n\n"
        f"{len(stats.countries)}개 관청 합계 {total:,}건. {wo_note}"
        "해외 검색에는 **기간 필터가 없어 전 기간이 집계**되므로, "
        "국내 연도별 표와 건수를 직접 견주면 안 된다.\n\n"
        f"출처: KIPRIS Plus 해외특허 검색, 검색어 `{stats.term}`\n",
    ]
    # 글로벌 출원인 — 관청별 표본을 합쳐 센다(전수가 아님을 반드시 밝힌다).
    # 관청마다 표기가 달라 같은 회사가 갈리므로 병합 키로 묶는다(foreign._merge_key).
    merged: dict[str, int] = {}
    labels: dict[str, dict[str, int]] = {}
    sampled = 0
    for c in stats.countries:
        sampled += c.sampled
        for name, n in c.applicants:
            key = _merge_key(name)
            merged[key] = merged.get(key, 0) + n
            labels.setdefault(key, {})[name] = labels.setdefault(key, {}).get(name, 0) + n
    top = sorted(merged.items(), key=lambda kv: -kv[1])[:10]
    if top:
        rows = [
            [str(i), max(labels[key], key=lambda x: labels[key][x])[:44], f"{n:,}"]
            for i, (key, n) in enumerate(top, start=1)
        ]
        out.append(
            "### 표. 해외 주요 출원인(표본 기준)\n\n"
            f"{_table(['순위', '출원인', '표본 내 건수'], rows)}\n\n"
            f"관청별 검색 결과 첫 페이지를 합친 {sampled:,}건 표본 기준이다 — 전수 순위가 "
            "아니므로 순위 자체보다 '어떤 주체가 반복 등장하는가'로 읽어야 한다.\n\n"
            f"출처: KIPRIS Plus 해외특허 검색, 검색어 `{stats.term}`\n"
        )
    return "\n".join(out)


def _methodology(
    query: PatentQuery,
    collected_at: str,
    *,
    domestic: bool,
    foreign: bool,
) -> str:
    """검색 프로세스 — a05가 필수 산출물로 요구하는 '유효데이터 도출 흐름'.

    **실제로 돈 것만 적는다.** 초판은 안 돌린 DB를 데이터베이스 줄에 싣고, 자유검색을
    했는데 검색식은 `제목 "..."`이라고 썼다(2026-09-06 실호출 육안 검사에서 발견).
    방법론 절의 거짓은 본문 수치의 거짓보다 무겁다 — 독자에게 검증 경로를 잘못
    알려 주기 때문이다.
    """
    databases = []
    if domestic:
        databases.append("KIPRIS Plus 특허·실용(국내)")
    if foreign:
        # 관청은 조회 대상에서 읽는다 — 여기 박아 두면 대상이 바뀐 날 방법론이 거짓말한다.
        databases.append(f"KIPRIS Plus 해외특허({countries_phrase(query.countries)})")
    lines = [
        "## 검색 방법론\n",
        f"- 수집 일시: {collected_at}",
        "- 데이터베이스: " + (", ".join(databases) or "없음"),
        f"- 검색식: {query.describe()}",
    ]
    if domestic:
        # 범위 설명은 **검색식이 실제로 무엇을 훑었는지**에 맞춘다. 담당자가
        # `TL=[...]`로 명칭만 지정했는데 "초록·청구범위까지 포함해 넓게 잡힌다"고
        # 적으면, 1건짜리 검색을 넓은 검색으로 소개하는 셈이다(2026-09-07).
        if _FIELD_QUALIFIED.search(query.keyword):
            lines.append(
                "- 국내 검색식이 검색 필드를 지정했다(TL 명칭·AB 초록·CL 청구범위·IPC 분류). "
                "지정한 필드 안에서만 대조하므로 전체 자유검색보다 좁게 잡힌다."
            )
        else:
            lines.append(
                "- 국내 자유검색은 발명의 명칭뿐 아니라 **초록·청구범위에 해당 용어가 언급된 "
                "건**을 포함한다 — 핵심 특허만 센 수치보다 넓게 잡히므로 해석에 유의."
            )
            if '"' not in query.keyword:
                lines.append(
                    "- 한국어 검색어는 조각으로 나뉘어 대조되므로, 용어가 통째로 쓰인 문헌보다 "
                    '넓게 잡힌다(실측: `수소환원제철` 266건 vs 큰따옴표로 묶은 `"수소환원제철"` '
                    "10건, 2024년 출원). 좁게 세려면 검색식에 큰따옴표를 쓴다."
                )
    if foreign:
        lines.append(
            "- 해외 검색은 관청별로 따로 던진다(관청당 1회). 총 건수는 검색이 보고한 "
            "전체 건수이고, 출원인 분포는 첫 페이지 표본이다. 이 조회에는 출원일 범위 "
            "파라미터가 없어 **전 기간**이 집계된다 — 국내 연도별 표와 창이 다르다."
        )
    lines.append(
        "- 기간 기준: 출원일(filing date). 공개 시차로 최근 1~2개 연도는 과소계상된다 "
        "— 추세 해석 시 유의."
    )
    return "\n".join(lines) + "\n"


def build_document(
    topic: str,
    query: PatentQuery,
    *,
    domestic_counts: list[KiprisYearCount],
    domestic_records: list[KiprisRecord],
    domestic_details: list[KiprisDetail] | None = None,
    domestic_stats: KiprisStats | None = None,
    foreign_stats: ForeignStats | None = None,
) -> str:
    """집계 결과 → 마크다운 문서(순수 함수). 표가 하나도 없으면 빈 문자열."""
    collected_at = now().strftime("%Y-%m-%d")
    foreign = foreign_stats or ForeignStats()
    sections = [
        _domestic_section(domestic_counts, domestic_records, domestic_details or []),
        _domestic_stats_section(domestic_stats or KiprisStats()),
        _foreign_section(foreign, query),
        _detail_section(domestic_details or []),
    ]
    body = [s for s in sections if s]
    if not body:
        return ""
    header = f"# {topic} 특허 동향 집계\n\n"
    method = _methodology(
        query,
        collected_at,
        domestic=bool(domestic_counts or domestic_records),
        foreign=foreign.has_data,
    )
    return header + method + "\n" + "\n".join(body)


async def build_patent_source(
    topic: str,
    query: PatentQuery,
    *,
    kipris: KiprisClient | None = None,
    foreign: ForeignPatentClient | None = None,
) -> CollectedSource | None:
    """특허 집계를 자료 1건으로 만든다. 쓸 값이 하나도 없으면 None.

    국내(KIPRIS 특허·실용)와 해외(KIPRIS 해외특허)는 **같은 키를 쓰지만 호출 규격이
    다른 두 계열**이다. 한쪽이 안 돌아도 다른 쪽 표는 실린다.
    """
    kipris = kipris or KiprisClient()
    foreign_client = foreign or ForeignPatentClient()
    if not kipris.available:
        logger.info("patents.connector.skipped", reason="KIPRIS 키 없음")
        return None

    years = list(range(query.year_from, query.year_to + 1))
    counts = await kipris.yearly_counts(query.keyword, years)
    # 상위 출원인·IPC 분포 - 경쟁 구도가 나오는 지점(1~3콜).
    stats = await kipris.stats(query.keyword, query.year_from, query.year_to)
    records = await kipris.sample_records(query.keyword)
    # 대표 특허의 청구항·국가R&D는 상세 조회에서만 나온다(건당 1콜).
    details = await kipris.details([r.application_number for r in records if r.application_number])
    # 해외는 관청을 골랐고 영문 검색식이 있을 때만 - 한글 질의는 0건이 온다(실측).
    foreign_stats = ForeignStats()
    if query.foreign_enabled:
        foreign_stats = await foreign_client.country_stats(query.keyword_en, query.countries)

    content = build_document(
        topic,
        query,
        domestic_counts=counts,
        domestic_records=records,
        domestic_details=details,
        domestic_stats=stats,
        foreign_stats=foreign_stats,
    )
    if not content:
        logger.warning("patents.connector.empty", topic=topic, kipris_calls=kipris.calls_used)
        return None
    logger.info(
        "patents.connector.built",
        topic=topic,
        n_chars=len(content),
        kipris_calls=kipris.calls_used,
        foreign_calls=foreign_client.calls_used,
    )
    return CollectedSource(
        # **검색어를 URL에 담는다.** 자료 적재(WebSourceIndexer.stage)가 URL로
        # 업서트하는데, 절마다 만든 특허 자료가 같은 URL을 쓰면 두 번째부터
        # "본문이 이미 있음"으로 판정돼 **문서가 통째로 버려진다**(2026-09-07 발견).
        #
        # 퍼센트 인코딩하지 않는다 — 이 URL은 **참고문헌에 그대로 인쇄**되는데
        # `?q=%EC%88%98%EC%86%8C…`는 납품 문서에서 읽을 수 없다. 우리에겐 업서트
        # 키이고 독자에겐 "어떤 검색의 결과인가"를 알려 주는 표기라 읽히는 쪽이 맞다.
        url=f"{KIPRIS_SOURCE_URL}?q={query.keyword}",
        title=f"{topic} 특허 동향 집계 (KIPRIS)",
        content_md=content,
        # 특허청 공공 DB 원본 집계다 — 도메인 규칙과 같은 등급.
        reliability="high",
    )

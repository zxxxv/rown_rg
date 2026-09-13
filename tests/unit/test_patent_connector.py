"""특허 커넥터 — 문서 조립 계약 단위 테스트.

핵심 계약 셋:
1. 수치는 API가 센 값이 표로 직행한다(LLM 경유 없음).
2. 자격증명이 없으면 조용히 None — 커넥터 부재가 수집을 죽이지 않는다.
3. **방법론은 실제로 돈 것만 적는다.** 안 돌린 DB를 적으면 독자에게 검증 경로를
   잘못 알려 주는 것이고, 그 거짓은 본문 수치의 거짓보다 무겁다.
"""

from src.core.config import settings
from src.services.research.patents.connector import build_document, build_patent_source
from src.services.research.patents.foreign import ForeignCountryStat, ForeignStats
from src.services.research.patents.kipris import (
    KiprisDetail,
    KiprisRecord,
    KiprisRnd,
    KiprisStats,
    KiprisYearCount,
)
from src.services.research.patents.query import PatentQuery

QUERY = PatentQuery(
    keyword="수소환원제철",
    keyword_en="hydrogen reduction ironmaking",
    year_from=2020,
    year_to=2024,
)


def _doc(**kwargs) -> str:
    base = {
        "domestic_counts": [],
        "domestic_records": [],
        "domestic_details": None,
        "domestic_stats": None,
        "foreign_stats": None,
    }
    return build_document("수소환원제철", QUERY, **{**base, **kwargs})


class TestQueryDescribe:
    def test_search_expression_names_both_axes(self):
        """검색식은 방법론 절에 그대로 인쇄된다 - 사람이 재현할 수 있어야 한다."""
        text = QUERY.describe()
        assert "수소환원제철" in text
        assert "hydrogen reduction ironmaking" in text
        assert "2020~2024" in text

    def test_foreign_axis_omitted_without_english_term(self):
        assert "해외" not in PatentQuery(keyword="수소환원제철").describe()

    def test_foreign_axis_omitted_when_no_country_picked(self):
        """관청을 하나도 안 고르면 영문 식이 있어도 해외는 안 돈다 - 방법론도 그렇게 적는다."""
        q = PatentQuery(keyword="수소환원제철", keyword_en="hydrogen", countries=())
        assert not q.foreign_enabled
        assert "해외" not in q.describe()

    def test_countries_are_named_in_korean(self):
        """방법론의 관청 표기는 한글 - 'US·EP'는 독자에게 코드일 뿐이다."""
        text = PatentQuery(keyword="a", keyword_en="b", countries=("US", "JP")).describe()
        assert "미국·일본" in text


class TestDomesticSections:
    def test_yearly_table_and_source_line(self):
        doc = _doc(domestic_counts=[KiprisYearCount(2023, 210), KiprisYearCount(2024, 266)])
        assert "| 2024 | 266 |" in doc
        assert "출처: KIPRIS Plus" in doc
        assert "검색 방법론" in doc

    def test_all_zero_counts_render_no_table(self):
        """0으로 채운 표는 '없었다'가 아니라 '검색어가 안 맞았다'일 때가 많다."""
        assert _doc(domestic_counts=[KiprisYearCount(2024, 0)]) == ""

    def test_applicant_table_carries_hhi_with_its_basis(self):
        stats = KiprisStats(
            applicants=[("포스코홀딩스", 61), ("현대제철", 32)],
            ipc=[("C21B 13/00", 40)],
            total=1293,
            covered=1293,
        )
        doc = _doc(domestic_stats=stats)
        assert "포스코홀딩스" in doc
        assert "허핀달" in doc
        assert "전수" in doc  # 표본인지 전수인지 밝힌다

    def test_sample_basis_is_disclosed(self):
        stats = KiprisStats(applicants=[("포스코", 5)], total=5000, covered=1500)
        assert "표본" in _doc(domestic_stats=stats)


class TestForeignSection:
    def _stats(self) -> ForeignStats:
        return ForeignStats(
            term="hydrogen reduction ironmaking",
            countries=[
                ForeignCountryStat("US", total=305, sampled=30, applicants=[("JFE STEEL", 4)]),
                ForeignCountryStat("JP", total=8, sampled=8, applicants=[("JFE STEEL", 2)]),
            ],
        )

    def test_country_table_has_shares(self):
        """관청은 한글 이름+코드로 찍는다 - 납품 문서 독자는 'EP'만 보고 유럽을 못 읽는다."""
        doc = _doc(foreign_stats=self._stats())
        assert "국가별 출원 비교" in doc
        assert "| 미국(US) | 305 |" in doc.replace(" 97.4% |", "").replace(" 2.6% |", "")
        assert "| 일본(JP) | 8 |" in doc.replace(" 97.4% |", "").replace(" 2.6% |", "")

    def test_wo_note_only_when_wo_was_searched(self):
        """WO(PCT)는 기본 축에서 뺐다 - 표에 없는 관청을 해설하면 독자가 찾게 된다."""
        assert "PCT" not in _doc(foreign_stats=self._stats())
        with_wo = ForeignStats(term="x", countries=[ForeignCountryStat("WO", total=3, sampled=3)])
        assert "PCT" in _doc(foreign_stats=with_wo)

    def test_global_applicants_are_labelled_as_sample(self):
        """총 건수는 정확하고 출원인은 표본이다 - 근거가 다르므로 구분해 적는다."""
        doc = _doc(foreign_stats=self._stats())
        assert "표본 기준" in doc
        assert "JFE STEEL" in doc

    def test_empty_foreign_renders_nothing(self):
        assert "국가별 출원 비교" not in _doc(domestic_counts=[KiprisYearCount(2024, 5)])


class TestMethodology:
    def test_lists_only_databases_that_ran(self):
        """국내만 돌았으면 해외 DB를 적지 않는다."""
        doc = _doc(domestic_counts=[KiprisYearCount(2024, 5)])
        assert "KIPRIS Plus 특허·실용(국내)" in doc
        assert "해외특허" not in doc.split("## ")[1]  # 방법론 절 안에

    def test_warns_about_publication_lag(self):
        assert "과소계상" in _doc(domestic_counts=[KiprisYearCount(2024, 5)])

    def test_free_text_caveat_is_stated(self):
        """자유검색은 초록 언급까지 센다 - 과대 해석을 막는 단서다."""
        assert "초록·청구범위" in _doc(domestic_counts=[KiprisYearCount(2024, 5)])

    def test_morpheme_caveat_is_dropped_when_quoted(self):
        """따옴표로 묶었으면 조각으로 나뉘지 않는다 - 그 단서를 달면 거짓이다."""
        doc = build_document(
            "수소환원제철",
            PatentQuery(keyword='"수소환원제철"'),
            domestic_counts=[KiprisYearCount(2024, 5)],
            domestic_records=[],
        )
        assert "조각으로 나뉘어" not in doc

    def test_field_qualified_search_is_described_as_narrow(self):
        """`TL=[...]`은 명칭만 훑는다.

        범위 설명을 자유검색 기준으로 박아 두면, 1건짜리 좁은 검색을 "초록·청구범위까지
        포함해 넓게 잡힌다"고 소개하게 된다(2026-09-07).
        """
        doc = build_document(
            "수소환원제철",
            PatentQuery(keyword="TL=[수소환원]*IPC=[C21B]"),
            domestic_counts=[KiprisYearCount(2024, 5)],
            domestic_records=[],
        )
        assert "검색 필드를 지정했다" in doc
        assert "넓게 잡히므로" not in doc
        assert "조각으로 나뉘어" not in doc


class TestDetailSection:
    def test_claims_and_national_rnd_are_rendered(self):
        detail = KiprisDetail(
            application_number="10-2024-0143410",
            title="수소환원제철 시스템",
            applicants=["재단법인 포항산업과학연구원"],
            claims=["1. 환원가스 공급 장치를 포함하는 시스템."],
            claim_count="16",
            register_status="공개",
            examiner_cited=["KR1020050003220 A"],
            rnd=KiprisRnd(department="산업통상자원부", task_number="2050000039"),
        )
        doc = _doc(
            domestic_records=[KiprisRecord("수소환원제철", "RIST", "1", "20241018", "C21B")],
            domestic_details=[detail],
        )
        assert "국가연구개발사업" in doc
        assert "2050000039" in doc
        assert "> 청구항 1:" in doc
        assert "심사관 인용" in doc


class TestBuildPatentSource:
    async def test_returns_none_without_credentials(self, monkeypatch):
        """자격증명이 없으면 조용히 None — 수집이 계속돼야 한다."""
        monkeypatch.setattr(settings, "kipris_service_key", "")

        class _Off:
            available = False
            calls_used = 0

        assert await build_patent_source("주제", QUERY, kipris=_Off(), foreign=_Off()) is None


class TestSourceIdentity:
    async def test_url_carries_the_keyword(self, monkeypatch):
        """자료 적재가 URL로 업서트하므로 검색어마다 URL이 갈려야 한다.

        절별 자료를 만들게 바꾸고도 URL을 고정해 뒀더니, 두 번째 절부터
        "본문이 이미 있음"으로 판정돼 문서가 통째로 버려졌다(2026-09-07).
        """
        from src.services.research.patents.connector import KIPRIS_SOURCE_URL

        class _Kipris:
            available = True
            calls_used = 0

            async def yearly_counts(self, *a, **k):
                return [KiprisYearCount(2024, 5)]

            async def stats(self, *a, **k):
                return KiprisStats()

            async def sample_records(self, *a, **k):
                return []

            async def details(self, *a, **k):
                return []

        class _Foreign:
            available = False
            calls_used = 0

            async def country_stats(self, *a, **k):
                return ForeignStats()

        urls = []
        for keyword in ("수소환원제철", "전기로"):
            src = await build_patent_source(
                keyword,
                PatentQuery(keyword=keyword),
                kipris=_Kipris(),
                foreign=_Foreign(),
            )
            assert src is not None
            urls.append(src.url)
        assert urls[0] != urls[1]
        assert all(u.startswith(KIPRIS_SOURCE_URL) for u in urls)

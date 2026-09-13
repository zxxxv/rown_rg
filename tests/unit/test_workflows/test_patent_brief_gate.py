"""특허 집계 계획의 사전 공개 계약 단위 테스트.

일반 검색 질의는 설계 브리프에서 수집 전에 공개된다. 특허만 사후에 보여 주면
"무엇이 검색될지 미리 본다"는 게이트의 약속이 특허에서만 깨진다.

**검색어의 정본은 목차(SectionPlan.patent_keyword)다.** 브리프는 읽기만 한다 —
같은 값을 두 화면에서 고치게 하면 정본이 둘이 되어 어긋난다. 그래서 여기 테스트가
고정하는 것은 "목차에 적은 값이 그대로 보이는가"와 "안 적었을 때 무엇이 보이는가"다.
"""

from uuid import uuid4

from src.core.types import SectionPlan
from src.services.generation.design_brief import build_design_brief, patent_plan
from src.workflows.stages import _patent_query_from_options


def _section(
    title: str,
    analysts: list[str] | None = None,
    *,
    keyword: str = "",
    chapter: int = 4,
) -> SectionPlan:
    return SectionPlan(
        section_id=uuid4(),
        chapter_number=chapter,
        section_number=3,
        chapter_title="기술 분석",
        title=title,
        analysts=analysts or [],
        patent_keyword=keyword,
    )


class TestPatentPlan:
    def test_none_when_no_section_needs_patents(self):
        assert patent_plan([_section("추진 배경")]) is None

    def test_lists_only_sections_that_need_patent_data(self):
        plan = patent_plan([_section("기술 동향", ["특허분석"]), _section("추진 배경")])
        assert plan is not None
        assert [s["label"] for s in plan["sections"]] == ["4.3 기술 동향"]

    def test_shows_keyword_typed_in_the_outline(self):
        """목차에 적은 값이 그대로 예고돼야 한다 - 화면과 실행이 같아야 한다."""
        plan = patent_plan([_section("기술 동향", ["특허분석"], keyword="수소환원제철")])
        assert plan is not None
        entry = plan["sections"][0]
        assert entry["keyword"] == "수소환원제철"
        assert entry["from_user"] is True

    def test_derives_keyword_from_section_title_when_blank(self):
        """안 적었으면 절 제목에서 뽑은 값을 보여 준다 - 수집이 던질 바로 그 값이다."""
        plan = patent_plan([_section("수소환원제철 기술 동향", ["특허분석"])])
        assert plan is not None
        entry = plan["sections"][0]
        assert entry["keyword"] == "수소환원제철"
        assert entry["from_user"] is False

    def test_period_is_exposed(self):
        plan = patent_plan([_section("특허 동향", ["특허분석"])], year_from=2016, year_to=2026)
        assert plan is not None
        assert (plan["year_from"], plan["year_to"]) == (2016, 2026)

    def test_databases_name_the_kipris_families_only(self):
        """자료원은 KIPRIS 하나다 - BigQuery는 걷어냈으므로 화면에 남으면 거짓이다.

        브리프는 **계획**이라 조회할 두 계열(국내·해외)을 다 적는다. '실제로 돈 것만
        적는다'는 규칙은 산출 문서의 방법론 절에 적용된다(test_patent_connector).
        """
        plan = patent_plan([_section("특허 동향", ["특허분석"])])
        assert plan is not None
        assert plan["databases"] == [
            "KIPRIS Plus 특허·실용(국내)",
            "KIPRIS Plus 해외특허(미국·유럽·일본·중국)",
        ]
        assert not any("BigQuery" in d for d in plan["databases"])

    def test_databases_follow_picked_countries(self):
        """해외 줄은 어느 절이든 고른 관청의 합집합 - 아무도 안 골랐으면 국내만 적는다."""
        only_jp = _section("특허 동향", ["특허분석"]).model_copy(
            update={"patent_countries": ["JP"]}
        )
        plan = patent_plan([only_jp])
        assert plan is not None
        assert plan["databases"][1] == "KIPRIS Plus 해외특허(일본)"
        none = _section("특허 동향", ["특허분석"]).model_copy(update={"patent_countries": []})
        plan = patent_plan([none])
        assert plan is not None
        assert plan["databases"] == ["KIPRIS Plus 특허·실용(국내)"]

    def test_brief_omits_key_when_not_needed(self):
        brief = build_design_brief([_section("추진 배경")], topic="주제")
        assert "patent_plan" not in brief

    def test_brief_carries_plan_when_provided(self):
        sections = [_section("특허 동향", ["특허분석"], keyword="수소환원제철")]
        brief = build_design_brief(sections, topic="주제", patent=patent_plan(sections))
        assert brief["patent_plan"]["sections"][0]["keyword"] == "수소환원제철"


class TestPatentQueryFromOptions:
    def test_reads_committed_period(self):
        saved = _patent_query_from_options({"_patent_query": {"year_from": 2016, "year_to": 2026}})
        assert saved == {"year_from": 2016, "year_to": 2026}

    def test_missing_or_malformed_is_none(self):
        assert _patent_query_from_options(None) is None
        assert _patent_query_from_options({}) is None
        assert _patent_query_from_options({"_patent_query": "이상한 값"}) is None

    def test_non_numeric_period_is_ignored(self):
        assert _patent_query_from_options({"_patent_query": {"year_from": "올해"}}) is None

    def test_keyword_is_not_stored_here(self):
        """검색어의 정본은 목차다 - 프로젝트 설정에 남기면 정본이 둘이 된다."""
        saved = _patent_query_from_options(
            {"_patent_query": {"domestic_keyword": "수소환원제철", "year_to": 2026}}
        )
        assert saved == {"year_to": 2026}


class TestForeignCountries:
    """해외 조회 관청은 절마다 고른다(2026-09-14 결정) - 검색어는 국문 하나.

    영문 검색식은 브리프 단계(stages._patent_brief)가 국문에서 번역해 채운다. 순수 함수인
    patent_plan은 LLM을 못 부르므로 빈 값을 두고, 관청 목록만 그대로 예고한다.
    """

    def test_countries_are_previewed(self):
        section = _section("특허 동향", ["특허분석"], keyword="수소환원제철").model_copy(
            update={"patent_countries": ["US", "CN"]}
        )
        plan = patent_plan([section])
        assert plan is not None
        assert plan["sections"][0]["countries"] == ["US", "CN"]
        assert plan["sections"][0]["keyword_en"] == ""  # 번역은 호출부(stages) 몫

    def test_default_is_four_offices(self):
        plan = patent_plan([_section("특허 동향", ["특허분석"], keyword="수소환원제철")])
        assert plan is not None
        assert plan["sections"][0]["countries"] == ["US", "EP", "JP", "CN"]

    def test_round_trip_keeps_countries_including_empty(self):
        """dump/load가 필드 열거식이라 한쪽만 고치면 조용히 소실된다.

        빈 목록('해외 안 함')도 살아 돌아와야 한다 - 기본값으로 되살아나면 사람이 끈
        스위치가 다시 켜진다.
        """
        from src.core.section_plan import dump_section_plan, load_section_plan

        s = _section("특허 동향", ["특허분석"]).model_copy(
            update={"patent_keyword": "수소환원제철", "patent_countries": ["JP"]}
        )
        back = load_section_plan(dump_section_plan([s]))[0]
        assert back.patent_keyword == "수소환원제철"
        assert back.patent_countries == ["JP"]
        off = s.model_copy(update={"patent_countries": []})
        assert load_section_plan(dump_section_plan([off]))[0].patent_countries == []

    def test_legacy_plan_without_key_gets_default(self):
        """이 필드 이전에 저장된 계획(키 없음)은 기본 4개국 - 옛 프로젝트의 해외 표가
        말없이 사라지면 안 된다."""
        from src.core.section_plan import dump_section_plan, load_section_plan

        item = dump_section_plan([_section("특허 동향", ["특허분석"])])[0]
        del item["patent_countries"]
        assert load_section_plan([item])[0].patent_countries == ["US", "EP", "JP", "CN"]

    def test_codes_are_normalized(self):
        from src.core.types import normalize_patent_countries

        assert normalize_patent_countries(["cn", "US", "us", "XX"]) == ["US", "CN"]
        assert normalize_patent_countries(None) is None
        assert normalize_patent_countries("US") == []


class TestMergePatentPlan:
    """게이트 승인 시 무엇이 커밋되는가 - 기간은 수정본 우선, 번역은 원안에서 읽는다."""

    def test_translations_survive_a_period_only_override(self):
        from src.workflows.runner import merge_patent_plan

        original = {
            "year_from": 2016,
            "year_to": 2026,
            "sections": [
                {"keyword": "수소환원제철", "keyword_en": '"hydrogen reduction"*ironmaking'},
                {"keyword": "전기로", "keyword_en": ""},  # 번역 실패 - 커밋하지 않는다
            ],
        }
        saved = merge_patent_plan(original, {"year_from": 2018, "year_to": 2026})
        assert saved["year_from"] == 2018
        assert saved["translations"] == {"수소환원제철": '"hydrogen reduction"*ironmaking'}

    def test_nothing_to_commit_returns_empty(self):
        from src.workflows.runner import merge_patent_plan

        assert merge_patent_plan(None, None) == {}
        assert merge_patent_plan({"sections": []}, "이상한 값") == {}

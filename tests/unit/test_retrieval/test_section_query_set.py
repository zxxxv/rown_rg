"""절 질의 분화 — 질의 집합 구성과 RRF 병합 계약.

절 하나가 던지는 1차 검색 질의가 '장 제목 + 절 제목' 하나뿐이라, 절이 무엇을 다루든
같은 자료가 왔다. 핵심 포인트와 담당 에이전트 관점을 각각 독립 질의로 올린다.
AnalystSpec.queries는 계약만 적혀 있고 소비처가 없던 죽은 필드였다(2026-08-19).
"""

from __future__ import annotations

import uuid

import pytest

from src.core.types import SectionPlan
from src.prompts import AnalystSpec
from src.services.retrieval.base import SearchHit
from src.services.retrieval.section import (
    MAX_KEYPOINT_CHARS,
    MAX_SECTION_QUERIES,
    interleave_by_query,
    section_query_set,
    section_search_query,
)


def _section(**kw) -> SectionPlan:
    base = {
        "chapter_number": 2,
        "section_number": 3,
        "chapter_title": "EU CBAM",
        "title": "적용 범위와 일정",
        "direction": "",
        "key_points": [],
        "analysts": [],
    }
    base.update(kw)
    return SectionPlan(**base)


def _spec(name: str, queries: list[str]) -> AnalystSpec:
    return AnalystSpec(
        id=f"x-{name}", name=name, cat="테스트", desc="", prompt="p", queries=queries
    )


def _hit(score: float) -> SearchHit:
    return SearchHit(
        chunk_id=uuid.uuid4(),
        content="c",
        source_id=uuid.uuid4(),
        chunk_index=0,
        score=score,
        score_source="semantic",
    )


class TestQuerySet:
    def test_base_query_is_first(self):
        """기본 질의(장+절 제목)가 재현율 담당이라 항상 맨 앞이다."""
        qs = section_query_set(_section())
        assert qs[0] == section_search_query(_section())

    def test_key_points_become_separate_queries(self):
        """한 질의에 이어 붙이면 dense 벡터가 흐려진다 - 각각 독립 질의로 올린다."""
        qs = section_query_set(_section(key_points=["수입자 신고 의무", "전환기간 종료"]))
        assert any("수입자 신고 의무" in q for q in qs)
        assert any("전환기간 종료" in q for q in qs)
        # 절 맥락이 함께 실린다 - '전환기간 종료'만 던지면 주제를 벗어난다.
        for q in qs[1:]:
            assert "적용 범위와 일정" in q

    def test_analyst_queries_are_wired(self):
        """배정 에이전트의 질의 템플릿이 실제로 발화되는지 - 죽어 있던 계약."""
        catalog = {"SWOT분석": _spec("SWOT분석", ["{topic} SWOT", "{topic} 경쟁 분석"])}
        qs = section_query_set(_section(analysts=["SWOT분석"]), "글로벌 탄소규제 동향", catalog)
        assert any("SWOT" in q for q in qs)

    def test_analyst_query_is_anchored_on_the_section_not_the_topic(self):
        """주제로 치환하면 같은 에이전트를 쓴 절들이 또 같은 질의를 던진다 - 8/14 재발."""
        catalog = {"SWOT분석": _spec("SWOT분석", ["{topic} SWOT"])}
        a = section_query_set(
            _section(title="적용 범위", analysts=["SWOT분석"]), "같은주제", catalog
        )
        b = section_query_set(
            _section(title="산업별 영향", analysts=["SWOT분석"]), "같은주제", catalog
        )
        swot_a = [q for q in a if "SWOT" in q]
        swot_b = [q for q in b if "SWOT" in q]
        assert swot_a and swot_b
        assert swot_a != swot_b  # 절이 다르면 에이전트 질의도 달라야 한다
        assert "적용 범위" in swot_a[0]

    def test_falls_back_to_topic_when_section_title_empty(self):
        catalog = {"SWOT분석": _spec("SWOT분석", ["{topic} SWOT"])}
        qs = section_query_set(
            _section(title=" ", chapter_title="", analysts=["SWOT분석"]), "탄소규제", catalog
        )
        assert any("탄소규제" in q and "SWOT" in q for q in qs)

    def test_topic_placeholder_never_leaks(self):
        """치환할 말이 하나도 없어도 '{topic}'이 그대로 나가면 중괄호가 잡음 토큰이 된다."""
        catalog = {"SWOT분석": _spec("SWOT분석", ["{topic} SWOT"])}
        qs = section_query_set(
            _section(title=" ", chapter_title="", analysts=["SWOT분석"]), None, catalog
        )
        assert all("{topic}" not in q for q in qs)

    def test_unknown_analyst_is_skipped_not_fatal(self):
        qs = section_query_set(_section(analysts=["없는에이전트"]), "주제", {})
        assert qs == [section_search_query(_section())]

    def test_no_catalog_falls_back_to_old_behavior(self):
        """카탈로그를 못 읽는 호출부에서도 검색은 정상 동작해야 한다."""
        qs = section_query_set(_section(analysts=["SWOT분석"]), "주제", None)
        assert all("SWOT" not in q for q in qs)

    def test_queries_are_unique_and_capped(self):
        catalog = {
            f"a{i}": _spec(f"a{i}", [f"{{topic}} 관점{i}a", f"{{topic}} 관점{i}b"])
            for i in range(5)
        }
        qs = section_query_set(
            _section(key_points=["p1", "p2", "p3"], analysts=list(catalog)), "주제", catalog
        )
        assert len(qs) == len(set(qs))
        assert len(qs) <= MAX_SECTION_QUERIES

    def test_long_key_point_survives_but_is_bounded(self):
        """긴 서술은 그 절에만 있는 문구라 변별력이 크다 - 자르면 분화가 나빠졌다
        (실측: 캡 60자에서 절쌍 자카드 0.061→0.072). 병적인 입력만 막는다."""
        long_point = "진단 프레임워크 설계 " + "가나다라마바사아자차카타파하 " * 50
        qs = section_query_set(_section(key_points=[long_point]))
        kp = [q for q in qs if "진단 프레임워크" in q][0]
        assert len(kp) > 200  # 통째로는 아니어도 넉넉히 살아남는다
        assert len(kp) <= len(section_search_query(_section())) + MAX_KEYPOINT_CHARS + 1

    def test_leading_number_marker_is_stripped(self):
        """'(1-3-1)' 같은 앞머리 번호표는 검색에 값이 없고 키워드 토큰만 늘린다."""
        qs = section_query_set(_section(key_points=["(1-3-1) 진단 프레임워크 설계"]))
        kp = [q for q in qs if "진단 프레임워크" in q][0]
        assert "(1-3-1)" not in kp
        assert "진단 프레임워크 설계" in kp

    def test_circled_marker_is_stripped(self):
        qs = section_query_set(_section(key_points=["① 배출량 관리 역량"]))
        assert any("배출량 관리 역량" in q and "①" not in q for q in qs)

    def test_year_in_body_is_not_eaten(self):
        """번호표 제거가 본문을 갉아먹으면 안 된다."""
        qs = section_query_set(_section(key_points=["2026년 시행 일정"]))
        assert any("2026년 시행 일정" in q for q in qs)

    def test_key_point_already_in_title_is_skipped(self):
        """절 제목이 이미 담은 말이면 같은 질의가 하나 더 생길 뿐이다."""
        qs = section_query_set(_section(title="적용 범위", key_points=["적용 범위"]))
        assert len(qs) == 1

    def test_brief_queries_are_included(self):
        """설계 브리프가 만든 절별 질의 - 사람이 안 채워도 각도가 생긴다."""
        qs = section_query_set(
            _section(search_queries=["CBAM 전환기간 신고 의무", "CBAM reporting obligation"])
        )
        assert any("전환기간 신고 의무" in q for q in qs)
        assert any("reporting obligation" in q for q in qs)

    def test_brief_queries_go_before_analyst_queries(self):
        """상한에 걸려 잘리는 쪽이 뒤가 되도록 - 절 맞춤이 관점 재사용보다 앞선다."""
        catalog = {"SWOT분석": _spec("SWOT분석", ["{topic} SWOT"])}
        qs = section_query_set(
            _section(search_queries=["브리프 질의"], analysts=["SWOT분석"]), "주제", catalog
        )
        assert qs.index("브리프 질의") < next(i for i, q in enumerate(qs) if "SWOT" in q)

    def test_empty_brief_queries_change_nothing(self):
        """계획 콜이 실패해도 검색은 절 제목·핵심 포인트로 그대로 돈다."""
        assert section_query_set(_section(search_queries=[])) == section_query_set(_section())

    def test_flag_off_returns_single_query(self, monkeypatch):
        """되돌리기·통제 실험이 설정 한 줄이어야 한다."""
        from src.core import config

        monkeypatch.setattr(config.settings, "retrieval_multi_query_enabled", False)
        catalog = {"SWOT분석": _spec("SWOT분석", ["{topic} SWOT"])}
        qs = section_query_set(_section(key_points=["p1"], analysts=["SWOT분석"]), "주제", catalog)
        assert qs == [section_search_query(_section())]


class TestDirectionAxisQueries:
    """2026-08-29 철강 2.1 실사고: direction의 5개 축이 검색 어디에도 안 실려
    사회·경제·정치 소재가 수집 단계에서 통째로 빠졌다 - 축을 결정적 질의로 승격."""

    def test_direction_열거_축이_질의로_승격된다(self):
        qs = section_query_set(_section(direction="사회·기술·경제·환경·정치 분석"))
        for axis in ["사회", "기술", "경제", "환경", "정치"]:
            assert any(q.endswith(axis) for q in qs)

    def test_축_질의는_절_맥락을_앞에_단다(self):
        qs = section_query_set(_section(direction="사회·기술·경제·환경·정치 분석"))
        axis_q = next(q for q in qs if q.endswith("사회"))
        assert "적용 범위와 일정" in axis_q

    def test_철강_2_1_재현_모든_질의원이_함께_들어간다(self):
        # 종전 상한 6에서는 에이전트 질의가 잘리고 축 질의는 존재하지 않았다.
        catalog = {
            "STEEP분석": _spec("STEEP분석", ["{topic} STEEP analysis", "{topic} 거시환경 분석"])
        }
        qs = section_query_set(
            _section(
                direction="사회·기술·경제·환경·정치 분석",
                key_points=["5개 요인", "핵심 트렌드"],
                search_queries=[
                    "EU CBAM 철강 탄소국경조정",
                    "IEA steel decarbonization",
                    "AI 데이터센터 전력 철강 수요",
                ],
                analysts=["STEEP분석"],
            ),
            "철강",
            catalog,
        )
        for axis in ["사회", "경제", "정치"]:
            assert any(q.endswith(axis) for q in qs)
        assert any("STEEP analysis" in q for q in qs)
        assert any("CBAM" in q for q in qs)

    def test_두_개짜리_대구는_축이_아니다(self):
        qs = section_query_set(_section(direction="국내·외 동향 비교"))
        assert qs == [section_search_query(_section())]

    def test_축이_없으면_상한은_종전과_같다(self):
        catalog = {
            f"a{i}": _spec(f"a{i}", [f"{{topic}} 관점{i}a", f"{{topic}} 관점{i}b"])
            for i in range(5)
        }
        qs = section_query_set(
            _section(key_points=["p1", "p2", "p3"], analysts=list(catalog)), "주제", catalog
        )
        assert len(qs) <= MAX_SECTION_QUERIES


class TestInterleaveByQuery:
    def test_every_query_gets_its_turn(self):
        """한 질의만 찾아온 자료도 반드시 들어와야 한다 - RRF가 못 하던 일.

        RRF는 공통으로 올라온 것을 끌어올려, 관점 하나가 혼자 찾은 청크를 밀어냈다
        (2026-08-19 실측: 절쌍 자카드 0.243→0.319, 영어 비율 50.6%→36.0%).
        """
        a = [_hit(0.9), _hit(0.8), _hit(0.7)]
        lone = _hit(0.4)  # b 질의만 찾아온 자료, 점수도 낮다
        b = [lone]
        merged = interleave_by_query([a, b], limit=3)
        assert lone.chunk_id in {h.chunk_id for h in merged}

    def test_first_query_leads(self):
        """앞쪽 질의(기본=재현율 담당)가 먼저 걷힌다."""
        a, b = [_hit(0.5)], [_hit(0.9)]
        merged = interleave_by_query([a, b], limit=2)
        assert merged[0].chunk_id == a[0].chunk_id

    def test_dedupes_by_chunk_id(self):
        shared = _hit(0.5)
        merged = interleave_by_query([[shared], [shared], [shared]], limit=10)
        assert len(merged) == 1

    def test_keeps_best_original_score(self):
        """리랭커 off일 때 순서에 쓰이는 폴백 점수는 최댓값을 유지한다."""
        cid = uuid.uuid4()
        low, high = _hit(0.2), _hit(0.8)
        low.chunk_id = high.chunk_id = cid
        merged = interleave_by_query([[low], [high]], limit=5)
        assert merged[0].score == pytest.approx(0.8)

    def test_respects_limit(self):
        merged = interleave_by_query([[_hit(0.9) for _ in range(10)]], limit=4)
        assert len(merged) == 4

    def test_uneven_lists_do_not_lose_the_tail(self):
        """짧은 리스트가 먼저 소진돼도 긴 리스트의 나머지가 계속 걷힌다."""
        long_list = [_hit(0.9) for _ in range(5)]
        merged = interleave_by_query([long_list, [_hit(0.5)]], limit=6)
        assert len(merged) == 6

    def test_empty_input_is_empty(self):
        assert interleave_by_query([], limit=5) == []


class TestKeypointQueryBudget:
    """2026-09-06 철강 4.1.1 실측: 핵심 포인트 10개 중 2개만 질의가 되어 저자가 항목별로
    적은 2026년 규제 수치(TRQ·CBAM·NDC)의 소재가 검색 자체에서 빠졌다 — 상한 6."""

    def test_six_key_points_become_queries(self):
        points = [f"항목 {i} 고유한 서술 내용" for i in range(10)]
        qs = section_query_set(_section(key_points=points))
        matched = [p for p in points if any(p in q for q in qs)]
        assert len(matched) == 6
        assert matched == points[:6]  # 앞쪽이 저자가 중요하게 적은 순서

    def test_standard_composition_fits_under_cap(self):
        """1(기본) + 6(핵심 포인트) + 3(브리프) + 2(에이전트) = 12가 잘리지 않는다."""
        catalog = {"SWOT분석": _spec("SWOT분석", ["{topic} SWOT", "{topic} 경쟁 분석"])}
        qs = section_query_set(
            _section(
                key_points=[f"포인트 {i}" for i in range(6)],
                search_queries=["브리프 1", "브리프 2", "브리프 3"],
                analysts=["SWOT분석"],
            ),
            "주제",
            catalog,
        )
        assert len(qs) == 12 == MAX_SECTION_QUERIES
        assert any("경쟁 분석" in q for q in qs)  # 마지막 에이전트 질의까지 산다

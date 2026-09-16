"""계획은 지금 목차에서 - 정본(_section_plan)이 목차와 어긋나면 목차가 이긴다(2026-09-15).

운영에서 8절 목차에 4절짜리 옛 계획이 굳어 있었다: 재작성이 옛 제목·옛 담당으로 쓰고,
새 절은 미반영 목록에 아예 안 떴다. 수집·작성이 끝난 뒤의 경로는 전부 effective_plan을 쓴다.
"""

from __future__ import annotations

from uuid import uuid4

from src.core.section_plan import SECTION_PLAN_KEY, dump_section_plan
from src.core.types import SectionPlan
from src.services.generation.planner import effective_plan, plan_is_stale


def _outline(sections: list[tuple[str, str, list[str]]]) -> dict:
    return {
        "chapters": [
            {
                "id": "c1",
                "title": "1장",
                "sections": [
                    {"id": sid, "title": title, "direction": "", "key_points": [], "analysts": ag}
                    for sid, title, ag in sections
                ],
            }
        ]
    }


def test_outline_wins_over_stale_plan_and_keeps_search_queries():
    kept, added = str(uuid4()), str(uuid4())
    stale = SectionPlan(
        section_id=kept,
        chapter_number=1,
        section_number=1,
        title="사업성 분석",  # 옛 제목
        analysts=["SWOT분석", "수요분석"],
        search_queries=["브리프가 뽑은 질의"],
    )
    config = {
        SECTION_PLAN_KEY: dump_section_plan([stale]),
        "outline": _outline(
            [(kept, "SWOT 분석", ["SWOT분석"]), (added, "수익 모델", ["위험분석"])]
        ),
    }
    plan = effective_plan(config)
    assert [p.title for p in plan] == ["SWOT 분석", "수익 모델"]
    assert plan[0].analysts == ["SWOT분석"]  # 사람이 고친 담당이 이긴다
    assert plan[0].search_queries == ["브리프가 뽑은 질의"]  # 브리프 산출만 정본에서 잇는다
    assert str(plan[1].section_id) == added
    assert plan_is_stale(config) is True


def test_legacy_project_without_plan_derives_from_outline():
    sid = str(uuid4())
    config = {"outline": _outline([(sid, "배경", [])])}
    plan = effective_plan(config)
    assert len(plan) == 1 and str(plan[0].section_id) == sid
    assert plan_is_stale(config) is True  # 정본 0개 vs 목차 1개


def test_matching_plan_is_not_stale():
    sid = str(uuid4())
    config = {"outline": _outline([(sid, "배경", ["시장분석"])])}
    config[SECTION_PLAN_KEY] = dump_section_plan(effective_plan(config))
    assert plan_is_stale(config) is False


def test_no_outline_keeps_stored_plan():
    stale = SectionPlan(section_id=uuid4(), chapter_number=1, section_number=1, title="x")
    config = {SECTION_PLAN_KEY: dump_section_plan([stale])}
    assert [p.title for p in effective_plan(config)] == ["x"]

"""필수 산출물 검출·파트 보강 — 구조 줄에서만 찾고, 빠진 산출물은 소주제로 붙인다."""

from __future__ import annotations

from uuid import uuid4

from src.core.types import SectionPlan
from src.prompts import load_analyst
from src.prompts.outputs import RequiredOutput
from src.services.generation.outputs import (
    ensure_titles_cover,
    missing_outputs,
    outputs_for_section,
    outputs_note,
)

_SWOT_ONLY = """□ 4.1 SWOT 분석

□ 기술 차별성 기반 강점 분석
- cf-mRNA 기반 진단은 독자적 분자 검출 메커니즘을 보유함(출처 3)
표: cf-mRNA 기반 알츠하이머 진단 기술의 경쟁 기술 대비 차별성 비교
| 항목 | cf-mRNA | p-tau217 |
|---|---|---|

□ 임상 성능 데이터 부재 — 규제 진입의 선결 장벽
- 약점 서술. TOWS 전략은 뒤에서 다룬다고 본문 산문에만 적혀 있다.

□ 글로벌 시장 성장세에 따른 기회 요인
□ 글로벌 시장의 경쟁 심화는 가장 직접적인 외부 위협 요인임
"""


def _swot_outputs() -> list[RequiredOutput]:
    return list(load_analyst("SWOT분석").required_outputs)


class TestMissingOutputs:
    def test_prose_mention_does_not_count(self) -> None:
        missing = [o.name for o in missing_outputs(_SWOT_ONLY, _swot_outputs())]
        assert any("TOWS" in n for n in missing)
        assert any("이슈" in n for n in missing)
        assert any(n.startswith("소결") for n in missing)
        assert not any(n.startswith("SWOT 요인") for n in missing)  # 강점·약점 소제목이 있다

    def test_structural_lines_satisfy(self) -> None:
        content = (
            _SWOT_ONLY
            + "\n□ Cross-SWOT(TOWS) 교차 전략\n표: TOWS 전략 매트릭스\n|SO|ST|\n|---|---|\n"
            + "\n□ 핵심 이슈 트리\n- 이슈 1\n\n□ 소결\n- 통합 해결 대안\n"
        )
        assert missing_outputs(content, _swot_outputs()) == []

    def test_optional_outputs_are_ignored(self) -> None:
        outs = [RequiredOutput(name="조건부 표", keywords=["조건부"], required=False)]
        assert missing_outputs("□ 아무 소제목\n", outs) == []


class TestEnsureTitlesCover:
    def test_appends_uncovered_outputs_as_subtopics(self) -> None:
        titles = [
            "기술 차별성 기반 강점",
            "임상 데이터 부재 약점",
            "시장 성장 기회",
            "경쟁 심화 위협",
        ]
        out = ensure_titles_cover(titles, _swot_outputs())
        assert out[:4] == titles
        assert any("TOWS" in t for t in out[4:])
        assert any("소결" in t for t in out[4:])

    def test_covered_titles_unchanged(self) -> None:
        titles = ["SWOT 요인", "TOWS 교차 전략 표", "핵심 이슈 트리", "소결"]
        assert ensure_titles_cover(titles, _swot_outputs()) == titles


class TestSectionWiring:
    def test_outputs_follow_assigned_agents(self) -> None:
        plan = SectionPlan(
            section_id=uuid4(),
            chapter_number=4,
            section_number=1,
            title="SWOT 분석",
            chapter_title="4장",
            analysts=["SWOT분석"],
        )
        outs = outputs_for_section(plan, None)
        assert outs and any("TOWS" in o.name for o in outs)
        assert outputs_for_section(plan.model_copy(update={"analysts": []}), None) == []
        note = outputs_note(outs[:2])
        assert "필수 산출물" in note and "표" in note

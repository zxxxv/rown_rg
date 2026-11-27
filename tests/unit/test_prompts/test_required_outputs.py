"""필수 산출물 계약 — 프롬프트 산문의 '## 핵심 산출물'을 기계가 읽는 목록으로.

2026-09-16 알츠하이머 정독: SWOT 에이전트의 "TOWS 표·이슈 트리·소결 (필수)"를 어느
단계도 확인하지 않았다. 계약은 파일 카탈로그·개인 에이전트 어디서 와도 같은 모양이어야 한다.
"""

from __future__ import annotations

from src.prompts import list_analysts, load_analyst
from src.prompts.outputs import derive_required_outputs, keywords_for


class TestDerive:
    def test_swot_prompt_yields_tows_issue_tree_and_conclusion(self) -> None:
        swot = load_analyst("SWOT분석")
        names = [o.name for o in swot.required_outputs]
        assert any("TOWS" in n for n in names)
        assert any("이슈" in n for n in names)
        assert any(n.startswith("소결") for n in names)
        tows = next(o for o in swot.required_outputs if "TOWS" in o.name)
        assert tows.kind == "table" and "TOWS" in tows.keywords

    def test_every_builtin_agent_has_a_contract(self) -> None:
        # 내장 23개 전부 산출물 목록이 있다 — 하나라도 비면 그 에이전트 절은 게이트 없이 쓰인다.
        for spec in list_analysts():
            assert spec.required_outputs, spec.name

    def test_conditional_items_are_not_required(self) -> None:
        prompt = (
            "# X\n\n## 핵심 산출물\n"
            "- 관련 법령 계층구조 맵 (필수)\n"
            "- 상위계획 부합성 3점 척도 매트릭스 (해당 시 필수)\n"
            "- 조사설계 8행 표 (설문 데이터 사용 시 필수)\n\n## 다음\n- 무관\n"
        )
        outs = derive_required_outputs(prompt)
        assert [o.required for o in outs] == [True, False, False]
        assert outs[0].name == "관련 법령 계층구조 맵" and outs[0].kind == "chart"

    def test_no_output_heading_means_no_contract(self) -> None:
        assert derive_required_outputs("# 에이전트\n\n## 임무\n그냥 쓴다.\n") == []

    def test_keywords_prefer_acronyms_and_last_noun_phrases(self) -> None:
        keys = keywords_for("S&T 핵심 이슈 → 해결 방향 → 본 사업 기획 이슈 트리(Issue Tree)")
        assert "Issue" in keys and "Tree" in keys
        assert "이슈 트리" in keys and "해결 방향" in keys
        assert keywords_for("소결: 핵심 이슈 통합 해결 대안")[0] == "소결"
        assert "TAM-SAM-SOM" in keywords_for("TAM-SAM-SOM 타겟 시장 정의 다이어그램 (필수)")

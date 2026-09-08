"""주입 값 위반 검출(2026-09-08) - 앞 절 확정값을 받고도 본문이 다른 값을 쓴 것."""

from __future__ import annotations

from types import SimpleNamespace

from src.core.section_plan import config_with_plan
from src.core.types import SectionPlan
from src.services.qa.evidence_findings import injected_value_findings


def _rows(plan, contents, metas):
    return [
        SimpleNamespace(
            chapter_number=p.chapter_number,
            section_number=p.section_number,
            content=c,
            meta=m,
        )
        for p, c, m in zip(plan, contents, metas, strict=True)
    ]


def _entry():
    return {
        "section_ref": "2.2",
        "metric": "협동형 ③-1-B 매칭",
        "value": "16",
        "unit": "건",
        "chunk_ids": [],
        "qualifiers": {},
        "source_kind": "table",
    }


def test_violation_when_metric_line_has_other_number():
    p1 = SectionPlan(chapter_number=2, section_number=2, title="수요")
    p2 = SectionPlan(chapter_number=4, section_number=3, title="추진", builds_on=["2.2"])
    config = config_with_plan({}, [p1, p2])
    rows = _rows(
        [p1, p2],
        [
            "ㅇ 협동형 ③-1-B 매칭 16건(출처 3)",
            "ㅇ 품목 도출표의 협동형 ③-1-B 매칭 17건으로 집계됨(출처 2)",
        ],
        [{"ledger_entries": [_entry()]}, {}],
    )
    out = injected_value_findings(rows, config)
    assert len(out) == 1
    assert out[0]["category"] == "주입 값 위반" and out[0]["severity"] == "critical"
    assert "16" in out[0]["detail"] and "17" in out[0]["detail"]


def test_no_violation_when_other_number_has_different_unit():
    """같은 지표명 줄의 다른 속성 수치(건수)는 위반이 아니다 - E5 실측 오탐 2건."""
    p1 = SectionPlan(chapter_number=2, section_number=2, title="수요")
    p2 = SectionPlan(chapter_number=4, section_number=2, title="후보", builds_on=["2.2"])
    config = config_with_plan({}, [p1, p2])
    entry = {**_entry(), "metric": "고합금 STS 대형 단조소재", "value": "250", "unit": "mm"}
    rows = _rows(
        [p1, p2],
        [
            "ㅇ 고합금 STS 대형 단조소재는 두께 250mm 이상(출처 2)",
            "| 고합금 STS 대형 단조소재·부품(②-5-D) | 13 |\n"
            "ㅇ 고합금 STS 대형 단조소재 수요 제안 13건",
        ],
        [{"ledger_entries": [entry]}, {}],
    )
    assert injected_value_findings(rows, config) == []
    # 같은 단위로 다른 값을 쓰면 위반
    rows = _rows(
        [p1, p2],
        [
            "ㅇ 고합금 STS 대형 단조소재는 두께 250mm 이상(출처 2)",
            "ㅇ 고합금 STS 대형 단조소재는 두께 200mm 이상급으로 정의됨",
        ],
        [{"ledger_entries": [entry]}, {}],
    )
    out = injected_value_findings(rows, config)
    assert len(out) == 1 and "200" in out[0]["detail"]


def test_table_row_entry_requires_column_name_and_skips_name_columns():
    """표 행 라벨 엔트리는 열 이름이 함께 있는 줄만 대조, 이름 열에서 긁힌 숫자는 대조 안 함."""
    p1 = SectionPlan(chapter_number=2, section_number=2, title="수요")
    p2 = SectionPlan(chapter_number=4, section_number=2, title="후보", builds_on=["2.2"])
    config = config_with_plan({}, [p1, p2])
    by_col = {
        **_entry(),
        "metric": "고합금 STS 대형 단조소재",
        "value": "250",
        "unit": None,
        "qualifiers": {"열": "핵심 요구 물성·규격"},
    }
    name_col = {
        **_entry(),
        "metric": "전기용융로 후보",
        "value": "30",
        "unit": None,
        "qualifiers": {"열": "단위과제 후보명"},
    }
    rows = _rows(
        [p1, p2],
        [
            "| 고합금 STS 대형 단조소재 | 250mm 이상 |\n| 전기용융로 후보 | 연산 30만톤급 |",
            "| 고합금 STS 대형 단조소재·부품 | 13 |\nㅇ 전기용융로 후보에는 10개 항목이 연계됨",
        ],
        [{"ledger_entries": [by_col, name_col]}, {}],
    )
    assert injected_value_findings(rows, config) == []
    # 열 이름이 같이 있는 줄에서 다른 값이면 위반
    rows = _rows(
        [p1, p2],
        [
            "| 고합금 STS 대형 단조소재 | 250mm 이상 |",
            "ㅇ 핵심 요구 물성·규격상 고합금 STS 대형 단조소재는 200mm 이상급",
        ],
        [{"ledger_entries": [by_col]}, {}],
    )
    assert len(injected_value_findings(rows, config)) == 1


def test_ambiguous_metric_with_many_values_is_not_judged():
    """같은 (지표명, 열)에 값이 여럿(표 '축' 열)이면 어느 값이 정답인지 몰라 대조하지 않는다."""
    p1 = SectionPlan(chapter_number=4, section_number=2, title="후보")
    p2 = SectionPlan(chapter_number=4, section_number=3, title="추진", builds_on=["4.2"])
    config = config_with_plan({}, [p1, p2])
    e1 = {
        **_entry(),
        "section_ref": "4.2",
        "metric": "전기용융로 축",
        "value": "4.749",
        "unit": None,
        "qualifiers": {"열": "종합점수"},
    }
    e2 = {**e1, "value": "4.564"}
    rows = _rows(
        [p1, p2],
        [
            "| 전기용융로 축 | 4.749 |\n| 전기용융로 축 | 4.564 |",
            "ㅇ 전기용융로 축 최상위 후보의 종합점수는 4.749로 확인됨",
        ],
        [{"ledger_entries": [e1, e2]}, {}],
    )
    assert injected_value_findings(rows, config) == []


def test_no_violation_when_value_matches():
    p1 = SectionPlan(chapter_number=2, section_number=2, title="수요")
    p2 = SectionPlan(chapter_number=4, section_number=3, title="추진", builds_on=["2.2"])
    config = config_with_plan({}, [p1, p2])
    rows = _rows(
        [p1, p2],
        [
            "ㅇ 협동형 ③-1-B 매칭 16건(출처 3)",
            "ㅇ 협동형 ③-1-B 매칭 16건을 승계함\nㅇ 다른 지표 99건",
        ],
        [{"ledger_entries": [_entry()]}, {}],
    )
    assert injected_value_findings(rows, config) == []

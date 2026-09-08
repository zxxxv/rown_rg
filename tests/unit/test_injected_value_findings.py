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

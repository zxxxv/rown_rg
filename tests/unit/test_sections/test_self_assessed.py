"""자체 평가 표 표기 — 출처 없는 점수형 표에 '(자체 평가)'를 붙이고, 출처 있는 표는 두며,
서술 표는 건드리지 않는다(2026-09-16 알츠하이머 4.3 RPN 매트릭스)."""

from __future__ import annotations

from src.services.sections.self_assessed import (
    SELF_ASSESSED_NOTE,
    label_self_assessed_tables,
    self_assessed_issues,
)

_RPN = """□ 리스크 매트릭스

표: cf-mRNA 기반 알츠하이머 진단 사업 리스크 매트릭스 종합 평가

| 리스크 축 | 리스크 항목 | 발생 가능성(1~5) | 영향도(1~5) | RPN | 등급 | 대응 방향 |
|---|---|---|---|---|---|---|
| 규제 | 임상 성능 데이터 부재로 인한 IVD 허가 지연 | 5 | 5 | 25 | Critical | 조기 확보 |
| 규제 | 진단 기준 개정에 따른 데이터 유효성 약화 | 4 | 4 | 16 | Critical | 재검증 |

- 규제 축의 허가 지연이 RPN 25로 최고 점수를 기록함
"""


def test_unlabeled_score_table_gets_the_suffix() -> None:
    out, n = label_self_assessed_tables(_RPN)
    assert n == 1
    assert "리스크 매트릭스 종합 평가 (자체 평가)" in out
    assert out.count("(자체 평가)") == 1
    # 다시 돌려도 안 겹친다
    again, n2 = label_self_assessed_tables(out)
    assert n2 == 0 and again == out


def test_table_without_caption_gets_a_note_line() -> None:
    body = "\n".join(_RPN.split("\n")[3:])  # 캡션 제거
    out, n = label_self_assessed_tables(body)
    assert n == 1 and SELF_ASSESSED_NOTE in out
    # 노트는 표 바로 아래에 붙는다
    lines = out.split("\n")
    idx = lines.index(SELF_ASSESSED_NOTE)
    assert lines[idx - 1].startswith("|")


def test_sourced_score_table_is_left_alone() -> None:
    sourced = _RPN.replace("종합 평가\n", "종합 평가 (출처 3)\n")
    assert label_self_assessed_tables(sourced) == (sourced, 0)
    assert self_assessed_issues(sourced) == []


def test_descriptive_table_is_not_a_score_table() -> None:
    desc = (
        "표: 경쟁 기술 비교\n\n| 항목 | cf-mRNA | p-tau217 |\n|---|---|---|\n"
        "| 검체 | 혈장 | 혈장 |\n| 등급 | 연구 단계 | 허가 |\n"
    )
    assert label_self_assessed_tables(desc) == (desc, 0)


def test_issue_text_names_the_table() -> None:
    issues = self_assessed_issues(_RPN)
    assert len(issues) == 1 and "리스크 매트릭스" in issues[0] and "자체 평가" in issues[0]

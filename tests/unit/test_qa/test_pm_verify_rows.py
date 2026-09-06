"""pm_verify 행 필터 — 판정 LLM이 스스로 거둔 경고는 행이 아니다(2026-09-06 철강 4장 실측)."""

from __future__ import annotations

from src.services.qa.pm_verify import self_cancelled


def test_cancelled_verdict_is_not_a_finding():
    detail = (
        "1.1절과 1.2절 모두 2026년 6월 17일 시행으로 표기하여 시행일은 일치함. "
        "충돌 없음 — 이 항목은 취소함."
    )
    assert self_cancelled(detail)


def test_real_conflict_is_kept():
    assert not self_cancelled("1.6절은 66.7백만 톤, 1.1절은 6,220만 톤으로 기준연도가 다름")

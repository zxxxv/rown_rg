"""용어 채굴 표기의 선행 접속사 제거 — "또한 보에스타핀" 적재가 비문 7곳의 근인(2026-09-08)."""

from __future__ import annotations

from src.services.indexing.terms import _entry


def test_leading_conjunction_stripped_from_ko():
    e = _entry(ko="또한 보에스타핀", en="Voestalpine")
    assert e["ko"] == "보에스타핀" and e["en"] == "Voestalpine"


def test_plain_ko_untouched():
    assert _entry(ko="수소환원제철")["ko"] == "수소환원제철"

"""목차 저장 거절 문구 — 어느 절의 어느 칸이 왜 틀렸는지 사람 말로.

2026-09-17 운영: 목차 저장 422를 11번 받고도 원인을 못 찾았다. 문구가 "String should have
at most 300 characters"뿐이라 300자가 어느 칸인지 알 수 없었다(300자 칸은 특허 검색어뿐).
"""

from __future__ import annotations

import pytest

from src.api.routers.projects import _validate_outline_config
from src.core.exceptions import ValidationError


def _outline(**section) -> dict:
    base = {"title": "특허 동향", "direction": "", "key_points": ["a"], "analysts": []}
    return {
        "outline": {
            "chapters": [
                {"title": "1장", "sections": [{"title": "시장", "key_points": ["b"]}]},
                {
                    "title": "3장",
                    "sections": [{"title": "기술", "key_points": ["c"]}, {**base, **section}],
                },
            ]
        }
    }


def test_long_patent_keyword_names_the_section_and_field() -> None:
    with pytest.raises(ValidationError) as ei:
        _validate_outline_config(_outline(patent_keyword="x" * 301), set())
    msg = ei.value.message
    assert "2.2절" in msg and "특허 검색어" in msg and "300" in msg
    assert "String should" not in msg


def test_long_title_names_the_field() -> None:
    with pytest.raises(ValidationError) as ei:
        _validate_outline_config(_outline(title="제" * 256), set())
    assert "2.2절 제목" in ei.value.message and "255" in ei.value.message


def test_unknown_patent_office_is_rejected_with_location() -> None:
    with pytest.raises(ValidationError) as ei:
        _validate_outline_config(_outline(patent_countries=["XX"]), set())
    assert "2.2절" in ei.value.message and "특허 검색 관청" in ei.value.message


def test_valid_outline_passes() -> None:
    out = _validate_outline_config(_outline(patent_keyword="x" * 300), set())
    assert out["outline"]["chapters"][1]["sections"][1]["patent_keyword"] == "x" * 300

"""이미 전역 번호인 본문을 스택에 실을 때(절 재작성) — 변환 없이 태그만 씌운다.

작성 루프의 마커 상속은 로컬 n을 근거팩 n번째로 읽는다. 조립을 지난 본문은 번호가
이미 전역이라 그 규칙을 그대로 적용하면 풀 안이면 다른 자료로 바뀌고 풀 밖이면 마커가
사라진다(2026-09-08 재작성 일원화 점검).
"""

from __future__ import annotations

from uuid import uuid4

from src.services.generation.cumulative import inherit_markers, tag_global_markers


def test_global_numbers_are_tagged_as_is():
    out = tag_global_markers("본문 값(출처 27) 그리고 병기(출처 3, 27) 및 직접인용[8]")
    assert out == "본문 값(자료 G27) 그리고 병기(자료 G3, G27) 및 직접인용(자료 G8)"


def test_tagged_text_is_untouched_by_inherit_markers():
    """태그는 로컬 마커 정규식에 안 걸린다 - 두 층을 겹쳐도 안전하다."""
    c1 = uuid4()
    tagged = tag_global_markers("값(출처 27)")
    assert inherit_markers(tagged, [str(c1)], {c1: 5}) == tagged


def test_local_reading_of_global_numbers_would_corrupt():
    """수리 전 동작의 고정 - 전역 27을 로컬로 읽으면 풀 밖이라 마커가 사라졌다."""
    c1 = uuid4()
    assert inherit_markers("값(출처 27)", [str(c1)], {c1: 5}) == "값"
    # 풀 안 번호면 더 나쁘다 - 조용히 다른 자료가 된다
    assert inherit_markers("값(출처 1)", [str(c1)], {c1: 5}) == "값(자료 G5)"


def test_no_markers_returns_input():
    assert tag_global_markers("마커 없는 본문") == "마커 없는 본문"

"""새 자료 미반영 — 본문을 쓴 뒤 채택 자료에 청크가 새로 생긴 절은 미반영이다.

2026-09-16 실측: 알츠하이머 프로젝트에 자료 10건·청크 660개를 넣었는데 미반영 사유가
없어 어느 화면도 다시 쓰라고 안 했다. 판정 자체는 호출부가 시각을 대조해 스냅샷에
싣고, 여기서는 그 플래그가 사유로 이어지는지만 본다.
"""

from __future__ import annotations

from uuid import uuid4

from src.core.types import SectionPlan
from src.services.sections.drift import SectionSnapshot, content_fingerprint, detect_drift


def _plan(sid, title="배경") -> SectionPlan:
    return SectionPlan(
        section_id=sid, chapter_number=1, section_number=1, title=title, chapter_title="1장"
    )


def test_sources_added_is_a_reason_on_its_own() -> None:
    sid = uuid4()
    plan = _plan(sid)
    snap = SectionSnapshot(
        section_id=sid,
        has_content=True,
        plan_hash=content_fingerprint(plan),
        sources_added=True,
    )
    out = detect_drift([plan], {sid: snap})
    assert len(out) == 1 and out[0].reasons == ("sources_added",)


def test_sources_added_does_not_apply_to_empty_sections() -> None:
    """본문 없는 절은 'missing'이지 '새 자료 미반영'이 아니다 — 사유가 겹치지 않는다."""
    sid = uuid4()
    plan = _plan(sid)
    snap = SectionSnapshot(section_id=sid, has_content=False, plan_hash="x", sources_added=True)
    out = detect_drift([plan], {sid: snap})
    assert out[0].reasons == ("missing",)


def test_sources_added_combines_with_plan_changed() -> None:
    sid = uuid4()
    plan = _plan(sid)
    snap = SectionSnapshot(
        section_id=sid, has_content=True, plan_hash="old-hash", sources_added=True
    )
    out = detect_drift([plan], {sid: snap})
    assert out[0].reasons == ("plan_changed", "sources_added")

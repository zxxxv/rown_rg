"""편집 지시를 작성 방향에 저장(2026-09-08 일원화) — 목차와 검토 화면이 같은 계약을 본다.

계획 정본(_section_plan)과 목차(outline)를 함께 고쳐야 다음 목차 편집이 옛 문장으로
되돌리지 않는다. 같은 지시를 두 번 저장하지도 않는다(누를 때마다 길어지면 안 된다).
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from src.api.routers.projects import persist_instruction
from src.core.section_plan import SECTION_PLAN_KEY


class _Session:
    """flush만 받는 가짜 세션 — 이 함수는 DB를 읽지 않는다."""

    def __init__(self) -> None:
        self.flushed = 0

    async def flush(self) -> None:
        self.flushed += 1


def _fixture():
    sid = uuid4()
    project = SimpleNamespace(
        id=uuid4(),
        config={
            SECTION_PLAN_KEY: [{"section_id": str(sid), "direction": "현황을 정리하라"}],
            "outline": {
                "chapters": [
                    {"sections": [{"id": str(sid), "direction": "현황을 정리하라"}]},
                ]
            },
        },
    )
    row = SimpleNamespace(id=sid, chapter_number=1, section_number=1)
    return project, row


async def test_merges_into_plan_and_outline():
    project, row = _fixture()
    assert await persist_instruction(_Session(), project, row, "수치를 더 촘촘히") is True
    merged = "현황을 정리하라 — 수치를 더 촘촘히"
    assert project.config[SECTION_PLAN_KEY][0]["direction"] == merged
    assert project.config["outline"]["chapters"][0]["sections"][0]["direction"] == merged


async def test_same_instruction_twice_is_not_appended_again():
    project, row = _fixture()
    await persist_instruction(_Session(), project, row, "수치를 더 촘촘히")
    before = project.config[SECTION_PLAN_KEY][0]["direction"]
    assert await persist_instruction(_Session(), project, row, "수치를 더 촘촘히") is False
    assert project.config[SECTION_PLAN_KEY][0]["direction"] == before


async def test_empty_instruction_changes_nothing():
    project, row = _fixture()
    assert await persist_instruction(_Session(), project, row, "   ") is False
    assert project.config[SECTION_PLAN_KEY][0]["direction"] == "현황을 정리하라"


async def test_empty_direction_takes_instruction_as_is():
    project, row = _fixture()
    project.config[SECTION_PLAN_KEY][0]["direction"] = ""
    project.config["outline"]["chapters"][0]["sections"][0]["direction"] = ""
    await persist_instruction(_Session(), project, row, "표를 먼저 보여줘")
    assert project.config[SECTION_PLAN_KEY][0]["direction"] == "표를 먼저 보여줘"

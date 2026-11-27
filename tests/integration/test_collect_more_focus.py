"""추가 검색의 겨냥 — 미반영 카드가 근거 부족 절 id를 넘기면 그 절 제목만 겨냥한다."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from src.db.models.user import User
from tests.conftest import auth_headers as _auth
from tests.fixtures.builders import completed_project as _completed_project


@pytest.fixture
def _capture_spawn(monkeypatch):
    from src.workflows import runner

    calls: list[dict] = []

    def _spawn(project_id, **kwargs):
        calls.append({"project_id": project_id, **kwargs})
        return True

    monkeypatch.setattr(runner, "_spawn_collect_more", _spawn)
    return calls


class TestCollectMoreFocus:
    async def test_section_ids_become_focus_titles(
        self,
        test_client: AsyncClient,
        worker_token: str,
        worker_user: User,
        test_session: AsyncSession,
        _capture_spawn,
    ) -> None:
        sid = uuid.uuid4()
        pid = await _completed_project(test_session, worker_user.id, sid, "방향")
        resp = await test_client.post(
            f"/api/v1/projects/{pid}/collect-more",
            headers=_auth(worker_token),
            json={"section_ids": [str(sid)]},
        )
        assert resp.status_code == 202, resp.text
        assert resp.json()["n_focus"] == 1
        # 잡은 뒤 spawn이 불릴 틈
        import asyncio

        for _ in range(10):
            await asyncio.sleep(0)
        assert _capture_spawn and _capture_spawn[-1]["focus_titles"] == ["배경"]

    async def test_empty_body_keeps_auto_focus(
        self,
        test_client: AsyncClient,
        worker_token: str,
        worker_user: User,
        test_session: AsyncSession,
        _capture_spawn,
    ) -> None:
        sid = uuid.uuid4()
        pid = await _completed_project(test_session, worker_user.id, sid, "방향")
        resp = await test_client.post(
            f"/api/v1/projects/{pid}/collect-more", headers=_auth(worker_token)
        )
        assert resp.status_code == 202, resp.text
        assert resp.json()["n_focus"] == 0
        import asyncio

        for _ in range(10):
            await asyncio.sleep(0)
        assert _capture_spawn and _capture_spawn[-1]["focus_titles"] is None

"""색인 안 된 자료 다시 색인 API — 완료된 보고서에서도 202, 진행은 폴링으로 본다.

'다시 열기'와 달리 게이트·리허설·재조립을 건드리지 않는다(2026-09-16 전수 조사 후속).
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from src.db.models.project import Project
from src.db.models.user import User
from tests.conftest import auth_headers as _auth


async def _project(session: AsyncSession, owner_id: uuid.UUID, status: str) -> uuid.UUID:
    proj = Project(
        title="다시 색인",
        topic="주제",
        config={},
        status=status,
        depth_mode="full_report",
        owner_id=owner_id,
    )
    session.add(proj)
    await session.commit()
    return proj.id


@pytest.fixture(autouse=True)
def _no_real_index(monkeypatch):
    """실제 색인은 돌리지 않는다 — 관심은 '누를 수 있는가'와 '진행이 보이는가'."""
    from src.workflows import stages

    async def _fake(_pid: uuid.UUID) -> dict[str, int]:
        return {"indexed": 2, "remaining": 1}

    monkeypatch.setattr(stages, "index_missing_sources", _fake)


class TestReindexSources:
    @pytest.mark.parametrize("status", ["completed", "reviewing"])
    async def test_accepted_and_progress_visible(
        self,
        test_client: AsyncClient,
        worker_token: str,
        worker_user: User,
        test_session: AsyncSession,
        status: str,
    ) -> None:
        pid = await _project(test_session, worker_user.id, status)
        resp = await test_client.post(
            f"/api/v1/projects/{pid}/sources/reindex", headers=_auth(worker_token)
        )
        assert resp.status_code == 202, resp.text
        assert resp.json()["started"] is True

        # 백그라운드 작업이 끝날 틈을 준다(가짜 색인은 즉시 끝난다).
        for _ in range(10):
            await asyncio.sleep(0)
        st = await test_client.get(
            f"/api/v1/projects/{pid}/sources/reindex", headers=_auth(worker_token)
        )
        assert st.status_code == 200, st.text
        body = st.json()
        assert body["running"] is False and body["done"] == 2
        # 여전히 0청크인 자료는 실패 목록으로 드러난다 — 조용히 삼키지 않는다.
        assert "remaining" in body["failures"]

    async def test_status_without_job_is_idle(
        self,
        test_client: AsyncClient,
        worker_token: str,
        worker_user: User,
        test_session: AsyncSession,
    ) -> None:
        pid = await _project(test_session, worker_user.id, "completed")
        st = await test_client.get(
            f"/api/v1/projects/{pid}/sources/reindex", headers=_auth(worker_token)
        )
        assert st.status_code == 200 and st.json()["running"] is False

    async def test_viewer_cannot_reindex(
        self,
        test_client: AsyncClient,
        viewer_token: str,
        worker_user: User,
        test_session: AsyncSession,
    ) -> None:
        pid = await _project(test_session, worker_user.id, "completed")
        resp = await test_client.post(
            f"/api/v1/projects/{pid}/sources/reindex", headers=_auth(viewer_token)
        )
        assert resp.status_code in (403, 404), resp.text

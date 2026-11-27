"""자료 역할 API — PATCH로 지정하면 목록에 그대로 보이고 자동 제안 표시가 사라진다."""

from __future__ import annotations

import uuid

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from src.db.models.project import Project
from src.db.models.project_source import ProjectSource
from src.db.models.user import User
from tests.conftest import auth_headers as _auth


async def _project_with_upload(
    session: AsyncSession, owner_id: uuid.UUID
) -> tuple[uuid.UUID, uuid.UUID]:
    proj = Project(
        title="역할",
        topic="주제",
        config={},
        status="completed",
        depth_mode="full_report",
        owner_id=owner_id,
    )
    session.add(proj)
    await session.flush()
    src = ProjectSource(
        project_id=proj.id,
        source_type="upload",
        title="보고서_v1_수정본.hwpx",
        upload_path="data/x/v1.hwpx",
        metadata_={"chunks": 3, "role": "prior_draft", "role_auto": True},
    )
    session.add(src)
    await session.commit()
    return proj.id, src.id


class TestSourceRole:
    async def test_list_shows_role_and_auto_flag(
        self,
        test_client: AsyncClient,
        worker_token: str,
        worker_user: User,
        test_session: AsyncSession,
    ) -> None:
        pid, sid = await _project_with_upload(test_session, worker_user.id)
        resp = await test_client.get(f"/api/v1/projects/{pid}/sources", headers=_auth(worker_token))
        assert resp.status_code == 200, resp.text
        item = next(s for s in resp.json() if s["id"] == str(sid))
        assert item["role"] == "prior_draft" and item["role_auto"] is True

    async def test_patch_role_clears_auto_and_keeps_inclusion(
        self,
        test_client: AsyncClient,
        worker_token: str,
        worker_user: User,
        test_session: AsyncSession,
    ) -> None:
        pid, sid = await _project_with_upload(test_session, worker_user.id)
        resp = await test_client.patch(
            f"/api/v1/projects/{pid}/sources/{sid}",
            headers=_auth(worker_token),
            json={"role": "review_memo"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["role"] == "review_memo" and body["role_auto"] is False
        assert body["is_included"] is True  # 채택은 건드리지 않았다

    async def test_unknown_role_rejected(
        self,
        test_client: AsyncClient,
        worker_token: str,
        worker_user: User,
        test_session: AsyncSession,
    ) -> None:
        pid, sid = await _project_with_upload(test_session, worker_user.id)
        resp = await test_client.patch(
            f"/api/v1/projects/{pid}/sources/{sid}",
            headers=_auth(worker_token),
            json={"role": "garbage"},
        )
        assert resp.status_code == 422, resp.text

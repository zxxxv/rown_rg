"""미반영 카드의 근거 배지 — 지금 계획 지문과 맞는 리허설 판정만 싣는다.

목차를 고친 절이 "근거 부족"인지 쓰기 전에 알아야 '자료 더 찾기'로 갈 수 있다
(2026-09-16). 낡은 판정(목차 고치기 전)은 거짓 안심이라 싣지 않는다.
"""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from src.db.models.project import Project
from src.db.models.section_rehearsal import SectionRehearsal
from src.db.models.user import User
from tests.conftest import auth_headers as _auth
from tests.fixtures.builders import completed_project as _completed_project
from tests.fixtures.builders import drift_outline as _outline


@pytest.fixture(autouse=True)
def _skip_design_refresh(monkeypatch):
    """목차 저장이 띄우는 설계 재계산(LLM)은 이 테스트의 관심이 아니다."""
    import src.workflows.runner as runner

    async def _no_refresh(_pid):
        return None

    monkeypatch.setattr(runner, "refresh_design_plan", _no_refresh)


async def _edit_outline(test_client: AsyncClient, token: str, pid: uuid.UUID, sid: uuid.UUID):
    patch = await test_client.patch(
        f"/api/v1/projects/{pid}/config",
        headers=_auth(token),
        json={"config": {"outline": _outline("완전히 다른 방향", sid)}},
    )
    assert patch.status_code == 200, patch.text


async def _store(
    session: AsyncSession, pid: uuid.UUID, sid: uuid.UUID, *, plan_hash: str, band: str
) -> None:
    project = await session.get(Project, pid)
    session.add(
        SectionRehearsal(
            project_id=pid,
            section_id=sid,
            index_version=int(project.index_version or 0),
            band=band,
            floor_passed=12,
            needed=27,
            chunks=[],
            warnings={"missing_types": ["patent_stats"]},
            plan_hash=plan_hash,
        )
    )
    await session.commit()


class TestDriftEvidence:
    async def test_current_judgement_is_exposed(
        self,
        test_client: AsyncClient,
        worker_token: str,
        worker_user: User,
        test_session: AsyncSession,
    ) -> None:
        from src.services.generation.planner import effective_plan
        from src.services.retrieval.rehearsal import plan_fingerprint

        sid = uuid.uuid4()
        pid = await _completed_project(test_session, worker_user.id, sid, "원래 방향")
        await _edit_outline(test_client, worker_token, pid, sid)
        project = await test_session.get(Project, pid)
        await test_session.refresh(project)
        current_hash = plan_fingerprint(effective_plan(project.config)[0])
        await _store(test_session, pid, sid, plan_hash=current_hash, band="hyde")

        resp = await test_client.get(f"/api/v1/projects/{pid}/drift", headers=_auth(worker_token))
        body = resp.json()
        ev = body["sections"][0]["evidence"]
        assert ev["band"] == "hyde" and ev["found"] == 12 and ev["needed"] == 27
        assert ev["gap"] is True and ev["missing_types"]  # 종류 부족은 사람이 읽는 라벨로
        assert body["n_evidence_gap"] == 1

    async def test_new_chunks_after_write_mark_sources_added(
        self,
        test_client: AsyncClient,
        worker_token: str,
        worker_user: User,
        test_session: AsyncSession,
    ) -> None:
        """본문을 쓴 뒤 채택 자료에 청크가 생기면 '새 자료 미반영' — '이대로 두기'로 닫힌다."""
        from src.db.models.chunk import Chunk
        from src.db.models.project_source import ProjectSource

        sid = uuid.uuid4()
        pid = await _completed_project(test_session, worker_user.id, sid, "원래 방향")
        src = ProjectSource(
            project_id=pid, source_type="web_search", title="새 자료", url="https://x.test/a"
        )
        test_session.add(src)
        await test_session.flush()
        test_session.add(
            Chunk(project_id=pid, source_id=src.id, track="content", content="새로 색인된 본문")
        )
        await test_session.commit()

        resp = await test_client.get(f"/api/v1/projects/{pid}/drift", headers=_auth(worker_token))
        body = resp.json()
        assert body["n_sources_added"] == 1
        assert body["sections"][0]["reasons"] == ["sources_added"]

        done = await test_client.post(
            f"/api/v1/projects/{pid}/drift/dismiss",
            headers=_auth(worker_token),
            json={"section_ids": [str(sid)]},
        )
        assert done.status_code == 200, done.text
        after = await test_client.get(f"/api/v1/projects/{pid}/drift", headers=_auth(worker_token))
        assert after.json()["n_sources_added"] == 0 and after.json()["sections"] == []

    async def test_stale_judgement_is_not_exposed(
        self,
        test_client: AsyncClient,
        worker_token: str,
        worker_user: User,
        test_session: AsyncSession,
    ) -> None:
        sid = uuid.uuid4()
        pid = await _completed_project(test_session, worker_user.id, sid, "원래 방향")
        await _edit_outline(test_client, worker_token, pid, sid)
        # 목차를 고치기 전 판정 — 지문이 다르다
        await _store(test_session, pid, sid, plan_hash="before-edit", band="ok")

        resp = await test_client.get(f"/api/v1/projects/{pid}/drift", headers=_auth(worker_token))
        body = resp.json()
        assert body["sections"][0]["evidence"] is None
        assert body["n_evidence_gap"] == 0

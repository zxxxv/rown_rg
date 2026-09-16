"""미반영 현황 API — 완료 보고서의 목차를 고쳐도 본문이 살아 있고, 어긋남이 드러난다.

2026-08-25 설계 전환: 보고서는 완성 순간이 끝이 아니다. 완료 상태에서도 목차를 고칠 수
있고(동결 해제), 고친 내용이 본문에 닿기 전까지 그 절은 "미반영"으로 표시된다.
"""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from src.db.models.project import Project
from src.db.models.section import Section
from src.db.models.user import User
from tests.conftest import auth_headers as _auth
from tests.fixtures.builders import completed_project as _completed_project
from tests.fixtures.builders import drift_outline as _outline
from tests.fixtures.builders import wait_job_done


@pytest.fixture(autouse=True)
def _skip_design_refresh(monkeypatch):
    """재작성 전 설계 재계산(LLM)은 여기서 검증 대상이 아니다 - 건너뛴다.

    낡은 설계(정본 어긋남·분담 없음)면 어느 모드든 먼저 다시 뽑는데(2026-09-16),
    이 파일의 프로젝트는 분담이 없어 전부 그 조건에 걸린다. 실제 호출 여부는
    test_outline_mode_writes_missing_with_current_contract가 자기 가짜로 따로 센다.
    """
    import src.workflows.runner as runner

    async def _no_refresh(_pid):
        return None

    monkeypatch.setattr(runner, "refresh_design_plan", _no_refresh)


# 공용 골격은 tests/fixtures/builders가 정본(교차 import 해소, 2026-09-04 정리).


class TestDriftApi:
    async def test_unchanged_report_has_no_drift(
        self,
        test_client: AsyncClient,
        worker_token: str,
        worker_user: User,
        test_session: AsyncSession,
    ):
        pid = await _completed_project(test_session, worker_user.id, uuid.uuid4(), "원래 방향")
        resp = await test_client.get(f"/api/v1/projects/{pid}/drift", headers=_auth(worker_token))
        assert resp.status_code == 200, resp.text
        assert resp.json()["sections"] == []

    async def test_outline_edit_on_completed_report_marks_section_unreflected(
        self,
        test_client: AsyncClient,
        worker_token: str,
        worker_user: User,
        test_session: AsyncSession,
    ):
        """완료 상태에서도 목차를 고칠 수 있고, 그 절이 미반영으로 드러난다."""
        sid = uuid.uuid4()
        pid = await _completed_project(test_session, worker_user.id, sid, "원래 방향")

        patch = await test_client.patch(
            f"/api/v1/projects/{pid}/config",
            headers=_auth(worker_token),
            json={"config": {"outline": _outline("완전히 다른 방향", sid)}},
        )
        assert patch.status_code == 200, patch.text

        resp = await test_client.get(f"/api/v1/projects/{pid}/drift", headers=_auth(worker_token))
        body = resp.json()
        assert body["n_plan_changed"] == 1
        assert body["sections"][0]["reasons"] == ["plan_changed"]
        assert body["sections"][0]["label"] == "1.1 배경"

        # 본문은 그대로 살아 있어야 한다 — 미반영은 '표시'지 '삭제'가 아니다.
        row = await test_session.get(Section, sid)
        await test_session.refresh(row)
        assert row.content == "이미 쓰인 본문입니다."

    async def test_rewrite_clears_the_unreflected_mark(
        self,
        test_client: AsyncClient,
        worker_token: str,
        worker_user: User,
        test_session: AsyncSession,
        monkeypatch,
    ):
        """재작성이 지문을 다시 찍어 루프를 닫는다.

        안 찍으면 미반영 절을 다시 써도 배지가 그대로 남아, 사용자가 무엇을 더 해야
        하는지 알 수 없다(0047과 한 세트).
        """
        from src.api.routers import projects as projects_router
        from src.core.types import SectionDraft

        sid = uuid.uuid4()
        pid = await _completed_project(test_session, worker_user.id, sid, "원래 방향")
        patch = await test_client.patch(
            f"/api/v1/projects/{pid}/config",
            headers=_auth(worker_token),
            json={"config": {"outline": _outline("완전히 다른 방향", sid)}},
        )
        assert patch.status_code == 200, patch.text
        before = await test_client.get(f"/api/v1/projects/{pid}/drift", headers=_auth(worker_token))
        assert before.json()["n_plan_changed"] == 1

        async def _fake_rewriter(_proj, plan, _instruction) -> SectionDraft:
            # 재작성은 **새 계획**을 읽는다 - 지문도 그 계획으로 찍혀야 한다.
            assert plan.direction == "완전히 다른 방향"
            return SectionDraft(
                section_id=sid, content="새 방향으로 다시 쓴 본문", cited_chunk_ids=[]
            )

        monkeypatch.setattr(projects_router, "_section_rewriter", _fake_rewriter)

        resp = await test_client.post(
            f"/api/v1/projects/{pid}/sections/{sid}/rewrite",
            headers=_auth(worker_token),
            json={"instruction": ""},
        )
        assert resp.status_code == 200, resp.text

        after = await test_client.get(f"/api/v1/projects/{pid}/drift", headers=_auth(worker_token))
        assert after.json()["sections"] == [], "재작성했으면 미반영이 사라져야 한다"

    async def test_batch_rewrite_goes_through_the_same_apply_path(
        self,
        test_client: AsyncClient,
        worker_token: str,
        worker_user: User,
        test_session: AsyncSession,
        monkeypatch,
    ):
        """묶음 재작성도 절 1개 경로와 같은 반영 로직을 쓴다.

        따로 짰다가 전역 인용 재매핑·근거 추적 meta·버전 스냅샷을 통째로 빠뜨렸었다
        (2026-08-26). 두 경로가 갈라지면 묶음으로 고친 절만 문서와 어긋난다.
        """
        from src.api.routers import projects as projects_router
        from src.core.types import SectionDraft
        from src.services.jobs import clear_job

        sid = uuid.uuid4()
        pid = await _completed_project(test_session, worker_user.id, sid, "원래 방향")
        await test_client.patch(
            f"/api/v1/projects/{pid}/config",
            headers=_auth(worker_token),
            json={"config": {"outline": _outline("완전히 다른 방향", sid)}},
        )

        pool = [uuid.uuid4(), uuid.uuid4()]

        async def _fake_rewriter(_proj, _plan, _instruction) -> SectionDraft:
            return SectionDraft(
                section_id=sid,
                content="묶음으로 다시 쓴 본문",
                cited_chunk_ids=[],
                pool_chunk_ids=pool,
            )

        monkeypatch.setattr(projects_router, "_section_rewriter", _fake_rewriter)

        resp = await test_client.post(
            f"/api/v1/projects/{pid}/rewrite-batch",
            headers=_auth(worker_token),
            json={"section_ids": [str(sid)]},
        )
        assert resp.status_code == 202, resp.text

        job = await wait_job_done(pid, projects_router.REWRITE_JOB, tries=80)
        assert job is not None and job.failures == {}, f"실패: {job and job.failures}"
        clear_job(pid, projects_router.REWRITE_JOB)

        row = await test_session.get(Section, sid)
        await test_session.refresh(row)
        assert row.content == "묶음으로 다시 쓴 본문"
        # 근거 추적 meta가 채워져야 한다 - 절 1개 경로와 같은 계약.
        assert row.meta["pool_chunk_ids"] == [str(c) for c in pool]
        assert row.meta["evidence_count"] == 2

        # 버전이 얼려져야 한다 - 되돌릴 지점.
        versions = await test_client.get(
            f"/api/v1/projects/{pid}/versions", headers=_auth(worker_token)
        )
        assert any(v["reason"].startswith("rewrite:") for v in versions.json())

        # 그리고 미반영이 사라진다.
        after = await test_client.get(f"/api/v1/projects/{pid}/drift", headers=_auth(worker_token))
        assert after.json()["sections"] == []

    async def test_legacy_id_mismatch_does_not_fake_missing_sections(
        self,
        test_client: AsyncClient,
        worker_token: str,
        worker_user: User,
        test_session: AsyncSession,
    ):
        """절 안정 id 이전 보고서 - 행 id가 어긋나도 본문이 있으면 미반영이 아니다.

        그대로 두면 본문 멀쩡한 절이 전부 '본문 없음'으로 떠서, 사람이 전체 다시 쓰기를
        누르면 실측 $13를 태우고 멀쩡한 본문을 덮어쓴다(2026-08-26 실측: v5c-2 20절
        전부 본문 있는데 id 일치 0).
        """
        sid = uuid.uuid4()
        pid = await _completed_project(test_session, worker_user.id, sid, "원래 방향")
        # 행 id만 옛 값으로 바꿔 놓는다(목차 정본의 section_id와 어긋난 상태 재현).
        row = await test_session.get(Section, sid)
        stale = uuid.uuid4()
        await test_session.delete(row)
        await test_session.flush()
        test_session.add(
            Section(
                id=stale,
                project_id=pid,
                chapter_number=1,
                section_number=1,
                chapter_title="1장",
                title="배경",
                content="이미 쓰인 본문입니다.",
                source_ids=[],
                status="completed",
            )
        )
        await test_session.commit()

        resp = await test_client.get(f"/api/v1/projects/{pid}/drift", headers=_auth(worker_token))
        assert resp.status_code == 200, resp.text
        assert resp.json()["sections"] == [], "번호로 찾아 본문이 있으면 미반영이 아니다"

    async def test_archived_report_stays_frozen(
        self,
        test_client: AsyncClient,
        worker_token: str,
        worker_user: User,
        test_session: AsyncSession,
    ):
        sid = uuid.uuid4()
        pid = await _completed_project(test_session, worker_user.id, sid, "원래 방향")
        proj = await test_session.get(Project, pid)
        proj.status = "archived"
        await test_session.commit()

        resp = await test_client.patch(
            f"/api/v1/projects/{pid}/config",
            headers=_auth(worker_token),
            json={"config": {"outline": _outline("딴 방향", sid)}},
        )
        assert resp.status_code == 422
        assert resp.json()["error"]["code"] == "PROJECT_CONFIG_FROZEN"


class TestOutlineSyncOnStalePlan:
    """정본이 목차와 어긋난 보고서 - 새 절이 미반영에 뜨고, '목차대로 갱신'이 그것을 쓴다.

    2026-09-15 운영 사고의 재현: 목차 저장 뒤 설계 재계산이 저장 전의 옛 계획을 읽어
    되써서(경쟁 조건) 정본이 옛 상태로 굳었다. 그 상태에서 새 절은 미반영 목록에 없었고
    기존 절만 옛 계약으로 다시 쓰였다. 판정·재작성이 지금 목차에서 계획을 파생하면 정본이
    낡아도 사람이 본 목차대로 돈다.
    """

    async def _stale_project(
        self, test_client: AsyncClient, token: str, session: AsyncSession, owner_id: uuid.UUID
    ) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
        from src.core.section_plan import SECTION_PLAN_KEY

        old_sid, new_sid = uuid.uuid4(), uuid.uuid4()
        pid = await _completed_project(session, owner_id, old_sid, "원래 방향")
        outline = _outline("원래 방향", old_sid)
        outline["chapters"][0]["sections"].append(
            {
                "id": str(new_sid),
                "title": "수익 모델",
                "direction": "새로 넣은 절",
                "key_points": [],
                "agents": [],
            }
        )
        patch = await test_client.patch(
            f"/api/v1/projects/{pid}/config",
            headers=_auth(token),
            json={"config": {"outline": outline}},
        )
        assert patch.status_code == 200, patch.text
        # 재계산이 옛 계획을 되쓴 상태를 재현 - 정본을 옛 1절짜리로 되돌린다.
        proj = await session.get(Project, pid)
        await session.refresh(proj)
        stale_plan = [
            item for item in proj.config[SECTION_PLAN_KEY] if item["section_id"] == str(old_sid)
        ]
        stale_plan[0]["title"] = "옛 제목"
        proj.config = {**proj.config, SECTION_PLAN_KEY: stale_plan}
        await session.commit()
        return pid, old_sid, new_sid

    async def test_new_section_shows_as_missing_despite_stale_plan(
        self,
        test_client: AsyncClient,
        worker_token: str,
        worker_user: User,
        test_session: AsyncSession,
    ):
        pid, old_sid, new_sid = await self._stale_project(
            test_client, worker_token, test_session, worker_user.id
        )
        resp = await test_client.get(f"/api/v1/projects/{pid}/drift", headers=_auth(worker_token))
        body = resp.json()
        by_id = {s["section_id"]: s for s in body["sections"]}
        assert str(new_sid) in by_id and by_id[str(new_sid)]["reasons"] == ["missing"]
        assert by_id[str(new_sid)]["label"] == "1.2 수익 모델"
        # 기존 절은 목차 기준 계약이 그대로라(방향 동일) 미반영이 아니다 - 옛 정본의 '옛 제목'
        # 으로 판정했다면 여기 plan_changed가 떴을 것이다.
        assert str(old_sid) not in by_id

    async def test_outline_mode_writes_missing_with_current_contract(
        self,
        test_client: AsyncClient,
        worker_token: str,
        worker_user: User,
        test_session: AsyncSession,
        monkeypatch,
    ):
        import src.workflows.runner as runner
        from src.api.routers import projects as projects_router
        from src.core.types import SectionDraft
        from src.services.jobs import clear_job

        pid, _old_sid, new_sid = await self._stale_project(
            test_client, worker_token, test_session, worker_user.id
        )
        seen_titles: list[str] = []
        refreshed: list[uuid.UUID] = []

        async def _fake_rewriter(_proj, plan, _instruction) -> SectionDraft:
            seen_titles.append(plan.title)
            return SectionDraft(
                section_id=plan.section_id, content="새 절 본문", cited_chunk_ids=[]
            )

        async def _fake_refresh(project_id: uuid.UUID) -> None:
            refreshed.append(project_id)

        monkeypatch.setattr(projects_router, "_section_rewriter", _fake_rewriter)
        monkeypatch.setattr(runner, "refresh_design_plan", _fake_refresh)

        resp = await test_client.post(
            f"/api/v1/projects/{pid}/rewrite-batch",
            headers=_auth(worker_token),
            json={"mode": "outline"},
        )
        assert resp.status_code == 202, resp.text
        assert resp.json()["started"] is True and resp.json()["total"] == 1
        job = await wait_job_done(pid, projects_router.REWRITE_JOB, tries=80)
        assert job is not None and job.failures == {}, f"실패: {job and job.failures}"
        clear_job(pid, projects_router.REWRITE_JOB)

        # 설계를 먼저 새 목차로 맞췄고, 새 절은 **목차의 제목**으로 쓰였다(옛 정본이 아니라).
        assert refreshed == [pid]
        assert seen_titles == ["수익 모델"]
        row = await test_session.get(Section, new_sid)
        await test_session.refresh(row)
        assert row.content == "새 절 본문" and row.status == "completed"
        after = await test_client.get(f"/api/v1/projects/{pid}/drift", headers=_auth(worker_token))
        assert after.json()["sections"] == []

    async def test_request_while_running_is_queued_not_refused(
        self,
        test_client: AsyncClient,
        worker_token: str,
        worker_user: User,
        test_session: AsyncSession,
        monkeypatch,
    ):
        """도는 중의 요청은 대기열에 붙어 순서대로 처리된다 - 종전엔 started=false로 튕겼다."""
        import asyncio

        import src.workflows.runner as runner
        from src.api.routers import projects as projects_router
        from src.core.types import SectionDraft
        from src.services.jobs import clear_job

        pid, old_sid, new_sid = await self._stale_project(
            test_client, worker_token, test_session, worker_user.id
        )
        gate = asyncio.Event()
        order: list[uuid.UUID] = []

        async def _slow_rewriter(_proj, plan, _instruction) -> SectionDraft:
            order.append(plan.section_id)
            if plan.section_id == old_sid:
                await gate.wait()
            return SectionDraft(
                section_id=plan.section_id, content="다시 쓴 본문", cited_chunk_ids=[]
            )

        async def _no_refresh(_pid: uuid.UUID) -> None:
            return None

        monkeypatch.setattr(projects_router, "_section_rewriter", _slow_rewriter)
        # 낡은 설계는 어느 모드든 먼저 다시 뽑는다(LLM) - 테스트에서는 건너뛴다.
        monkeypatch.setattr(runner, "refresh_design_plan", _no_refresh)

        first = await test_client.post(
            f"/api/v1/projects/{pid}/rewrite-batch",
            headers=_auth(worker_token),
            json={"section_ids": [str(old_sid)]},
        )
        assert first.json()["started"] is True
        await asyncio.sleep(0.05)
        second = await test_client.post(
            f"/api/v1/projects/{pid}/rewrite-batch",
            headers=_auth(worker_token),
            json={"section_ids": [str(new_sid)]},
        )
        assert second.status_code == 202, second.text
        assert second.json() == {
            **second.json(),
            "started": False,
            "running": True,
            "queued": 1,
        }
        status = await test_client.get(
            f"/api/v1/projects/{pid}/rewrite-batch", headers=_auth(worker_token)
        )
        assert str(new_sid) in status.json()["queue"] and status.json()["total"] == 2
        gate.set()
        job = await wait_job_done(pid, projects_router.REWRITE_JOB, tries=80)
        assert job is not None and job.failures == {}
        clear_job(pid, projects_router.REWRITE_JOB)
        assert order == [old_sid, new_sid]
        row = await test_session.get(Section, new_sid)
        await test_session.refresh(row)
        assert row.content == "다시 쓴 본문"

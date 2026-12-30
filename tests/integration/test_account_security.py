"""계정 보호 - 비밀번호 재설정 자격과 변경 시 세션 폐기(2026-12-02 보안 점검)."""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from src.db.models.user import User
from tests.conftest import FIXTURE_PASSWORD, _login, _make_user
from tests.conftest import auth_headers as _auth

pytestmark = pytest.mark.asyncio

_NEW_PASSWORD = "Str0ng!Passw0rd-2026"


async def test_admin_cannot_reset_peer_admin_password(
    test_client: AsyncClient, test_session: AsyncSession, admin_token: str
) -> None:
    """같은 등급 관리자의 비밀번호를 재설정하면 그 계정을 가져갈 수 있다 - 막는다."""
    peer = await _make_user(test_session, "admin2@test.com", "admin", "Admin Two")
    resp = await test_client.post(
        f"/api/v1/admin/users/{peer.id}/reset-password",
        json={"new_password": _NEW_PASSWORD},
        headers=_auth(admin_token),
    )
    assert resp.status_code == 403, resp.text


async def test_admin_can_reset_lower_role_and_super_admin_can_reset_admin(
    test_client: AsyncClient,
    worker_user: User,
    admin_user: User,
    admin_token: str,
    super_admin_token: str,
) -> None:
    lower = await test_client.post(
        f"/api/v1/admin/users/{worker_user.id}/reset-password",
        json={"new_password": _NEW_PASSWORD},
        headers=_auth(admin_token),
    )
    assert lower.status_code == 200, lower.text
    # 최상위는 누구든 - 그 위가 없어 막으면 분실 복구 수단이 사라진다
    top = await test_client.post(
        f"/api/v1/admin/users/{admin_user.id}/reset-password",
        json={"new_password": _NEW_PASSWORD},
        headers=_auth(super_admin_token),
    )
    assert top.status_code == 200, top.text


async def test_change_password_revokes_other_sessions_and_keeps_this_one(
    test_client: AsyncClient, worker_user: User
) -> None:
    """다른 기기의 refresh 토큰은 죽고, 변경한 브라우저는 새 토큰으로 이어진다."""
    # 다른 기기의 세션(탈취됐다고 가정) - refresh 토큰을 따로 받아 둔다
    stolen = await test_client.post(
        "/api/v1/auth/login",
        json={"login_id": worker_user.email, "password": FIXTURE_PASSWORD},
    )
    stolen_refresh = stolen.json()["refresh_token"]
    token = await _login(test_client, worker_user.email)

    changed = await test_client.post(
        "/api/v1/auth/change-password",
        json={"current_password": FIXTURE_PASSWORD, "new_password": _NEW_PASSWORD},
        headers=_auth(token),
    )
    assert changed.status_code == 200, changed.text
    # 이 브라우저에는 새 쿠키가 내려왔다
    assert "refresh_token" in changed.cookies

    replay = await test_client.post("/api/v1/auth/refresh", json={"refresh_token": stolen_refresh})
    assert replay.status_code == 401, replay.text
    fresh = await test_client.post(
        "/api/v1/auth/refresh", json={"refresh_token": changed.cookies["refresh_token"]}
    )
    assert fresh.status_code == 200, fresh.text


async def test_sso_only_account_change_password_is_clean_401(
    test_client: AsyncClient, test_session: AsyncSession, worker_user: User
) -> None:
    """비밀번호가 없는 SSO 전용 계정 - 종전엔 None 검증으로 500이 났다."""
    token = await _login(test_client, worker_user.email)
    worker_user.password_hash = None
    await test_session.commit()
    resp = await test_client.post(
        "/api/v1/auth/change-password",
        json={"current_password": "anything-12345", "new_password": _NEW_PASSWORD},
        headers=_auth(token),
    )
    assert resp.status_code == 401, resp.text

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from src.api.dependencies.db import get_async_session
from src.core.config import settings
from src.db.base import Base
from src.db.models.user import User
from src.infrastructure.auth.password_handler import hash_password
from src.main import app

# 테스트 DB 이름은 **프로세스마다 다르다**. 예전엔 "rown_test" 하나를 공유해서 두 세션이
# 동시에 pytest를 돌리면 뒤에 시작한 쪽의 DROP DATABASE ... WITH (FORCE)가 앞 세션의 DB를
# 통째로 날렸다. 결과는 느려지는 정도가 아니라 **없는 실패를 만들어 내는 것**이었다
# (2026-08-25~26 실측: 유닛 스위트가 4분 → 17~30분, 매번 다른 테스트가 무작위로 실패).
# 이름을 갈라 두면 동시 실행이 서로를 밟지 않는다. CI가 이름을 고정하고 싶으면 env로 준다.
TEST_DB_NAME = os.environ.get("ROWN_TEST_DB") or f"rown_test_{os.getpid()}"
_STALE_PREFIX = "rown_test_"


@pytest.fixture(autouse=True)
def _plain_log_tracebacks() -> None:
    """테스트의 로그 예외는 평문 traceback으로 찍는다.

    테스트에서는 앱 시작(lifespan)의 configure_logging이 돌지 않아 structlog 기본 설정이
    쓰인다. 기본값은 rich traceback에 지역 변수까지 색칠해 그리는데, 실패를 건너뛰는
    경로가 경고를 남길 때마다 수 초씩 걸렸다(파이프라인 단위 테스트 하나에 10초 이상).
    기본 처리기 순서는 그대로 두고 예외 표시만 바꾼다. 로그 규약 테스트처럼 직접
    설정하는 테스트는 그 설정이 이긴다(설정돼 있으면 건드리지 않는다).
    """
    import structlog

    if structlog.is_configured():
        return
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.StackInfoRenderer(),
            structlog.dev.set_exc_info,
            structlog.processors.TimeStamper(fmt="%Y-%m-%d %H:%M:%S", utc=False),
            structlog.dev.ConsoleRenderer(exception_formatter=structlog.dev.plain_traceback),
        ]
    )


@pytest.fixture(autouse=True, scope="session")
def _fast_password_hashing() -> Iterator[None]:
    """테스트에서는 bcrypt 강도를 최저(4)로 낮춘다.

    운영 기본(12)은 한 번에 0.2~0.3초라, 사용자를 만들고 로그인하는 테스트마다 수백 ms씩
    쌓였다. 검증(checkpw)은 해시에 적힌 강도를 따르므로 함께 빨라진다.
    """
    import bcrypt

    real_gensalt = bcrypt.gensalt
    mp = pytest.MonkeyPatch()
    mp.setattr(bcrypt, "gensalt", lambda rounds=4, prefix=b"2b": real_gensalt(4, prefix))
    yield
    mp.undo()


@pytest.fixture(autouse=True)
def _reset_login_rate_limiter() -> None:
    """각 테스트 전에 로그인 실패 rate limiter의 인메모리 상태를 비운다(테스트 격리).

    프로세스 전역 dict라, 테스트들이 같은 client IP로 반복 로그인하면 누적돼 429가 난다.
    """
    from src.infrastructure.auth import rate_limiter

    rate_limiter.clear()


@pytest.fixture(autouse=True)
def _reset_quota_settings_cache() -> Iterator[None]:
    """한도 설정 캐시를 매 테스트 전후로 비운다(테스트 격리).

    프로세스 전역 캐시라 앞 테스트가 만든 한도가 뒤 테스트에 샌다. 종전엔 이
    autouse가 파일 5곳에 복붙돼 있어, 빠뜨린 신규 테스트가 이웃을 오염시키는
    사고가 구조적으로 열려 있었다(2026-09-03 conftest 승격, 전후 소거는 원본 그대로).
    """
    from src.services.quota_settings import invalidate_quota_setting_cache

    invalidate_quota_setting_cache()
    yield
    invalidate_quota_setting_cache()


def auth_headers(token: str) -> dict[str, str]:
    """Bearer 헤더 조립 — 통합 테스트 32곳이 같은 한 줄을 복붙하던 것(2026-09-03 승격)."""
    return {"Authorization": f"Bearer {token}"}


def _swap_db_name(url: str, dbname: str) -> str:
    base, _ = url.rsplit("/", 1)
    return f"{base}/{dbname}"


async def _drop_orphan_test_databases(conn) -> None:
    """죽은 pytest 프로세스가 남긴 rown_test_* DB만 걷어낸다.

    프로세스별 이름을 쓰면 강제 종료된 런의 DB가 쌓인다. **살아 있는 프로세스의 것은
    절대 건드리지 않는다** — 이름 뒤의 pid가 지금 살아 있는지로 판정한다(연결 수로
    판정하면 테스트 사이에 연결이 잠깐 0인 세션의 DB를 날린다).
    """
    import psutil

    rows = (
        await conn.execute(
            text("SELECT datname FROM pg_database WHERE datname LIKE :p"),
            {"p": f"{_STALE_PREFIX}%"},
        )
    ).all()
    for (name,) in rows:
        if name == TEST_DB_NAME:
            continue
        suffix = name[len(_STALE_PREFIX) :]
        if not suffix.isdigit() or psutil.pid_exists(int(suffix)):
            continue
        await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def _ensure_test_database() -> AsyncIterator[None]:
    """이 프로세스 전용 테스트 DB를 만든다(있으면 지우고 새로)."""
    admin_url = _swap_db_name(settings.database_url, "postgres")
    admin_engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    async with admin_engine.connect() as conn:
        await _drop_orphan_test_databases(conn)
        await conn.execute(text(f'DROP DATABASE IF EXISTS "{TEST_DB_NAME}" WITH (FORCE)'))
        await conn.execute(text(f'CREATE DATABASE "{TEST_DB_NAME}"'))
    await admin_engine.dispose()

    test_url = _swap_db_name(settings.database_url, TEST_DB_NAME)
    test_engine = create_async_engine(test_url)
    async with test_engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pgroonga"))
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pgcrypto"))
    await test_engine.dispose()

    yield

    admin_engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    async with admin_engine.connect() as conn:
        await conn.execute(text(f'DROP DATABASE IF EXISTS "{TEST_DB_NAME}" WITH (FORCE)'))
    await admin_engine.dispose()


_EXISTING_TABLES_SQL = text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")


async def _existing_model_tables(conn) -> list[str]:
    existing = {row[0] for row in (await conn.execute(_EXISTING_TABLES_SQL)).all()}
    return [t.name for t in Base.metadata.sorted_tables if t.name in existing]


@pytest_asyncio.fixture(scope="function")
async def test_db_engine(_ensure_test_database: None) -> AsyncIterator[AsyncEngine]:
    """테스트마다 빈 표를 준다. 스키마는 처음 한 번만 만들고, 끝나면 행만 비운다.

    예전엔 테스트마다 create_all/drop_all로 표 수십 개와 pgroonga·벡터 색인을 새로
    만들고 지웠다. CI에서 integration 테스트 시간의 대부분이 이 준비 비용이었다.
    빠진 표가 있으면(표를 DROP하는 테스트가 있다) 그 표만 다시 만든다.
    """
    test_url = _swap_db_name(settings.database_url, TEST_DB_NAME)
    engine = create_async_engine(test_url)
    async with engine.begin() as conn:
        if len(await _existing_model_tables(conn)) < len(Base.metadata.sorted_tables):
            await conn.run_sync(Base.metadata.create_all)  # 없는 표만 만든다
    yield engine
    await engine.dispose()
    await _empty_tables(test_url)


_OTHER_BACKENDS_SQL = text(
    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
    "WHERE datname = current_database() AND pid <> pg_backend_pid()"
)


async def _empty_tables(test_url: str) -> None:
    """테스트가 끝난 DB의 행을 비운다.

    앱이 create_task로 띄운 백그라운드 작업(판 스냅숏, 사용량 기록 등)이 테스트 뒤에도
    연결을 쥐고 쓰기를 하면, TRUNCATE와 서로 잠금을 기다리다 교착이 났다(CI 실측). 그
    작업들은 끝난 테스트의 것이므로 이 DB의 다른 연결을 먼저 끊는다. 끊긴 직후 잠금이
    풀리기 전의 경합에 대비해 교착이면 몇 번 다시 시도한다.
    """
    from sqlalchemy.exc import DBAPIError
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(test_url, poolclass=NullPool)
    try:
        for attempt in range(5):
            try:
                async with engine.begin() as conn:
                    await conn.execute(_OTHER_BACKENDS_SQL)
                    tables = await _existing_model_tables(conn)
                    if tables:
                        names = ", ".join(f'"{t}"' for t in tables)
                        await conn.execute(text(f"TRUNCATE TABLE {names} RESTART IDENTITY CASCADE"))
                return
            except DBAPIError as exc:
                if "deadlock" not in str(exc) or attempt == 4:
                    raise
                await asyncio.sleep(0.1 * (attempt + 1))
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def test_session_maker(
    test_db_engine: AsyncEngine,
) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(test_db_engine, class_=AsyncSession, expire_on_commit=False)


@pytest_asyncio.fixture
async def test_session(
    test_session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[AsyncSession]:
    """Yields a test session AND wires the app/middleware/token_tracker to use it."""

    async def _override_get_async_session() -> AsyncGenerator[AsyncSession, None]:
        async with test_session_maker() as s:
            try:
                yield s
                await s.commit()
            except Exception:
                await s.rollback()
                raise

    app.dependency_overrides[get_async_session] = _override_get_async_session
    # open_session()이 호출 시점에 이 모듈 전역을 찾으므로 한 줄이면 전부 먹는다 —
    # 종전의 소비 모듈별 추가 패치(ip_whitelist·token_tracker·ws)는 모듈 상단
    # 바인딩의 응급 처치였고, 그 바인딩 자체를 걷어냈다(2026-09-03 통일).
    monkeypatch.setattr("src.db.session.async_session_maker", test_session_maker)

    try:
        async with test_session_maker() as session:
            yield session
    finally:
        app.dependency_overrides.pop(get_async_session, None)


@pytest_asyncio.fixture
async def test_client(test_session: AsyncSession) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


# ─────────────────────────────────────────────────────────────
# User fixtures (4 roles)
# ─────────────────────────────────────────────────────────────

FIXTURE_PASSWORD = "TestPassword123!@"


async def _make_user(
    session: AsyncSession, email: str, role: str, name: str, username: str | None = None
) -> User:
    user = User(
        email=email,
        username=username,
        name=name,
        role=role,
        password_hash=hash_password(FIXTURE_PASSWORD),
        is_active=True,
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


@pytest_asyncio.fixture
async def super_admin_user(test_session: AsyncSession) -> User:
    return await _make_user(test_session, "sadmin@test.com", "super_admin", "Super Admin")


@pytest_asyncio.fixture
async def admin_user(test_session: AsyncSession) -> User:
    return await _make_user(test_session, "admin@test.com", "admin", "Admin")


@pytest_asyncio.fixture
async def worker_user(test_session: AsyncSession) -> User:
    return await _make_user(test_session, "worker@test.com", "worker", "Worker")


@pytest_asyncio.fixture
async def viewer_user(test_session: AsyncSession) -> User:
    return await _make_user(test_session, "viewer@test.com", "viewer", "Viewer")


async def _login(test_client: AsyncClient, email: str) -> str:
    resp = await test_client.post(
        "/api/v1/auth/login",
        json={"login_id": email, "password": FIXTURE_PASSWORD},
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["access_token"])


@pytest_asyncio.fixture
async def super_admin_token(test_client: AsyncClient, super_admin_user: User) -> str:
    return await _login(test_client, super_admin_user.email)


@pytest_asyncio.fixture
async def admin_token(test_client: AsyncClient, admin_user: User) -> str:
    return await _login(test_client, admin_user.email)


@pytest_asyncio.fixture
async def worker_token(test_client: AsyncClient, worker_user: User) -> str:
    return await _login(test_client, worker_user.email)


@pytest_asyncio.fixture
async def viewer_token(test_client: AsyncClient, viewer_user: User) -> str:
    return await _login(test_client, viewer_user.email)


# ─────────────────────────────────────────────────────────────
# LLM cassette tmp dir
# ─────────────────────────────────────────────────────────────


@pytest.fixture
def cassette_tmp_dir(tmp_path: Path) -> Path:
    return tmp_path / "cassettes"


# Legacy: keep the old `app` fixture for any tests that referenced it.
@pytest.fixture
def fastapi_app():
    return app

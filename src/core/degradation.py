"""원격 추론(GPU) 폴백을 사용자에게 알린다 - 조용한 폴백 금지(2026-09-07 사용자 결정).

RemoteEmbeddingClient·RemoteRerankerClient는 GPU 서비스가 죽거나 안 닿으면 CPU(또는
통과)로 내려가 서비스는 멈추지 않는다(2026-08-20 결정). 그 대가로 사용자는 아무것도
모른 채 느리고 품질이 다른 결과를 받았다 - 임베딩은 dtype이 달라 색인 공간이 갈리고,
재채점은 순위가 흐려진다. 로그와 Sentry에만 남아 "보고서 돌릴 때 GPU가 나가 있으면
조용히 실패"였다.

여기서는 폴백이 처음 일어난 순간, **지금 도는 보고서 전부**에 세 갈래로 알린다.
(1) 진행 화면의 단계 줄(실패 표시), (2) 프로젝트 기록(config._degradations - 완료 뒤에도
남는다), (3) 네이버웍스 봇 메시지(프로젝트가 알림을 켰을 때).

러너를 거치지 않는 이유: 클라이언트는 프로세스 싱글턴이라 어느 런의 호출인지 모르고,
GPU 장애는 그 순간 돌고 있는 런 전부의 일이다(단일 워커 전제 - events 브로커와 같다).
"지금 도는 런"은 최근 진행 이벤트를 낸 프로젝트로 근사한다.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid

import structlog

from src.core.clock import now
from src.core.config import settings
from src.workflows import events

logger = structlog.get_logger(__name__)

KIND_EMBEDDING = "embedding"
KIND_RERANKER = "reranker"

LABELS: dict[str, str] = {
    KIND_EMBEDDING: (
        "GPU 추론 서버 연결 실패 - 임베딩을 CPU로 대신 처리 중"
        "(느려지고, 검색 벡터 공간이 달라질 수 있음)"
    ),
    KIND_RERANKER: (
        "GPU 추론 서버 연결 실패 - 재채점을 CPU/통과로 대신 처리 중(검색 순위 품질 저하 가능)"
    ),
}

# 같은 런에 같은 종류를 되풀이 알리지 않는다. 색인은 수천 번 호출이라 첫 폴백 뒤의
# 폴백은 전부 같은 장애다. 다만 장애가 한 시간 넘게 이어지면 한 번 더 - "아직도?"를 알게.
RENOTIFY_AFTER_S = 3600.0
# "지금 도는 런" 창. 색인·RAPTOR 같은 수 분짜리 단계도 그 안에서 진행 이벤트를 낸다.
RUNNING_WINDOW_S = 900.0

_notified: dict[tuple[uuid.UUID, str], float] = {}
_tasks: set[asyncio.Task[None]] = set()


def running_projects(*, within_s: float = RUNNING_WINDOW_S) -> list[uuid.UUID]:
    return events.recent_projects(within_seconds=within_s)


def notify_fallback(kind: str, *, reason: str, detail: str | None) -> None:
    """폴백이 일어난 자리에서 부른다 - 절대 raise하지 않고 호출자를 기다리게 하지 않는다.

    임베딩 폴백 경로 안에서 예외가 새면 폴백까지 죽어 색인이 멈춘다. 그래서 알림은
    백그라운드 태스크로 떼어 내고, 어떤 실패도 로그로만 남긴다.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.warning("degradation.no_loop", kind=kind, reason=reason, detail=detail)
        return
    task = loop.create_task(_notify_all(kind, reason=reason, detail=detail))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _notify_all(kind: str, *, reason: str, detail: str | None) -> None:
    projects = running_projects()
    if not projects:
        # 도는 런이 없다 - 검토 화면의 절 재작성 같은 요청 단위 호출. 로그로만 남긴다.
        logger.warning("degradation.no_running_project", kind=kind, reason=reason, detail=detail)
        return
    for pid in projects:
        if not _should_notify(pid, kind):
            continue
        try:
            await _notify_one(pid, kind, reason=reason, detail=detail)
        except Exception:  # noqa: BLE001 - 알림 실패가 파이프라인을 건드리면 안 된다
            logger.warning(
                "degradation.notify_failed", project_id=str(pid), kind=kind, exc_info=True
            )


def _should_notify(pid: uuid.UUID, kind: str) -> bool:
    key = (pid, kind)
    t = time.monotonic()
    last = _notified.get(key)
    if last is not None and t - last < RENOTIFY_AFTER_S:
        return False
    _notified[key] = t
    return True


def reset_notified() -> None:
    """테스트용 - 알림 기억을 비운다."""
    _notified.clear()


async def _notify_one(pid: uuid.UUID, kind: str, *, reason: str, detail: str | None) -> None:
    label = LABELS.get(kind, f"GPU 추론 서버 연결 실패 - {kind} CPU 폴백")
    last = events.last_step(pid)
    phase = (last or {}).get("phase") or "indexing"
    # 진행 화면: 단계 한 줄을 '실패'로 띄운다. 런 자체는 계속 간다(폴백이 살렸다).
    events.emit_step(pid, phase, f"⚠ {label}", "failed")
    entry = {
        "kind": kind,
        "reason": reason,
        "detail": (detail or "")[:200],
        "label": label,
        "at": now().isoformat(),
    }
    await _persist(pid, entry)
    await _bot(pid, label)
    logger.warning("degradation.notified", project_id=str(pid), kind=kind, reason=reason)


async def _persist(pid: uuid.UUID, entry: dict[str, str]) -> None:
    """config._degradations에 덧붙인다 - 완료 뒤에도 "이 보고서는 GPU 없이 돌았다"가 남게."""
    from sqlalchemy import text

    from src.db.session import async_session_maker

    async with async_session_maker() as session:
        await session.execute(
            text(
                "UPDATE projects SET config = jsonb_set(coalesce(config, '{}'::jsonb), "
                "'{_degradations}', coalesce(config->'_degradations', '[]'::jsonb) || "
                "CAST(:entry AS jsonb), true) WHERE id = :pid"
            ),
            {"entry": json.dumps(entry, ensure_ascii=False), "pid": pid},
        )
        await session.commit()


async def _bot(pid: uuid.UUID, label: str) -> None:
    """네이버웍스 봇 - 러너의 완료 알림과 같은 옵트인(config.notification_channels)."""
    from src.db.models.project import Project
    from src.db.models.user import User
    from src.db.session import async_session_maker
    from src.infrastructure.naver_works.bot import send_bot_text

    async with async_session_maker() as session:
        project = await session.get(Project, pid)
        if project is None:
            return
        channels = (project.config or {}).get("notification_channels") or []
        if "naver_works" not in channels:
            return
        owner = await session.get(User, project.owner_id)
        if owner is None or not owner.is_active:
            return
        email, title = owner.email, project.title
    await send_bot_text(
        email,
        f"[{title}] {label}. 보고서는 계속 진행되지만 속도와 검색 품질이 떨어질 수 있습니다. "
        "GPU 서버 상태를 확인해 주세요.",
        "프로젝트 확인하기",
        f"{settings.react_frontend_url}/projects/{pid}",
    )

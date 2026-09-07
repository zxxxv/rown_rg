"""진행 이벤트 인프로세스 pub/sub 브로커 — 러너/스테이지/토큰트래커 → WebSocket.

러너는 요청-응답 밖 asyncio 백그라운드 태스크로 돌고, WS 엔드포인트도 같은 프로세스·
이벤트 루프에 산다. 그래서 프로세스 전역 싱글턴 브로커로 project_id별 fan-out이 성립한다.

⚠️ 단일 워커 전제. uvicorn을 --workers>1로 띄우면 러너 태스크와 WS 구독이 다른 프로세스에
갈릴 수 있어 이 인메모리 브로커로는 이어지지 않는다(그 경우 Redis pub/sub 등 외부 브로커 필요).

메시지 JSON은 프론트 계약(web/src/api/ws-messages.ts)의 discriminated union과 1:1:
phase / step / stream / fake_stream / cost / checkpoint / error 7종. 'done'은 별도 타입이 아니라
{type:phase, phase:export, status:completed}로 표현하고, cost는 누적값(delta 아님)을 보낸다.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from datetime import datetime, timedelta

import structlog

from src.core.clock import now as clock_now

logger = structlog.get_logger(__name__)

_QUEUE_MAX = 512

# 프론트 enum과 일치해야 하는 값들(오타 방지용 상수)
PHASES = ("research", "indexing", "writing", "qa", "export")
STEP_STATUSES = ("started", "completed", "failed")
PHASE_STATUSES = ("started", "completed")

# 백엔드 게이트(ReviewGate) → 프론트 checkpoint.level(1|2). 그 외는 2로.
# level은 **순서가 아니라 거친 분류**다(프론트 zod가 1|2 리터럴 union이라 3은 파싱 실패).
# 1 = 작성 전 준비 단계 결정(설계·자료), 2 = 본문이 생긴 뒤의 결정. 그래서 design_brief를
# 앞에 넣어도 source_pool을 2로 밀 필요가 없다.
_GATE_LEVEL = {"design_brief": 1, "source_pool": 1, "qa_select": 2}


def gate_level(gate: str) -> int:
    return _GATE_LEVEL.get(gate, 2)


class ProgressBroker:
    """project_id별 구독 큐 fan-out. 발행은 비차단(느린 구독자는 이벤트를 잃을 뿐)."""

    def __init__(self) -> None:
        self._subs: dict[uuid.UUID, set[asyncio.Queue[dict]]] = {}

    def subscribe(self, project_id: uuid.UUID) -> asyncio.Queue[dict]:
        queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=_QUEUE_MAX)
        self._subs.setdefault(project_id, set()).add(queue)
        return queue

    def unsubscribe(self, project_id: uuid.UUID, queue: asyncio.Queue[dict]) -> None:
        subs = self._subs.get(project_id)
        if subs is None:
            return
        subs.discard(queue)
        if not subs:
            self._subs.pop(project_id, None)

    def has_subscribers(self, project_id: uuid.UUID) -> bool:
        return bool(self._subs.get(project_id))

    def publish(self, project_id: uuid.UUID, message: dict) -> None:
        """구독 큐 전체에 비차단 발행. 큐가 가득 차면 가장 오래된 것을 버리고 최신을 넣는다.

        발행자(러너/스테이지)를 절대 막지 않는다 — 구독 시 스냅샷을 먼저 보내므로
        일부 이벤트를 잃어도 상태 정합성은 폴링 재동기화로 회복된다."""
        for queue in list(self._subs.get(project_id, ())):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                try:
                    queue.get_nowait()
                    queue.put_nowait(message)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    pass


# 프로세스 전역 싱글턴
progress_broker = ProgressBroker()

# 프로젝트별 최근 세부 단계(단일 워커 전제) — WS 미구독 화면(개요 스테퍼의 HTTP 폴링)도
# 색인·RAPTOR 같은 수 분짜리 단계의 내부 진행을 보게 하는 용도. 진행 API가 읽어 노출한다.
_last_steps: dict[uuid.UUID, dict] = {}

# 진행 중(started 후 completed/failed 안 된) 세부 단계 전부 — 병렬 작성은 절 4개가
# 동시에 도는데 마지막 하나만 보이면 "멈춘 것 아니냐"로 읽힌다(2026-08-15 사용자 지적).
# dict를 순서 보존 집합으로 쓴다(키=(phase, step)). 누수 방지 캡은 _ACTIVE_STEPS_CAP.
_active_steps: dict[uuid.UUID, dict[tuple[str, str], None]] = {}
_ACTIVE_STEPS_CAP = 12
# 진행 카운터("3/25")와 그 뒤 꼬리 — 같은 계열 틱 판별용(교체 대상).
_COUNTER_RE = re.compile(r"\d+/\d+.*$")


def last_step(project_id: uuid.UUID) -> dict | None:
    """최근 emit_step 메시지({phase, step, status}) — 없으면 None."""
    return _last_steps.get(project_id)


def active_steps(project_id: uuid.UUID) -> list[str]:
    """진행 중 세부 단계 라벨 전부(시작 순서) — 병렬 작성의 절 4개가 다 보이게."""
    return [step for (_phase, step) in _active_steps.get(project_id, {})]


# 프로젝트별 마지막 이벤트 시각(단일 워커 전제) — 죽은/고착된 런 판정용. 진행 API가
# 노출한다. 인메모리라 재시작에 사라지지만, 그때는 runner_alive=False가 먼저 잡는다.
_last_event_at: dict[uuid.UUID, datetime] = {}


def last_event_at(project_id: uuid.UUID) -> datetime | None:
    """이 프로젝트로 마지막 진행 이벤트를 발행한 시각 — 없으면 None."""
    return _last_event_at.get(project_id)


def recent_projects(*, within_seconds: float) -> list[uuid.UUID]:
    """최근 within_seconds 안에 진행 이벤트를 낸 프로젝트 — "지금 도는 런"의 근사(단일 워커).

    GPU 폴백 알림(core/degradation)이 쓴다: 싱글턴 클라이언트는 어느 런의 호출인지 모르고,
    장애는 그 순간 도는 런 전부의 일이라 이 목록 전부에 알린다.
    """
    cutoff = clock_now() - timedelta(seconds=within_seconds)
    return [pid for pid, at in _last_event_at.items() if at >= cutoff]


def _publish(project_id: uuid.UUID, message: dict) -> None:
    _last_event_at[project_id] = clock_now()
    progress_broker.publish(project_id, message)


# ── emit 헬퍼(no-op safe: 구독자가 없으면 그냥 버려진다) ─────────────────────


def emit_phase(project_id: uuid.UUID | None, phase: str, status: str) -> None:
    if project_id is None:
        return
    if status == "completed":
        # 단계 종료 시 세부 단계 잔재 정리 — 다음 단계의 첫 emit_step이 다시 채운다.
        _last_steps.pop(project_id, None)
        # 이 단계 소속 진행 중 표시도 정리(실패로 안 닫힌 잔재가 다음 단계에 남지 않게).
        steps = _active_steps.get(project_id)
        if steps:
            for key in [k for k in steps if k[0] == phase]:
                steps.pop(key, None)
    _publish(project_id, {"type": "phase", "phase": phase, "status": status})


def emit_step(
    project_id: uuid.UUID | None,
    phase: str,
    step: str,
    status: str,
    *,
    eta_seconds: int | None = None,
) -> None:
    if project_id is None:
        return
    msg: dict = {"type": "step", "phase": phase, "step": step, "status": status}
    if eta_seconds is not None:
        msg["eta_seconds"] = eta_seconds
    _last_steps[project_id] = msg
    steps = _active_steps.setdefault(project_id, {})
    if status == "started":
        # 진행 카운터형 라벨("청킹·임베딩 3/25 · …")은 매 틱이 새 started고 닫히지
        # 않는다 — 같은 계열의 이전 틱을 교체해 목록이 틱으로 차지 않게 한다.
        family = _COUNTER_RE.sub("", step)
        if family != step:
            for key in [k for k in steps if k[0] == phase and _COUNTER_RE.sub("", k[1]) == family]:
                steps.pop(key, None)
        if len(steps) < _ACTIVE_STEPS_CAP:
            steps[(phase, step)] = None
    else:  # completed | failed
        steps.pop((phase, step), None)
    _publish(project_id, msg)


def emit_cost(project_id: uuid.UUID | None, tokens_used: int, cost_usd: float) -> None:
    """누적 토큰·비용. 프론트는 이 값으로 교체 표시하므로 반드시 누적값을 보낸다."""
    if project_id is None:
        return
    _publish(
        project_id,
        {"type": "cost", "tokens_used": int(tokens_used), "cost_usd": round(float(cost_usd), 6)},
    )


def emit_checkpoint(project_id: uuid.UUID | None, checkpoint_id: str, level: int) -> None:
    if project_id is None:
        return
    _publish(
        project_id,
        {
            "type": "checkpoint",
            "checkpoint_id": checkpoint_id,
            "level": level,
            "requires_user_decision": True,
        },
    )


def emit_error(project_id: uuid.UUID | None, code: str, message: str) -> None:
    if project_id is None:
        return
    _publish(project_id, {"type": "error", "code": code, "message": message})

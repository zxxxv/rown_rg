"""GPU 폴백 알림 - 조용한 폴백 금지(2026-09-07)."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest

from src.core import degradation
from src.workflows import events


@pytest.fixture(autouse=True)
def _clean_state():
    events._last_event_at.clear()
    events._last_steps.clear()
    events._active_steps.clear()
    degradation.reset_notified()
    yield
    events._last_event_at.clear()
    events._last_steps.clear()
    events._active_steps.clear()
    degradation.reset_notified()


def _running(pid: uuid.UUID, phase: str = "indexing") -> None:
    events.emit_step(pid, phase, "청킹·임베딩 3/25", "started")


class TestRecentProjects:
    def test_only_recent_events_count(self):
        fresh, stale = uuid.uuid4(), uuid.uuid4()
        _running(fresh)
        _running(stale)
        events._last_event_at[stale] -= timedelta(seconds=3600)
        assert events.recent_projects(within_seconds=900) == [fresh]


class TestNotify:
    @pytest.mark.asyncio
    async def test_notifies_every_running_project_once(self, monkeypatch):
        persisted: list[tuple[uuid.UUID, dict]] = []
        botted: list[uuid.UUID] = []

        async def fake_persist(pid, entry):
            persisted.append((pid, entry))

        async def fake_bot(pid, label):
            botted.append(pid)

        monkeypatch.setattr(degradation, "_persist", fake_persist)
        monkeypatch.setattr(degradation, "_bot", fake_bot)
        a, b = uuid.uuid4(), uuid.uuid4()
        _running(a, "indexing")
        _running(b, "writing")

        await degradation._notify_all("embedding", reason="error", detail="ConnectError: x")
        await degradation._notify_all("embedding", reason="cooldown", detail=None)

        assert sorted(p for p, _ in persisted) == sorted([a, b])
        assert sorted(botted) == sorted([a, b])
        entry = dict(persisted[0][1])
        assert entry["kind"] == "embedding" and entry["reason"] == "error"
        assert "GPU" in entry["label"]
        # 진행 화면: 그 런의 단계로 실패 줄이 뜬다
        last = events.last_step(a)
        assert last["status"] == "failed" and last["phase"] == "indexing"
        assert "GPU 추론 서버" in last["step"]
        assert events.last_step(b)["phase"] == "writing"

    @pytest.mark.asyncio
    async def test_different_kind_is_notified_separately(self, monkeypatch):
        calls: list[str] = []

        async def fake_persist(pid, entry):
            calls.append(entry["kind"])

        async def fake_bot(pid, label):
            pass

        monkeypatch.setattr(degradation, "_persist", fake_persist)
        monkeypatch.setattr(degradation, "_bot", fake_bot)
        _running(uuid.uuid4())
        await degradation._notify_all("embedding", reason="error", detail=None)
        await degradation._notify_all("reranker", reason="error", detail=None)
        assert calls == ["embedding", "reranker"]

    @pytest.mark.asyncio
    async def test_no_running_project_is_log_only(self, monkeypatch):
        async def boom(*a, **k):
            raise AssertionError("도는 런이 없으면 아무 데도 쓰지 않는다")

        monkeypatch.setattr(degradation, "_persist", boom)
        monkeypatch.setattr(degradation, "_bot", boom)
        await degradation._notify_all("embedding", reason="error", detail=None)

    @pytest.mark.asyncio
    async def test_notify_failure_never_raises(self, monkeypatch):
        async def boom(*a, **k):
            raise RuntimeError("db down")

        monkeypatch.setattr(degradation, "_persist", boom)
        _running(uuid.uuid4())
        await degradation._notify_all("reranker", reason="error", detail=None)

    @pytest.mark.asyncio
    async def test_notify_fallback_schedules_task(self, monkeypatch):
        seen: list[str] = []

        async def fake_all(kind, *, reason, detail):
            seen.append(kind)

        monkeypatch.setattr(degradation, "_notify_all", fake_all)
        degradation.notify_fallback("embedding", reason="error", detail=None)
        import asyncio

        await asyncio.sleep(0)
        assert seen == ["embedding"]

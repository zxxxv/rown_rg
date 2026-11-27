"""색인 속도 변경(2026-09-28) — 웹 자료 병렬 색인의 순서·동시성 계약, 대목 벡터 백그라운드."""

from __future__ import annotations

import asyncio
from uuid import UUID, uuid4

import pytest

from src.core.config import settings
from src.services.indexing.web import StagedWebSource
from src.workflows import stages


class _Result:
    def __init__(self, n: int, timing: dict | None = None) -> None:
        self.chunks_created = n
        self.timing = timing or {"chunk_ms": 1.0, "total_ms": 2.0}


class _SlowIndexer:
    """자료마다 잠깐 기다리는 색인기 — 동시에 몇 개가 돌았는지(peak) 센다."""

    def __init__(self, staged: list[StagedWebSource], delay: float = 0.02) -> None:
        self.staged = staged
        self.delay = delay
        self.in_flight = 0
        self.peak = 0
        self.order: list[UUID] = []

    async def load_included(self, project_id: object) -> list[StagedWebSource]:
        return self.staged

    async def index_existing(
        self, *, project_id: object, source_id: UUID, content_md: str, track: str = "content"
    ) -> _Result:
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        await asyncio.sleep(self.delay)
        self.in_flight -= 1
        self.order.append(source_id)
        return _Result(2 if content_md else 0)


_BODY = (
    "저탄소 철강 기술은 수소환원제철과 전기로 고급화를 축으로 전환되고 있다. "
    "2030년 감축 목표와 EU CBAM 시행이 수요 측 압력을 만든다. "
) * 40


def _staged(n: int) -> list[StagedWebSource]:
    return [
        StagedWebSource(source_id=uuid4(), title=f"s{i}", content_md=f"{i}. {_BODY}")
        for i in range(n)
    ]


async def test_web_sources_index_concurrently_but_results_keep_todo_order(monkeypatch):
    staged = _staged(8)
    indexer = _SlowIndexer(staged)

    async def _chunked(_pid: UUID) -> set[UUID]:
        return set()

    monkeypatch.setattr(stages, "_chunked_source_ids", _chunked)
    monkeypatch.setattr(settings, "index_web_concurrency", 4)
    _s, _u, _a, indexed, timings = await stages._index_missing_web_sources(uuid4(), indexer)

    assert indexer.peak == 4, f"세마포어 상한만큼 겹쳐야 한다(peak={indexer.peak})"
    assert indexed == [s.source_id for s in staged], "결과는 todo 순서(문서 순서)를 지킨다"
    assert len(timings) == 8


async def test_web_concurrency_one_is_strictly_sequential(monkeypatch):
    staged = _staged(5)
    indexer = _SlowIndexer(staged)

    async def _chunked(_pid: UUID) -> set[UUID]:
        return set()

    monkeypatch.setattr(stages, "_chunked_source_ids", _chunked)
    monkeypatch.setattr(settings, "index_web_concurrency", 1)
    await stages._index_missing_web_sources(uuid4(), indexer)
    assert indexer.peak == 1


async def test_span_backfill_runs_in_background_for_the_project(monkeypatch):
    from src.services.qa import span_vectors

    seen: list[UUID | None] = []
    done = asyncio.Event()

    async def _fake_backfill(limit=None, *, batch=40, project_id=None):
        seen.append(project_id)
        done.set()
        return 0

    monkeypatch.setattr(span_vectors, "backfill", _fake_backfill)
    pid = uuid4()
    span_vectors.backfill_in_background(pid)
    await asyncio.wait_for(done.wait(), timeout=2)
    assert seen == [pid]


async def test_span_backfill_background_swallows_failure(monkeypatch):
    from src.services.qa import span_vectors

    async def _boom(limit=None, *, batch=40, project_id=None):
        raise RuntimeError("gpu down")

    monkeypatch.setattr(span_vectors, "backfill", _boom)
    span_vectors.backfill_in_background(uuid4())
    await asyncio.sleep(0.05)  # 태스크가 돌고 예외가 로그로 삼켜질 시간
    assert not any(t for t in span_vectors._background if not t.done())


@pytest.mark.parametrize("inline", [False, True])
def test_inline_span_setting_is_read_by_config(inline, monkeypatch):
    monkeypatch.setattr(settings, "index_span_vectors_inline", inline)
    assert settings.index_span_vectors_inline is inline

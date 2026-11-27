"""색인 안 된 자료 다시 색인 — 청크 없는 채택 자료만 색인하고, 있는 건 건너뛴다.

2026-09-16 운영 전수 조사: 8/10~8/12 프로젝트 셋에서 회수된 웹 자료 33건·업로드 2건이
0청크로 남아 작성기가 본 적이 없었다. 다시 열기(게이트·리허설·재조립) 없이 색인만
채우는 문 — 중복 색인은 검색 결과를 오염시키므로 이미 청크 있는 자료는 반드시 건너뛴다.
"""

from __future__ import annotations

from uuid import UUID, uuid4

from src.services.indexing.web import StagedWebSource
from src.workflows import stages


class _Result:
    def __init__(self, n: int) -> None:
        self.chunks_created = n


class _Indexer:
    def __init__(self, staged: list[StagedWebSource]) -> None:
        self.staged = staged
        self.calls: list[UUID] = []

    async def load_included(self, project_id: object) -> list[StagedWebSource]:
        return self.staged

    async def index_existing(
        self, *, project_id: object, source_id: UUID, content_md: str, track: str = "content"
    ) -> _Result:
        self.calls.append(source_id)
        return _Result(3)


def _wire(monkeypatch, indexer: _Indexer, chunked_before: set[UUID], chunked_after: set[UUID]):
    """_chunked_source_ids는 세 번 불린다(전·증분 판정·후) — 앞 두 번은 전, 마지막은 후."""
    calls = {"n": 0}

    async def _chunked(_pid: UUID) -> set[UUID]:
        calls["n"] += 1
        return set(chunked_before) if calls["n"] <= 2 else set(chunked_after)

    async def _files(_pid: UUID) -> None:
        return None

    bumped: list[UUID] = []

    async def _bump(pid: UUID) -> None:
        bumped.append(pid)

    monkeypatch.setattr(stages, "_chunked_source_ids", _chunked)
    monkeypatch.setattr(stages, "_index_pending_file_sources", _files)
    monkeypatch.setattr(stages, "_web_indexer_factory", lambda: indexer)
    monkeypatch.setattr("src.services.retrieval.rehearsal.bump_index_version", _bump)
    return bumped


async def test_indexes_only_chunkless_sources(monkeypatch) -> None:
    pid, a, b, c = uuid4(), uuid4(), uuid4(), uuid4()
    body = "혈액 기반 바이오마커 검사의 급여 현황을 정리한 본문이다. " * 200
    staged = [
        StagedWebSource(source_id=a, content_md=body),  # 이미 청크 있음 — 건너뛴다
        StagedWebSource(source_id=b, content_md=body),  # 회수됐는데 0청크 — 색인 대상
        StagedWebSource(source_id=c, content_md="껍데기"),  # 본문 없음 — 대상 아님
    ]
    indexer = _Indexer(staged)
    bumped = _wire(monkeypatch, indexer, {a}, {a, b})

    result = await stages.index_missing_sources(pid)

    assert indexer.calls == [b]
    assert result == {"indexed": 1, "remaining": 0}
    assert bumped == [pid]  # 청크 구성이 변했으니 리허설 캐시 무효


async def test_nothing_missing_touches_nothing(monkeypatch) -> None:
    pid, a = uuid4(), uuid4()
    body = "이미 색인된 자료의 본문이다. " * 300
    indexer = _Indexer([StagedWebSource(source_id=a, content_md=body)])
    bumped = _wire(monkeypatch, indexer, {a}, {a})

    result = await stages.index_missing_sources(pid)

    assert indexer.calls == [] and result == {"indexed": 0, "remaining": 0}
    assert bumped == []


async def test_remaining_counts_sources_still_chunkless(monkeypatch) -> None:
    """색인이 청크를 못 만든 자료(파싱 결과 0)는 remaining으로 드러난다 — 조용히 삼키지 않는다."""
    pid, a = uuid4(), uuid4()
    body = "본문은 있는데 청킹이 빈 결과를 낸 자료다. " * 200

    class _Empty(_Indexer):
        async def index_existing(self, **kw) -> _Result:  # type: ignore[override]
            self.calls.append(kw["source_id"])
            return _Result(0)

    indexer = _Empty([StagedWebSource(source_id=a, content_md=body)])
    bumped = _wire(monkeypatch, indexer, set(), set())

    result = await stages.index_missing_sources(pid)

    assert indexer.calls == [a]
    assert result == {"indexed": 0, "remaining": 1}
    assert bumped == []

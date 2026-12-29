"""GPU 파싱 엔드포인트 HTTP 계약 — 인증·게이트·크기 상한·레인 포화·데드라인.

모델 없이 서비스 대역으로 검증한다. 핵심 계약: (1) 문서 본문이 오가므로 인증은
fail-closed, (2) Content-Length를 믿지 않고 실제 바이트로 413, (3) placeholder는
받은 그대로 변환기에 전달(페이지 마커 계약은 앱 소유), (4) 임시 파일은 항상 정리.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import sys
import threading
import weakref
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from gpu_service.app import main as gpu_main
from gpu_service.app import parse_service as parse_module
from gpu_service.app.gpu_queue import GpuBusy, GpuQueue
from gpu_service.app.parse_service import ClientGone, ParseService, ParseTimeout

AUTH = {"Authorization": "Bearer testtoken"}


class _FakeParseService:
    def __init__(self) -> None:
        self.ready = True
        self.device = "cuda"
        self.docling_version = "2.105.0"
        self.calls: list[dict] = []
        self.raise_exc: Exception | None = None
        self.seen_tmp_path: Path | None = None
        self.tmp_existed_during_parse: bool | None = None

    def load(self) -> None:  # lifespan이 부른다 - 대역은 로드할 것이 없다
        return None

    async def parse(self, tmp_path: Path, placeholder: str, is_disconnected):
        self.seen_tmp_path = tmp_path
        self.tmp_existed_during_parse = tmp_path.exists()
        self.calls.append({"placeholder": placeholder, "bytes": tmp_path.stat().st_size})
        if self.raise_exc is not None:
            raise self.raise_exc
        return {
            "markdown": "# Parsed",
            "page_count": 2,
            "image_count": 0,
            "elapsed_ms": 5.0,
            "device": self.device,
            "docling_version": self.docling_version,
        }


@pytest.fixture
def fake_service(monkeypatch) -> _FakeParseService:
    monkeypatch.setattr(gpu_main, "config", dataclasses.replace(gpu_main.config, token="testtoken"))
    monkeypatch.setattr(gpu_main.service, "load", lambda: None)
    fake = _FakeParseService()
    monkeypatch.setattr(gpu_main, "parse_service", fake)
    return fake


@pytest.fixture
def client(fake_service):
    with TestClient(gpu_main.app) as c:
        yield c


def _upload(client: TestClient, content: bytes = b"%PDF-1.4 x", **kwargs):
    return client.post(
        "/v1/parse",
        files={"file": ("doc.pdf", content, "application/pdf")},
        data={"page_break_placeholder": "<!-- rown:page-break -->"},
        headers=AUTH,
        **kwargs,
    )


class TestParseEndpoint:
    def test_success_passes_placeholder_verbatim(self, client, fake_service):
        response = _upload(client)
        assert response.status_code == 200
        body = response.json()
        assert body["markdown"] == "# Parsed"
        assert body["page_count"] == 2
        # 마커 계약은 앱 소유 - 서버가 바꾸거나 기본값으로 갈아치우면 안 된다
        assert fake_service.calls[0]["placeholder"] == "<!-- rown:page-break -->"
        assert fake_service.calls[0]["bytes"] == len(b"%PDF-1.4 x")

    def test_tmp_file_cleaned_up(self, client, fake_service):
        _upload(client)
        assert fake_service.tmp_existed_during_parse is True
        assert fake_service.seen_tmp_path is not None
        assert not fake_service.seen_tmp_path.exists()

    def test_tmp_file_cleaned_up_on_error(self, client, fake_service):
        fake_service.raise_exc = ParseTimeout("too slow")
        _upload(client)
        assert not fake_service.seen_tmp_path.exists()

    def test_missing_token_is_401(self, client):
        response = client.post("/v1/parse", files={"file": ("doc.pdf", b"%PDF", "application/pdf")})
        assert response.status_code == 401

    def test_disabled_is_501(self, client, monkeypatch):
        monkeypatch.setattr(gpu_main, "parse_service", None)
        assert _upload(client).status_code == 501

    def test_not_ready_is_503(self, client, fake_service):
        fake_service.ready = False
        assert _upload(client).status_code == 503

    def test_oversize_is_413_by_actual_bytes(self, client, monkeypatch):
        # Content-Length가 뭐라고 주장하든 실제 바이트 수로 자른다
        monkeypatch.setattr(
            gpu_main,
            "config",
            dataclasses.replace(gpu_main.config, token="testtoken", parse_max_bytes=8),
        )
        response = _upload(client, content=b"123456789")
        assert response.status_code == 413

    def test_empty_file_is_400(self, client):
        assert _upload(client, content=b"").status_code == 400

    def test_lane_saturated_is_429(self, client, fake_service):
        fake_service.raise_exc = GpuBusy(3, 240.0, 300.0)
        response = _upload(client)
        assert response.status_code == 429
        assert response.headers.get("Retry-After") == "5"

    def test_deadline_is_504(self, client, fake_service):
        fake_service.raise_exc = ParseTimeout("변환이 570초를 넘었습니다")
        assert _upload(client).status_code == 504


class TestHealthParseSection:
    def test_health_reports_parse_lane(self, client):
        body = client.get("/health").json()
        assert body["parse"]["ready"] is True
        assert body["parse"]["device"] == "cuda"
        assert body["parse"]["docling_version"] == "2.105.0"
        # 전용 레인 스냅샷 - 리랭킹·임베딩 queue와 분리돼 있어야 한다
        assert "estimated_wait_s" in body["parse"]["lane"]

    def test_health_parse_none_when_disabled(self, client, monkeypatch):
        monkeypatch.setattr(gpu_main, "parse_service", None)
        assert client.get("/health").json()["parse"] is None


class _Held:
    """변환 중에만 살아 있어야 하는 것(텐서를 쥔 결과 객체)의 대역."""


class _FakeConverter:
    """convert 한 번에 events에 "convert"를 남긴다. 이름이 bad인 파일은 실패한다."""

    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.held: weakref.ref[_Held] | None = None
        self.gate: threading.Event | None = None

    def convert(self, path: Path):
        self.events.append("convert")
        held = _Held()
        held.cycle = held  # docling 단계 스레드가 남기는 순환 - gc 없이는 안 풀린다
        self.held = weakref.ref(held)
        if self.gate is not None:
            self.gate.wait(10)
        if path.stem == "bad":
            try:
                raise ValueError("stage")
            except ValueError as exc:
                raise RuntimeError("convert failed") from exc
        document = SimpleNamespace(
            export_to_markdown=lambda page_break_placeholder: "# ok",
            pages={1: object()},
            pictures=[],
            held=held,
        )
        return SimpleNamespace(document=document)


async def _connected() -> bool:
    return False


async def _gone() -> bool:
    return True


class TestReleaseGpuMemory:
    @pytest.fixture
    def events(self) -> list[str]:
        return []

    @pytest.fixture
    def converter(self, events) -> _FakeConverter:
        return _FakeConverter(events)

    @pytest.fixture
    def make_service(self, monkeypatch, events, converter):
        monkeypatch.setattr(parse_module, "_POLL_INTERVAL_S", 0.01)

        def empty_cache() -> None:
            # 결과를 아직 쥔 채 부르면 실제로는 돌려줄 것이 없다
            alive = converter.held is not None and converter.held() is not None
            events.append("release(held)" if alive else "release")

        fake_torch = SimpleNamespace(cuda=SimpleNamespace(empty_cache=empty_cache))
        monkeypatch.setitem(sys.modules, "torch", fake_torch)

        def make(**overrides) -> ParseService:
            config = dataclasses.replace(gpu_main.config, **overrides)
            service = ParseService(config, lane=GpuQueue(1, 0))
            service._converter = converter
            return service

        return make

    async def test_success_releases_before_next_parse(self, make_service, events):
        service = make_service()
        results = await asyncio.gather(
            service.parse(Path("a.pdf"), "", _connected),
            service.parse(Path("b.pdf"), "", _connected),
        )
        assert [r["markdown"] for r in results] == ["# ok", "# ok"]
        assert events == ["convert", "release", "convert", "release"]

    async def test_failure_releases_before_next_parse(self, make_service, events):
        service = make_service()
        failed, ok = await asyncio.gather(
            service.parse(Path("bad.pdf"), "", _connected),
            service.parse(Path("b.pdf"), "", _connected),
            return_exceptions=True,
        )
        assert isinstance(failed, RuntimeError)
        assert str(failed) == "convert failed"
        assert ok["markdown"] == "# ok"
        assert events == ["convert", "release", "convert", "release"]

    @pytest.mark.parametrize(
        ("timeout_s", "is_disconnected", "expected"),
        [(0.05, _connected, ParseTimeout), (30.0, _gone, ClientGone)],
    )
    async def test_abandoned_parse_releases_now_and_when_it_ends(
        self, make_service, events, converter, timeout_s, is_disconnected, expected
    ):
        converter.gate = threading.Event()
        service = make_service(parse_timeout_s=timeout_s)
        try:
            with pytest.raises(expected):
                await service.parse(Path("a.pdf"), "", is_disconnected)
            # 워커가 아직 돌고 있어 결과는 쥐고 있다 - 레인을 넘기기 전에 한 번
            assert events == ["convert", "release(held)"]
        finally:
            converter.gate.set()
        async with asyncio.timeout(5):
            while len(events) < 3:
                await asyncio.sleep(0.01)
        assert events == ["convert", "release(held)", "release"]

    async def test_stuck_release_does_not_hold_the_lane(self, make_service, monkeypatch, converter):
        converter.gate = threading.Event()
        stuck = threading.Event()
        monkeypatch.setattr(parse_module, "_RELEASE_WAIT_S", 0.05)
        monkeypatch.setattr(sys.modules["torch"].cuda, "empty_cache", lambda: stuck.wait(10))
        service = make_service(parse_timeout_s=0.05)
        try:
            async with asyncio.timeout(5):
                with pytest.raises(ParseTimeout):
                    await service.parse(Path("a.pdf"), "", _connected)
            assert service._lane.in_flight == 0
        finally:
            stuck.set()
            converter.gate.set()

    @pytest.mark.parametrize("name", ["a.pdf", "bad.pdf"])
    async def test_release_error_is_only_logged(self, make_service, monkeypatch, caplog, name):
        calls: list[int] = []

        def broken() -> None:
            calls.append(1)
            raise RuntimeError("CUDA error")

        service = make_service()
        monkeypatch.setattr(sys.modules["torch"].cuda, "empty_cache", broken)
        with caplog.at_level(logging.WARNING, logger="gpu_service"):
            if name == "bad.pdf":
                with pytest.raises(RuntimeError, match="convert failed"):
                    await service.parse(Path(name), "", _connected)
            else:
                result = await service.parse(Path(name), "", _connected)
                assert result["markdown"] == "# ok"
        assert calls == [1]
        assert "gpu memory release failed" in caplog.text

    async def test_without_gpu_parse_still_succeeds(self, make_service, monkeypatch, events):
        # GPU가 없으면 PyTorch의 empty_cache는 초기화 여부만 보고 그냥 돌아온다
        calls: list[int] = []
        service = make_service(parse_device="cpu")
        monkeypatch.setattr(sys.modules["torch"].cuda, "empty_cache", lambda: calls.append(1))
        result = await service.parse(Path("a.pdf"), "", _connected)
        assert result["markdown"] == "# ok"
        assert result["device"] == "cpu"
        assert (events, calls) == (["convert"], [1])

    async def test_without_torch_parse_still_succeeds(self, make_service, monkeypatch):
        service = make_service()
        monkeypatch.setitem(sys.modules, "torch", None)  # import torch가 ImportError가 된다
        result = await service.parse(Path("a.pdf"), "", _connected)
        assert result["markdown"] == "# ok"

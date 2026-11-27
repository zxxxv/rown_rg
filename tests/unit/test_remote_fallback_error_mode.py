"""fallback=error — GPU 원격이 죽었을 때 CPU로 조용히 내려가지 않고 실패로 드러낸다.

2026-09-25 사용자 결정("GPU가 안 되면 말을 하고 절대 CPU로 돌리지 마"). 임베딩은 이미
error 모드가 있었고, 리랭커·파서에 같은 모드를 추가했다. 세 곳 모두 로컬 모델을 **한 번도
올리지 않아야** 한다 — 올리는 순간 CPU가 조용히 돈 것이다.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from src.clients.remote_reranker_client import FALLBACK_ERROR, RemoteRerankerClient


def _boom_local():
    raise AssertionError("fallback=error가 로컬 CPU 모델을 올리면 안 된다")


def test_reranker_error_mode_raises_instead_of_local_cpu():
    client = RemoteRerankerClient(
        base_url="http://gpu.local:8009",
        token="",
        timeout_s=1.0,
        connect_timeout_s=1.0,
        cooldown_s=60.0,
        fallback=FALLBACK_ERROR,
        client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(503))),
        local_factory=_boom_local,
    )
    with pytest.raises(RuntimeError, match="fallback=error"):
        asyncio.run(client.score_pairs("q", ["a", "b"]))


def test_reranker_error_mode_raises_during_cooldown_too():
    client = RemoteRerankerClient(
        base_url="http://gpu.local:8009",
        token="",
        timeout_s=1.0,
        connect_timeout_s=1.0,
        cooldown_s=60.0,
        fallback=FALLBACK_ERROR,
        client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(503))),
        local_factory=_boom_local,
    )
    with pytest.raises(RuntimeError):
        asyncio.run(client.score_pairs("q", ["a"]))
    # 첫 실패로 쿨다운에 들어간 뒤에도 CPU로 가지 않는다.
    with pytest.raises(RuntimeError, match="cooldown"):
        asyncio.run(client.score_pairs("q", ["a"]))


@pytest.mark.asyncio
async def test_pdf_parser_error_mode_stops_before_local_docling_and_pymupdf(
    monkeypatch, tmp_path: Path
):
    from src.clients.parser import pdf as pdf_mod
    from src.core.config import settings

    monkeypatch.setattr(settings, "parser_remote_url", "http://gpu.local:8009")
    monkeypatch.setattr(settings, "parser_remote_fallback", "error")

    class _DeadRemote:
        def available(self, size_bytes: int) -> bool:
            return True

        async def convert(self, path: Path):
            raise httpx.ConnectError("gpu box down")

    monkeypatch.setattr(
        "src.clients.parser.remote.get_remote_docling", lambda: _DeadRemote(), raising=False
    )
    monkeypatch.setattr(
        pdf_mod,
        "_pymupdf_convert",
        lambda p: (_ for _ in ()).throw(AssertionError("pymupdf(CPU)로 내려가면 안 된다")),
    )
    parser = pdf_mod.PdfParser()
    monkeypatch.setattr(
        parser,
        "_docling_with_daemon_timeout",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("로컬 docling(CPU) 금지")),
    )
    warnings: list[str] = []
    with pytest.raises(RuntimeError, match="fallback=error"):
        await parser._convert(path=tmp_path / "x.pdf", size_bytes=1024, warnings=warnings)
    assert any(w.startswith("remote_parse_failed") for w in warnings), warnings

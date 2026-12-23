"""PDF 내려받기 방어 - 공인 주소만 허용, 받는 도중 크기 상한(2026-12-02 보안 점검)."""

from __future__ import annotations

import ipaddress
from collections.abc import AsyncIterator

import httpx
import pytest

from src.services.research import pdf_fetch
from src.services.research.pdf_fetch import PdfSourceFetcher, _is_public_ip, _TooLargeError


@pytest.mark.parametrize(
    "addr",
    [
        "10.0.0.5",
        "172.17.0.1",
        "192.168.1.1",
        "127.0.0.1",
        "169.254.169.254",  # 클라우드 메타데이터
        "100.64.0.1",  # 통신사 공유 대역(Tailscale) - 옛 금지 목록이 놓친 대역
        "100.100.100.100",
        "0.0.0.0",
        "224.0.0.1",
        "::1",
        "fe80::1",
        "fd00::1",
        "::ffff:10.0.0.1",  # IPv4를 감싼 IPv6
        "::ffff:100.64.0.1",
    ],
)
def test_internal_addresses_are_rejected(addr: str) -> None:
    assert _is_public_ip(ipaddress.ip_address(addr)) is False


@pytest.mark.parametrize("addr", ["8.8.8.8", "1.1.1.1", "2606:4700:4700::1111", "::ffff:8.8.8.8"])
def test_public_addresses_pass(addr: str) -> None:
    assert _is_public_ip(ipaddress.ip_address(addr)) is True


async def _allow_all(url: str) -> None:
    return None


@pytest.mark.asyncio
async def test_download_stops_when_body_exceeds_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdf_fetch, "_assert_public_url", _allow_all)

    async def big_body() -> AsyncIterator[bytes]:
        for _ in range(100):
            yield b"x" * 1024

    def handler(request: httpx.Request) -> httpx.Response:
        # content-length가 없는 응답 - 받는 도중에 끊겨야 한다
        return httpx.Response(200, headers={"content-type": "application/pdf"}, content=big_body())

    fetcher = PdfSourceFetcher(max_bytes=10 * 1024)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(_TooLargeError):
            await fetcher._get_validated(client, "https://example.org/big.pdf")


@pytest.mark.asyncio
async def test_declared_length_over_cap_is_refused_early(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdf_fetch, "_assert_public_url", _allow_all)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-length": "999999999"}, content=b"%PDF")

    fetcher = PdfSourceFetcher(max_bytes=1024)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(_TooLargeError):
            await fetcher._get_validated(client, "https://example.org/a.pdf")


@pytest.mark.asyncio
async def test_redirect_hops_are_each_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    async def record(url: str) -> None:
        seen.append(url)

    monkeypatch.setattr(pdf_fetch, "_assert_public_url", record)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "https://cdn.example.org/final.pdf"})
        return httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF-1.7")

    fetcher = PdfSourceFetcher()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        final_url, ctype, body = await fetcher._get_validated(client, "https://example.org/start")
    assert seen == ["https://example.org/start", "https://cdn.example.org/final.pdf"]
    assert final_url == "https://cdn.example.org/final.pdf"
    assert ctype == "application/pdf"
    assert body == b"%PDF-1.7"

"""프로젝트 삭제 시 업로드 원본과 해석 캐시 정리(2026-12-02 보안 점검)."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from src.api.routers.projects import _purge_project_uploads
from src.clients.parser import ParseCache, ParseResult


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # ParseCache 기본 위치(./cache/parsed)가 임시 폴더 아래로 가도록 작업 폴더를 옮긴다.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("src.core.config.settings.library_dir", str(tmp_path / "library"))
    return tmp_path / "library"


def _result(doc: Path) -> ParseResult:
    return ParseResult(source_path=doc, markdown="해석된 전문")


def test_purge_removes_uploads_and_their_parse_cache(library: Path) -> None:
    pid = uuid4()
    upload_dir = library / "project_sources" / str(pid)
    upload_dir.mkdir(parents=True)
    doc = upload_dir / "abc_기밀.pdf"
    doc.write_bytes(b"%PDF-1.7 secret")
    cache = ParseCache()
    cache.store(doc, _result(doc))
    assert cache.load(doc) is not None
    cache_files_before = list(cache.root.glob("*.json"))
    assert len(cache_files_before) == 1

    _purge_project_uploads(pid)

    assert not upload_dir.exists()
    assert list(cache.root.glob("*.json")) == []


def test_purge_leaves_other_projects_alone(library: Path) -> None:
    mine, other = uuid4(), uuid4()
    for pid in (mine, other):
        d = library / "project_sources" / str(pid)
        d.mkdir(parents=True)
        (d / "x.pdf").write_bytes(b"%PDF")

    _purge_project_uploads(mine)

    assert not (library / "project_sources" / str(mine)).exists()
    assert (library / "project_sources" / str(other) / "x.pdf").exists()


def test_purge_without_upload_dir_is_noop(library: Path) -> None:
    _purge_project_uploads(uuid4())  # 업로드가 한 번도 없던 프로젝트 - 조용히 통과


def test_evict_after_file_is_gone_returns_false(tmp_path: Path) -> None:
    cache = ParseCache(tmp_path / "cache")
    doc = tmp_path / "gone.pdf"
    doc.write_bytes(b"%PDF")
    cache.store(doc, _result(doc))
    doc.unlink()
    # 키가 경로+수정시각이라 파일이 사라지면 캐시를 못 찾는다 - 그래서 지우기 전에 부른다
    assert cache.evict(doc) is False

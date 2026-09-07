"""릴리스 노트 파일 검증 - 노트가 깨진 채 배포되지 않게 한다.

여기서 잡는 것: 태그 오타·모르는 영역·버전 중복·파일명 불일치·죽은 링크.
노트를 새로 쓰면 이 파일만 돌려도 된다.
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from src.changelog import AREAS, Release, list_releases
from src.changelog.loader import _RELEASES_DIR, load_release_file

_VALID = {
    "version": "2026.09.05",
    "date": "2026-09-05",
    "title": "제목",
    "entries": [{"type": "fix", "title": "고쳤습니다"}],
}


def _release(**over):
    return {**_VALID, **over}


class TestRealFiles:
    """releases/ 실제 파일 전체 - 배포 전 마지막 잣대."""

    def test_all_files_load(self):
        for path in sorted(_RELEASES_DIR.glob("*.json")):
            load_release_file(path)

    def test_sorted_newest_first(self):
        releases = list_releases()
        assert releases, "릴리스가 하나도 없다"
        versions = [r.version for r in releases]
        assert versions == sorted(versions, reverse=True)

    def test_no_duplicate_versions(self):
        versions = [r.version for r in list_releases()]
        assert len(versions) == len(set(versions))

    def test_entries_are_written_for_users(self):
        # 커밋 메시지를 그대로 옮기면 이런 흔적이 남는다(README 규칙 1).
        for release in list_releases():
            for entry in release.entries:
                assert not entry.title.startswith("-"), entry.title
                assert "  " not in entry.title, entry.title


class TestValidation:
    def test_unknown_type_rejected(self):
        with pytest.raises(ValidationError):
            Release.model_validate(_release(entries=[{"type": "chore", "title": "x"}]))

    def test_unknown_area_rejected(self):
        with pytest.raises(ValidationError):
            Release.model_validate(
                _release(entries=[{"type": "fix", "title": "x", "areas": ["출력"]}])
            )

    def test_known_areas_accepted(self):
        r = Release.model_validate(
            _release(entries=[{"type": "fix", "title": "x", "areas": list(AREAS)}])
        )
        assert r.entries[0].areas == list(AREAS)

    def test_misspelled_field_rejected(self):
        # extra="forbid" - 'area'로 잘못 쓰면 조용히 버려지는 대신 죽는다.
        with pytest.raises(ValidationError):
            Release.model_validate(
                _release(entries=[{"type": "fix", "title": "x", "area": "관리자"}])
            )

    def test_parameterized_link_rejected(self):
        with pytest.raises(ValidationError):
            Release.model_validate(
                _release(entries=[{"type": "fix", "title": "x", "link": "/projects/:id/preview"}])
            )

    def test_external_link_rejected(self):
        with pytest.raises(ValidationError):
            Release.model_validate(
                _release(entries=[{"type": "fix", "title": "x", "link": "https://example.com"}])
            )

    def test_bad_version_shape_rejected(self):
        with pytest.raises(ValidationError):
            Release.model_validate(_release(version="v1.4.0"))

    def test_version_date_mismatch_rejected(self):
        with pytest.raises(ValidationError):
            Release.model_validate(_release(version="2026.09.05", date="2026-09-04"))

    def test_same_day_second_release(self):
        r = Release.model_validate(_release(version="2026.09.05.2"))
        assert r.version == "2026.09.05.2"

    def test_empty_entries_rejected(self):
        with pytest.raises(ValidationError):
            Release.model_validate(_release(entries=[]))


class TestFilename:
    def test_filename_must_match_version(self, tmp_path):
        path = tmp_path / "2026-09-01.json"
        path.write_text(json.dumps(_VALID, ensure_ascii=False), encoding="utf-8")
        with pytest.raises(ValueError, match="파일명"):
            load_release_file(path)

    def test_matching_filename_loads(self, tmp_path):
        path = tmp_path / "2026-09-05.json"
        path.write_text(json.dumps(_VALID, ensure_ascii=False), encoding="utf-8")
        assert load_release_file(path).version == "2026.09.05"

    def test_error_names_the_file(self, tmp_path):
        path = tmp_path / "2026-09-05.json"
        path.write_text(json.dumps(_release(version="nope"), ensure_ascii=False), encoding="utf-8")
        with pytest.raises(ValueError, match="2026-09-05.json"):
            load_release_file(path)

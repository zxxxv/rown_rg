"""릴리스 노트 — 배포마다 사용자에게 알리는 변경 이력. 파일이 단일 진실이다.

배포 1건 = `releases/<버전>.json` 1개. 노트를 DB가 아니라 레포에 두는 이유는
**배포 커밋에 노트가 같이 들어가게** 하려는 것이다 - 따로 쓰는 자리를 만들면
"고쳤는데 아무도 모르는" 변경이 쌓인다. 되돌리기·리뷰도 git이 해 준다.

읽기는 이 모듈 단일 관문(`src.prompts.loader`와 같은 꼴). 작성 규칙은 README.md.
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_RELEASES_DIR = Path(__file__).parent / "releases"

# 변경의 성격 - 화면의 색 배지 하나에 대응한다.
# quality(품질)를 fix와 나눈 이유: 화면은 그대로인데 나오는 보고서가 좋아지는
# 변경이 이 제품 작업의 절반인데, feat/fix 두 갈래만 있으면 그게 전부 "버그였네"로
# 읽히거나 아예 안 보인다.
EntryType = Literal["feat", "improve", "fix", "quality", "change", "remove"]

# 영향 영역 - 사용자가 자기가 쓰는 것만 골라 보는 필터. 화면은 서버가 준 값을
# 그대로 적으므로 늘릴 곳은 여기뿐이다(모르는 값은 아래 검증이 막는다).
AREAS = (
    "보고서 작성",
    "자료·검색",
    "한글 출력",
    "라이브러리",
    "관리자",
    "계정·권한",
)

_VERSION_RE = re.compile(r"^\d{4}\.\d{2}\.\d{2}(?:\.\d+)?$")


class ChangeEntry(BaseModel):
    """변경 1건. 제목만으로도 무엇이 달라졌는지 알 수 있어야 한다."""

    # 오타 난 칸(area/tags/detail…)을 조용히 버리지 않는다 - 유닛 테스트가 잡는다.
    model_config = ConfigDict(extra="forbid")

    type: EntryType
    areas: list[str] = Field(default_factory=list)
    title: str = Field(min_length=1)
    # 마크다운. 왜 바뀌었는지·어디서 보이는지를 쓴다.
    body: str | None = None
    # 앱 안 화면으로 데려가는 링크. 파라미터 없는 라우트만(아래 검증).
    link: str | None = None
    # 접수 시트의 요청 번호(NO). 있으면 '요청 #n' 배지가 시트로 이어진다.
    # 요청자 이름은 담지 않는다 - 누가 말했는지가 아니라 무엇이 반영됐는지가 소식이다.
    refs: list[int] = Field(default_factory=list)

    @field_validator("areas")
    @classmethod
    def _known_areas(cls, v: list[str]) -> list[str]:
        unknown = [a for a in v if a not in AREAS]
        if unknown:
            raise ValueError(f"모르는 영역: {unknown} (가능: {list(AREAS)})")
        return v

    @field_validator("link")
    @classmethod
    def _static_route(cls, v: str | None) -> str | None:
        # `/projects/:id/preview` 같은 건 id를 알 수 없어 죽은 링크가 된다.
        # 프로젝트 안쪽으로 데려가고 싶으면 목록(`/projects`)으로 보낸다.
        if v is None:
            return v
        if not v.startswith("/") or ":" in v or "{" in v:
            raise ValueError(f"앱 안 고정 경로만 쓴다(파라미터 불가): {v}")
        return v


class Release(BaseModel):
    """배포 1건. 이 모델이 곧 API 응답 계약이다(나중에 DB로 옮겨도 이 모양 유지)."""

    model_config = ConfigDict(extra="forbid")

    version: str
    date: date
    # 버전 옆에 한 줄로 붙는 이번 배포의 요지.
    title: str = Field(min_length=1)
    # 켜면 다음 접속 때 '이번에 바뀐 것' 안내를 한 번 띄운다. 자잘한 배포엔 끈다.
    highlight: bool = False
    entries: list[ChangeEntry] = Field(min_length=1)

    @field_validator("version")
    @classmethod
    def _version_shape(cls, v: str) -> str:
        if not _VERSION_RE.match(v):
            raise ValueError(f"버전은 2026.09.05 또는 2026.09.05.2 꼴이어야 한다: {v}")
        return v

    @model_validator(mode="after")
    def _date_matches_version(self) -> Release:
        if self.version[:10].replace(".", "-") != self.date.isoformat():
            raise ValueError(f"버전({self.version})과 날짜({self.date})가 다르다")
        return self


def _sort_key(release: Release) -> tuple[date, int]:
    parts = release.version.split(".")
    return (release.date, int(parts[3]) if len(parts) == 4 else 1)


def _stem_for(version: str) -> str:
    return version.replace(".", "-")


def load_release_file(path: Path) -> Release:
    """파일 1개를 읽고 검증한다. 어긋나면 어느 파일인지 말하고 죽는다."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        release = Release.model_validate(data)
    except Exception as e:
        raise ValueError(f"{path.name}: {e}") from e
    if _stem_for(release.version) != path.stem:
        raise ValueError(f"{path.name}: 파일명이 버전({release.version})과 다르다")
    return release


def list_releases() -> list[Release]:
    """전체 릴리스 - 최신이 앞."""
    releases = [load_release_file(p) for p in sorted(_RELEASES_DIR.glob("*.json"))]
    seen: set[str] = set()
    for r in releases:
        if r.version in seen:
            raise ValueError(f"버전 중복: {r.version}")
        seen.add(r.version)
    return sorted(releases, key=_sort_key, reverse=True)


def latest_version() -> str | None:
    releases = list_releases()
    return releases[0].version if releases else None

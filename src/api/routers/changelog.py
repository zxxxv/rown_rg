"""릴리스 노트 API — 레포 안 파일(src/changelog/releases)을 그대로 내보낸다.

읽기 전용이라 서비스 계층이 없다. 로더의 Release 모델이 곧 응답 계약이므로,
나중에 DB로 옮기더라도 화면은 손대지 않는다.

요청 접수는 우리가 만들지 않는다 - 이미 구글 시트로 받고 있어서, 앱은 그 시트로
가는 길(request_sheet_url)만 함께 내보낸다. 접수처가 둘이면 어느 쪽도 안 본다.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from src.api.dependencies.auth import get_current_active_user
from src.changelog import Release, list_releases
from src.core.config import settings
from src.db.models.user import User

router = APIRouter(prefix="/changelog", tags=["changelog"])


class ChangelogResponse(BaseModel):
    """최신이 앞. request_sheet_url이 비면 화면에서 요청 관련 링크가 사라진다."""

    releases: list[Release]
    request_sheet_url: str | None = None


@router.get("", response_model=ChangelogResponse)
async def list_changelog(
    _user: Annotated[User, Depends(get_current_active_user)],
) -> ChangelogResponse:
    """전체 릴리스 - 역할 제한 없음(로그인한 사람은 다 본다)."""
    return ChangelogResponse(
        releases=list_releases(),
        request_sheet_url=settings.request_sheet_url or None,
    )

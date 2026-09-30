from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base


class PatentSearch(Base):
    """KIPRIS 검색 스냅샷.

    검색 후보는 아직 프로젝트 근거가 아니다. 사용자가 결과를 확인한 뒤 import한 건만
    `project_sources`와 `patent_documents`로 승격한다. results를 그대로 보존하므로
    프론트 새로고침 뒤에도 같은 후보를 재현하고, 선택값이 실제 검색 결과였는지 검증할 수 있다.
    """

    __tablename__ = "patent_searches"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    query_text: Mapped[str] = mapped_column(Text, nullable=False)
    search_expression: Mapped[str] = mapped_column(Text, nullable=False)
    kipris_params: Mapped[dict] = mapped_column(  # type: ignore[assignment]
        JSONB, server_default="{}", nullable=False
    )
    results: Mapped[list] = mapped_column(  # type: ignore[assignment]
        JSONB, server_default="[]", nullable=False
    )
    total_count: Mapped[int] = mapped_column(Integer, server_default="0", nullable=False)
    page_no: Mapped[int] = mapped_column(Integer, server_default="1", nullable=False)
    num_of_rows: Mapped[int] = mapped_column(Integer, server_default="20", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

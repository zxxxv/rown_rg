from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base


class PatentDocument(Base):
    """사용자가 선택해 KIPRIS 상세조회까지 완료한 특허 원문 스냅샷."""

    __tablename__ = "patent_documents"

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
    project_source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("project_sources.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    search_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("patent_searches.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    selected_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    application_number: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    applicant_names: Mapped[list] = mapped_column(  # type: ignore[assignment]
        JSONB, server_default="[]", nullable=False
    )
    inventor_names: Mapped[list] = mapped_column(  # type: ignore[assignment]
        JSONB, server_default="[]", nullable=False
    )
    application_date: Mapped[str] = mapped_column(String(32), server_default="", nullable=False)
    register_status: Mapped[str] = mapped_column(String(50), server_default="", nullable=False)
    register_number: Mapped[str] = mapped_column(String(40), server_default="", nullable=False)
    register_date: Mapped[str] = mapped_column(String(32), server_default="", nullable=False)
    open_number: Mapped[str] = mapped_column(String(40), server_default="", nullable=False)
    open_date: Mapped[str] = mapped_column(String(32), server_default="", nullable=False)
    publication_number: Mapped[str] = mapped_column(String(40), server_default="", nullable=False)
    publication_date: Mapped[str] = mapped_column(String(32), server_default="", nullable=False)
    ipc_codes: Mapped[list] = mapped_column(  # type: ignore[assignment]
        JSONB, server_default="[]", nullable=False
    )
    abstract: Mapped[str] = mapped_column(Text, server_default="", nullable=False)
    claims: Mapped[list] = mapped_column(  # type: ignore[assignment]
        JSONB, server_default="[]", nullable=False
    )
    claim_count: Mapped[str] = mapped_column(String(20), server_default="", nullable=False)
    final_disposal: Mapped[str] = mapped_column(String(100), server_default="", nullable=False)
    examiner_cited: Mapped[list] = mapped_column(  # type: ignore[assignment]
        JSONB, server_default="[]", nullable=False
    )
    rnd_info: Mapped[dict] = mapped_column(  # type: ignore[assignment]
        JSONB, server_default="{}", nullable=False
    )
    content_md: Mapped[str] = mapped_column(Text, nullable=False)
    raw_data: Mapped[dict] = mapped_column(  # type: ignore[assignment]
        JSONB, server_default="{}", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "application_number",
            name="uq_patent_documents_project_application",
        ),
        UniqueConstraint(
            "project_source_id",
            name="uq_patent_documents_project_source",
        ),
    )

"""0054 사용자 선택형 KIPRIS 특허 검색/상세 저장.

검색 결과는 `patent_searches.results`에 후보 스냅샷으로 보관하고, 사용자가 선택해
상세조회한 문헌만 `patent_documents` + 기존 `project_sources(source_type='patent')`로
승격한다. 검색 후보 전체가 보고서 근거로 들어가는 것을 구조적으로 막는 경계다.

Revision ID: 0054
Revises: 0053
Create Date: 2026-09-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0054"
down_revision: str | None = "0053"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "patent_searches",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("project_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("query_text", sa.Text(), nullable=False),
        sa.Column("search_expression", sa.Text(), nullable=False),
        sa.Column(
            "kipris_params",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "results",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("total_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("page_no", sa.Integer(), server_default="1", nullable=False),
        sa.Column("num_of_rows", sa.Integer(), server_default="20", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_patent_searches_project_id"),
        "patent_searches",
        ["project_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_patent_searches_created_by"),
        "patent_searches",
        ["created_by"],
        unique=False,
    )
    op.create_index(
        op.f("ix_patent_searches_created_at"),
        "patent_searches",
        ["created_at"],
        unique=False,
    )

    op.create_table(
        "patent_documents",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("project_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("project_source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("search_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("selected_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("application_number", sa.String(length=40), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column(
            "applicant_names",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "inventor_names",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("application_date", sa.String(length=32), server_default="", nullable=False),
        sa.Column("register_status", sa.String(length=50), server_default="", nullable=False),
        sa.Column("register_number", sa.String(length=40), server_default="", nullable=False),
        sa.Column("register_date", sa.String(length=32), server_default="", nullable=False),
        sa.Column("open_number", sa.String(length=40), server_default="", nullable=False),
        sa.Column("open_date", sa.String(length=32), server_default="", nullable=False),
        sa.Column("publication_number", sa.String(length=40), server_default="", nullable=False),
        sa.Column("publication_date", sa.String(length=32), server_default="", nullable=False),
        sa.Column(
            "ipc_codes",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("abstract", sa.Text(), server_default="", nullable=False),
        sa.Column(
            "claims",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("claim_count", sa.String(length=20), server_default="", nullable=False),
        sa.Column("final_disposal", sa.String(length=100), server_default="", nullable=False),
        sa.Column(
            "examiner_cited",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "rnd_info",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("content_md", sa.Text(), nullable=False),
        sa.Column(
            "raw_data",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["project_source_id"],
            ["project_sources.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["search_id"], ["patent_searches.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["selected_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "project_id",
            "application_number",
            name="uq_patent_documents_project_application",
        ),
        sa.UniqueConstraint(
            "project_source_id",
            name="uq_patent_documents_project_source",
        ),
    )
    op.create_index(
        op.f("ix_patent_documents_project_id"),
        "patent_documents",
        ["project_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_patent_documents_project_source_id"),
        "patent_documents",
        ["project_source_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_patent_documents_search_id"),
        "patent_documents",
        ["search_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_patent_documents_selected_by"),
        "patent_documents",
        ["selected_by"],
        unique=False,
    )
    op.create_index(
        op.f("ix_patent_documents_application_number"),
        "patent_documents",
        ["application_number"],
        unique=False,
    )
    op.create_index(
        op.f("ix_patent_documents_created_at"),
        "patent_documents",
        ["created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_table("patent_documents")
    op.drop_table("patent_searches")

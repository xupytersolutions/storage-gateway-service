"""upload capabilities

Revision ID: 0002_upload_capabilities
Revises: 0001_initial
Create Date: 2026-03-01 00:00:00.000000
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0002_upload_capabilities"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "upload_capabilities",
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("application_id", sa.String(length=26), nullable=False),
        sa.Column("created_by_api_key_id", sa.String(length=26), nullable=True),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("max_size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("allowed_content_types", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("filename", sa.String(length=1024), nullable=True),
        sa.Column("visibility", sa.String(length=16), nullable=False),
        sa.Column("on_duplicate", sa.String(length=16), nullable=False),
        sa.Column("retention_mode", sa.String(length=16), nullable=False),
        sa.Column("retention_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("idle_days", sa.Integer(), nullable=True),
        sa.Column("staging_provider_id", sa.String(length=26), nullable=True),
        sa.Column("staging_provider_name", sa.String(length=32), nullable=True),
        sa.Column("staging_storage_key", sa.String(length=1024), nullable=True),
        sa.Column("staging_content_type", sa.String(length=255), nullable=True),
        sa.Column("staging_size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("staging_sha256", sa.String(length=64), nullable=True),
        sa.Column("lease_owner", sa.String(length=64), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("file_id", sa.String(length=26), nullable=True),
        sa.Column("failure_reason", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["application_id"], ["applications.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_api_key_id"], ["api_keys.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["file_id"], ["files.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["staging_provider_id"], ["storage_providers.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_upload_capabilities")),
    )
    op.create_index(op.f("ix_upload_capabilities_application_id"), "upload_capabilities", ["application_id"], unique=False)
    op.create_index(op.f("ix_upload_capabilities_created_by_api_key_id"), "upload_capabilities", ["created_by_api_key_id"], unique=False)
    op.create_index(op.f("ix_upload_capabilities_expires_at"), "upload_capabilities", ["expires_at"], unique=False)
    op.create_index(op.f("ix_upload_capabilities_file_id"), "upload_capabilities", ["file_id"], unique=False)
    op.create_index(op.f("ix_upload_capabilities_lease_expires_at"), "upload_capabilities", ["lease_expires_at"], unique=False)
    op.create_index(op.f("ix_upload_capabilities_lease_owner"), "upload_capabilities", ["lease_owner"], unique=False)
    op.create_index(op.f("ix_upload_capabilities_staging_provider_id"), "upload_capabilities", ["staging_provider_id"], unique=False)
    op.create_index(op.f("ix_upload_capabilities_status"), "upload_capabilities", ["status"], unique=False)
    op.create_index(op.f("ix_upload_capabilities_token_hash"), "upload_capabilities", ["token_hash"], unique=True)


def downgrade() -> None:
    op.drop_index(op.f("ix_upload_capabilities_token_hash"), table_name="upload_capabilities")
    op.drop_index(op.f("ix_upload_capabilities_status"), table_name="upload_capabilities")
    op.drop_index(op.f("ix_upload_capabilities_staging_provider_id"), table_name="upload_capabilities")
    op.drop_index(op.f("ix_upload_capabilities_lease_owner"), table_name="upload_capabilities")
    op.drop_index(op.f("ix_upload_capabilities_lease_expires_at"), table_name="upload_capabilities")
    op.drop_index(op.f("ix_upload_capabilities_file_id"), table_name="upload_capabilities")
    op.drop_index(op.f("ix_upload_capabilities_expires_at"), table_name="upload_capabilities")
    op.drop_index(op.f("ix_upload_capabilities_created_by_api_key_id"), table_name="upload_capabilities")
    op.drop_index(op.f("ix_upload_capabilities_application_id"), table_name="upload_capabilities")
    op.drop_table("upload_capabilities")

"""api request logs

Revision ID: 0004_api_request_logs
Revises: 0003_file_compression_archive
Create Date: 2027-01-02 00:00:00.000000
"""

from alembic import op
import sqlalchemy as sa

revision = "0004_api_request_logs"
down_revision = "0003_file_compression_archive"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "api_request_logs",
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("application_id", sa.String(length=26), nullable=True),
        sa.Column("method", sa.String(length=10), nullable=False),
        sa.Column("path", sa.String(length=500), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Float(), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["applications.id"],
            name=op.f("fk_api_request_logs_application_id_applications"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_api_request_logs")),
    )
    op.create_index(
        op.f("ix_api_request_logs_created_at"),
        "api_request_logs",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_api_request_logs_application_id_created_at",
        "api_request_logs",
        ["application_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_api_request_logs_application_id_created_at", table_name="api_request_logs"
    )
    op.drop_index(op.f("ix_api_request_logs_created_at"), table_name="api_request_logs")
    op.drop_table("api_request_logs")

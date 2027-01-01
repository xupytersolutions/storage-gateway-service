"""file compression and archive metadata

Revision ID: 0003_file_compression_archive
Revises: 0002_upload_capabilities
Create Date: 2027-01-01 00:00:00.000000
"""

from alembic import op
import sqlalchemy as sa

revision = "0003_file_compression_archive"
down_revision = "0002_upload_capabilities"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("files", sa.Column("compression", sa.String(length=16), nullable=False, server_default="none"))
    op.add_column("files", sa.Column("original_size_bytes", sa.BigInteger(), nullable=True))
    op.add_column("files", sa.Column("original_sha256", sa.String(length=64), nullable=True))
    op.add_column("files", sa.Column("is_archive", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.add_column("files", sa.Column("archive_format", sa.String(length=16), nullable=True))
    op.add_column("files", sa.Column("bundle_mode", sa.String(length=16), nullable=True))
    op.add_column("files", sa.Column("original_filename", sa.String(length=1024), nullable=True))
    op.create_index(op.f("ix_files_original_sha256"), "files", ["original_sha256"], unique=False)
    op.execute(
        """
        UPDATE files
        SET original_size_bytes = size_bytes,
            original_sha256 = sha256,
            original_filename = filename
        WHERE original_size_bytes IS NULL
        """
    )

    op.add_column("upload_capabilities", sa.Column("compression", sa.String(length=16), nullable=False, server_default="none"))
    op.add_column("upload_capabilities", sa.Column("archive_format", sa.String(length=16), nullable=False, server_default="none"))
    op.add_column("upload_capabilities", sa.Column("bundle_mode", sa.String(length=16), nullable=True))


def downgrade() -> None:
    op.drop_column("upload_capabilities", "bundle_mode")
    op.drop_column("upload_capabilities", "archive_format")
    op.drop_column("upload_capabilities", "compression")

    op.drop_index(op.f("ix_files_original_sha256"), table_name="files")
    op.drop_column("files", "original_filename")
    op.drop_column("files", "bundle_mode")
    op.drop_column("files", "archive_format")
    op.drop_column("files", "is_archive")
    op.drop_column("files", "original_sha256")
    op.drop_column("files", "original_size_bytes")
    op.drop_column("files", "compression")

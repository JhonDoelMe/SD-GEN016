"""Add issued_reports registry table for cryptographically sealed PDF reports.

Revision ID: 019_issued_reports
Revises: 018_telegram_notifications
Create Date: 2026-12-08 22:20:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = '019_issued_reports'
down_revision = '018_telegram_notifications'
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    if hasattr(conn, "info_cache"):
        conn.info_cache.clear()

    insp = sa.inspect(conn)
    if "issued_reports" not in insp.get_table_names():
        op.create_table(
            "issued_reports",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("report_uid", sa.String(length=40), nullable=False),
            sa.Column("report_type", sa.String(length=40), nullable=False, server_default="OPERATIONAL_PDF"),
            sa.Column("title", sa.String(length=255), nullable=False),
            sa.Column("facility_id", sa.Integer(), nullable=True),
            sa.Column("facility_name", sa.String(length=255), nullable=True),
            sa.Column("generator_id", sa.Integer(), nullable=True),
            sa.Column("generator_name", sa.String(length=255), nullable=True),
            sa.Column("period_label", sa.String(length=120), nullable=False, server_default=""),
            sa.Column("issued_by", sa.String(length=255), nullable=False, server_default="Система SD-GEN016"),
            sa.Column("sha256_hash", sa.String(length=64), nullable=False),
            sa.Column("file_size_bytes", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("signed_pades", sa.Boolean(), nullable=False, server_default=sa.text("true" if conn.dialect.name == "postgresql" else "1")),
            sa.Column("signer_subject", sa.String(length=255), nullable=True),
            sa.Column("signer_fingerprint", sa.String(length=64), nullable=True),
            sa.Column("summary_json", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_issued_reports_id", "issued_reports", ["id"], unique=False)
        op.create_index("ix_issued_reports_report_uid", "issued_reports", ["report_uid"], unique=True)
        op.create_index("ix_issued_reports_facility_id", "issued_reports", ["facility_id"], unique=False)
        op.create_index("ix_issued_reports_generator_id", "issued_reports", ["generator_id"], unique=False)
        op.create_index("ix_issued_reports_sha256_hash", "issued_reports", ["sha256_hash"], unique=False)
        op.create_index("ix_issued_reports_created_at", "issued_reports", ["created_at"], unique=False)
        op.create_index("ix_issued_reports_uid_sha256", "issued_reports", ["report_uid", "sha256_hash"], unique=False)


def downgrade() -> None:
    op.drop_table("issued_reports")

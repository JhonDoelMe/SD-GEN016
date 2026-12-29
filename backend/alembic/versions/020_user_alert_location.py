"""Add optional user alert location override columns (city, district, region).

Zero raw GPS coordinates are stored in the database — only the confirmed
administrative location for personalized weather and air-alert routing.

Revision ID: 020_user_alert_location
Revises: 019_issued_reports
Create Date: 2026-12-29 21:55:00.000000
"""
from alembic import op
import sqlalchemy as sa

revision = "020_user_alert_location"
down_revision = "019_issued_reports"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    if hasattr(conn, "info_cache"):
        conn.info_cache.clear()

    insp = sa.inspect(conn)
    if "users" not in insp.get_table_names():
        return
    cols = {c["name"] for c in insp.get_columns("users")}
    if "alert_region" not in cols:
        op.add_column("users", sa.Column("alert_region", sa.String(length=100), nullable=True))
    if "alert_district" not in cols:
        op.add_column("users", sa.Column("alert_district", sa.String(length=120), nullable=True))
    if "alert_city" not in cols:
        op.add_column("users", sa.Column("alert_city", sa.String(length=120), nullable=True))


def downgrade() -> None:
    conn = op.get_bind()
    insp = sa.inspect(conn)
    if "users" not in insp.get_table_names():
        return
    cols = {c["name"] for c in insp.get_columns("users")}
    for col in ("alert_city", "alert_district", "alert_region"):
        if col in cols:
            op.drop_column("users", col)

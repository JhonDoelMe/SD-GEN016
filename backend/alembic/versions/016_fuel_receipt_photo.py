"""Add photo_path column to fuel_receipts table.

Revision ID: 016_fuel_receipt_photo
Revises: 015_user_quiet_mode
Create Date: 2026-11-29 21:24:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = '016_fuel_receipt_photo'
down_revision = '015_user_quiet_mode'
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    if hasattr(conn, "info_cache"):
        conn.info_cache.clear()

    if conn.dialect.name == "postgresql":
        conn.execute(sa.text("ALTER TABLE fuel_receipts ADD COLUMN IF NOT EXISTS photo_path VARCHAR(255)"))
        return

    insp = sa.inspect(conn)
    columns = {col["name"] for col in insp.get_columns("fuel_receipts")}
    if "photo_path" not in columns:
        op.add_column("fuel_receipts", sa.Column("photo_path", sa.String(length=255), nullable=True))


def downgrade() -> None:
    conn = op.get_bind()
    if conn.dialect.name == "postgresql":
        conn.execute(sa.text("ALTER TABLE fuel_receipts DROP COLUMN IF EXISTS photo_path"))
        return

    insp = sa.inspect(conn)
    columns = {col["name"] for col in insp.get_columns("fuel_receipts")}
    if "photo_path" in columns:
        op.drop_column("fuel_receipts", "photo_path")

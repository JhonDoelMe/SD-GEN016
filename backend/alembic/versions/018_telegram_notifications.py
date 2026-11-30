"""Add telegram_notifications_enabled flag to users.

Revision ID: 018_telegram_notifications
Revises: 017_telegram_auth
Create Date: 2026-11-30 18:30:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = '018_telegram_notifications'
down_revision = '017_telegram_auth'
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    if hasattr(conn, "info_cache"):
        conn.info_cache.clear()

    if conn.dialect.name == "postgresql":
        conn.execute(
            sa.text("ALTER TABLE users ADD COLUMN IF NOT EXISTS telegram_notifications_enabled BOOLEAN NOT NULL DEFAULT FALSE")
        )
    else:
        insp = sa.inspect(conn)
        cols = {c["name"] for c in insp.get_columns("users")}
        if "telegram_notifications_enabled" not in cols:
            op.add_column(
                "users",
                sa.Column("telegram_notifications_enabled", sa.Boolean(), nullable=False, server_default=sa.text("0")),
            )


def downgrade() -> None:
    op.drop_column("users", "telegram_notifications_enabled")

"""Add quiet_mode_outside_work_hours column to users table.

Revision ID: 015_user_quiet_mode
Revises: 014_user_avatar
Create Date: 2026-11-29 20:48:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = '015_user_quiet_mode'
down_revision = '014_user_avatar'
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    if hasattr(conn, "info_cache"):
        conn.info_cache.clear()

    if conn.dialect.name == "postgresql":
        conn.execute(
            sa.text(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS quiet_mode_outside_work_hours BOOLEAN NOT NULL DEFAULT FALSE"
            )
        )
        return

    insp = sa.inspect(conn)
    columns = {col["name"] for col in insp.get_columns("users")}
    if "quiet_mode_outside_work_hours" not in columns:
        op.add_column(
            "users",
            sa.Column(
                "quiet_mode_outside_work_hours",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
        )


def downgrade() -> None:
    conn = op.get_bind()
    if conn.dialect.name == "postgresql":
        conn.execute(
            sa.text("ALTER TABLE users DROP COLUMN IF EXISTS quiet_mode_outside_work_hours")
        )
        return

    insp = sa.inspect(conn)
    columns = {col["name"] for col in insp.get_columns("users")}
    if "quiet_mode_outside_work_hours" in columns:
        op.drop_column("users", "quiet_mode_outside_work_hours")

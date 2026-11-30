"""Add Telegram/Google OAuth fields to users and create telegram_auth_sessions table.

Revision ID: 017_telegram_auth
Revises: 016_fuel_receipt_photo
Create Date: 2026-11-30 16:40:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = '017_telegram_auth'
down_revision = '016_fuel_receipt_photo'
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    if hasattr(conn, "info_cache"):
        conn.info_cache.clear()

    if conn.dialect.name == "postgresql":
        conn.execute(sa.text("ALTER TABLE users ADD COLUMN IF NOT EXISTS telegram_id BIGINT"))
        conn.execute(sa.text("ALTER TABLE users ADD COLUMN IF NOT EXISTS telegram_username VARCHAR(100)"))
        conn.execute(sa.text("ALTER TABLE users ADD COLUMN IF NOT EXISTS google_sub VARCHAR(128)"))
        conn.execute(sa.text("ALTER TABLE users ADD COLUMN IF NOT EXISTS auth_provider VARCHAR(32)"))
        conn.execute(sa.text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_telegram_id ON users(telegram_id)"))
        conn.execute(sa.text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_google_sub ON users(google_sub)"))
    else:
        insp = sa.inspect(conn)
        cols = {c["name"] for c in insp.get_columns("users")}
        if "telegram_id" not in cols:
            op.add_column("users", sa.Column("telegram_id", sa.BigInteger(), nullable=True))
            op.create_index("ix_users_telegram_id", "users", ["telegram_id"], unique=True)
        if "telegram_username" not in cols:
            op.add_column("users", sa.Column("telegram_username", sa.String(length=100), nullable=True))
        if "google_sub" not in cols:
            op.add_column("users", sa.Column("google_sub", sa.String(length=128), nullable=True))
            op.create_index("ix_users_google_sub", "users", ["google_sub"], unique=True)
        if "auth_provider" not in cols:
            op.add_column("users", sa.Column("auth_provider", sa.String(length=32), nullable=True))

    insp = sa.inspect(conn)
    if "telegram_auth_sessions" not in set(insp.get_table_names()):
        op.create_table(
            "telegram_auth_sessions",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column("purpose", sa.String(length=20), nullable=False, server_default="login"),
            sa.Column("initiator_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
            sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
            sa.Column("telegram_id", sa.BigInteger(), nullable=True),
            sa.Column("telegram_username", sa.String(length=100), nullable=True),
            sa.Column("telegram_full_name", sa.String(length=255), nullable=True),
            sa.Column("resolved_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.Column("client_device", sa.String(length=120), nullable=True),
            sa.Column("client_ip", sa.String(length=45), nullable=True),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_telegram_auth_sessions_token_hash", "telegram_auth_sessions", ["token_hash"], unique=True)
        op.create_index("ix_telegram_auth_sessions_status", "telegram_auth_sessions", ["status"], unique=False)
        op.create_index("ix_telegram_auth_sessions_expires_at", "telegram_auth_sessions", ["expires_at"], unique=False)


def downgrade() -> None:
    conn = op.get_bind()
    insp = sa.inspect(conn)
    if "telegram_auth_sessions" in set(insp.get_table_names()):
        op.drop_table("telegram_auth_sessions")
    if conn.dialect.name == "postgresql":
        conn.execute(sa.text("DROP INDEX IF EXISTS ix_users_telegram_id"))
        conn.execute(sa.text("DROP INDEX IF EXISTS ix_users_google_sub"))
        conn.execute(sa.text("ALTER TABLE users DROP COLUMN IF EXISTS telegram_id"))
        conn.execute(sa.text("ALTER TABLE users DROP COLUMN IF EXISTS telegram_username"))
        conn.execute(sa.text("ALTER TABLE users DROP COLUMN IF EXISTS google_sub"))
        conn.execute(sa.text("ALTER TABLE users DROP COLUMN IF EXISTS auth_provider"))

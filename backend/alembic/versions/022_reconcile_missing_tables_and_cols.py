"""Reconcile tables and columns created via create_all/ensure_schema_updates into Alembic.

Revision ID: 022_reconcile_missing_tables_and_cols
Revises: 021_unique_maintenance_schedule
Create Date: 2027-01-02 09:26:00.000000
"""

from alembic import op
import sqlalchemy as sa

revision = "022_reconcile_missing_tables_and_cols"
down_revision = "021_unique_maintenance_schedule"
branch_labels = None
depends_on = None


def _has_column(insp: sa.Inspector, table: str, col: str) -> bool:
    if not insp.has_table(table):
        return False
    return any(c["name"] == col for c in insp.get_columns(table))


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    bool_false = sa.text("false") if bind.dialect.name == "postgresql" else sa.text("0")
    bool_true = sa.text("true") if bind.dialect.name == "postgresql" else sa.text("1")

    # 1. Missing tables from metadata vs Alembic-only upgrade
    if not insp.has_table("password_resets"):
        op.create_table(
            "password_resets",
            sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("token_hash", sa.String(length=64), nullable=False, unique=True),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("used", sa.Boolean(), nullable=False, server_default=bool_false),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_password_resets_id", "password_resets", ["id"])
        op.create_index("ix_password_resets_user_id", "password_resets", ["user_id"])
        op.create_index("ix_password_resets_token_hash", "password_resets", ["token_hash"], unique=True)
        op.create_index("ix_password_resets_expires_at", "password_resets", ["expires_at"])

    if not insp.has_table("email_verification_tokens"):
        op.create_table(
            "email_verification_tokens",
            sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("email", sa.String(length=255), nullable=False),
            sa.Column("token_hash", sa.String(length=64), nullable=False, unique=True),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("used", sa.Boolean(), nullable=False, server_default=bool_false),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_email_verification_tokens_id", "email_verification_tokens", ["id"])
        op.create_index("ix_email_verification_tokens_user_id", "email_verification_tokens", ["user_id"])
        op.create_index("ix_email_verification_tokens_token_hash", "email_verification_tokens", ["token_hash"], unique=True)
        op.create_index("ix_email_verification_tokens_expires_at", "email_verification_tokens", ["expires_at"])

    if not insp.has_table("push_subscriptions"):
        op.create_table(
            "push_subscriptions",
            sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
            sa.Column("facility_id", sa.Integer(), sa.ForeignKey("facilities.id", ondelete="SET NULL"), nullable=True),
            sa.Column("endpoint", sa.Text(), nullable=False, unique=True),
            sa.Column("p256dh", sa.Text(), nullable=False),
            sa.Column("auth", sa.Text(), nullable=False),
            sa.Column("channel", sa.String(length=20), nullable=False, server_default="webpush"),
            sa.Column("fcm_token", sa.Text(), nullable=True, unique=True),
            sa.Column("device_label", sa.String(length=255), nullable=True),
            sa.Column("user_agent", sa.String(length=512), nullable=True),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=bool_true),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_push_subscriptions_id", "push_subscriptions", ["id"])
        op.create_index("ix_push_subscriptions_user_id", "push_subscriptions", ["user_id"])
        op.create_index("ix_push_subscriptions_facility_id", "push_subscriptions", ["facility_id"])
        op.create_index("ix_push_subscriptions_channel", "push_subscriptions", ["channel"])

    if not insp.has_table("notification_logs"):
        op.create_table(
            "notification_logs",
            sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
            sa.Column("facility_id", sa.Integer(), sa.ForeignKey("facilities.id", ondelete="SET NULL"), nullable=True),
            sa.Column("generator_id", sa.Integer(), sa.ForeignKey("generators.id", ondelete="SET NULL"), nullable=True),
            sa.Column("event_type", sa.String(length=64), nullable=False),
            sa.Column("title", sa.String(length=255), nullable=False),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("recipients_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("success_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("failure_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("error_details", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_notification_logs_id", "notification_logs", ["id"])
        op.create_index("ix_notification_logs_facility_id", "notification_logs", ["facility_id"])
        op.create_index("ix_notification_logs_event_type", "notification_logs", ["event_type"])
        op.create_index("ix_notification_logs_created_at", "notification_logs", ["created_at"])

    # 2. Missing columns
    if insp.has_table("facilities") and not _has_column(insp, "facilities", "city"):
        op.add_column("facilities", sa.Column("city", sa.String(length=100), nullable=True))

    if insp.has_table("generator_runs") and not _has_column(insp, "generator_runs", "is_test"):
        op.add_column(
            "generator_runs",
            sa.Column("is_test", sa.Boolean(), nullable=False, server_default=bool_false),
        )

    if insp.has_table("users"):
        if not _has_column(insp, "users", "email_notifications_enabled"):
            op.add_column(
                "users",
                sa.Column("email_notifications_enabled", sa.Boolean(), nullable=False, server_default=bool_true),
            )
        if not _has_column(insp, "users", "email_verified"):
            op.add_column(
                "users",
                sa.Column("email_verified", sa.Boolean(), nullable=False, server_default=bool_false),
            )
        if not _has_column(insp, "users", "notifications_read_at"):
            op.add_column("users", sa.Column("notifications_read_at", sa.DateTime(), nullable=True))
        if not _has_column(insp, "users", "pending_email"):
            op.add_column("users", sa.Column("pending_email", sa.String(length=255), nullable=True))


def downgrade() -> None:
    # Reconciliation migration is intentionally non-destructive on downgrade.
    pass

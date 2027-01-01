"""Enforce one MaintenanceSchedule per generator_id (dedup + unique index).

Revision ID: 021_unique_maintenance_schedule
Revises: 020_user_alert_location
Create Date: 2027-01-01 22:05:00.000000
"""
from alembic import op
import sqlalchemy as sa

revision = "021_unique_maintenance_schedule"
down_revision = "020_user_alert_location"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    if hasattr(conn, "info_cache"):
        conn.info_cache.clear()

    insp = sa.inspect(conn)
    if "maintenance_schedules" not in insp.get_table_names():
        return

    # Deduplicate any existing duplicate schedules, keeping the latest row per generator_id
    conn.execute(sa.text(
        """
        DELETE FROM maintenance_schedules
        WHERE id NOT IN (
            SELECT MAX(id) FROM maintenance_schedules GROUP BY generator_id
        )
        """
    ))

    conn.execute(sa.text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_maintenance_schedules_generator_id "
        "ON maintenance_schedules(generator_id)"
    ))


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(sa.text("DROP INDEX IF EXISTS uq_maintenance_schedules_generator_id"))

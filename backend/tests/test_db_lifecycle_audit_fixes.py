import sqlite3
import subprocess
import sys
from pathlib import Path

from sqlalchemy import create_engine, text

import backend.app.models  # noqa: F401
from backend.app.database import Base
from backend.app.main import ensure_schema_updates

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_k1_maintenance_schedule_235_preserved_on_startup(tmp_path):
    db = tmp_path / "tz13_k1.db"
    eng = create_engine(f"sqlite:///{db.as_posix()}")
    try:
        Base.metadata.create_all(eng)
        with eng.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO facilities (id, name, address, timezone, yasno_enabled, yasno_region_id, yasno_dso_id, default_fuel_provider, created_at, updated_at) "
                    "VALUES (1, 'F', 'A', 'Europe/Kyiv', 0, 3, 301, 'wog', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO generators (id, name, model, manufacturer, serial_number, rated_power_kw, tank_capacity_l, fuel_type, nominal_consumption_l_per_h, current_operating_hours, fuel_tank_level_l, status, is_configured, is_active, timezone, facility_id, created_at, updated_at) "
                    "VALUES (1, 'G', 'M', 'X', 'S', 5, 25, 'A-95', 2, 240, 10, 'STOPPED', 1, 1, 'Europe/Kyiv', 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO maintenance_schedules (id, generator_id, interval_hours, last_performed_hours, next_due_hours, is_active) "
                    "VALUES (1, 1, 300.0, 235.0, 535.0, 1)"
                )
            )
            ensure_schema_updates(conn)
            row = conn.execute(
                text("SELECT last_performed_hours, next_due_hours FROM maintenance_schedules WHERE id = 1")
            ).fetchone()
            assert tuple(row) == (235.0, 535.0)
    finally:
        eng.dispose()


def test_k2_alembic_upgrade_head_matches_full_metadata(tmp_path):
    db = tmp_path / "tz13_alembic.db"
    url = f"sqlite+aiosqlite:///{db.as_posix()}"

    r1 = subprocess.run(
        [sys.executable, "-m", "alembic", "-x", f"db_url={url}", "upgrade", "head"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    assert r1.returncode == 0, r1.stderr

    # Idempotent rerun
    r2 = subprocess.run(
        [sys.executable, "-m", "alembic", "-x", f"db_url={url}", "upgrade", "head"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    assert r2.returncode == 0, r2.stderr

    con = sqlite3.connect(db)
    try:
        cur = con.cursor()
        alembic_tables = {
            row[0] for row in cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name != 'alembic_version'")
        }
        meta_tables = set(Base.metadata.tables.keys())
        assert sorted(meta_tables - alembic_tables) == []

        col_diffs = {}
        for tbl in sorted(meta_tables & alembic_tables):
            a_cols = {row[1] for row in cur.execute(f"PRAGMA table_info({tbl})")}
            m_cols = {c.name for c in Base.metadata.tables[tbl].columns}
            missing = sorted(m_cols - a_cols)
            if missing:
                col_diffs[tbl] = missing
        assert col_diffs == {}
    finally:
        con.close()


def test_k2_k3_startup_and_alembic_lock_guards():
    main_src = (REPO_ROOT / "backend/app/main.py").read_text(encoding="utf-8")
    env_src = (REPO_ROOT / "backend/alembic/env.py").read_text(encoding="utf-8")

    # K-2: PG branch has telegram_notifications_enabled and serial_tables includes new tables
    assert "telegram_notifications_enabled BOOLEAN NOT NULL DEFAULT FALSE" in main_src
    for tbl in ("issued_reports", "email_verification_tokens", "telegram_auth_sessions"):
        assert f'"{tbl}"' in main_src

    # K-3: PostgreSQL advisory locks present in both main.py startup and alembic/env.py
    assert "pg_advisory_xact_lock(78916013)" in main_src
    assert "pg_advisory_lock(78916014)" in env_src
    assert "pg_advisory_unlock(78916014)" in env_src
    assert "Startup reconciliation closed" in main_src

import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import backend.app.services.operational_guard_service as og

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.asyncio
async def test_k1_guard_health_status_records_run_errors():
    og.guard_health_status["consecutive_failures"] = 0
    og.guard_health_status["last_error"] = None
    og.guard_health_status["last_successful_check"] = None

    fake_gen = SimpleNamespace(
        id=1,
        name="G1",
        facility_id=1,
        timezone="Europe/Kyiv",
        schedules=[],
        current_operating_hours=10.0,
        fuel_tank_level_l=5.0,
    )
    fake_run = SimpleNamespace(
        id=1,
        status="RUNNING",
        start_time=datetime.datetime(2020, 1, 1, 0, 0, 0),
        generator=fake_gen,
        note="",
    )
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = [fake_run]
    mock_db = AsyncMock()
    mock_db.execute.return_value = mock_result

    with patch.object(og, "stop_generator", side_effect=RuntimeError("BOOM in stop_generator")), \
         patch.object(og, "_check_preventive_warmup_due_notifications", return_value=0):
        res = await og.check_operational_guardrails(mock_db)

    assert res["errors"] == 1
    assert og.guard_health_status["consecutive_failures"] == 1
    assert "BOOM in stop_generator" in str(og.guard_health_status["last_error"])
    assert og.guard_health_status["last_successful_check"] is None


def test_k2_k3_session_level_advisory_locks_present():
    guard_src = (REPO_ROOT / "backend/app/services/operational_guard_service.py").read_text(encoding="utf-8")
    backup_src = (REPO_ROOT / "backend/app/services/backup_service.py").read_text(encoding="utf-8")

    # K-2: Operational guard loop uses session-level advisory lock & unlock
    assert "pg_try_advisory_lock(78916017)" in guard_src
    assert "pg_advisory_unlock(78916017)" in guard_src

    # K-3: Backup scheduler uses session-level advisory lock & unlock (not xact lock)
    assert "pg_try_advisory_lock(78916002)" in backup_src
    assert "pg_advisory_unlock(78916002)" in backup_src
    assert "pg_try_advisory_xact_lock(78916002)" not in backup_src

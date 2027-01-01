import datetime
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from backend.app.models.facility import Facility
from backend.app.models.fault import Fault
from backend.app.models.generator import Generator, GeneratorRun, GeneratorSchedule
from backend.app.models.maintenance import MaintenanceRecord, MaintenanceSchedule
from backend.app.models.user import User
from backend.app.schemas.fault import FaultCreate, FaultStatusUpdate
from backend.app.schemas.maintenance import MaintenanceRecordCreate, MaintenanceScheduleUpdate
from backend.app.services.fault_service import create_fault, update_fault_status
from backend.app.services.generator_service import start_generator
from backend.app.services.idempotency_service import run_idempotent_endpoint
from backend.app.services.maintenance_service import (
    get_maintenance_schedule_status,
    record_maintenance,
)


async def _make_gen(db_session, *, serial="TZ6-SN-1", hours=240.0, status="STOPPED"):
    fac = (await db_session.execute(select(Facility).order_by(Facility.id.asc()))).scalars().first()
    su = (await db_session.execute(select(User).where(User.is_superadmin == True))).scalars().first()
    g = Generator(
        facility_id=fac.id,
        name=f"Gen {serial}",
        model="M",
        manufacturer="MF",
        serial_number=serial,
        rated_power_kw=5.0,
        tank_capacity_l=50.0,
        fuel_type="А-95",
        nominal_consumption_l_per_h=2.0,
        current_operating_hours=hours,
        fuel_tank_level_l=30.0,
        status=status,
        is_configured=True,
        is_active=True,
        timezone="Europe/Kyiv",
    )
    db_session.add(g)
    await db_session.flush()
    db_session.add(
        GeneratorSchedule(
            generator_id=g.id,
            weekday=-1,
            start_time="00:00",
            end_time="23:59",
            timezone="Europe/Kyiv",
            is_active=True,
        )
    )
    await db_session.commit()
    return g, su, fac


@pytest.mark.asyncio
async def test_k1_blocked_generator_not_unblocked_by_critical_fault(db_session):
    """К-1: creating, resolving, or reopening a CRITICAL fault must never overwrite BLOCKED."""
    g, su, _ = await _make_gen(db_session, serial="TZ6-BLOCK", status="BLOCKED")

    flt = await create_fault(
        db_session,
        FaultCreate(generator_id=g.id, title="Critical leak", description="Fuel leak on blocked gen", priority="CRITICAL"),
        su.id,
    )
    await db_session.refresh(g)
    assert g.status == "BLOCKED"

    await update_fault_status(db_session, flt.id, FaultStatusUpdate(status="RESOLVED", resolution_notes="Fixed"), su.id)
    await db_session.refresh(g)
    assert g.status == "BLOCKED"

    await update_fault_status(db_session, flt.id, FaultStatusUpdate(status="IN_PROGRESS"), su.id)
    await db_session.refresh(g)
    assert g.status == "BLOCKED"


@pytest.mark.asyncio
async def test_k2_reopen_critical_fault_stops_running_generator(db_session):
    """К-2: reopening a CRITICAL fault while generator is RUNNING must stop it and mark FAULTY."""
    g, su, _ = await _make_gen(db_session, serial="TZ6-REOPEN", hours=100.0)
    flt = await create_fault(
        db_session,
        FaultCreate(generator_id=g.id, title="Overheat", description="Engine overheating issue", priority="CRITICAL"),
        su.id,
    )
    await update_fault_status(db_session, flt.id, FaultStatusUpdate(status="RESOLVED", resolution_notes="Checked"), su.id)
    await db_session.refresh(g)
    assert g.status == "STOPPED"

    run = await start_generator(db_session, g.id, su.id, skip_cooldown=True)
    await update_fault_status(db_session, flt.id, FaultStatusUpdate(status="IN_PROGRESS"), su.id)

    await db_session.refresh(g)
    await db_session.refresh(run)
    assert run.status == "COMPLETED"
    assert g.status == "FAULTY"
    assert (await db_session.get(Fault, flt.id)).status == "IN_PROGRESS"


@pytest.mark.asyncio
async def test_k3_no_legacy_autoheal_at_235_hours(db_session):
    """К-3: GET maintenance schedule must not wipe a legitimate schedule performed at 235.0 hours."""
    g, _, _ = await _make_gen(db_session, serial="TZ6-235", hours=240.0)
    db_session.add(
        MaintenanceSchedule(
            generator_id=g.id,
            interval_hours=300.0,
            last_performed_hours=235.0,
            next_due_hours=535.0,
            is_active=True,
        )
    )
    await db_session.commit()

    sched = await get_maintenance_schedule_status(db_session, generator_id=g.id)
    assert sched.last_performed_hours == pytest.approx(235.0)
    assert sched.next_due_hours == pytest.approx(535.0)


@pytest.mark.asyncio
async def test_k4_maintenance_bounds_and_no_infinity(db_session):
    """К-4: reject future operating_hours, backward SCHEDULED below prior record, and inf values."""
    g, su, _ = await _make_gen(db_session, serial="TZ6-BOUNDS", hours=240.0)
    db_session.add(
        MaintenanceSchedule(
            generator_id=g.id,
            interval_hours=300.0,
            last_performed_hours=0.0,
            next_due_hours=300.0,
            is_active=True,
        )
    )
    await db_session.commit()

    # Future hours > current_operating_hours rejected
    with pytest.raises(HTTPException) as exc_fut:
        await record_maintenance(
            db_session,
            MaintenanceRecordCreate(
                generator_id=g.id, maintenance_type="SCHEDULED", operating_hours=9999.0, work_description="Future TO"
            ),
            su.id,
        )
    assert exc_fut.value.status_code == 400

    # Valid scheduled TO at 200.0h
    rec1 = await record_maintenance(
        db_session,
        MaintenanceRecordCreate(
            generator_id=g.id, maintenance_type="SCHEDULED", operating_hours=200.0, work_description="Scheduled TO 200"
        ),
        su.id,
    )
    assert rec1.operating_hours == pytest.approx(200.0)

    # Retroactive SCHEDULED older than 200.0h rejected
    with pytest.raises(HTTPException) as exc_back:
        await record_maintenance(
            db_session,
            MaintenanceRecordCreate(
                generator_id=g.id, maintenance_type="SCHEDULED", operating_hours=100.0, work_description="Older TO 100"
            ),
            su.id,
        )
    assert exc_back.value.status_code == 400

    # Schemas reject inf
    for bad_fn in (
        lambda: MaintenanceRecordCreate(maintenance_type="SCHEDULED", work_description="Bad TO", operating_hours=float("inf")),
        lambda: MaintenanceRecordCreate(maintenance_type="INTERMEDIATE", work_description="Bad TO", cost=float("inf")),
        lambda: MaintenanceScheduleUpdate(interval_hours=float("inf")),
    ):
        with pytest.raises(ValidationError):
            bad_fn()


@pytest.mark.asyncio
async def test_k5_unique_maintenance_schedule_per_generator(db_session):
    """К-5: DB unique constraint prevents duplicate MaintenanceSchedule rows for the same generator."""
    g, _, _ = await _make_gen(db_session, serial="TZ6-UNIQ")
    db_session.add(MaintenanceSchedule(generator_id=g.id, interval_hours=300.0, last_performed_hours=0.0, next_due_hours=300.0, is_active=True))
    await db_session.commit()

    db_session.add(MaintenanceSchedule(generator_id=g.id, interval_hours=200.0, last_performed_hours=0.0, next_due_hours=200.0, is_active=True))
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()


@pytest.mark.asyncio
async def test_k6_atomic_idempotency_and_preserve_resolver_metadata(db_session):
    """К-6 + МП: atomic idempotency prevents duplicate maintenance/fault records; re-closing preserves original resolver."""
    g, su, _ = await _make_gen(db_session, serial="TZ6-IDEM", hours=100.0)
    db_session.add(MaintenanceSchedule(generator_id=g.id, interval_hours=300.0, last_performed_hours=0.0, next_due_hours=300.0, is_active=True))
    other_user = User(login="adm_second", full_name="Second Admin", password_hash="x", is_active=True, facility_id=g.facility_id)
    db_session.add(other_user)
    await db_session.commit()

    # Maintenance atomic idempotency
    m_req = MaintenanceRecordCreate(
        generator_id=g.id, maintenance_type="INTERMEDIATE", work_description="Check oil", idempotency_key="TZ6-M-KEY"
    )
    async def _exec_m():
        rec = await record_maintenance(db_session, m_req, su.id, _auto_commit=False)
        return {"id": rec.id}
    await run_idempotent_endpoint(db_session, None, su, "/maintenance/record", m_req, 201, _exec_m)
    replay_m = await run_idempotent_endpoint(db_session, None, su, "/maintenance/record", m_req, 201, _exec_m)
    assert replay_m.headers.get("X-Idempotency-Replayed") == "true"
    cnt_m = (await db_session.execute(select(func.count(MaintenanceRecord.id)).where(MaintenanceRecord.generator_id == g.id))).scalar()
    assert cnt_m == 1

    # Fault atomic idempotency
    f_req = FaultCreate(
        generator_id=g.id, title="Small rattle", description="Minor vibration noticed", priority="LOW", idempotency_key="TZ6-F-KEY"
    )
    async def _exec_f():
        flt = await create_fault(db_session, f_req, su.id, _auto_commit=False)
        return {"id": flt.id}
    f_out = await run_idempotent_endpoint(db_session, None, su, "/faults", f_req, 201, _exec_f)
    replay_f = await run_idempotent_endpoint(db_session, None, su, "/faults", f_req, 201, _exec_f)
    assert replay_f.headers.get("X-Idempotency-Replayed") == "true"
    cnt_f = (await db_session.execute(select(func.count(Fault.id)).where(Fault.generator_id == g.id))).scalar()
    assert cnt_f == 1

    # Re-closing RESOLVED -> CLOSED preserves original resolved_by_id & resolved_at
    await update_fault_status(db_session, f_out["id"], FaultStatusUpdate(status="RESOLVED", resolution_notes="Fixed"), su.id)
    f_res = await db_session.get(Fault, f_out["id"])
    orig_resolver, orig_at = f_res.resolved_by_id, f_res.resolved_at
    await update_fault_status(db_session, f_out["id"], FaultStatusUpdate(status="CLOSED", resolution_notes="Verified"), other_user.id)
    await db_session.refresh(f_res)
    assert f_res.resolved_by_id == orig_resolver
    assert f_res.resolved_at == orig_at

    # Service-layer facility_id guard on update_fault_status
    other_fac = Facility(name="Інший об'єкт ТЗ6", city="Львів")
    db_session.add(other_fac)
    await db_session.commit()
    with pytest.raises(HTTPException) as exc_fac:
        await update_fault_status(
            db_session, f_out["id"], FaultStatusUpdate(status="NEW"), other_user.id, facility_id=other_fac.id
        )
    assert exc_fac.value.status_code == 403

import datetime
from decimal import Decimal
from unittest.mock import AsyncMock, patch
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from backend.app.models.canister import CanisterPool, CanisterTransaction
from backend.app.models.facility import Facility
from backend.app.models.fuel import FuelStock
from backend.app.models.generator import Generator, GeneratorRun, GeneratorSchedule
from backend.app.models.measurement import FuelMeasurement
from backend.app.models.user import User
from backend.app.schemas.fault import FaultCreate
from backend.app.schemas.generator import (
    GeneratorFacilityTransferRequest,
    GeneratorManualRunCreate,
    GeneratorStopRequest,
    GeneratorWizardSetup,
)
from backend.app.services.fault_service import create_fault
from backend.app.services.generator_service import (
    add_manual_run,
    cleanup_short_runs_as_test,
    delete_test_run,
    edit_run_times,
    setup_generator_wizard,
    start_generator,
    stop_generator,
    toggle_run_test_flag,
    transfer_generator_facility,
)


async def _get_or_create_two_facilities(db_session):
    facs = (await db_session.execute(select(Facility).order_by(Facility.id.asc()))).scalars().all()
    if len(facs) >= 2:
        return facs[0], facs[1]
    fac1 = facs[0]
    fac2 = Facility(name="Об'єкт 2 (Аудит ТЗ4)", city="Львів")
    db_session.add(fac2)
    await db_session.flush()
    return fac1, fac2


async def _make_gen(db_session, facility_id, *, name="Gen", serial="SN-A", fuel="А-95", cap=60.0, tank=55.0, nominal=5.0, hours=100.0, sched_start="00:00", sched_end="23:59"):
    g = Generator(
        facility_id=facility_id,
        name=name,
        model="PG-5",
        manufacturer="PG",
        serial_number=serial,
        rated_power_kw=5.0,
        tank_capacity_l=cap,
        fuel_type=fuel,
        nominal_consumption_l_per_h=nominal,
        current_operating_hours=hours,
        fuel_tank_level_l=tank,
        status="STOPPED",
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
            start_time=sched_start,
            end_time=sched_end,
            timezone="Europe/Kyiv",
            is_active=True,
        )
    )
    await db_session.flush()
    return g


async def _make_stock_and_pool(db_session, facility_id, *, fuel="А-95", balance=20.0, full=1, empty=3, reserve=15.0):
    stock = (
        await db_session.execute(
            select(FuelStock).where(FuelStock.facility_id == facility_id, FuelStock.is_active == True)
        )
    ).scalars().first()
    if not stock:
        stock = FuelStock(
            facility_id=facility_id,
            name="Склад ПММ",
            fuel_type=fuel,
            current_balance_l=Decimal(str(balance)),
            is_active=True,
        )
        db_session.add(stock)
        await db_session.flush()
    else:
        stock.fuel_type = fuel
        stock.current_balance_l = Decimal(str(balance))
    pool = CanisterPool(
        facility_id=facility_id,
        stock_id=stock.id,
        name=f"Пул {fuel}",
        fuel_type=fuel,
        canister_volume_l=Decimal("20.00"),
        total_count=full + empty,
        full_count=full,
        empty_count=empty,
        away_refill_count=0,
        reserve_liters=Decimal(str(reserve)),
        is_active=True,
    )
    db_session.add(pool)
    await db_session.flush()
    return stock, pool


@pytest.mark.asyncio
async def test_edit_run_times_no_infinite_fuel_minting(db_session):
    """К-1: repeated lengthen->shorten cycles never create fuel out of thin air."""
    fac1, _ = await _get_or_create_two_facilities(db_session)
    su = (await db_session.execute(select(User).where(User.is_superadmin == True))).scalars().first()
    gen = await _make_gen(db_session, fac1.id, serial="SN-MINT", cap=10.0, tank=5.0, nominal=5.0, hours=100.0, sched_start="08:00", sched_end="20:00")
    stock, pool = await _make_stock_and_pool(db_session, fac1.id, balance=20.0, full=1, empty=3, reserve=15.0)
    now_off = datetime.datetime(2026, 12, 7, 20, 0, 0)  # 22:00 Kyiv

    run = GeneratorRun(
        generator_id=gen.id,
        user_id=su.id,
        start_time=now_off - datetime.timedelta(hours=10),
        end_time=now_off - datetime.timedelta(hours=9),
        start_hours=99.0,
        end_hours=100.0,
        duration_hours=1.0,
        duration_seconds=3600,
        start_fuel_level_l=10.0,
        end_fuel_level_l=5.0,
        calculated_consumption_l=5.0,
        status="COMPLETED",
        is_test=False,
    )
    db_session.add(run)
    await db_session.commit()

    for i in range(3):
        await edit_run_times(
            db_session, run.id, run.start_time, run.start_time + datetime.timedelta(hours=4),
            f"Extend #{i}", su, now_override_utc=now_off,
        )
        await edit_run_times(
            db_session, run.id, run.start_time, run.start_time + datetime.timedelta(hours=1),
            f"Shorten #{i}", su, now_override_utc=now_off,
        )
        await db_session.refresh(gen)
        await db_session.refresh(stock)
        await db_session.refresh(pool)
        await db_session.refresh(run)

    assert float(gen.fuel_tank_level_l) == pytest.approx(5.0, abs=1e-3)
    assert float(stock.current_balance_l) == pytest.approx(20.0, abs=1e-3)
    assert pool.full_count == 1
    assert float(pool.reserve_liters) == pytest.approx(15.0, abs=1e-3)
    assert float(run.calculated_consumption_l) == pytest.approx(5.0, abs=1e-3)


@pytest.mark.asyncio
async def test_edit_run_times_shorten_then_lengthen_reclaims_overflow(db_session):
    """К-1: shortening with overflow then reverting reclaims stock & canister pool cleanly."""
    fac1, _ = await _get_or_create_two_facilities(db_session)
    su = (await db_session.execute(select(User).where(User.is_superadmin == True))).scalars().first()
    gen = await _make_gen(db_session, fac1.id, serial="SN-RECLAIM", cap=60.0, tank=55.0, nominal=5.0, hours=100.0, sched_start="08:00", sched_end="20:00")
    stock, pool = await _make_stock_and_pool(db_session, fac1.id, balance=20.0, full=1, empty=2, reserve=15.0)
    now_off = datetime.datetime(2026, 12, 7, 20, 0, 0)

    run = GeneratorRun(
        generator_id=gen.id,
        user_id=su.id,
        start_time=now_off - datetime.timedelta(hours=6),
        end_time=now_off - datetime.timedelta(hours=3),
        start_hours=97.0,
        end_hours=100.0,
        duration_hours=3.0,
        duration_seconds=10800,
        start_fuel_level_l=60.0,
        end_fuel_level_l=45.0,
        calculated_consumption_l=15.0,
        status="COMPLETED",
        is_test=False,
    )
    db_session.add(run)
    await db_session.commit()

    await edit_run_times(
        db_session, run.id, run.start_time, run.start_time + datetime.timedelta(hours=1),
        "Shorten", su, now_override_utc=now_off,
    )
    await db_session.refresh(stock)
    await db_session.refresh(pool)
    assert float(stock.current_balance_l) == pytest.approx(25.0, abs=1e-3)
    assert pool.full_count == 2

    await edit_run_times(
        db_session, run.id, run.start_time, run.start_time + datetime.timedelta(hours=3),
        "Revert", su, now_override_utc=now_off,
    )
    await db_session.refresh(gen)
    await db_session.refresh(stock)
    await db_session.refresh(pool)
    assert float(gen.fuel_tank_level_l) == pytest.approx(55.0, abs=1e-3)
    assert float(stock.current_balance_l) == pytest.approx(20.0, abs=1e-3)
    assert pool.full_count == 1
    assert pool.empty_count == 2
    assert float(pool.reserve_liters) == pytest.approx(15.0, abs=1e-3)

    reclaim_tx = (
        await db_session.execute(select(CanisterTransaction).where(CanisterTransaction.operation == "RUN_EDIT_RECLAIM"))
    ).scalars().first()
    assert reclaim_tx is not None


@pytest.mark.asyncio
async def test_edit_run_times_rejects_cross_fuel_type_refund(db_session):
    """К-2: diesel generator overflow must never be refunded into an А-95 stock."""
    fac1, _ = await _get_or_create_two_facilities(db_session)
    su = (await db_session.execute(select(User).where(User.is_superadmin == True))).scalars().first()
    gen_d = await _make_gen(db_session, fac1.id, serial="SN-DSL", fuel="ДП", cap=10.0, tank=10.0, nominal=5.0, hours=50.0, sched_start="08:00", sched_end="20:00")
    stock_p, _ = await _make_stock_and_pool(db_session, fac1.id, fuel="А-95", balance=30.0)
    now_off = datetime.datetime(2026, 12, 7, 20, 0, 0)

    run = GeneratorRun(
        generator_id=gen_d.id, user_id=su.id,
        start_time=now_off - datetime.timedelta(hours=6),
        end_time=now_off - datetime.timedelta(hours=3),
        start_hours=47.0, end_hours=50.0, duration_hours=3.0, duration_seconds=10800,
        start_fuel_level_l=10.0, end_fuel_level_l=0.0, calculated_consumption_l=15.0,
        status="COMPLETED", is_test=False,
    )
    db_session.add(run)
    await db_session.commit()

    with pytest.raises(HTTPException) as exc:
        await edit_run_times(
            db_session, run.id, run.start_time, run.start_time + datetime.timedelta(hours=1),
            "Diesel shorten", su, now_override_utc=now_off,
        )
    assert exc.value.status_code == 400
    assert "сумісним типом пального" in exc.value.detail
    await db_session.refresh(stock_p)
    assert float(stock_p.current_balance_l) == pytest.approx(30.0, abs=1e-3)


@pytest.mark.asyncio
async def test_edit_run_times_historical_rate_counter_order_and_gen_schedule(db_session):
    """К-1/МП: uses run's own rate, blocks counter overlap with next run, respects generator schedule."""
    fac1, _ = await _get_or_create_two_facilities(db_session)
    su = (await db_session.execute(select(User).where(User.is_superadmin == True))).scalars().first()
    gen = await _make_gen(db_session, fac1.id, serial="SN-HIST", cap=60.0, tank=30.0, nominal=10.0, hours=105.0, sched_start="10:00", sched_end="12:00")
    now_in_gen_sched = datetime.datetime(2026, 12, 7, 9, 0, 0)   # 11:00 Kyiv (inside 10-12)
    now_out_gen_sched = datetime.datetime(2026, 12, 7, 12, 0, 0)  # 14:00 Kyiv (outside 10-12, inside global 08-20)

    r1 = GeneratorRun(
        generator_id=gen.id, user_id=su.id,
        start_time=now_out_gen_sched - datetime.timedelta(hours=10),
        end_time=now_out_gen_sched - datetime.timedelta(hours=7),
        start_hours=100.0, end_hours=103.0, duration_hours=3.0, duration_seconds=10800,
        start_fuel_level_l=45.0, end_fuel_level_l=30.0, calculated_consumption_l=15.0,  # old rate 5 L/h != new nominal 10 L/h
        status="COMPLETED", is_test=False,
    )
    r2 = GeneratorRun(
        generator_id=gen.id, user_id=su.id,
        start_time=now_out_gen_sched - datetime.timedelta(hours=5),
        end_time=now_out_gen_sched - datetime.timedelta(hours=3),
        start_hours=103.0, end_hours=105.0, duration_hours=2.0, duration_seconds=7200,
        calculated_consumption_l=10.0, status="COMPLETED", is_test=False,
    )
    db_session.add_all([r1, r2])
    await db_session.commit()

    # Blocked inside generator's own 10:00-12:00 schedule
    with pytest.raises(HTTPException) as exc_in:
        await edit_run_times(db_session, r1.id, r1.start_time, r1.end_time - datetime.timedelta(minutes=1), "in sched", su, now_override_utc=now_in_gen_sched)
    assert exc_in.value.status_code == 400

    # Allowed outside generator's own 10:00-12:00 schedule; uses 5 L/h historical rate (not 10 L/h)
    res = await edit_run_times(
        db_session, r1.id, r1.start_time, r1.start_time + datetime.timedelta(hours=2),
        "shorten hist", su, now_override_utc=now_out_gen_sched,
    )
    assert res["delta_consumption_l"] == pytest.approx(-5.0, abs=1e-3)

    # Blocked when extending end_hours past next run's start_hours (103.0)
    with pytest.raises(HTTPException) as exc_cnt:
        await edit_run_times(
            db_session, r1.id, r1.start_time, r1.start_time + datetime.timedelta(hours=4),
            "exceed next", su, now_override_utc=now_out_gen_sched,
        )
    assert exc_cnt.value.status_code == 409


@pytest.mark.asyncio
async def test_transfer_generator_blocked_during_active_measurement(db_session):
    """К-3: transfer_generator_facility must block during active FuelMeasurement."""
    fac1, fac2 = await _get_or_create_two_facilities(db_session)
    su = (await db_session.execute(select(User).where(User.is_superadmin == True))).scalars().first()
    gen = await _make_gen(db_session, fac1.id, serial="SN-MEAS")
    meas = FuelMeasurement(
        facility_id=fac1.id, generator_id=gen.id, status="MEASURING",
        started_by_id=su.id, started_at=datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
        start_operating_hours=100.0, start_tank_level_l=Decimal("55.000"),
        old_nominal_consumption_l_per_h=5.0, min_liters_threshold=Decimal("100.000"),
        added_during_measurement_l=Decimal("0.000"),
    )
    db_session.add(meas)
    await db_session.commit()

    for m_status in ("MEASURING", "PENDING_INVENTORY", "PENDING_APPROVAL"):
        meas.status = m_status
        await db_session.commit()
        with pytest.raises(HTTPException) as exc:
            await transfer_generator_facility(
                db_session, gen.id,
                GeneratorFacilityTransferRequest(target_facility_id=fac2.id, reason="Test transfer"),
                su.id,
            )
        assert exc.value.status_code == 400
        assert "вимірювання" in exc.value.detail


@pytest.mark.asyncio
async def test_cross_facility_idempotency_key_rejected_start_and_manual(db_session):
    """К-4: reusing another facility's idempotency_key returns 409 instead of leaking the run."""
    fac1, fac2 = await _get_or_create_two_facilities(db_session)
    su = (await db_session.execute(select(User).where(User.is_superadmin == True))).scalars().first()
    g1 = await _make_gen(db_session, fac1.id, serial="SN-IDEM-1")
    g2 = await _make_gen(db_session, fac2.id, serial="SN-IDEM-2")
    await db_session.commit()

    await start_generator(db_session, g1.id, su.id, idempotency_key="IDEM-CROSS-START", facility_id=fac1.id, skip_cooldown=True)
    with pytest.raises(HTTPException) as exc_s:
        await start_generator(db_session, g2.id, su.id, idempotency_key="IDEM-CROSS-START", facility_id=fac2.id, skip_cooldown=True)
    assert exc_s.value.status_code == 409

    await stop_generator(db_session, g1.id, su.id, facility_id=fac1.id)
    now_u = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    await add_manual_run(
        db_session, g1.id, su.id,
        GeneratorManualRunCreate(generator_id=g1.id, start_time=now_u - datetime.timedelta(hours=4), end_time=now_u - datetime.timedelta(hours=3), idempotency_key="IDEM-CROSS-MAN"),
        facility_id=fac1.id,
    )
    with pytest.raises(HTTPException) as exc_m:
        await add_manual_run(
            db_session, g2.id, su.id,
            GeneratorManualRunCreate(generator_id=g2.id, start_time=now_u - datetime.timedelta(hours=4), end_time=now_u - datetime.timedelta(hours=3), idempotency_key="IDEM-CROSS-MAN"),
            facility_id=fac2.id,
        )
    assert exc_m.value.status_code == 409


@pytest.mark.asyncio
async def test_manual_run_rejects_future_timestamps(db_session):
    """К-5: add_manual_run rejects runs ending in the future."""
    fac1, _ = await _get_or_create_two_facilities(db_session)
    su = (await db_session.execute(select(User).where(User.is_superadmin == True))).scalars().first()
    g = await _make_gen(db_session, fac1.id, serial="SN-FUT")
    await db_session.commit()

    fut_s = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) + datetime.timedelta(hours=5)
    with pytest.raises(HTTPException) as exc:
        await add_manual_run(
            db_session, g.id, su.id,
            GeneratorManualRunCreate(generator_id=g.id, start_time=fut_s, end_time=fut_s + datetime.timedelta(hours=1)),
            facility_id=fac1.id,
        )
    assert exc.value.status_code == 400
    assert "майбутньому" in exc.value.detail


@pytest.mark.asyncio
async def test_manual_run_handles_concurrent_idempotency_integrity_error(db_session):
    """К-5: simulated IntegrityError on duplicate idempotency_key returns existing run or 409 instead of crashing."""
    from sqlalchemy.exc import IntegrityError
    fac1, _ = await _get_or_create_two_facilities(db_session)
    su = (await db_session.execute(select(User).where(User.is_superadmin == True))).scalars().first()
    g = await _make_gen(db_session, fac1.id, serial="SN-RACE-MAN")
    await db_session.commit()

    now_u = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    orig_flush = db_session.flush
    triggered = {"done": False}

    async def fake_flush(*args, **kwargs):
        if not triggered["done"]:
            triggered["done"] = True
            raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed: generator_runs.idempotency_key"))
        return await orig_flush(*args, **kwargs)

    with patch.object(db_session, "flush", side_effect=fake_flush):
        with pytest.raises(HTTPException) as exc:
            await add_manual_run(
                db_session, g.id, su.id,
                GeneratorManualRunCreate(
                    generator_id=g.id,
                    start_time=now_u - datetime.timedelta(hours=4),
                    end_time=now_u - datetime.timedelta(hours=3),
                    idempotency_key="RACE-TEST-KEY",
                ),
                facility_id=fac1.id,
            )
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_fault_auto_stop_failure_does_not_strand_active_run(db_session):
    """К-6: critical fault preserves RUNNING state if auto-stop fails, and stop_generator closes diverged FAULTY+RUNNING."""
    fac1, _ = await _get_or_create_two_facilities(db_session)
    su = (await db_session.execute(select(User).where(User.is_superadmin == True))).scalars().first()
    g = await _make_gen(db_session, fac1.id, serial="SN-FAULT-STRAND")
    await db_session.commit()

    run = await start_generator(db_session, g.id, su.id, skip_cooldown=True)
    with patch("backend.app.services.fault_service.stop_generator", new=AsyncMock(side_effect=RuntimeError("boom"))):
        await create_fault(
            db_session,
            FaultCreate(generator_id=g.id, title="Critical leak", description="Oil leak detected", priority="CRITICAL"),
            su.id,
        )
    await db_session.refresh(g)
    assert g.status == "RUNNING"

    # Even if status manually diverged to FAULTY, stop_generator MUST still close the active RUNNING session
    g.status = "FAULTY"
    await db_session.commit()
    stopped = await stop_generator(db_session, g.id, su.id)
    assert stopped.status == "COMPLETED"
    await db_session.refresh(g)
    assert g.status == "FAULTY"
    assert stopped.id == run.id


@pytest.mark.asyncio
async def test_toggle_delete_and_cleanup_protect_long_real_runs(db_session):
    """К-7: long real COMPLETED runs cannot be toggled to TEST or erased by cleanup/delete."""
    fac1, _ = await _get_or_create_two_facilities(db_session)
    su = (await db_session.execute(select(User).where(User.is_superadmin == True))).scalars().first()
    g = await _make_gen(db_session, fac1.id, serial="SN-LONG")
    now_u = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    long_run = GeneratorRun(
        generator_id=g.id, user_id=su.id,
        start_time=now_u - datetime.timedelta(hours=5),
        end_time=now_u - datetime.timedelta(hours=2),
        start_hours=97.0, end_hours=100.0, duration_hours=3.0, duration_seconds=10800,
        start_fuel_level_l=55.0, end_fuel_level_l=40.0, calculated_consumption_l=15.0,
        status="COMPLETED", is_test=False,
    )
    long_test_flagged = GeneratorRun(
        generator_id=g.id, user_id=su.id,
        start_time=now_u - datetime.timedelta(hours=10),
        end_time=now_u - datetime.timedelta(hours=7),
        start_hours=94.0, end_hours=97.0, duration_hours=3.0, duration_seconds=10800,
        start_fuel_level_l=60.0, end_fuel_level_l=45.0, calculated_consumption_l=15.0,
        status="TEST", is_test=True,
    )
    db_session.add_all([long_run, long_test_flagged])
    await db_session.commit()

    with pytest.raises(HTTPException) as exc_tog:
        await toggle_run_test_flag(db_session, long_run.id, is_test=True, user_id=su.id)
    assert exc_tog.value.status_code == 400

    with pytest.raises(HTTPException) as exc_del:
        await delete_test_run(db_session, long_test_flagged.id, user_id=su.id)
    assert exc_del.value.status_code == 400

    clean = await cleanup_short_runs_as_test(db_session, su.id, generator_id=g.id, max_seconds=3600, delete_runs=True)
    assert clean["deleted_count"] == 0
    assert (await db_session.get(GeneratorRun, long_test_flagged.id)) is not None


@pytest.mark.asyncio
async def test_wizard_and_stop_precision(db_session):
    """МП: wizard blocks backward hours reset with history and diverged RUNNING row; stop preserves 4-decimal increment."""
    fac1, _ = await _get_or_create_two_facilities(db_session)
    su = (await db_session.execute(select(User).where(User.is_superadmin == True))).scalars().first()
    g = await _make_gen(db_session, fac1.id, serial="SN-WIZ", hours=100.0, tank=20.0, cap=50.0, nominal=5.0)
    await db_session.commit()

    run = await start_generator(db_session, g.id, su.id, skip_cooldown=True)
    stopped = await stop_generator(db_session, g.id, su.id, stop_data=GeneratorStopRequest(generator_id=g.id, end_hours=100.004))
    assert stopped.id == run.id
    assert stopped.duration_hours == pytest.approx(0.004, abs=1e-4)
    assert stopped.calculated_consumption_l == pytest.approx(0.02, abs=1e-3)

    with pytest.raises(HTTPException) as exc_wiz:
        await setup_generator_wizard(
            db_session,
            GeneratorWizardSetup(
                generator_id=g.id, facility_id=fac1.id, name="Gen", model="M", manufacturer="MF",
                serial_number="SN-WIZ", rated_power_kw=5.0, tank_capacity_l=50.0,
                nominal_consumption_l_per_h=5.0, initial_operating_hours=10.0,
                initial_fuel_tank_level_l=10.0,
            ),
            su.id,
        )
    assert exc_wiz.value.status_code == 400
    assert "зменшити мотогодини" in exc_wiz.value.detail

    # Diverged RUNNING row blocks wizard even if status == STOPPED
    r_div = GeneratorRun(
        generator_id=g.id, user_id=su.id,
        start_time=datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None),
        start_hours=100.004, status="RUNNING",
    )
    db_session.add(r_div)
    await db_session.commit()
    with pytest.raises(HTTPException) as exc_run:
        await setup_generator_wizard(
            db_session,
            GeneratorWizardSetup(
                generator_id=g.id, facility_id=fac1.id, name="Gen", model="M", manufacturer="MF",
                serial_number="SN-WIZ", rated_power_kw=5.0, tank_capacity_l=50.0,
                nominal_consumption_l_per_h=5.0, initial_operating_hours=100.004,
                initial_fuel_tank_level_l=10.0,
            ),
            su.id,
        )
    assert exc_run.value.status_code == 400
    assert "RUNNING" in exc_run.value.detail

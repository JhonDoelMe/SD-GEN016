import datetime
from decimal import Decimal
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from backend.app.models.canister import CanisterPool, CanisterTransaction
from backend.app.models.fuel import FuelStock
from backend.app.models.generator import Generator, GeneratorRun
from backend.app.models.user import User
from backend.app.services.generator_service import edit_run_times


async def _seed_gen_stock_pool(db_session, *, tank_l=55.0, cap_l=60.0, nominal=5.0, hours=100.0):
    gen = (await db_session.execute(select(Generator).order_by(Generator.id.asc()))).scalars().first()
    gen.fuel_tank_level_l = Decimal(str(tank_l))
    gen.tank_capacity_l = Decimal(str(cap_l))
    gen.nominal_consumption_l_per_h = Decimal(str(nominal))
    gen.current_operating_hours = Decimal(str(hours))
    gen.status = "STOPPED"
    gen.timezone = "Europe/Kyiv"

    stock = (
        await db_session.execute(
            select(FuelStock).where(FuelStock.facility_id == gen.facility_id, FuelStock.is_active == True)
        )
    ).scalars().first()
    if not stock:
        stock = FuelStock(
            name="Склад ПММ",
            fuel_type=gen.fuel_type,
            current_balance_l=Decimal("20.000"),
            is_active=True,
            facility_id=gen.facility_id,
        )
        db_session.add(stock)
        await db_session.flush()
    else:
        stock.fuel_type = gen.fuel_type
        stock.current_balance_l = Decimal("20.000")

    pool = CanisterPool(
        facility_id=gen.facility_id,
        stock_id=stock.id,
        name="Тестові каністри",
        fuel_type=gen.fuel_type,
        canister_volume_l=Decimal("20.00"),
        total_count=3,
        full_count=1,
        empty_count=2,
        away_refill_count=0,
        reserve_liters=Decimal("15.000"),
        is_active=True,
    )
    db_session.add(pool)
    await db_session.commit()
    await db_session.refresh(gen)
    await db_session.refresh(stock)
    await db_session.refresh(pool)
    return gen, stock, pool


@pytest.mark.asyncio
async def test_edit_run_times_blocked_during_work_hours_even_for_superadmin(db_session):
    gen, _, _ = await _seed_gen_stock_pool(db_session)
    su = (await db_session.execute(select(User).where(User.is_superadmin == True))).scalars().first()

    # Fixed daytime in Kyiv: 12:00 UTC = 14:00 Kyiv (inside 08:00-20:00)
    now_work = datetime.datetime(2026, 12, 7, 12, 0, 0)
    run = GeneratorRun(
        generator_id=gen.id,
        user_id=su.id,
        start_time=now_work - datetime.timedelta(hours=4),
        end_time=now_work - datetime.timedelta(hours=1),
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

    with pytest.raises(HTTPException) as exc:
        await edit_run_times(
            db=db_session,
            run_id=run.id,
            start_time=run.start_time,
            end_time=run.start_time + datetime.timedelta(hours=1),
            reason="Забув зупинити генератор",
            user=su,
            now_override_utc=now_work,
        )
    assert exc.value.status_code == 400
    assert "неробочий час" in exc.value.detail


@pytest.mark.asyncio
async def test_edit_run_times_shortens_shift_and_refunds_overflow_to_stock_and_canister_reserve(db_session):
    # Tank is almost full (55/60L -> only 5L free). Nominal = 5 L/h.
    # Run was 3h (15L burned), we shorten to 1h (5L burned) -> 10L refund!
    # Expected: +5L to tank (60L max), +5L overflow to stock (20 -> 25L) and canister reserve (15 + 5 = 20L -> promotes 1 empty canister to full, reserve -> 0L)!
    gen, stock, pool = await _seed_gen_stock_pool(db_session, tank_l=55.0, cap_l=60.0, nominal=5.0, hours=100.0)
    su = (await db_session.execute(select(User).where(User.is_superadmin == True))).scalars().first()

    # Fixed off-hours in Kyiv: 20:00 UTC = 22:00 Kyiv (outside 08:00-20:00)
    now_off = datetime.datetime(2026, 12, 7, 20, 0, 0)
    run = GeneratorRun(
        generator_id=gen.id,
        user_id=su.id,
        start_time=now_off - datetime.timedelta(hours=5),
        end_time=now_off - datetime.timedelta(hours=2),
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

    res = await edit_run_times(
        db=db_session,
        run_id=run.id,
        start_time=run.start_time,
        end_time=run.start_time + datetime.timedelta(hours=1),
        reason="Оператор забув натиснути Стоп",
        user=su,
        now_override_utc=now_off,
    )

    await db_session.refresh(gen)
    await db_session.refresh(stock)
    await db_session.refresh(pool)

    assert res["delta_hours"] == pytest.approx(-2.0, abs=1e-4)
    assert float(gen.current_operating_hours) == pytest.approx(98.0, abs=1e-4)
    assert float(gen.fuel_tank_level_l) == pytest.approx(60.0, abs=1e-3)
    assert res["overflow_to_stock_l"] == pytest.approx(5.0, abs=1e-3)
    assert float(stock.current_balance_l) == pytest.approx(25.0, abs=1e-3)
    assert res["canisters_promoted"] == 1
    assert pool.full_count == 2
    assert pool.empty_count == 1
    assert float(pool.reserve_liters) == pytest.approx(0.0, abs=1e-3)

    tx = (
        await db_session.execute(
            select(CanisterTransaction).where(CanisterTransaction.operation == "RUN_EDIT_REFUND")
        )
    ).scalars().first()
    assert tx is not None
    assert float(tx.liters_delta) == pytest.approx(5.0, abs=1e-3)


@pytest.mark.asyncio
async def test_edit_run_times_48h_window_and_overlap_and_operator_forbidden(client, db_session, operator_auth):
    gen, _, _ = await _seed_gen_stock_pool(db_session)
    su = (await db_session.execute(select(User).where(User.is_superadmin == True))).scalars().first()
    now_off = datetime.datetime(2026, 12, 7, 20, 0, 0)

    # 1. Run older than 48h -> rejected
    old_run = GeneratorRun(
        generator_id=gen.id,
        user_id=su.id,
        start_time=now_off - datetime.timedelta(hours=55),
        end_time=now_off - datetime.timedelta(hours=50),
        start_hours=90.0,
        end_hours=95.0,
        duration_hours=5.0,
        duration_seconds=18000,
        calculated_consumption_l=25.0,
        status="COMPLETED",
        is_test=False,
    )
    # 2. Two recent runs for overlap check
    run_a = GeneratorRun(
        generator_id=gen.id,
        user_id=su.id,
        start_time=now_off - datetime.timedelta(hours=10),
        end_time=now_off - datetime.timedelta(hours=8),
        start_hours=95.0,
        end_hours=97.0,
        duration_hours=2.0,
        duration_seconds=7200,
        calculated_consumption_l=10.0,
        status="COMPLETED",
        is_test=False,
    )
    run_b = GeneratorRun(
        generator_id=gen.id,
        user_id=su.id,
        start_time=now_off - datetime.timedelta(hours=6),
        end_time=now_off - datetime.timedelta(hours=4),
        start_hours=97.0,
        end_hours=99.0,
        duration_hours=2.0,
        duration_seconds=7200,
        calculated_consumption_l=10.0,
        status="COMPLETED",
        is_test=False,
    )
    db_session.add_all([old_run, run_a, run_b])
    await db_session.commit()

    with pytest.raises(HTTPException) as exc_old:
        await edit_run_times(
            db=db_session,
            run_id=old_run.id,
            start_time=old_run.start_time,
            end_time=old_run.start_time + datetime.timedelta(hours=1),
            reason="Стара зміна",
            user=su,
            now_override_utc=now_off,
        )
    assert exc_old.value.status_code == 400
    assert "48 годин" in exc_old.value.detail

    # Overlap with run_b -> 409 Conflict
    with pytest.raises(HTTPException) as exc_ov:
        await edit_run_times(
            db=db_session,
            run_id=run_a.id,
            start_time=run_a.start_time.replace(tzinfo=datetime.timezone.utc),
            end_time=(run_b.start_time + datetime.timedelta(minutes=30)).replace(tzinfo=datetime.timezone.utc),
            reason="Накладання на сусідню зміну",
            user=su,
            now_override_utc=now_off,
        )
    assert exc_ov.value.status_code == 409

    # Operator HTTP call -> 403 Forbidden
    op_res = await client.patch(
        f"/api/v1/generator/runs/{run_b.id}/times",
        json={
            "start_time": run_b.start_time.isoformat(),
            "end_time": (run_b.start_time + datetime.timedelta(hours=1)).isoformat(),
            "reason": "Оператор не має прав",
        },
        headers=operator_auth,
    )
    assert op_res.status_code == 403

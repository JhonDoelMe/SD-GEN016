import asyncio
from decimal import Decimal
from unittest.mock import patch
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.app.models.canister import CanisterPool, CanisterTransaction
from backend.app.models.facility import Facility
from backend.app.models.fuel import FuelReceipt, FuelStock, FuelTransfer
from backend.app.models.generator import Generator
from backend.app.models.user import User
from backend.app.schemas.fuel import (
    CanisterDispatchRequest,
    CanisterPoolCreate,
    CanisterPoolUpdate,
    CanisterReceiveRequest,
    FuelReceiptCreate,
    FuelReceiptUpdate,
    FuelStockCreate,
    FuelStockUpdate,
    FuelTransferCreate,
)
from backend.app.services.canister_service import (
    create_canister_pool,
    dispatch_canisters,
    receive_canisters,
    sync_stock_balance_from_pools,
)
from backend.app.services.fuel_service import (
    add_fuel_receipt,
    delete_fuel_stock,
    to_liters,
    transfer_fuel_to_tank,
    update_fuel_receipt,
    update_fuel_stock,
)
from backend.app.services.idempotency_service import run_idempotent_endpoint


async def _seed_two_facs(db_session):
    facs = (await db_session.execute(select(Facility).order_by(Facility.id.asc()))).scalars().all()
    if len(facs) >= 2:
        f1, f2 = facs[0], facs[1]
    else:
        f1 = facs[0]
        f2 = Facility(name="Об'єкт 2 (ТЗ5)", city="Львів")
        db_session.add(f2)
        await db_session.flush()
    s1 = FuelStock(facility_id=f1.id, name="Склад 1 А-95", fuel_type="А-95", current_balance_l=Decimal("100.000"), is_active=True)
    s2 = FuelStock(facility_id=f2.id, name="Склад 2 А-95", fuel_type="А-95", current_balance_l=Decimal("50.000"), is_active=True)
    db_session.add_all([s1, s2])
    await db_session.flush()
    g1 = Generator(
        facility_id=f1.id, name="G1", model="M", manufacturer="MF", serial_number="TZ5-SN-1",
        rated_power_kw=5.0, tank_capacity_l=100.0, fuel_type="А-95", nominal_consumption_l_per_h=2.0,
        current_operating_hours=0.0, fuel_tank_level_l=0.0, status="STOPPED", is_configured=True, is_active=True,
    )
    g2 = Generator(
        facility_id=f2.id, name="G2", model="M", manufacturer="MF", serial_number="TZ5-SN-2",
        rated_power_kw=5.0, tank_capacity_l=100.0, fuel_type="А-95", nominal_consumption_l_per_h=2.0,
        current_operating_hours=0.0, fuel_tank_level_l=0.0, status="STOPPED", is_configured=True, is_active=True,
    )
    db_session.add_all([g1, g2])
    await db_session.flush()
    su = (await db_session.execute(select(User).where(User.is_superadmin == True))).scalars().first()
    await db_session.commit()
    return f1, f2, s1, s2, g1, g2, su


@pytest.mark.asyncio
async def test_k1_cross_facility_idempotency_key_rejected_receipt_and_transfer(db_session):
    f1, f2, s1, s2, g1, g2, su = await _seed_two_facs(db_session)

    await add_fuel_receipt(
        db_session,
        FuelReceiptCreate(
            facility_id=f1.id, stock_id=s1.id, fuel_type="А-95",
            liters=10.0, cost_total=580.0, driver_name="Драйвер", receipt_number="R-1",
            idempotency_key="TZ5-SHARED-REC",
        ),
        su.id,
    )
    with pytest.raises(HTTPException) as exc_r:
        await add_fuel_receipt(
            db_session,
            FuelReceiptCreate(
                facility_id=f2.id, stock_id=s2.id, fuel_type="А-95",
                liters=10.0, cost_total=580.0, driver_name="Драйвер", receipt_number="R-2",
                idempotency_key="TZ5-SHARED-REC",
            ),
            su.id,
        )
    assert exc_r.value.status_code == 409

    await transfer_fuel_to_tank(
        db_session,
        FuelTransferCreate(facility_id=f1.id, stock_id=s1.id, generator_id=g1.id, liters=10.0, idempotency_key="TZ5-SHARED-TR"),
        su.id,
    )
    with pytest.raises(HTTPException) as exc_t:
        await transfer_fuel_to_tank(
            db_session,
            FuelTransferCreate(facility_id=f2.id, stock_id=s2.id, generator_id=g2.id, liters=10.0, idempotency_key="TZ5-SHARED-TR"),
            su.id,
        )
    assert exc_t.value.status_code == 409


@pytest.mark.asyncio
async def test_k1_integrity_error_handled_in_receipt_and_transfer(db_session):
    f1, _, s1, _, g1, _, su = await _seed_two_facs(db_session)
    f1_id, s1_id, g1_id, su_id = f1.id, s1.id, g1.id, su.id
    orig_flush = db_session.flush

    state = {"hit": False}
    async def fail_once(*args, **kwargs):
        if not state["hit"]:
            state["hit"] = True
            raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed"))
        return await orig_flush(*args, **kwargs)

    with patch.object(db_session, "flush", side_effect=fail_once):
        with pytest.raises(HTTPException) as exc:
            await add_fuel_receipt(
                db_session,
                FuelReceiptCreate(
                    facility_id=f1_id, stock_id=s1_id, fuel_type="А-95",
                    liters=10.0, cost_total=580.0, driver_name="Драйвер", receipt_number="RACE-1",
                    idempotency_key="TZ5-RACE-REC",
                ),
                su_id,
            )
    assert exc.value.status_code == 409

    state["hit"] = False
    with patch.object(db_session, "flush", side_effect=fail_once):
        with pytest.raises(HTTPException) as exc_tr:
            await transfer_fuel_to_tank(
                db_session,
                FuelTransferCreate(facility_id=f1_id, stock_id=s1_id, generator_id=g1_id, liters=5.0, idempotency_key="TZ5-RACE-TR"),
                su_id,
            )
    assert exc_tr.value.status_code == 409


@pytest.mark.asyncio
async def test_k2_receive_canisters_rejects_reused_direct_receipt_key(db_session):
    f1, f2, s1, s2, _, _, su = await _seed_two_facs(db_session)
    s2.current_balance_l = Decimal("0.000")
    await db_session.commit()

    await add_fuel_receipt(
        db_session,
        FuelReceiptCreate(
            facility_id=f1.id, stock_id=s1.id, fuel_type="А-95",
            liters=10.0, cost_total=580.0, driver_name="Драйвер", receipt_number="DIR-KEY-1",
            idempotency_key="TZ5-DIR-KEY",
        ),
        su.id,
    )
    pool = await create_canister_pool(
        db_session,
        CanisterPoolCreate(
            facility_id=f2.id, stock_id=s2.id, name="Каністри F2",
            canister_volume_l=20.0, full_count=0, empty_count=5, away_refill_count=0, reserve_liters=0.0,
        ),
        su.id,
    )

    with pytest.raises(HTTPException) as exc:
        await receive_canisters(
            db_session, pool.id,
            CanisterReceiveRequest(count=5, source="empty", create_receipt=True, driver_name="Драйвер", idempotency_key="TZ5-DIR-KEY"),
            su.id,
        )
    assert exc.value.status_code == 409
    await db_session.refresh(pool)
    await db_session.refresh(s2)
    assert pool.full_count == 0
    assert float(s2.current_balance_l) == 0.0


@pytest.mark.asyncio
async def test_k3_atomic_idempotency_prevents_double_dispatch_and_missing_greenlet(db_session):
    """К-3: atomic _auto_commit=False + cached user_id rolls back duplicate mutation and replays cleanly."""
    f1, _, s1, _, _, _, su = await _seed_two_facs(db_session)
    s1.current_balance_l = Decimal("0.000")
    await db_session.commit()
    pool = await create_canister_pool(
        db_session,
        CanisterPoolCreate(
            facility_id=f1.id, stock_id=s1.id, name="Каністри IDEM",
            canister_volume_l=20.0, full_count=0, empty_count=4, away_refill_count=0, reserve_liters=0.0,
        ),
        su.id,
    )
    req = CanisterDispatchRequest(count=1, comment="once", idempotency_key="TZ5-ATOMIC-DISP")

    async def _exec():
        p = await dispatch_canisters(db_session, pool.id, req, su.id, _auto_commit=False)
        return {"id": p.id, "away": p.away_refill_count, "empty": p.empty_count}

    r1 = await run_idempotent_endpoint(db_session, None, su, f"/fuel/canisters/{pool.id}/dispatch", req, 200, _exec)
    assert r1["away"] == 1
    assert r1["empty"] == 3

    r2 = await run_idempotent_endpoint(db_session, None, su, f"/fuel/canisters/{pool.id}/dispatch", req, 200, _exec)
    assert r2.status_code == 200
    assert r2.headers.get("X-Idempotency-Replayed") == "true"

    await db_session.refresh(pool)
    assert pool.away_refill_count == 1
    assert pool.empty_count == 3


@pytest.mark.asyncio
async def test_k4_delete_fuel_stock_fuel_type_canister_sync_and_inactive_pool_history(db_session):
    f_new = Facility(name="Об'єкт К4", city="Одеса")
    db_session.add(f_new)
    await db_session.flush()
    su = (await db_session.execute(select(User).where(User.is_superadmin == True))).scalars().first()

    st_petrol = FuelStock(facility_id=f_new.id, name="Бензин", fuel_type="А-95", current_balance_l=Decimal("50.000"), is_active=True)
    st_diesel = FuelStock(facility_id=f_new.id, name="Дизель", fuel_type="ДП", current_balance_l=Decimal("0.000"), is_active=True)
    db_session.add_all([st_petrol, st_diesel])
    await db_session.commit()

    # 1. Cannot merge petrol balance into diesel stock
    with pytest.raises(HTTPException) as exc_mix:
        await delete_fuel_stock(db_session, st_petrol.id, su.id)
    assert exc_mix.value.status_code == 400
    assert "сумісним типом пального" in exc_mix.value.detail

    # 2. Compatible alt_stock WITH CanisterPool keeps stock & canisters synced
    st_petrol_2 = FuelStock(facility_id=f_new.id, name="Бензин 2", fuel_type="А-95", current_balance_l=Decimal("0.000"), is_active=True)
    db_session.add(st_petrol_2)
    await db_session.flush()
    pool_2 = CanisterPool(
        facility_id=f_new.id, stock_id=st_petrol_2.id, name="Каністри 2", fuel_type="А-95",
        canister_volume_l=Decimal("20.00"), total_count=5, full_count=0, empty_count=5,
        away_refill_count=0, reserve_liters=Decimal("0.000"), is_active=True,
    )
    db_session.add(pool_2)
    await db_session.commit()

    await delete_fuel_stock(db_session, st_petrol.id, su.id)
    await db_session.refresh(st_petrol_2)
    await db_session.refresh(pool_2)
    assert float(st_petrol_2.current_balance_l) == pytest.approx(50.0)
    assert pool_2.full_count == 2
    assert float(pool_2.reserve_liters) == pytest.approx(10.0)
    await sync_stock_balance_from_pools(db_session, st_petrol_2)
    assert float(st_petrol_2.current_balance_l) == pytest.approx(50.0)

    # 3. Empty stock with INACTIVE CanisterPool + CanisterTransaction is soft-archived, NOT cascaded
    st_inact = FuelStock(facility_id=f_new.id, name="Архів-пул склад", fuel_type="А-95", current_balance_l=Decimal("0.000"), is_active=True)
    db_session.add(st_inact)
    await db_session.flush()
    inact_pool = CanisterPool(
        facility_id=f_new.id, stock_id=st_inact.id, name="Старий пул", fuel_type="А-95",
        canister_volume_l=Decimal("20.00"), total_count=2, full_count=0, empty_count=2,
        away_refill_count=0, reserve_liters=Decimal("0.000"), is_active=False,
    )
    db_session.add(inact_pool)
    await db_session.flush()
    tx = CanisterTransaction(
        facility_id=f_new.id, pool_id=inact_pool.id, user_id=su.id, operation="TEST_HIST",
        count=1, liters_delta=Decimal("20.000"), used_from_reserve_l=Decimal("0.000"),
        full_before=0, full_after=1, empty_before=2, empty_after=1, away_before=0, away_after=0,
        reserve_before=Decimal("0.000"), reserve_after=Decimal("0.000"),
    )
    db_session.add(tx)
    await db_session.commit()

    await delete_fuel_stock(db_session, st_inact.id, su.id)
    await db_session.refresh(st_inact)
    assert st_inact.is_active is False
    assert (await db_session.get(CanisterPool, inact_pool.id)) is not None
    assert (await db_session.get(CanisterTransaction, tx.id)) is not None

    # 4. Deleting already-archived stock is rejected
    with pytest.raises(HTTPException) as exc_arch:
        await delete_fuel_stock(db_session, st_inact.id, su.id)
    assert exc_arch.value.status_code == 400


@pytest.mark.asyncio
async def test_k5_k6_k7_and_archived_generator_transfer(db_session):
    f1, f2, s1, s2, g1, _, su = await _seed_two_facs(db_session)

    # К-5: cannot move empty stock with linked CanisterPool to another facility
    st_empty = FuelStock(facility_id=f1.id, name="Empty linked", fuel_type="А-95", current_balance_l=Decimal("0.000"), is_active=True)
    db_session.add(st_empty)
    await db_session.flush()
    db_session.add(
        CanisterPool(
            facility_id=f1.id, stock_id=st_empty.id, name="Linked pool", fuel_type="А-95",
            canister_volume_l=Decimal("20.00"), total_count=2, full_count=0, empty_count=2,
            away_refill_count=0, reserve_liters=Decimal("0.000"), is_active=True,
        )
    )
    await db_session.commit()
    with pytest.raises(HTTPException) as exc_mv:
        await update_fuel_stock(db_session, st_empty.id, FuelStockUpdate(facility_id=f2.id), su.id)
    assert exc_mv.value.status_code == 400

    # К-6: update_fuel_receipt force_confirm requires fuel:receipt:override or admin
    rec = await add_fuel_receipt(
        db_session,
        FuelReceiptCreate(
            facility_id=f1.id, stock_id=s1.id, fuel_type="А-95",
            liters=10.0, cost_total=580.0, driver_name="Драйвер", receipt_number="OVR-K6",
        ),
        su.id,
    )
    with pytest.raises(HTTPException) as exc_ovr:
        await update_fuel_receipt(
            db_session, rec.id,
            FuelReceiptUpdate(liters=10.0, cost_total=50.0, edit_reason="Anomalous price", force_confirm=True),
            user_id=su.id,
            user_permissions=[],
            is_admin=False,
        )
    assert exc_ovr.value.status_code == 403

    ok_ovr = await update_fuel_receipt(
        db_session, rec.id,
        FuelReceiptUpdate(liters=10.0, cost_total=50.0, edit_reason="Admin override", force_confirm=True),
        user_id=su.id,
        user_permissions=["fuel:receipt:override"],
        is_admin=False,
    )
    assert float(ok_ovr.price_per_liter) == pytest.approx(5.0)

    # К-7: schemas reject Infinity and to_liters rejects non-finite values
    for bad_fn in (
        lambda: FuelReceiptCreate(liters=float("inf"), driver_name="AA", receipt_number="1"),
        lambda: FuelReceiptCreate(liters=10.0, cost_total=float("inf"), driver_name="AA", receipt_number="1"),
        lambda: FuelStockCreate(facility_id=f1.id, name="XX", initial_balance_l=float("inf")),
        lambda: FuelTransferCreate(liters=float("inf")),
        lambda: CanisterPoolUpdate(reserve_liters=float("inf")),
    ):
        with pytest.raises(ValidationError):
            bad_fn()
    with pytest.raises(HTTPException) as exc_inf:
        to_liters(float("inf"))
    assert exc_inf.value.status_code == 400

    # МП: transfer to ARCHIVED generator rejected
    g1.is_active = False
    g1.status = "ARCHIVED"
    await db_session.commit()
    with pytest.raises(HTTPException) as exc_tr_arch:
        await transfer_fuel_to_tank(
            db_session,
            FuelTransferCreate(facility_id=f1.id, stock_id=s1.id, generator_id=g1.id, liters=5.0),
            su.id,
        )
    assert exc_tr_arch.value.status_code == 400

# -*- coding: utf-8 -*-
"""Regression tests for safe facility archiving (TZ-3 Variant A) preserving accounting history."""

import pytest
from sqlalchemy import select

from backend.app.models.canister import CanisterPool, CanisterTransaction
from backend.app.models.facility import Facility
from backend.app.models.fuel import FuelReceipt, FuelStock, FuelTransfer
from backend.app.models.generator import Generator


@pytest.mark.asyncio
async def test_delete_facility_with_history_returns_409_or_archives_safely(client, db_session, superadmin_auth):
    # Create a second facility with stock, generator, receipt, transfer, canister pool + transaction
    f2_res = await client.post(
        "/api/v1/facilities",
        headers=superadmin_auth,
        json={"name": "Архівний Об'єкт ТЗ-3", "address": "вул. Тестова, 1"},
    )
    assert f2_res.status_code == 201
    f2_id = f2_res.json()["id"]

    stock = (
        await db_session.execute(select(FuelStock).where(FuelStock.facility_id == f2_id))
    ).scalars().first()
    assert stock is not None

    gen = Generator(
        facility_id=f2_id,
        name="Gen-Archive-1",
        model="Honda",
        manufacturer="Honda",
        serial_number="ARC-001",
        status="STOPPED",
        fuel_type="А-95",
        current_operating_hours=10.0,
        fuel_tank_level_l=5.0,
        tank_capacity_l=20.0,
    )
    db_session.add(gen)
    await db_session.flush()

    receipt = FuelReceipt(
        facility_id=f2_id,
        stock_id=stock.id,
        user_id=1,
        fuel_type="А-95",
        liters=20.0,
        cost_total=1100.0,
        price_per_liter=55.0,
        driver_name="Водій Тест",
        receipt_number="ARC-RCP-1",
    )
    transfer = FuelTransfer(
        facility_id=f2_id,
        stock_id=stock.id,
        generator_id=gen.id,
        user_id=1,
        liters=5.0,
        source_balance_before=20.0,
        source_balance_after=15.0,
        tank_balance_before=0.0,
        tank_balance_after=5.0,
    )
    pool = CanisterPool(facility_id=f2_id, stock_id=stock.id, name="Каністри ТЗ-3", fuel_type="А-95", total_count=2, full_count=1, empty_count=1)
    db_session.add_all([receipt, transfer, pool])
    await db_session.flush()
    tx = CanisterTransaction(facility_id=f2_id, pool_id=pool.id, user_id=1, operation="RECEIVE", count=1, liters_delta=20.0)
    db_session.add(tx)
    await db_session.commit()

    # 1. cascade=False blocked cleanly with 400 (generators exist)
    r_no_cas = await client.delete(f"/api/v1/facilities/{f2_id}?cascade=false", headers=superadmin_auth)
    assert r_no_cas.status_code == 400

    # 2. cascade=True safely archives instead of crashing with IntegrityError or deleting history
    r_arch = await client.delete(f"/api/v1/facilities/{f2_id}?cascade=true", headers=superadmin_auth)
    assert r_arch.status_code == 200
    assert r_arch.json()["archived"] is True

    # Verify history is 100% preserved and resources are deactivated
    await db_session.refresh(stock)
    await db_session.refresh(gen)
    await db_session.refresh(pool)
    assert stock.is_active is False
    assert gen.is_active is False
    assert gen.archived_at is not None
    assert pool.is_active is False
    assert (await db_session.get(FuelReceipt, receipt.id)) is not None
    assert (await db_session.get(FuelTransfer, transfer.id)) is not None
    assert (await db_session.get(CanisterTransaction, tx.id)) is not None
    assert (await db_session.get(Facility, f2_id)) is not None


@pytest.mark.asyncio
async def test_delete_facility_without_generators_but_with_receipt_returns_409(client, db_session, superadmin_auth):
    f3_res = await client.post(
        "/api/v1/facilities",
        headers=superadmin_auth,
        json={"name": "Об'єкт Чеки ТЗ-3"},
    )
    assert f3_res.status_code == 201
    f3_id = f3_res.json()["id"]
    stock = (
        await db_session.execute(select(FuelStock).where(FuelStock.facility_id == f3_id))
    ).scalars().first()
    db_session.add(FuelReceipt(
        facility_id=f3_id,
        stock_id=stock.id,
        user_id=1,
        fuel_type="А-95",
        liters=10.0,
        cost_total=550.0,
        price_per_liter=55.0,
        driver_name="D",
        receipt_number="ARC-RCP-2",
    ))
    await db_session.commit()

    # Must NOT throw IntegrityError 500 -> returns clean 409 Conflict
    r_409 = await client.delete(f"/api/v1/facilities/{f3_id}?cascade=false", headers=superadmin_auth)
    assert r_409.status_code == 409
    assert "історію обліку" in r_409.json()["detail"]

    # With cascade=true -> safely archived
    r_ok = await client.delete(f"/api/v1/facilities/{f3_id}?cascade=true", headers=superadmin_auth)
    assert r_ok.status_code == 200
    assert r_ok.json()["archived"] is True

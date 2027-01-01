import datetime
import io
from unittest.mock import patch

import openpyxl
import pytest
from sqlalchemy import select

from backend.app.models.facility import Facility
from backend.app.models.fuel import FuelReceipt, FuelStock
from backend.app.models.generator import Generator, GeneratorRun
from backend.app.models.issued_report import IssuedReport
from backend.app.models.measurement import FuelMeasurement
from backend.app.services.pdf_report_service import generate_signed_pdf_report
from backend.app.services.pdf_signing_service import ReportUidCollisionError, sign_and_register_pdf
from backend.app.services.report_service import parse_report_dt


def _capture_drawn_tables(monkeypatch):
    """Capture rows passed into OperationalReportPDF.draw_table for exact Unicode assertions."""
    from backend.app.services.pdf_report_service import OperationalReportPDF

    captured = []
    orig = OperationalReportPDF.draw_table

    def spy(self, headers, widths, aligns, rows, *args, **kwargs):
        captured.append({"headers": list(headers), "rows": [list(r) for r in rows]})
        return orig(self, headers, widths, aligns, rows, *args, **kwargs)

    monkeypatch.setattr(OperationalReportPDF, "draw_table", spy)
    return captured


async def _seed_two_facilities(db_session):
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    f1 = (await db_session.execute(select(Facility).where(Facility.id == 1))).scalar_one()
    f2 = Facility(name="Об'єкт 2 (Львів)", address="вул. Городоцька, 2", timezone="Europe/Kyiv")
    db_session.add(f2)
    await db_session.flush()

    g1 = (await db_session.execute(select(Generator).where(Generator.facility_id == f1.id))).scalars().first()
    if g1 is None:
        g1 = Generator(
            facility_id=f1.id,
            name="Ген Київ-1",
            model="M1",
            manufacturer="H",
            serial_number="SN-K1",
            rated_power_kw=5.0,
            tank_capacity_l=30.0,
            fuel_type="А-95",
            nominal_consumption_l_per_h=2.0,
            current_operating_hours=10.0,
            fuel_tank_level_l=20.0,
            status="STOPPED",
        )
        db_session.add(g1)
        await db_session.flush()

    g2 = Generator(
        facility_id=f2.id,
        name="Ген Львів-2",
        model="M2",
        manufacturer="H",
        serial_number="SN-L2",
        rated_power_kw=6.0,
        tank_capacity_l=30.0,
        fuel_type="А-95",
        nominal_consumption_l_per_h=2.0,
        current_operating_hours=20.0,
        fuel_tank_level_l=15.0,
        status="STOPPED",
    )
    db_session.add(g2)
    await db_session.flush()

    s1 = (await db_session.execute(select(FuelStock).where(FuelStock.facility_id == f1.id))).scalars().first()
    if s1 is None:
        s1 = FuelStock(facility_id=f1.id, name="Склад Київ", fuel_type="А-95", current_balance_l=100.0, is_active=True)
        db_session.add(s1)
        await db_session.flush()
    else:
        s1.current_balance_l = 100.0

    s2 = FuelStock(facility_id=f2.id, name="Склад Львів", fuel_type="А-95", current_balance_l=200.0, is_active=True)
    db_session.add(s2)
    await db_session.flush()

    db_session.add_all([
        GeneratorRun(
            generator_id=g1.id,
            user_id=1,
            start_time=now - datetime.timedelta(days=2, hours=2),
            end_time=now - datetime.timedelta(days=2),
            duration_seconds=7200,
            duration_hours=2.0,
            start_hours=8.0,
            end_hours=10.0,
            calculated_consumption_l=4.0,
            status="COMPLETED",
            is_test=False,
        ),
        GeneratorRun(
            generator_id=g2.id,
            user_id=1,
            start_time=now - datetime.timedelta(days=1, hours=5),
            end_time=now - datetime.timedelta(days=1),
            duration_seconds=18000,
            duration_hours=5.0,
            start_hours=15.0,
            end_hours=20.0,
            calculated_consumption_l=10.0,
            status="COMPLETED",
            is_test=False,
        ),
        FuelReceipt(
            facility_id=f1.id,
            stock_id=s1.id,
            user_id=1,
            liters=100.0,
            cost_total=5500.0,
            price_per_liter=55.0,
            receipt_number="CHK-KYIV-1",
            driver_name="Водій 1",
            fuel_type="А-95",
            created_at=now - datetime.timedelta(days=3),
        ),
        FuelReceipt(
            facility_id=f2.id,
            stock_id=s2.id,
            user_id=1,
            liters=200.0,
            cost_total=11000.0,
            price_per_liter=55.0,
            receipt_number="CHK-LVIV-2",
            driver_name="Водій 2",
            fuel_type="А-95",
            created_at=now - datetime.timedelta(days=4),
        ),
    ])
    await db_session.commit()
    return f1, f2, g1, g2, s1, s2


@pytest.mark.asyncio
async def test_k1_all_facilities_export_aggregates_all_sites(client, superadmin_auth, db_session, monkeypatch):
    _f1, _f2, _g1, _g2, _s1, _s2 = await _seed_two_facilities(db_session)

    # JSON summary
    sum_res = await client.get("/api/v1/reports/summary", headers=superadmin_auth)
    assert sum_res.status_code == 200
    s_data = sum_res.json()
    assert s_data["facility_name"] == "Усі об'єкти"
    assert s_data["total_runs_count"] == 2
    assert s_data["total_operating_hours"] == 7.0
    assert s_data["total_fuel_received_l"] == 300.0
    assert s_data["current_stock_balance_l"] == 300.0

    # Excel export
    xls_res = await client.get("/api/v1/reports/export-excel", headers=superadmin_auth)
    assert xls_res.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(xls_res.content))
    ws1_text = " ".join(str(c.value) for row in wb["Загальний звіт"].iter_rows() for c in row if c.value is not None)
    ws3_text = " ".join(str(c.value) for row in wb["Рух палива та Склад ПММ"].iter_rows() for c in row if c.value is not None)
    assert "Усі об'єкти" in ws1_text
    assert "CHK-KYIV-1" in ws3_text
    assert "CHK-LVIV-2" in ws3_text

    # PDF export & IssuedReport metadata (capture tables rendered into PDF)
    captured = _capture_drawn_tables(monkeypatch)
    pdf_res = await client.get("/api/v1/reports/export-pdf", headers=superadmin_auth)
    assert pdf_res.status_code == 200
    assert pdf_res.content.startswith(b"%PDF-")
    assert pdf_res.headers.get("x-report-signed") in ("pades", "sha256-only")
    uid = pdf_res.headers["x-report-uid"]
    ir = (await db_session.execute(select(IssuedReport).where(IssuedReport.report_uid == uid))).scalar_one()
    assert ir.facility_id is None
    assert ir.facility_name == "Усі об'єкти"
    all_pdf_cells = " ".join(cell for tbl in captured for row in tbl["rows"] for cell in row)
    assert "CHK-KYIV-1" in all_pdf_cells
    assert "CHK-LVIV-2" in all_pdf_cells


@pytest.mark.asyncio
async def test_k1_single_generator_systemwide_does_not_hide_generatorless_facility(
    client, superadmin_auth, db_session
):
    f1 = (await db_session.execute(select(Facility).where(Facility.id == 1))).scalar_one()
    # Add a second facility with NO generators, only a warehouse and receipt
    f_empty = Facility(name="Склад-хаб Одеса", address="вул. Морська, 1", timezone="Europe/Kyiv")
    db_session.add(f_empty)
    await db_session.flush()
    s_empty = FuelStock(facility_id=f_empty.id, name="Склад Одеса", fuel_type="А-95", current_balance_l=77.0, is_active=True)
    db_session.add(s_empty)
    await db_session.flush()
    db_session.add(FuelReceipt(
        facility_id=f_empty.id,
        stock_id=s_empty.id,
        user_id=1,
        liters=77.0,
        cost_total=4235.0,
        price_per_liter=55.0,
        receipt_number="CHK-ODESA-77",
        driver_name="Водій О",
        fuel_type="А-95",
        created_at=datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(days=1),
    ))
    await db_session.commit()

    sum_res = await client.get("/api/v1/reports/summary", headers=superadmin_auth)
    assert sum_res.status_code == 200
    data = sum_res.json()
    assert data["facility_name"] == "Усі об'єкти"
    assert data["total_fuel_received_l"] >= 77.0
    assert any(r["receipt_number"] == "CHK-ODESA-77" for r in data["fuel_receipts"])


@pytest.mark.asyncio
async def test_k2_contradictory_facility_and_generator_rejected(client, superadmin_auth, db_session):
    f1, _f2, _g1, g2, _s1, _s2 = await _seed_two_facilities(db_session)
    for path in ("/api/v1/reports/summary", "/api/v1/reports/export-excel", "/api/v1/reports/export-pdf"):
        res = await client.get(f"{path}?facility_id={f1.id}&generator_id={g2.id}", headers=superadmin_auth)
        assert res.status_code == 400, f"Expected 400 for {path}, got {res.status_code}"


@pytest.mark.asyncio
async def test_k3_parse_report_dt_validation_and_timezone_consistency(client, superadmin_auth):
    # Invalid dates return HTTP 400 instead of silent fallback
    for bad in ("not-a-date", "2026-13-45"):
        res = await client.get(f"/api/v1/reports/summary?start_date={bad}", headers=superadmin_auth)
        assert res.status_code == 400

    # start_date > end_date returns HTTP 400 across reports & audit export
    for path in (
        "/api/v1/reports/summary",
        "/api/v1/reports/export-excel",
        "/api/v1/reports/export-pdf",
        "/api/v1/audit/export-excel",
    ):
        res = await client.get(f"{path}?start_date=2027-01-10&end_date=2026-12-01", headers=superadmin_auth)
        assert res.status_code == 400, f"Expected 400 for inverted range on {path}, got {res.status_code}"

    # Naive date-only and naive datetime-with-time both use facility TZ (no 2h/3h shift)
    d_only = parse_report_dt("2026-12-01", is_end=False)
    d_time = parse_report_dt("2026-12-01T00:00:00", is_end=False)
    assert d_only == d_time


@pytest.mark.asyncio
async def test_k4_running_session_excluded_from_kpi_and_tables(client, superadmin_auth, db_session):
    f1, _f2, g1, _g2, _s1, _s2 = await _seed_two_facilities(db_session)
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    db_session.add(GeneratorRun(
        generator_id=g1.id,
        user_id=1,
        start_time=now - datetime.timedelta(minutes=30),
        end_time=None,
        duration_seconds=None,
        duration_hours=None,
        start_hours=10.0,
        end_hours=None,
        calculated_consumption_l=0.0,
        status="RUNNING",
        is_test=False,
    ))
    await db_session.commit()

    sum_res = await client.get(f"/api/v1/reports/summary?facility_id={f1.id}", headers=superadmin_auth)
    assert sum_res.status_code == 200
    assert sum_res.json()["total_runs_count"] == 1

    xls_res = await client.get(f"/api/v1/reports/export-excel?facility_id={f1.id}", headers=superadmin_auth)
    assert xls_res.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(xls_res.content))
    ws2_statuses = [
        wb["Звіт по днях"].cell(row=r, column=15).value
        for r in range(2, wb["Звіт по днях"].max_row)
    ]
    assert "Завершено" in ws2_statuses
    assert "В роботі" not in ws2_statuses

    pdf_res = await client.get(f"/api/v1/reports/export-pdf?facility_id={f1.id}", headers=superadmin_auth)
    assert pdf_res.status_code == 200
    uid = pdf_res.headers["x-report-uid"]
    ir = (await db_session.execute(select(IssuedReport).where(IssuedReport.report_uid == uid))).scalar_one()
    import json
    assert json.loads(ir.summary_json)["runs_count"] == 1


@pytest.mark.asyncio
async def test_public_verify_hides_login_and_financial_cost(client, superadmin_auth, db_session):
    _f1, _f2, _g1, _g2, _s1, _s2 = await _seed_two_facilities(db_session)
    pdf_res = await client.get("/api/v1/reports/export-pdf", headers=superadmin_auth)
    assert pdf_res.status_code == 200
    uid = pdf_res.headers["x-report-uid"]

    ver_res = await client.get(f"/api/v1/reports/verify/{uid}")
    assert ver_res.status_code == 200
    rep = ver_res.json()["report"]
    assert "(" not in rep["issued_by"]
    assert "superadmin" not in rep["issued_by"].lower()
    assert "total_fuel_cost_uah" not in rep["summary"]
    assert "runs_count" in rep["summary"]


@pytest.mark.asyncio
async def test_pdf_section2_includes_non_run_fuel_days_and_section6_no_limit_100(db_session, monkeypatch):
    f1, _f2, g1, _g2, s1, _s2 = await _seed_two_facilities(db_session)
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    # Add 105 approved measurements (must NOT be truncated at 100 in PDF)
    for i in range(105):
        db_session.add(FuelMeasurement(
            generator_id=g1.id,
            facility_id=f1.id,
            status="APPROVED",
            statement_number=f"INV-BULK-{i+1:03d}",
            start_tank_level_l=20.0,
            start_operating_hours=10.0,
            total_fuel_consumed_l=5.0,
            total_hours_elapsed=2.0,
            old_nominal_consumption_l_per_h=2.0,
            calculated_consumption_l_per_h=2.5,
            started_by_id=1,
            approved_by_id=1,
            approved_at=now - datetime.timedelta(minutes=200 - i),
        ))
    await db_session.commit()

    captured = _capture_drawn_tables(monkeypatch)
    signed = await generate_signed_pdf_report(
        db=db_session,
        facility_id=f1.id,
        generator_id=g1.id,
        start_date=now - datetime.timedelta(days=10),
        end_date=now + datetime.timedelta(minutes=5),
    )
    assert signed.pdf_bytes.startswith(b"%PDF-")
    all_pdf_cells = " ".join(cell for tbl in captured for row in tbl["rows"] for cell in row)
    assert "INV-BULK-001" in all_pdf_cells
    assert "INV-BULK-105" in all_pdf_cells
    assert "Рух палива без пуску генератора" in all_pdf_cells


@pytest.mark.asyncio
async def test_pdf_report_uid_collision_retries_cleanly(db_session):
    calls = {"n": 0}
    real_fn = sign_and_register_pdf

    async def flaky_sign(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ReportUidCollisionError("simulated UID collision")
        return await real_fn(*args, **kwargs)

    with patch("backend.app.services.pdf_report_service.sign_and_register_pdf", side_effect=flaky_sign):
        signed = await generate_signed_pdf_report(db=db_session, issued_by="Тестовий користувач")
    assert calls["n"] == 2
    assert signed.pdf_bytes.startswith(b"%PDF-")

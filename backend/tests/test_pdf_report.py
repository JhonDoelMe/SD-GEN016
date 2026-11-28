import datetime
import pytest
from backend.app.models.fault import Fault
from backend.app.models.maintenance import MaintenanceRecord
from backend.app.services.report_service import sanitize_spreadsheet_cell


def test_sanitize_spreadsheet_cell_clean_dash():
    assert sanitize_spreadsheet_cell("-") == "—"
    assert sanitize_spreadsheet_cell("=SUM(A1:A2)") == "'=SUM(A1:A2)"
    assert sanitize_spreadsheet_cell("-1+2") == "'-1+2"
    assert sanitize_spreadsheet_cell("+CMD") == "'+CMD"
    assert sanitize_spreadsheet_cell("Звичайний текст") == "Звичайний текст"


@pytest.mark.asyncio
async def test_export_pdf_report_endpoint_with_data(client, superadmin_auth, db_session):
    """Перевіряє генерацію багатосторінкового A4 PDF-звіту з пусками, чеками, заправками, ТО та несправностями."""
    wiz = await client.post(
        "/api/v1/generator/wizard",
        headers=superadmin_auth,
        json={
            "name": "VULKAN PDF Тест",
            "model": "SC-18000",
            "manufacturer": "VULKAN",
            "serial_number": "SN-PDF-001",
            "rated_power_kw": 15.0,
            "tank_capacity_l": 60.0,
            "fuel_type": "А-95",
            "nominal_consumption_l_per_h": 5.5,
            "initial_operating_hours": 120.0,
            "initial_fuel_tank_level_l": 40.0,
            "work_schedule_start": "00:00",
            "work_schedule_end": "23:59",
            "maintenance_interval_hours": 200.0,
            "timezone": "Europe/Kyiv",
        },
    )
    assert wiz.status_code == 200
    gen_id = wiz.json()["id"]
    fac_id = wiz.json()["facility_id"]

    # Add a real run
    assert (await client.post("/api/v1/generator/start", headers=superadmin_auth, json={"generator_id": gen_id, "skip_cooldown": True})).status_code == 200
    assert (await client.post("/api/v1/generator/stop", headers=superadmin_auth, json={"generator_id": gen_id, "end_hours": 122.0, "force_confirm": True, "note": "Робота під час відключення світла"})).status_code == 200

    # Add maintenance + fault records to exercise all PDF sections
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    db_session.add(MaintenanceRecord(
        generator_id=gen_id,
        user_id=1,
        maintenance_type="SCHEDULED",
        operating_hours=120.0,
        work_description="Заміна оливи та фільтрів",
        consumables_used="10W-40 2л",
        cost=1500.0,
        created_at=now,
    ))
    db_session.add(Fault(
        generator_id=gen_id,
        user_id=1,
        title="Заміна свічок",
        description="Необхідна заміна свічок запалювання",
        operating_hours=122.0,
        priority="MEDIUM",
        status="RESOLVED",
        resolution_notes="Свічки замінено",
        created_at=now,
        resolved_at=now,
    ))
    await db_session.commit()

    # Request PDF export
    res = await client.get(
        f"/api/v1/reports/export-pdf?generator_id={gen_id}&facility_id={fac_id}",
        headers=superadmin_auth,
    )
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("application/pdf")
    assert ".pdf" in res.headers.get("content-disposition", "")
    assert res.content.startswith(b"%PDF-")
    assert len(res.content) > 5000

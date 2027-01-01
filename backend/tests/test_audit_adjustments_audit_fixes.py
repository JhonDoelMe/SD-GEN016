import json
import pytest
from sqlalchemy import select

from backend.app.api.v1.audit import _safe_details_json
from backend.app.models.audit import AuditLog, SystemAdjustment
from backend.app.models.facility import Facility
from backend.app.models.fault import Fault
from backend.app.models.fuel import FuelStock
from backend.app.models.generator import Generator
from backend.app.models.maintenance import MaintenanceSchedule
from backend.app.models.measurement import FuelMeasurement
from backend.app.models.user import User
from backend.app.core.security import create_access_token
from backend.app.services.audit_format_service import format_audit_details_ua
from backend.app.services.audit_service import (
    INVALID_JSON_PLACEHOLDER,
    is_sensitive_key,
    sanitize_audit_details,
    sanitize_historical_audit_logs,
)
from backend.app.services.init_service import ensure_permissions_and_roles


@pytest.mark.asyncio
async def test_k1_malformed_json_never_leaks_secrets(db_session):
    broken = '{"smtp_primary_password": "SUPER_LEAKED_PASS_999", "broken": '
    safe_out = _safe_details_json(broken)
    assert "SUPER_LEAKED_PASS_999" not in safe_out
    assert INVALID_JSON_PLACEHOLDER in safe_out

    ua_out = format_audit_details_ua(broken, "SYSTEM_SETTINGS_UPDATED")
    assert "SUPER_LEAKED_PASS_999" not in ua_out
    assert "приховано" in ua_out.lower()

    row = AuditLog(
        user_id=1,
        action="LEGACY_BROKEN",
        entity_type="SystemSetting",
        entity_id="global",
        details_json=broken,
    )
    db_session.add(row)
    await db_session.commit()

    cleaned = await sanitize_historical_audit_logs(db_session)
    assert cleaned >= 1
    await db_session.refresh(row)
    assert "SUPER_LEAKED_PASS_999" not in row.details_json
    assert INVALID_JSON_PLACEHOLDER in row.details_json


def test_k2_extended_sensitive_keys_and_inline_secret_redaction():
    for k in ("authorization", "cookie", "set-cookie", "dsn", "auth", "pass", "smtp_pass", "jwt", "private_blob"):
        assert is_sensitive_key(k) is True, f"Expected {k} to be sensitive"

    for k in ("updated_keys", "idempotency_key", "bypass_enabled", "pass_count", "authorized_user"):
        assert is_sensitive_key(k) is False, f"Expected {k} to be non-sensitive"

    payload = {
        "authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.secret",
        "cookie": "access_token=eyJhbGciOiJIUzI1NiJ9.secret",
        "dsn": "postgresql://admin:TopSecret@db:5432/prod",
        "auth": "Basic YWRtaW46c2VjcmV0",
        "pass": "ShortPass123",
        "message": "Failed with password=InlineSecretPass and Bearer abc.def.ghi",
        "url_note": "Tried postgresql://root:Pw123@host:5432/db",
    }
    sanitized = sanitize_audit_details(payload)
    for field in ("authorization", "cookie", "dsn", "auth", "pass"):
        assert sanitized[field] == "[REDACTED]"
    assert "InlineSecretPass" not in sanitized["message"]
    assert "abc.def.ghi" not in sanitized["message"]
    assert "Pw123" not in sanitized["url_note"]


@pytest.mark.asyncio
async def test_k3_audit_and_adjustments_facility_isolation(client, superadmin_auth, db_session):
    roles = await ensure_permissions_and_roles(db_session)
    f1 = (await db_session.execute(select(Facility).where(Facility.id == 1))).scalar_one()
    f2 = Facility(name="Об'єкт 2 (Львів)", address="Львів", timezone="Europe/Kyiv")
    db_session.add(f2)
    await db_session.flush()

    g1 = (await db_session.execute(select(Generator).where(Generator.facility_id == f1.id))).scalars().first()
    g2 = Generator(
        facility_id=f2.id, name="G2", model="M2", manufacturer="H", serial_number="SN-TZ8-2",
        rated_power_kw=5.0, tank_capacity_l=25.0, fuel_type="А-95", nominal_consumption_l_per_h=2.0,
        current_operating_hours=10.0, fuel_tank_level_l=10.0, status="STOPPED", is_active=True,
    )
    adm1 = User(login="tz8_adm1", full_name="Admin 1", password_hash="x", facility_id=f1.id, is_active=True, roles=[roles["admin"]])
    adm_none = User(login="tz8_adm_none", full_name="Admin None", password_hash="x", facility_id=None, is_active=True, roles=[roles["admin"]])
    db_session.add_all([g2, adm1, adm_none])
    await db_session.flush()

    db_session.add_all([
        AuditLog(user_id=1, action="SERVER_CONFIG_UPDATED", entity_type="SystemSetting", entity_id="server-config",
                 details_json=json.dumps({"updated_keys": ["tracebox_url"]}), ip_address="203.0.113.99"),
        AuditLog(user_id=1, action="GENERATOR_START", entity_type="Generator", entity_id=str(g2.id),
                 details_json=json.dumps({"facility_id": f2.id, "start_hours": 10.0}), ip_address="198.51.100.77"),
        AuditLog(user_id=1, action="GENERATOR_START", entity_type="Generator", entity_id=str(g1.id),
                 details_json=json.dumps({"facility_id": f1.id, "start_hours": 5.0}), ip_address="192.0.2.55"),
        SystemAdjustment(user_id=1, facility_id=f1.id, target_name="G1", entity_type="Generator", entity_id=g1.id,
                         field_name="current_operating_hours", old_value="1.0", new_value="2.0", reason="F1 adj"),
        SystemAdjustment(user_id=1, facility_id=f2.id, target_name="G2", entity_type="Generator", entity_id=g2.id,
                         field_name="current_operating_hours", old_value="10.0", new_value="11.0", reason="F2 adj"),
    ])
    await db_session.commit()

    adm1_hdr = {"Authorization": f"Bearer {create_access_token({'sub': str(adm1.id)})}"}
    adm_none_hdr = {"Authorization": f"Bearer {create_access_token({'sub': str(adm_none.id)})}"}

    # Admin without facility_id -> 403
    assert (await client.get("/api/v1/audit", headers=adm_none_hdr)).status_code == 403
    assert (await client.get("/api/v1/adjustments", headers=adm_none_hdr)).status_code == 403

    # Admin of Facility 1 sees only Facility 1 logs, no IP, no superadmin actions
    r_aud = await client.get("/api/v1/audit", headers=adm1_hdr)
    assert r_aud.status_code == 200
    items = r_aud.json()
    assert len(items) == 1
    assert items[0]["entity_id"] == str(g1.id)
    assert items[0]["ip_address"] is None

    # SuperAdmin sees everything including IP
    r_sa = await client.get("/api/v1/audit?limit=50", headers=superadmin_auth)
    assert r_sa.status_code == 200
    assert any(x["action"] == "SERVER_CONFIG_UPDATED" and x["ip_address"] == "203.0.113.99" for x in r_sa.json())

    # Admin of Facility 1 adjustments isolation
    assert (await client.get(f"/api/v1/adjustments?facility_id={f2.id}", headers=adm1_hdr)).status_code == 403
    r_adj = await client.get("/api/v1/adjustments", headers=adm1_hdr)
    assert r_adj.status_code == 200
    assert all(x["facility_id"] == f1.id for x in r_adj.json())


@pytest.mark.asyncio
async def test_k4_k5_adjustments_guards_normalization_and_noop(client, superadmin_auth, db_session):
    f1 = (await db_session.execute(select(Facility).where(Facility.id == 1))).scalar_one()
    f2 = Facility(name="Інший об'єкт", address="Одеса", timezone="Europe/Kyiv")
    db_session.add(f2)
    await db_session.flush()

    g_faulty = Generator(
        facility_id=f1.id, name="G Faulty", model="M", manufacturer="H", serial_number="SN-TZ8-F",
        rated_power_kw=5.0, tank_capacity_l=25.0, fuel_type="А-95", nominal_consumption_l_per_h=2.0,
        current_operating_hours=10.0, fuel_tank_level_l=10.0, status="FAULTY", is_active=True,
    )
    g_arch = Generator(
        facility_id=f1.id, name="G Arch", model="M", manufacturer="H", serial_number="SN-TZ8-A",
        rated_power_kw=5.0, tank_capacity_l=25.0, fuel_type="А-95", nominal_consumption_l_per_h=2.0,
        current_operating_hours=10.0, fuel_tank_level_l=10.0, status="ARCHIVED", is_active=False,
    )
    st1 = (await db_session.execute(select(FuelStock).where(FuelStock.facility_id == f1.id))).scalars().first()
    db_session.add_all([g_faulty, g_arch])
    await db_session.flush()

    ms1 = MaintenanceSchedule(generator_id=g_faulty.id, interval_hours=100.0, last_performed_hours=0.0, next_due_hours=100.0)
    flt = Fault(generator_id=g_faulty.id, user_id=1, title="Аварія", description="Critical oil leak",
                operating_hours=10.0, priority="CRITICAL", status="OPEN")
    db_session.add_all([ms1, flt])
    await db_session.commit()

    # K-4: Cannot clear FAULTY/BLOCKED with open CRITICAL fault
    r_bypass = await client.post("/api/v1/adjustments", headers=superadmin_auth, json={
        "entity_type": "Generator", "entity_id": g_faulty.id,
        "field_name": "status", "new_value": "stopped", "reason": "Обхід аварії",
    })
    assert r_bypass.status_code == 400

    # K-4: Cannot alter status of ARCHIVED generator
    r_arch = await client.post("/api/v1/adjustments", headers=superadmin_auth, json={
        "entity_type": "Generator", "entity_id": g_arch.id,
        "field_name": "status", "new_value": "STOPPED", "reason": "Зміна архівного",
    })
    assert r_arch.status_code == 400

    # Close fault -> status adjustment succeeds and stores normalized uppercase
    flt.status = "RESOLVED"
    await db_session.commit()
    r_ok_st = await client.post("/api/v1/adjustments", headers=superadmin_auth, json={
        "entity_type": "Generator", "entity_id": g_faulty.id,
        "field_name": "status", "new_value": "stopped", "reason": "Після усунення аварії",
    })
    assert r_ok_st.status_code == 201
    assert r_ok_st.json()["new_value"] == "STOPPED"

    # K-5: Empty names rejected
    assert (await client.post("/api/v1/adjustments", headers=superadmin_auth, json={
        "entity_type": "FuelStock", "entity_id": st1.id,
        "field_name": "name", "new_value": "   ", "reason": "Порожня назва складу",
    })).status_code == 400
    assert (await client.post("/api/v1/adjustments", headers=superadmin_auth, json={
        "entity_type": "Facility", "entity_id": f1.id,
        "field_name": "name", "new_value": "   ", "reason": "Порожня назва об'єкта",
    })).status_code == 400

    # K-5: No-op adjustment rejected
    assert (await client.post("/api/v1/adjustments", headers=superadmin_auth, json={
        "entity_type": "Generator", "entity_id": g_faulty.id,
        "field_name": "current_operating_hours", "new_value": " 10.00 ", "reason": "Без фактичної зміни",
    })).status_code == 400

    # K-5: Contradictory facility_id rejected
    assert (await client.post("/api/v1/adjustments", headers=superadmin_auth, json={
        "facility_id": f2.id, "entity_type": "Generator", "entity_id": g_faulty.id,
        "field_name": "current_operating_hours", "new_value": "12.0", "reason": "Чужий об'єкт",
    })).status_code == 400

    # K-5: Huge negative tank level rejected
    assert (await client.post("/api/v1/adjustments", headers=superadmin_auth, json={
        "entity_type": "Generator", "entity_id": g_faulty.id,
        "field_name": "fuel_tank_level_l", "new_value": "-999999.0", "reason": "Занадто малий рівень",
    })).status_code == 400

    # K-5: MaintenanceSchedule blocked during locked FuelMeasurement (PENDING_INVENTORY / PENDING_APPROVAL)
    db_session.add(FuelMeasurement(
        facility_id=f1.id, generator_id=g_faulty.id, status="PENDING_INVENTORY",
        started_by_id=1, start_operating_hours=10.0, start_tank_level_l=10.0,
        old_nominal_consumption_l_per_h=2.0,
    ))
    await db_session.commit()
    r_ms_lock = await client.post("/api/v1/adjustments", headers=superadmin_auth, json={
        "entity_type": "MaintenanceSchedule", "entity_id": ms1.id,
        "field_name": "next_due_hours", "new_value": "5.0", "reason": "Під час заміру",
    })
    assert r_ms_lock.status_code == 423


@pytest.mark.asyncio
async def test_delete_user_preserves_audit_history_even_without_fk(client, superadmin_auth, db_session):
    u = User(login="tz8_hist_user", full_name="Hist User", password_hash="x", is_active=True)
    db_session.add(u)
    await db_session.flush()
    db_session.add(AuditLog(user_id=u.id, action="GENERATOR_START", entity_type="Generator", entity_id="1"))
    await db_session.commit()
    uid = u.id

    res = await client.delete(f"/api/v1/users/{uid}", headers=superadmin_auth)
    assert res.status_code == 200
    assert "деактивовано" in res.json()["message"]

    await db_session.refresh(u)
    assert u.is_active is False

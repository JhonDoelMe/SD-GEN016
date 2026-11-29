import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.security import get_password_hash
from backend.app.models.facility import Facility
from backend.app.models.notification import PushSubscription
from backend.app.models.user import Role, User


@pytest.mark.asyncio
async def test_user_analytics_rbac_and_privacy(
    client: AsyncClient,
    superadmin_auth: dict,
    operator_auth: dict,
    db_session: AsyncSession,
):
    # Ensure facility 2 exists and create:
    # - facility 1 admin
    # - facility 2 operator
    fac2 = (await db_session.execute(select(Facility).where(Facility.id == 2))).scalars().first()
    if not fac2:
        fac2 = Facility(id=2, name="Філія №2", city="Дніпро", address="вул. Тестова, 2")
        db_session.add(fac2)
        await db_session.flush()

    admin_role = (await db_session.execute(select(Role).where(Role.name == "admin"))).scalars().first()
    op_role = (await db_session.execute(select(Role).where(Role.name == "operator"))).scalars().first()
    assert admin_role is not None and op_role is not None

    fac1_admin = User(
        login="fac1_admin_ua",
        full_name="Адмін Філії 1",
        password_hash=get_password_hash("AdminPass123"),
        facility_id=1,
        is_active=True,
        is_superadmin=False,
    )
    fac1_admin.roles = [admin_role]

    fac2_op = User(
        login="fac2_op_ua",
        full_name="Оператор Філії 2",
        password_hash=get_password_hash("OperPass123"),
        facility_id=2,
        is_active=True,
        is_superadmin=False,
    )
    fac2_op.roles = [op_role]

    db_session.add_all([fac1_admin, fac2_op])
    await db_session.commit()
    await db_session.refresh(fac1_admin)
    await db_session.refresh(fac2_op)

    # Get operator1 (facility 1) id
    me_op1 = (await client.get("/api/v1/auth/me", headers=operator_auth)).json()
    op1_id = me_op1["id"]

    # Add a PushSubscription for operator1 to verify secrets are NEVER exposed
    db_session.add(
        PushSubscription(
            user_id=op1_id,
            facility_id=1,
            endpoint="fcm://secret-fcm-token-never-expose",
            p256dh="secret-p256dh",
            auth="secret-auth",
            user_agent="Mozilla/5.0 (Linux; Android 14; Pixel 8; wv) Capacitor",
            is_active=True,
        )
    )
    await db_session.commit()

    # Log in as fac1_admin with realistic UA so login event records device label
    login_res = await client.post(
        "/api/v1/auth/login",
        json={"login": "fac1_admin_ua", "password": "AdminPass123"},
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130.0.0.0"},
    )
    assert login_res.status_code == 200
    fac1_admin_headers = {"Authorization": f"Bearer {login_res.json()['access_token']}"}

    # 1. Operator cannot access analytics -> 403
    res_op_forb = await client.get(f"/api/v1/users/{op1_id}/analytics", headers=operator_auth)
    assert res_op_forb.status_code == 403

    # 2. Facility 1 Admin CAN access facility 1 operator analytics -> 200
    res_adm_ok = await client.get(f"/api/v1/users/{op1_id}/analytics?days=30", headers=fac1_admin_headers)
    assert res_adm_ok.status_code == 200
    body = res_adm_ok.json()
    assert body["user"]["id"] == op1_id
    assert len(body["devices"]) >= 1
    assert body["devices"][0]["channel"] == "Android APK (FCM)"
    # Privacy check: never leak push tokens or cryptographic keys
    raw_text = res_adm_ok.text
    assert "secret-fcm-token-never-expose" not in raw_text
    assert "secret-p256dh" not in raw_text
    assert "secret-auth" not in raw_text

    # 3. Facility 1 Admin CANNOT access facility 2 operator -> 403
    res_cross = await client.get(f"/api/v1/users/{fac2_op.id}/analytics", headers=fac1_admin_headers)
    assert res_cross.status_code == 403

    # 4. Facility 1 Admin CANNOT access SuperAdmin analytics -> 403
    me_sa = (await client.get("/api/v1/auth/me", headers=superadmin_auth)).json()
    res_sa_forb = await client.get(f"/api/v1/users/{me_sa['id']}/analytics", headers=fac1_admin_headers)
    assert res_sa_forb.status_code == 403

    # 5. SuperAdmin CAN access everyone (including fac1_admin with parsed device label & fac2_op)
    res_sa_adm = await client.get(
        f"/api/v1/users/{fac1_admin.id}/analytics?days=30&category=auth",
        headers=superadmin_auth,
    )
    assert res_sa_adm.status_code == 200
    sa_body = res_sa_adm.json()
    assert sa_body["summary"]["logins_success"] >= 1
    assert any(ev.get("device") == "Windows · Chrome" for ev in sa_body["events"])

    res_sa_f2 = await client.get(f"/api/v1/users/{fac2_op.id}/analytics", headers=superadmin_auth)
    assert res_sa_f2.status_code == 200

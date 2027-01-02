import json
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.security import get_password_hash
from backend.app.models.audit import AuditLog
from backend.app.models.facility import Facility
from backend.app.models.generator import Generator, GeneratorSchedule
from backend.app.models.notification import NotificationLog, PushSubscription
from backend.app.models.settings import SystemSetting
from backend.app.models.user import Role, User
from backend.app.services import alert_service, fcm_service, notification_service as ns
from backend.app.services.audit_format_service import format_audit_details_ua
from backend.app.services.settings_service import set_runtime_setting
from backend.app.services.telegram.client import build_notification_keyboard


async def _mk_user(
    db: AsyncSession,
    login: str,
    role_name: str,
    facility_id=None,
    is_superadmin: bool = False,
    telegram_id=None,
    telegram_enabled: bool = False,
    alert_city=None,
    alert_region=None,
) -> User:
    role = (await db.execute(select(Role).where(Role.name == role_name))).scalars().first()
    u = User(
        login=login,
        full_name=login,
        password_hash=get_password_hash("TestPass123!"),
        is_active=True,
        is_superadmin=is_superadmin,
        facility_id=facility_id,
        telegram_id=telegram_id,
        telegram_notifications_enabled=telegram_enabled,
        alert_city=alert_city,
        alert_region=alert_region,
        roles=[role] if role else [],
    )
    db.add(u)
    await db.flush()
    return u


async def _login_headers(client, user: User) -> dict:
    res = await client.post("/api/v1/auth/login", json={"login": user.login, "password": "TestPass123!"})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


@pytest.mark.asyncio
async def test_k1_clear_logs_facility_isolation_and_structured_audit(client, db_session: AsyncSession):
    f1 = Facility(name="TZ9-F1", city="Самар")
    f2 = Facility(name="TZ9-F2", city="Львів")
    db_session.add_all([f1, f2])
    await db_session.flush()

    admin_none = await _mk_user(db_session, "tz9_adm_none", "admin", facility_id=None)
    admin_f1 = await _mk_user(db_session, "tz9_adm_f1", "admin", facility_id=f1.id)
    db_session.add_all([
        NotificationLog(event_type="SYSTEM_ALERT", facility_id=f1.id, title="Log F1", body="b1"),
        NotificationLog(event_type="SYSTEM_ALERT", facility_id=f2.id, title="Log F2", body="b2"),
    ])
    await db_session.commit()

    h_none = await _login_headers(client, admin_none)
    h_f1 = await _login_headers(client, admin_f1)

    # Admin without facility_id MUST get 403 and delete nothing
    res_none = await client.delete("/api/v1/notifications/logs", headers=h_none)
    assert res_none.status_code == 403

    # Admin of facility 1 attempting to delete facility 2 logs MUST get 403
    res_cross = await client.delete(f"/api/v1/notifications/logs?facility_id={f2.id}", headers=h_f1)
    assert res_cross.status_code == 403

    # Both logs must still exist
    remaining_before = (await db_session.execute(select(NotificationLog))).scalars().all()
    assert {l.title for l in remaining_before} >= {"Log F1", "Log F2"}

    # Admin of facility 1 clearing own logs deletes ONLY facility 1 and logs dict details
    res_ok = await client.delete("/api/v1/notifications/logs", headers=h_f1)
    assert res_ok.status_code == 200
    assert res_ok.json()["deleted_count"] == 1

    remaining_titles = {l.title for l in (await db_session.execute(select(NotificationLog))).scalars().all()}
    assert "Log F1" not in remaining_titles
    assert "Log F2" in remaining_titles

    audit_row = (
        await db_session.execute(
            select(AuditLog)
            .where(AuditLog.action == "NOTIFICATION_LOGS_CLEARED", AuditLog.user_id == admin_f1.id)
            .order_by(AuditLog.id.desc())
        )
    ).scalars().first()
    assert audit_row is not None
    parsed = json.loads(audit_row.details_json)
    assert isinstance(parsed, dict)
    assert parsed["deleted_count"] == 1
    formatted = format_audit_details_ua(audit_row.details_json, "NOTIFICATION_LOGS_CLEARED")
    assert "Пошкоджені деталі журналу приховано" not in formatted


@pytest.mark.asyncio
async def test_k2_personal_geo_alert_telegram_and_feed_isolation(client, db_session: AsyncSession, monkeypatch):
    f1 = Facility(name="TZ9-K2-F1", city="Самар")
    f2 = Facility(name="TZ9-K2-F2", city="Одеса")
    db_session.add_all([f1, f2])
    await db_session.flush()

    op1 = await _mk_user(
        db_session, "tz9_k2_op1", "operator", facility_id=f1.id,
        telegram_id=910001, telegram_enabled=True, alert_city="Київ", alert_region="м. Київ",
    )
    op2 = await _mk_user(
        db_session, "tz9_k2_op2", "operator", facility_id=f2.id,
        telegram_id=910002, telegram_enabled=True,
    )
    db_session.add_all([
        PushSubscription(user_id=op1.id, facility_id=f1.id, endpoint="fcm://tz9_k2_op1_tok", p256dh="fcm", auth="android", is_active=True),
        PushSubscription(user_id=op2.id, facility_id=f2.id, endpoint="fcm://tz9_k2_op2_tok", p256dh="fcm", auth="android", is_active=True),
    ])
    await db_session.commit()

    sent_fcm = []
    sent_tg = []

    async def fake_fcm(device_token, title, body, event_type, data=None):
        sent_fcm.append((device_token, event_type))
        return True, False

    async def fake_tg(chat_id, text, reply_markup=None):
        sent_tg.append(int(chat_id))
        return True

    monkeypatch.setattr(ns, "send_fcm_message", fake_fcm)
    with (
        patch("backend.app.services.telegram_service.get_telegram_bot_token", return_value="fake-token"),
        patch("backend.app.services.telegram_service.send_telegram_message", new=AsyncMock(side_effect=fake_tg)),
    ):
        res = await ns.send_push_notification(
            db=db_session,
            title="🚨 Тривога — 📍 Київ",
            body="Персональна тривога",
            event_type="AIR_ALERT_START",
            facility_id=None,
            target_user_ids=[op1.id],
        )

    assert res["sent"] == 2
    assert res["failed"] == 0
    assert sent_fcm == [("tz9_k2_op1_tok", "AIR_ALERT_START")]
    assert sent_tg == [910001]

    # Log must be isolated as PERSONAL_AIR_ALERT_START and hidden from /feed and /logs
    h_op2 = await _login_headers(client, op2)
    feed_op2 = (await client.get("/api/v1/notifications/feed", headers=h_op2)).json()
    assert all("Київ" not in item["title"] for item in feed_op2["items"])

    sa = await _mk_user(db_session, "tz9_k2_sa", "superadmin", facility_id=f1.id, is_superadmin=True)
    await db_session.commit()
    h_sa = await _login_headers(client, sa)
    logs_sa = (await client.get("/api/v1/notifications/logs", headers=h_sa)).json()
    assert all(not l["event_type"].startswith("PERSONAL_") for l in logs_sa)


@pytest.mark.asyncio
async def test_k3_fail_closed_facility_routing(db_session: AsyncSession, monkeypatch):
    f1 = Facility(name="TZ9-K3-F1")
    f2 = Facility(name="TZ9-K3-F2")
    db_session.add_all([f1, f2])
    await db_session.flush()

    sa = await _mk_user(db_session, "tz9_k3_sa", "superadmin", facility_id=f1.id, is_superadmin=True)
    vw_none = await _mk_user(db_session, "tz9_k3_vw_none", "viewer", facility_id=None)
    op1_stale = await _mk_user(db_session, "tz9_k3_op1", "operator", facility_id=f1.id)
    op2 = await _mk_user(db_session, "tz9_k3_op2", "operator", facility_id=f2.id)

    db_session.add_all([
        PushSubscription(user_id=sa.id, facility_id=f1.id, endpoint="fcm://k3_sa_tok", p256dh="fcm", auth="android", is_active=True),
        PushSubscription(user_id=vw_none.id, facility_id=None, endpoint="fcm://k3_vw_none_tok", p256dh="fcm", auth="android", is_active=True),
        PushSubscription(user_id=op1_stale.id, facility_id=f2.id, endpoint="fcm://k3_op1_stale_tok", p256dh="fcm", auth="android", is_active=True),
        PushSubscription(user_id=op2.id, facility_id=f2.id, endpoint="fcm://k3_op2_tok", p256dh="fcm", auth="android", is_active=True),
    ])
    await db_session.commit()

    delivered = []

    async def fake_fcm(device_token, title, body, event_type, data=None):
        delivered.append(device_token)
        return True, False

    monkeypatch.setattr(ns, "send_fcm_message", fake_fcm)
    await ns.send_push_notification(
        db=db_session,
        title="Критична аварія F2",
        body="Тест ізоляції",
        event_type="CRITICAL_FAULT",
        facility_id=f2.id,
    )
    assert "k3_sa_tok" in delivered
    assert "k3_op2_tok" in delivered
    assert "k3_vw_none_tok" not in delivered
    assert "k3_op1_stale_tok" not in delivered


@pytest.mark.asyncio
async def test_k4_ordinary_admin_cannot_hijack_or_spoof_facility_subscription(client, db_session: AsyncSession):
    f1 = Facility(name="TZ9-K4-F1")
    f2 = Facility(name="TZ9-K4-F2")
    db_session.add_all([f1, f2])
    await db_session.flush()

    sa = await _mk_user(db_session, "tz9_k4_sa", "superadmin", facility_id=f1.id, is_superadmin=True)
    adm1 = await _mk_user(db_session, "tz9_k4_adm1", "admin", facility_id=f1.id)
    sa_tok = "fcm_sa_protected_token_0123456789abcdef"
    db_session.add(PushSubscription(
        user_id=sa.id, facility_id=f1.id, endpoint=f"fcm://{sa_tok}", p256dh="fcm", auth="android", is_active=True
    ))
    await db_session.commit()

    h_adm1 = await _login_headers(client, adm1)

    # Ordinary admin cannot hijack SuperAdmin's FCM token
    r_hijack = await client.post(
        "/api/v1/notifications/fcm/subscribe",
        json={"token": sa_tok, "facility_id": f1.id},
        headers=h_adm1,
    )
    assert r_hijack.status_code == 403

    # Ordinary admin cannot unsubscribe SuperAdmin's FCM token
    r_unsub = await client.post(
        "/api/v1/notifications/fcm/unsubscribe",
        json={"token": sa_tok},
        headers=h_adm1,
    )
    assert r_unsub.status_code == 403

    # Ordinary admin cannot subscribe with foreign facility_id
    r_spoof = await client.post(
        "/api/v1/notifications/fcm/subscribe",
        json={"token": "fcm_adm1_own_token_0123456789abcdef", "facility_id": f2.id},
        headers=h_adm1,
    )
    assert r_spoof.status_code == 403

    sub_row = (await db_session.execute(select(PushSubscription).where(PushSubscription.endpoint == f"fcm://{sa_tok}"))).scalars().first()
    assert sub_row.user_id == sa.id
    assert sub_row.is_active is True


def test_k5_fcm_unregistered_strict_json_parsing():
    # Must NOT deactivate on project 404, 403, 500, 429, or non-JSON text
    assert fcm_service._is_token_unregistered(404, '{"error":{"status":"NOT_FOUND","message":"Project not found"}}') is False
    assert fcm_service._is_token_unregistered(500, '{"error":{"status":"INTERNAL","message":"UNREGISTERED backend glitch"}}') is False
    assert fcm_service._is_token_unregistered(403, '{"error":{"status":"PERMISSION_DENIED","message":"UNREGISTERED"}}') is False
    assert fcm_service._is_token_unregistered(429, '{"error":{"status":"RESOURCE_EXHAUSTED","message":"UNREGISTERED"}}') is False
    assert fcm_service._is_token_unregistered(404, "UNREGISTERED plain text") is False

    # MUST deactivate on genuine FCM HTTP v1 UNREGISTERED or invalid token 400
    assert fcm_service._is_token_unregistered(
        404, '{"error":{"status":"NOT_FOUND","details":[{"errorCode":"UNREGISTERED"}]}}'
    ) is True
    assert fcm_service._is_token_unregistered(
        400, '{"error":{"status":"INVALID_ARGUMENT","message":"The registration token is not a valid FCM registration token"}}'
    ) is True


def test_k6_malformed_runtime_json_falls_back_to_env(monkeypatch):
    valid_env = json.dumps({
        "project_id": "env-proj",
        "private_key": "-----BEGIN PRIVATE KEY-----\nABC\n-----END PRIVATE KEY-----",
        "client_email": "sender@env-proj.iam.gserviceaccount.com",
    })
    prev_runtime = None
    from backend.app.services import settings_service
    prev_runtime = settings_service.RUNTIME_SETTINGS.get("firebase_service_account_json", "")
    try:
        set_runtime_setting("firebase_service_account_json", "{broken-json")
        monkeypatch.setattr(fcm_service.settings, "FIREBASE_SERVICE_ACCOUNT_JSON", valid_env)
        loaded = fcm_service._load_service_account()
        assert loaded is not None
        assert loaded["project_id"] == "env-proj"
    finally:
        set_runtime_setting("firebase_service_account_json", prev_runtime)


@pytest.mark.asyncio
async def test_k7_telegram_failure_count_geo_skip_and_event_type_parity(db_session: AsyncSession):
    f1 = Facility(name="TZ9-K7-F1", city="Самар")
    db_session.add(f1)
    await db_session.flush()

    op_local = await _mk_user(
        db_session, "tz9_k7_local", "operator", facility_id=f1.id,
        telegram_id=920001, telegram_enabled=True,
    )
    op_override = await _mk_user(
        db_session, "tz9_k7_override", "operator", facility_id=f1.id,
        telegram_id=920002, telegram_enabled=True, alert_city="Львів", alert_region="Львівська область",
    )
    await db_session.commit()

    called_chats = []

    async def fake_tg_fail(chat_id, text, reply_markup=None):
        called_chats.append(int(chat_id))
        return False

    with (
        patch("backend.app.services.telegram_service.get_telegram_bot_token", return_value="fake-token"),
        patch("backend.app.services.telegram_service.send_telegram_message", new=AsyncMock(side_effect=fake_tg_fail)),
    ):
        res = await ns.send_push_notification(
            db=db_session,
            title="Повітряна тривога F1",
            body="Тест статистики Telegram",
            event_type="AIR_ALERT_START",
            facility_id=f1.id,
        )

    assert called_chats == [920001]  # op_override skipped!
    assert res["sent"] == 0
    assert res["failed"] == 1
    assert res["recipients"] == 1

    # Event type parity checks
    assert "YASNO_OUTAGE_ALERT" in fcm_service.HIGH_PRIORITY_EVENTS

    kb_hb = build_notification_keyboard("GENERATOR_HEARTBEAT", user=None, generator_id=1, facility_id=1)
    hb_texts = [btn["text"] for row in kb_hb["inline_keyboard"] for btn in row]
    assert "📊 Стан" in hb_texts

    kb_yasno = build_notification_keyboard("YASNO_OUTAGE_ALERT", user=None, generator_id=None, facility_id=1)
    yasno_texts = [btn["text"] for row in kb_yasno["inline_keyboard"] for btn in row]
    assert "🌤️ Обстановка" in yasno_texts


@pytest.mark.asyncio
async def test_maybe_works_vapid_mismatch_repair_and_schedule_scope(db_session: AsyncSession):
    # 1. Mismatched VAPID public key must be repaired to match valid private key
    await db_session.execute(delete(SystemSetting).where(SystemSetting.key.in_(["vapid_public_key", "vapid_private_key_pem"])))
    await db_session.commit()
    pub_ok, priv_ok, _ = await ns.get_or_create_vapid_keys(db_session)

    pub_row = await db_session.get(SystemSetting, "vapid_public_key")
    pub_row.value_json = json.dumps("MISMATCHED_WRONG_PUBLIC_KEY")
    await db_session.commit()

    pub_repaired, priv_repaired, _ = await ns.get_or_create_vapid_keys(db_session)
    assert pub_repaired == pub_ok
    assert priv_repaired == priv_ok

    # 2. _load_active_schedules_for_scope must NOT fall back to unrelated facility schedules
    f1 = Facility(name="TZ9-S-F1")
    f2 = Facility(name="TZ9-S-F2")
    db_session.add_all([f1, f2])
    await db_session.flush()
    g2 = Generator(facility_id=f2.id, name="G2", model="M", manufacturer="X", serial_number="SN-TZ9-G2")
    db_session.add(g2)
    await db_session.flush()
    db_session.add(GeneratorSchedule(generator_id=g2.id, weekday=-1, start_time="08:00", end_time="18:00", is_active=True))
    await db_session.commit()

    loaded = await ns._load_active_schedules_for_scope(db_session, generator_id=None, facility_id=f1.id, cache={})
    assert loaded == []


@pytest.mark.asyncio
async def test_maybe_works_subscribe_integrity_error_retry_enforces_ownership(db_session: AsyncSession):
    u1 = await _mk_user(db_session, "tz9_ie_u1", "operator")
    u2 = await _mk_user(db_session, "tz9_ie_u2", "operator")
    await db_session.commit()

    ep = "https://fcm.googleapis.com/fcm/send/tz9-race-endpoint"
    # Pre-seed u1's subscription and force IntegrityError on first commit attempt for u2
    existing = PushSubscription(user_id=u1.id, endpoint=ep, p256dh="p1", auth="a1", is_active=True)
    db_session.add(existing)
    await db_session.commit()

    orig_commit = db_session.commit
    state = {"raised": False}

    async def flaky_commit():
        if not state["raised"]:
            state["raised"] = True
            raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed"))
        return await orig_commit()

    with patch.object(db_session, "commit", side_effect=flaky_commit):
        with pytest.raises(HTTPException) as exc:
            await ns.subscribe_device(
                db=db_session, user_id=u2.id, endpoint=ep, p256dh="p2", auth="a2", is_admin=False
            )
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_maybe_works_user_override_alert_dedup_via_persisted_log(db_session: AsyncSession):
    u = await _mk_user(
        db_session, "tz9_ov_u", "operator", alert_region="м. Київ", alert_city="ТестМістоTZ9"
    )
    db_session.add(NotificationLog(
        event_type="PERSONAL_AIR_ALERT_START",
        facility_id=None,
        title="🚨 Ракетна небезпека — 📍 ТестМістоTZ9",
        body="already sent by another worker",
    ))
    await db_session.commit()

    orig = dict(alert_service._USER_OVERRIDE_ALERT_HISTORY)
    try:
        alert_service._USER_OVERRIDE_ALERT_HISTORY.clear()
        with (
            patch(
                "backend.app.services.location_service.get_alert_for_location",
                new=AsyncMock(side_effect=[
                    {"level": "green", "threat_title": "Відбій", "threat_icon": "🟢"},
                    {"level": "red", "threat_title": "Ракетна небезпека", "threat_icon": "🚨"},
                ]),
            ),
            patch(
                "backend.app.services.notification_service.send_push_notification",
                new=AsyncMock(return_value={"sent": 1, "failed": 0}),
            ) as mock_push,
        ):
            await alert_service.check_user_location_override_alerts(db_session)
            await alert_service.check_user_location_override_alerts(db_session)
            assert mock_push.call_count == 0
    finally:
        alert_service._USER_OVERRIDE_ALERT_HISTORY.clear()
        alert_service._USER_OVERRIDE_ALERT_HISTORY.update(orig)

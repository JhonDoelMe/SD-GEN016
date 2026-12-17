# -*- coding: utf-8 -*-
"""Tests for enhanced Telegram Bot v6.6.6 features:
- Rich live status & fuel autonomy + canisters
- Operational environment (YASNO, Air Alerts, Weather/UHMC)
- Tank refuel flow (presets + custom liters + running guard + RBAC)
- Faults & TO hub + fault resolution (1-tap & custom comment + RBAC)
- Operational report summaries & signed PAdES PDF delivery via sendDocument
- Admin network overview (RBAC)
- Actionable notification keyboards (RBAC-aware)
"""

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import backend.app.services.telegram_service as tgs
from backend.app.models.fault import Fault
from backend.app.models.fuel import FuelStock
from backend.app.models.generator import Generator
from backend.app.models.user import User
from backend.app.services.settings_service import update_system_settings


WEBHOOK_SECRET = "test-tg-enhanced-secret-999"


async def _configure_bot(db_session: AsyncSession, monkeypatch):
    await update_system_settings(
        db=db_session,
        updates={
            "telegram_bot_token": "123456:TEST_ENHANCED_TOKEN",
            "telegram_bot_username": "sdgen_test_bot",
            "telegram_webhook_secret": WEBHOOK_SECRET,
            "telegram_auth_enabled": True,
        },
    )
    calls = []

    async def fake_tg_api(method, payload=None, bot_token_override=None, timeout=8.0):
        calls.append((method, payload or {}))
        return {"ok": True, "result": {"message_id": 200}}

    monkeypatch.setattr(tgs, "telegram_api_call", fake_tg_api)
    return calls


async def _send_cb(client: AsyncClient, tg_id: int, data: str):
    res = await client.post(
        "/api/v1/telegram/webhook",
        json={
            "callback_query": {
                "id": f"cb-{data}",
                "data": data,
                "from": {"id": tg_id, "username": f"u_{tg_id}", "first_name": "Тест"},
                "message": {"message_id": 200, "chat": {"id": tg_id, "type": "private"}},
            }
        },
        headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
    )
    assert res.status_code == 200
    assert res.json().get("ok") is True


async def _send_msg(client: AsyncClient, tg_id: int, text: str):
    res = await client.post(
        "/api/v1/telegram/webhook",
        json={
            "message": {
                "chat": {"id": tg_id, "type": "private"},
                "from": {"id": tg_id, "username": f"u_{tg_id}", "first_name": "Тест"},
                "text": text,
            }
        },
        headers={"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET},
    )
    assert res.status_code == 200
    assert res.json().get("ok") is True


def _last_message_text(calls) -> str:
    for method, payload in reversed(calls):
        if method in ("editMessageText", "sendMessage"):
            return str(payload.get("text") or "")
    return ""


@pytest.mark.asyncio
async def test_telegram_rich_status_fuel_refuel_and_faults_flow(
    client: AsyncClient,
    superadmin_auth: dict,
    operator_auth: dict,
    db_session: AsyncSession,
    monkeypatch,
):
    calls = await _configure_bot(db_session, monkeypatch)

    # Link Telegram IDs directly to superadmin and operator1
    admin_user = (await db_session.execute(select(User).where(User.login == "superadmin"))).scalars().first()
    op_user = (await db_session.execute(select(User).where(User.login == "operator1"))).scalars().first()
    admin_user.telegram_id = 777001
    op_user.telegram_id = 777002

    # Ensure generator has partial tank and stock has fuel
    gen = (await db_session.execute(select(Generator).where(Generator.is_active == True))).scalars().first()
    gen.status = "STOPPED"
    gen.fuel_tank_level_l = 10.0
    gen.tank_capacity_l = 60.0
    gen.nominal_fuel_consumption_l_per_h = 4.0

    stock = (await db_session.execute(select(FuelStock).where(FuelStock.facility_id == gen.facility_id))).scalars().first()
    stock.current_balance_l = 100.0
    stock.fuel_type = gen.fuel_type
    await db_session.commit()

    # 1. Rich live generator status shows autonomy hours & TO info
    await _send_cb(client, 777002, "gen_status")
    st_txt = _last_message_text(calls)
    assert "Оперативний стан генераторів" in st_txt
    assert "2.5 год" in st_txt  # 10L / 4 L/h
    assert "До ТО" in st_txt

    # 2. Rich fuel status shows warehouse autonomy hours
    await _send_cb(client, 777002, "fuel_status")
    fl_txt = _last_message_text(calls)
    assert "Залишки ПММ" in fl_txt
    assert "100.0 л" in fl_txt
    assert "25.0 год" in fl_txt

    # 3. Tank refuel via preset (+10L)
    await _send_cb(client, 777002, "refuel_menu")
    assert "Заправка бака" in _last_message_text(calls)

    await _send_cb(client, 777002, f"refuel_ask:{gen.id}:10")
    assert "Підтвердження заправки" in _last_message_text(calls)

    await _send_cb(client, 777002, f"refuel_do:{gen.id}:10")
    refuel_res = _last_message_text(calls)
    assert "заправлено (+10 л)" in refuel_res

    await db_session.refresh(gen)
    await db_session.refresh(stock)
    assert gen.fuel_tank_level_l == pytest.approx(20.0, abs=0.05)
    assert stock.current_balance_l == pytest.approx(90.0, abs=0.05)

    # 4. Tank refuel via custom text liters (+5.5L)
    await _send_cb(client, 777002, f"refuel_custom:{gen.id}")
    await _send_msg(client, 777002, "5,5")
    assert "Підтвердження заправки" in _last_message_text(calls)
    assert "+5.5 л" in _last_message_text(calls)

    # 5. Tank refuel blocked when generator is RUNNING
    gen.status = "RUNNING"
    await db_session.commit()
    await _send_cb(client, 777002, f"refuel_gen:{gen.id}")
    assert "Заправка під час роботи заборонена" in _last_message_text(calls)
    gen.status = "STOPPED"
    await db_session.commit()

    # 6. Faults & TO hub + create fault + resolve fault (SuperAdmin has faults:manage)
    await _send_cb(client, 777002, f"fault_sev:{gen.id}:HIGH")
    await _send_msg(client, 777002, "Підтікання мастила біля фільтра")
    assert "зареєстровано" in _last_message_text(calls)

    created_fault = (
        await db_session.execute(select(Fault).where(Fault.generator_id == gen.id).order_by(Fault.id.desc()))
    ).scalars().first()
    assert created_fault is not None

    await _send_cb(client, 777001, "faults_hub")
    hub_txt = _last_message_text(calls)
    assert f"#{created_fault.id}" in hub_txt
    assert "Регламентне ТО" in hub_txt

    # Operator without faults:manage cannot resolve
    await _send_cb(client, 777002, f"fault_do_res:{created_fault.id}")
    assert "Недостатньо прав" in _last_message_text(calls)

    # SuperAdmin resolves with custom note via draft message
    await _send_cb(client, 777001, f"fault_res_note:{created_fault.id}")
    await _send_msg(client, 777001, "Замінено прокладку фільтра, перевірено під навантаженням")
    assert "позначено як вирішену" in _last_message_text(calls)

    await db_session.refresh(created_fault)
    assert created_fault.status == "RESOLVED"
    assert "прокладку" in (created_fault.resolution_notes or "")


@pytest.mark.asyncio
async def test_telegram_environment_reports_pdf_and_network_summary(
    client: AsyncClient,
    superadmin_auth: dict,
    operator_auth: dict,
    db_session: AsyncSession,
    monkeypatch,
):
    calls = await _configure_bot(db_session, monkeypatch)

    admin_user = (await db_session.execute(select(User).where(User.login == "superadmin"))).scalars().first()
    op_user = (await db_session.execute(select(User).where(User.login == "operator1"))).scalars().first()
    admin_user.telegram_id = 888001
    op_user.telegram_id = 888002
    await db_session.commit()

    # Mock external weather/alert/yasno calls so test is 100% offline & deterministic
    import backend.app.services.alert_service as alert_svc
    import backend.app.services.weather_service as weather_svc
    import backend.app.services.yasno_service as yasno_svc

    async def fake_alert(db, facility_id, force=False):
        return {
            "is_active": False,
            "level": "green",
            "icon": "🟢",
            "threat_title": "Тривог немає",
            "location_title": "Київ",
        }

    async def fake_weather(db, facility_id, force=False):
        return {
            "temp_c": -6.0,
            "temp_formatted": "-6°C",
            "feels_like_formatted": "-10°C",
            "description": "хмарно",
            "wind_speed_mps": 4.2,
            "icon_emoji": "☁️",
            "city": "Київ",
            "warnings": [{"level_ua": "Жовтий", "event": "Ожеледиця"}],
            "generator_tip": "Використовуйте зимове ДП.",
        }

    async def fake_yasno_raw(region_id, dso_id, force_refresh=False, timeout_sec=5.0):
        return {}

    monkeypatch.setattr(alert_svc, "get_facility_alert", fake_alert)
    monkeypatch.setattr(weather_svc, "get_facility_weather", fake_weather)
    monkeypatch.setattr(yasno_svc, "fetch_raw_yasno_schedule", fake_yasno_raw)

    # 1. Operational environment view
    await _send_cb(client, 888001, "env_status")
    env_txt = _last_message_text(calls)
    assert "Оперативна обстановка" in env_txt
    assert "Тривог немає" in env_txt
    assert "-6°C" in env_txt
    assert "Ожеледиця" in env_txt

    # 2. Network summary: allowed for superadmin, blocked for operator
    await _send_cb(client, 888002, "network_summary")
    assert "лише адміністраторам" in _last_message_text(calls)

    await _send_cb(client, 888001, "network_summary")
    net_txt = _last_message_text(calls)
    assert "Зведення мережі" in net_txt

    # 3. Reports summary & signed PAdES PDF delivery via sendDocument
    await _send_cb(client, 888001, "reports_menu")
    assert "Оперативні звіти та PDF" in _last_message_text(calls)

    await _send_cb(client, 888001, "rep_sum:7")
    sum_txt = _last_message_text(calls)
    assert "Зведення за останні 7 днів" in sum_txt
    assert "Собівартість" in sum_txt

    await _send_cb(client, 888001, "rep_pdf:7")
    doc_calls = [(m, p) for m, p in calls if m == "sendDocument"]
    assert len(doc_calls) == 1
    doc_payload = doc_calls[0][1]
    assert doc_payload["filename"].endswith(".pdf")
    assert doc_payload["file_size"] > 1000
    assert "SHA-256" in doc_payload["caption"]


@pytest.mark.asyncio
async def test_actionable_notification_keyboard_rbac(db_session: AsyncSession):
    admin_user = await tgs._find_user_by_telegram_id(db_session, -1)
    assert admin_user is None

    # Load real superadmin & create a mock read-only viewer-like user
    sup = (await db_session.execute(select(User).where(User.login == "superadmin"))).scalars().first()
    sup_full = await tgs._find_user_by_telegram_id(db_session, sup.telegram_id) if sup.telegram_id else sup

    kb_low_admin = tgs.build_notification_keyboard("LOW_FUEL", user=sup_full, generator_id=3, facility_id=1)
    flat_admin = [b.get("callback_data") for r in kb_low_admin["inline_keyboard"] for b in r if b.get("callback_data")]
    assert "refuel_gen:3" in flat_admin

    # None / viewer user must NOT receive mutating refuel or stop buttons
    kb_low_viewer = tgs.build_notification_keyboard("LOW_FUEL", user=None, generator_id=3, facility_id=1)
    flat_viewer = [b.get("callback_data") for r in kb_low_viewer["inline_keyboard"] for b in r if b.get("callback_data")]
    assert "refuel_gen:3" not in flat_viewer
    assert "fuel_status" in flat_viewer

    kb_start_admin = tgs.build_notification_keyboard("GENERATOR_START", user=sup_full, generator_id=3, facility_id=1)
    flat_start = [b.get("callback_data") for r in kb_start_admin["inline_keyboard"] for b in r if b.get("callback_data")]
    assert "gen_ask_stop:3" in flat_start


@pytest.mark.asyncio
async def test_telegram_errors_forwarded_to_tracebox(
    client: AsyncClient,
    superadmin_auth: dict,
    db_session: AsyncSession,
    monkeypatch,
):
    await _configure_bot(db_session, monkeypatch)

    admin_user = (await db_session.execute(select(User).where(User.login == "superadmin"))).scalars().first()
    admin_user.telegram_id = 999001
    await db_session.commit()

    captured = []
    import backend.app.core.tracebox as tb_sdk

    def fake_capture(exc=None, **kwargs):
        captured.append((exc, kwargs))
        return "evt-test-1"

    monkeypatch.setattr(tb_sdk, "capture_exception", fake_capture)

    # 1. Unexpected exception inside PDF generation is reported with action="pdf_report"
    import backend.app.services.telegram.reports as tg_reports

    async def boom_pdf(*args, **kwargs):
        raise RuntimeError("Synthetic PDF crash for TraceBox test")

    monkeypatch.setattr(tg_reports, "generate_signed_pdf_report", boom_pdf)
    await _send_cb(client, 999001, "rep_pdf:7")

    assert len(captured) == 1
    assert isinstance(captured[0][0], RuntimeError)
    assert captured[0][1]["tags"] == {"component": "telegram-bot", "action": "pdf_report"}
    assert captured[0][1]["user"]["username"] == "superadmin"

    # 2. Unhandled exception in top-level webhook returns HTTP 200 ok=True AND forwards to TraceBox
    import backend.app.api.v1.telegram as tg_router

    async def boom_webhook(*args, **kwargs):
        raise ValueError("Synthetic unhandled webhook crash")

    monkeypatch.setattr(tg_router, "handle_telegram_update", boom_webhook)
    await _send_cb(client, 999001, "gen_status")

    assert len(captured) == 2
    assert isinstance(captured[1][0], ValueError)
    assert captured[1][1]["tags"] == {"component": "telegram-bot", "action": "webhook"}
    assert captured[1][1]["extra"] == {"update_type": "callback_query", "callback_action": "gen_status"}
    assert captured[1][1]["user"] == {"id": "tg:999001"}


@pytest.mark.asyncio
async def test_dispatch_telegram_notifications_imports_user_and_sends(
    db_session, monkeypatch
):
    """Regression test: _dispatch_telegram_notifications must import User and send without NameError."""
    from backend.app.core.timezone import now_utc
    from backend.app.models.user import User
    from backend.app.services.notification_service import _dispatch_telegram_notifications
    from backend.app.services import telegram_service

    user = User(
        login="tg_notif_recipient",
        email="tg_notif@example.com",
        password_hash="x",
        full_name="TG Recipient",
        is_active=True,
        is_superadmin=True,
        telegram_id=77712345,
        telegram_notifications_enabled=True,
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)

    sent = []

    async def fake_send(chat_id, text, reply_markup=None, **kwargs):
        sent.append((chat_id, text))
        return True

    monkeypatch.setattr(telegram_service, "get_telegram_bot_token", lambda: "123456:fake-token")
    monkeypatch.setattr(telegram_service, "send_telegram_message", fake_send)

    count = await _dispatch_telegram_notifications(
        db=db_session,
        title="Запуск генератора",
        body="Тестове повідомлення",
        generator_id=None,
        facility_id=None,
        target_user_id=user.id,
        now=now_utc(),
        schedule_cache={},
    )

    assert count == 1
    assert len(sent) == 1
    assert sent[0][0] == 77712345
    assert "Запуск генератора" in sent[0][1]

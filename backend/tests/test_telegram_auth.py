import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import backend.app.services.telegram_service as tgs
from backend.app.models.user import TelegramAuthSession, User
from backend.app.services.settings_service import update_system_settings


@pytest.mark.asyncio
async def test_telegram_login_variant_b_and_admin_linking(
    client: AsyncClient,
    superadmin_auth: dict,
    operator_auth: dict,
    db_session: AsyncSession,
    monkeypatch,
):
    # Configure fake bot settings in DB (never real secrets in tests!)
    await update_system_settings(
        db=db_session,
        updates={
            "telegram_bot_token": "123456:TEST_FAKE_TOKEN",
            "telegram_bot_username": "sdgen_test_bot",
            "telegram_webhook_secret": "test-webhook-secret-xyz",
            "telegram_auth_enabled": True,
        },
    )

    sent_calls = []

    async def fake_tg_api(method, payload=None, bot_token_override=None, timeout=8.0):
        sent_calls.append((method, payload or {}))
        return {"ok": True, "result": {"message_id": 101}}

    monkeypatch.setattr(tgs, "telegram_api_call", fake_tg_api)

    # 1. Public providers endpoint shows Telegram enabled
    prov = await client.get("/api/v1/auth/providers")
    assert prov.status_code == 200
    assert prov.json()["telegram_enabled"] is True
    assert prov.json()["telegram_bot_username"] == "sdgen_test_bot"

    # 2. Start Telegram login session
    start_res = await client.post("/api/v1/auth/telegram/start")
    assert start_res.status_code == 200
    sess_token = start_res.json()["session_token"]
    assert "t.me/sdgen_test_bot?start=auth_" in start_res.json()["bot_url"]

    # 3. Webhook rejects invalid secret -> 403
    bad_wh = await client.post(
        "/api/v1/telegram/webhook",
        json={"message": {"chat": {"id": 555001, "type": "private"}, "from": {"id": 555001}, "text": "/start"}},
        headers={"X-Telegram-Bot-Api-Secret-Token": "wrong-secret"},
    )
    assert bad_wh.status_code == 403

    # 4. User taps deep link in Telegram -> bot sends inline confirmation buttons
    wh_msg = await client.post(
        "/api/v1/telegram/webhook",
        json={
            "message": {
                "chat": {"id": 555001, "type": "private"},
                "from": {"id": 555001, "username": "new_tg_user", "first_name": "Олег", "last_name": "Тест"},
                "text": f"/start auth_{sess_token}",
            }
        },
        headers={"X-Telegram-Bot-Api-Secret-Token": "test-webhook-secret-xyz"},
    )
    assert wh_msg.status_code == 200
    sess_row = (
        await db_session.execute(
            select(TelegramAuthSession).where(TelegramAuthSession.token_hash == tgs.hash_auth_token(sess_token))
        )
    ).scalars().first()
    assert sess_row is not None
    assert sess_row.status == "pending"

    # 5. User clicks "✅ Підтвердити вхід" -> Variant B viewer created with facility_id=None
    wh_cb = await client.post(
        "/api/v1/telegram/webhook",
        json={
            "callback_query": {
                "id": "cb-1",
                "data": f"auth_ok:{sess_row.id}",
                "from": {"id": 555001, "username": "new_tg_user", "first_name": "Олег", "last_name": "Тест"},
                "message": {"message_id": 101, "chat": {"id": 555001, "type": "private"}},
            }
        },
        headers={"X-Telegram-Bot-Api-Secret-Token": "test-webhook-secret-xyz"},
    )
    assert wh_cb.status_code == 200

    # 6. Client polls -> receives JWT and Variant B viewer profile (facility_id is None!)
    poll_res = await client.get(f"/api/v1/auth/telegram/poll?token={sess_token}")
    assert poll_res.status_code == 200
    poll_data = poll_res.json()
    assert poll_data["status"] == "confirmed"
    assert poll_data["access_token"]
    new_user = poll_data["user"]
    assert new_user["telegram_id"] == 555001
    assert new_user["facility_id"] is None
    assert "viewer" in new_user["roles"]

    # 7. SuperAdmin links this Telegram viewer to existing operator1
    me_op = (await client.get("/api/v1/auth/me", headers=operator_auth)).json()
    op_id = me_op["id"]

    link_res = await client.post(
        f"/api/v1/users/{new_user['id']}/link-to/{op_id}",
        headers=superadmin_auth,
    )
    assert link_res.status_code == 200
    linked = link_res.json()
    assert linked["id"] == op_id
    assert linked["telegram_id"] == 555001
    assert linked["telegram_username"] == "new_tg_user"

    # Temporary viewer user was cleanly removed
    gone = await db_session.get(User, new_user["id"])
    assert gone is None

    # 8. Test bot inline menu callbacks (gen_status, fuel_status, my_profile, toggle_tg_notif, gen_ctrl, menu)
    for cb_key in ("gen_status", "fuel_status", "my_profile", "toggle_tg_notif", "gen_ctrl", "menu"):
        cb_res = await client.post(
            "/api/v1/telegram/webhook",
            json={
                "callback_query": {
                    "id": f"cb-{cb_key}",
                    "data": cb_key,
                    "from": {"id": 555001, "username": "new_tg_user", "first_name": "Олег"},
                    "message": {"message_id": 102, "chat": {"id": 555001, "type": "private"}},
                }
            },
            headers={"X-Telegram-Bot-Api-Secret-Token": "test-webhook-secret-xyz"},
        )
        assert cb_res.status_code == 200
        assert cb_res.json().get("ok") is True

    # Verify toggle_tg_notif flipped telegram_notifications_enabled to True
    me_after = (await client.get("/api/v1/auth/me", headers=operator_auth)).json()
    assert me_after["telegram_notifications_enabled"] is True


@pytest.mark.asyncio
async def test_smart_open_app_and_apk_download_menu(client):
    """Перевіряє /api/v1/auth/open-app (Android Intent vs Desktop 302) та кнопку «Скачати APK» у меню бота."""
    from backend.app.services.telegram_service import _build_main_menu_payload

    # 1. Desktop UA -> immediate 302 redirect to web app
    res_desktop = await client.get(
        "/api/v1/auth/open-app",
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0"},
        follow_redirects=False,
    )
    assert res_desktop.status_code == 302
    assert res_desktop.headers["location"].startswith("https://")

    # 2. Android UA -> HTML with Android Intent + browser_fallback_url
    res_android = await client.get(
        "/api/v1/auth/open-app",
        headers={"User-Agent": "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 Chrome/131.0"},
        follow_redirects=False,
    )
    assert res_android.status_code == 200
    assert "intent://open#Intent;package=ua.pp.sdgen.app;" in res_android.text
    assert "S.browser_fallback_url=" in res_android.text

    # 3. Bot menu includes smart open-app link and direct latest APK download button
    _, kb = _build_main_menu_payload(None)
    flat_buttons = [btn for row in kb["inline_keyboard"] for btn in row]
    urls = {btn["text"]: btn.get("url") for btn in flat_buttons}
    assert urls["⚡ Відкрити SD-GEN016"].endswith("/api/v1/auth/open-app")
    assert urls["📲 Скачати APK"].endswith("/ota/download/latest.apk")

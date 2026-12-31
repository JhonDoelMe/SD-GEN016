"""Tests for superadmin registration email notifications and user/admin account unlinking."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.security import create_access_token, get_password_hash
from backend.app.models.user import User
from backend.app.services.email_service import send_new_user_registered_email


@pytest.mark.asyncio
async def test_send_new_user_registered_email_targets_all_active_superadmins(db_session: AsyncSession):
    sa1 = User(
        login="sa_email_1",
        full_name="Суперадмін Один",
        email="sa1@example.com",
        password_hash=get_password_hash("StrongPass1!"),
        is_active=True,
        is_superadmin=True,
    )
    sa2 = User(
        login="sa_email_2",
        full_name="Суперадмін Два",
        email="sa2@example.com",
        password_hash=get_password_hash("StrongPass1!"),
        is_active=True,
        is_superadmin=True,
    )
    sa_inactive = User(
        login="sa_inactive",
        full_name="Неактивний",
        email="inactive@example.com",
        password_hash=get_password_hash("StrongPass1!"),
        is_active=False,
        is_superadmin=True,
    )
    sa_no_email = User(
        login="sa_no_email",
        full_name="Без пошти",
        email=None,
        password_hash=get_password_hash("StrongPass1!"),
        is_active=True,
        is_superadmin=True,
    )
    db_session.add_all([sa1, sa2, sa_inactive, sa_no_email])
    await db_session.commit()

    fake_user = SimpleNamespace(
        id=999,
        full_name="Новий Оператор",
        login="g_newop",
        email="newop@example.com",
        email_verified=False,
        roles=[SimpleNamespace(name="viewer")],
        is_active=True,
        facility_id=None,
        telegram_id=123456,
        telegram_username="newop_tg",
        google_sub="sub-abc",
    )

    with patch("backend.app.services.email_service.get_runtime_setting", return_value=True), \
         patch("backend.app.services.email_service._send_personalized_email", new_callable=AsyncMock, return_value=(True, "ok")) as mock_send:
        ok, _ = await send_new_user_registered_email(
            db=db_session,
            user=fake_user,
            registration_method="Вхід через Google (самореєстрація)",
            ip_address="203.0.113.10",
            device_info="Android 14",
        )
        assert ok is True
        mock_send.assert_awaited_once()
        kwargs = mock_send.await_args.kwargs
        assert "sa1@example.com" in kwargs["recipients"]
        assert "sa2@example.com" in kwargs["recipients"]
        assert "inactive@example.com" not in kwargs["recipients"]
        html_body = kwargs["content_html"]
        assert "Новий Оператор" in html_body
        assert "g_newop" in html_body
        assert "newop@example.com" in html_body
        assert "203.0.113.10" in html_body
        assert "Android 14" in html_body
        assert "@newop_tg" in html_body

    with patch("backend.app.services.email_service.get_runtime_setting", return_value=False), \
         patch("backend.app.services.email_service._send_personalized_email", new_callable=AsyncMock) as mock_send_off:
        ok_off, _ = await send_new_user_registered_email(
            db=db_session,
            user=fake_user,
            registration_method="Вхід через Google (самореєстрація)",
        )
        assert ok_off is False
        mock_send_off.assert_not_awaited()


@pytest.mark.asyncio
async def test_user_cannot_unlink_last_login_method_but_can_unlink_when_second_exists(
    client: AsyncClient,
    db_session: AsyncSession,
):
    tg_only = User(
        login="tg_only_user",
        full_name="TG Only",
        password_hash=get_password_hash("RandomPass1!"),
        is_active=True,
        is_superadmin=False,
        telegram_id=777001,
        telegram_username="tgonly",
        auth_provider="telegram",
    )
    db_session.add(tg_only)
    await db_session.commit()
    token = create_access_token({"sub": str(tg_only.id), "login": tg_only.login})
    headers = {"Authorization": f"Bearer {token}"}

    resp_block = await client.delete("/api/v1/auth/me/telegram", headers=headers)
    assert resp_block.status_code == 400
    assert "єдиний спосіб входу" in resp_block.json()["detail"]

    # Add Google as a second login method -> unlinking Telegram must succeed
    tg_only.google_sub = "google-sub-777"
    await db_session.commit()

    resp_ok = await client.delete("/api/v1/auth/me/telegram", headers=headers)
    assert resp_ok.status_code == 200
    assert resp_ok.json()["telegram_id"] is None


@pytest.mark.asyncio
async def test_admin_can_unlink_telegram_and_google_even_if_last_method(
    client: AsyncClient,
    db_session: AsyncSession,
):
    admin = User(
        login="sa_unlinker",
        full_name="Super Admin",
        password_hash=get_password_hash("AdminPass1!"),
        is_active=True,
        is_superadmin=True,
    )
    target = User(
        login="ext_target",
        full_name="External Target",
        password_hash=get_password_hash("RandomPass1!"),
        is_active=True,
        is_superadmin=False,
        telegram_id=888001,
        telegram_username="exttarget",
        google_sub="google-sub-888",
        auth_provider="google",
    )
    db_session.add_all([admin, target])
    await db_session.commit()

    token = create_access_token({"sub": str(admin.id), "login": admin.login})
    headers = {"Authorization": f"Bearer {token}"}

    r_bad = await client.delete(f"/api/v1/users/{target.id}/unlink/github", headers=headers)
    assert r_bad.status_code == 400

    r_tg = await client.delete(f"/api/v1/users/{target.id}/unlink/telegram", headers=headers)
    assert r_tg.status_code == 200
    assert r_tg.json()["telegram_id"] is None

    r_g = await client.delete(f"/api/v1/users/{target.id}/unlink/google", headers=headers)
    assert r_g.status_code == 200
    refreshed = (await db_session.execute(select(User).where(User.id == target.id))).scalars().first()
    assert refreshed.google_sub is None

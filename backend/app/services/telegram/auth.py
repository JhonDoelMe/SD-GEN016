# -*- coding: utf-8 -*-
"""
Telegram Bot Deep-Link Auth & Account Linking (Variant B Pending Viewer).
"""

from __future__ import annotations

import datetime
import logging
import re
import secrets
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger("sd_gen016.telegram_auth")

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.security import get_password_hash
from backend.app.core.timezone import now_utc
from backend.app.models.user import Role, TelegramAuthSession, User
from backend.app.services.audit_service import log_audit
from backend.app.services.settings_service import get_runtime_setting, update_system_settings
from backend.app.services.telegram.client import (
    AUTH_SESSION_TTL_SECONDS,
    _esc_html,
    _find_user_by_telegram_id,
    _public_app_url,
    _smart_open_app_url,
    call_telegram_api,
    get_telegram_bot_username,
    hash_auth_token,
    send_telegram_dm,
)


async def create_telegram_auth_session(
    db: AsyncSession,
    purpose: str = "login",
    initiator_user_id: Optional[int] = None,
    client_device: Optional[str] = None,
    client_ip: Optional[str] = None,
) -> Tuple[str, str, int]:
    """Creates a short-lived one-time Telegram deep-link auth/link session."""
    bot_username = get_telegram_bot_username()
    if not bot_username:
        me = await call_telegram_api("getMe")
        if me.get("ok") and isinstance(me.get("result"), dict):
            bot_username = str(me["result"].get("username") or "").strip().lstrip("@")
            if bot_username:
                await update_system_settings(db=db, updates={"telegram_bot_username": bot_username})

    if not bot_username:
        raise ValueError("Telegram-бот ще не налаштований адміністратором")

    now = now_utc(naive=True)
    try:
        stale_cutoff = now - datetime.timedelta(hours=1)
        await db.execute(delete(TelegramAuthSession).where(TelegramAuthSession.expires_at < stale_cutoff))
    except Exception:
        pass

    raw_token = secrets.token_urlsafe(24)
    sess = TelegramAuthSession(
        token_hash=hash_auth_token(raw_token),
        purpose=purpose,
        initiator_user_id=initiator_user_id,
        status="pending",
        client_device=(client_device or "")[:120] or None,
        client_ip=(client_ip or "")[:45] or None,
        expires_at=now + datetime.timedelta(seconds=AUTH_SESSION_TTL_SECONDS),
        created_at=now,
    )
    db.add(sess)
    await db.commit()

    prefix = "link_" if purpose == "link" else "auth_"
    bot_url = f"https://t.me/{bot_username}?start={prefix}{raw_token}"
    return raw_token, bot_url, AUTH_SESSION_TTL_SECONDS


async def _auto_register_telegram_viewer(
    db: AsyncSession,
    telegram_id: int,
    telegram_username: Optional[str],
    full_name: str,
) -> User:
    """Варіант Б: створює нового користувача з роллю viewer і facility_id=None."""
    viewer_role = (await db.execute(select(Role).where(Role.name == "viewer"))).scalars().first()
    clean_uname = re.sub(r"[^a-zA-Z0-9_.\-]", "", str(telegram_username or "").strip())[:32]
    base_login = f"tg_{clean_uname}" if len(clean_uname) >= 2 else f"tg_{telegram_id}"
    candidate_login = base_login[:50]

    existing = (await db.execute(select(User).where(User.login == candidate_login))).scalars().first()
    if existing:
        candidate_login = f"tg_{telegram_id}"[:50]

    random_pwd_hash = get_password_hash(secrets.token_urlsafe(24) + "A1")
    new_user = User(
        login=candidate_login,
        full_name=(full_name or f"Telegram #{telegram_id}")[:150],
        email=None,
        password_hash=random_pwd_hash,
        is_active=True,
        is_superadmin=False,
        email_notifications_enabled=False,
        facility_id=None,
        telegram_id=int(telegram_id),
        telegram_username=(telegram_username or "").strip().lstrip("@")[:100] or None,
        auth_provider="telegram",
    )
    if viewer_role:
        new_user.roles = [viewer_role]
    db.add(new_user)
    await db.flush()

    await log_audit(
        db=db,
        action="USER_SELF_REGISTERED_TELEGRAM",
        entity_type="User",
        entity_id=str(new_user.id),
        user_id=new_user.id,
        details={
            "login": new_user.login,
            "telegram_username": new_user.telegram_username,
            "role": "viewer",
            "facility_id": None,
        },
    )
    return new_user


async def handle_auth_callback(
    db: AsyncSession,
    cb_data: str,
    tg_id: Any,
    tg_username: Optional[str],
    tg_full_name: str,
    chat_id: Any,
    msg_id: Any,
) -> Dict[str, Any]:
    is_confirm = cb_data.startswith("auth_ok:")
    try:
        sess_id = int(cb_data.split(":", 1)[1])
    except ValueError:
        return {"ok": True}

    sess = await db.get(TelegramAuthSession, sess_id)
    now = now_utc(naive=True)
    if not sess or sess.status != "pending" or sess.expires_at < now:
        if chat_id and msg_id:
            await call_telegram_api(
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": msg_id,
                    "text": "⏱️ Термін дії цього запиту вичерпано. Спробуйте ще раз у SD-GEN016.",
                    "reply_markup": {"inline_keyboard": [[{"text": "⚡ Відкрити SD-GEN016", "url": _smart_open_app_url()}]]},
                },
            )
        return {"ok": True}

    clean_tg_username = (tg_username or "").strip().lstrip("@")[:100] or None
    # Atomically claim pending session before any mutation to prevent concurrent overwrite/replay (TZ19 K-3)
    claim_status = "cancelled" if not is_confirm else "processing"
    claim_values: Dict[str, Any] = {"status": claim_status}
    if is_confirm:
        claim_values.update({
            "telegram_id": int(tg_id),
            "telegram_username": clean_tg_username,
            "telegram_full_name": tg_full_name[:255],
        })
    claim = await db.execute(
        update(TelegramAuthSession)
        .where(
            TelegramAuthSession.id == sess_id,
            TelegramAuthSession.status == "pending",
            TelegramAuthSession.expires_at >= now,
        )
        .values(**claim_values)
    )
    if (claim.rowcount or 0) != 1:
        await db.rollback()
        if chat_id and msg_id:
            await call_telegram_api(
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": msg_id,
                    "text": "⏱️ Термін дії цього запиту вичерпано або його вже оброблено. Спробуйте ще раз у SD-GEN016.",
                    "reply_markup": {"inline_keyboard": [[{"text": "⚡ Відкрити SD-GEN016", "url": _smart_open_app_url()}]]},
                },
            )
        return {"ok": True}

    if not is_confirm:
        await db.commit()
        if chat_id and msg_id:
            await call_telegram_api(
                "editMessageText",
                {"chat_id": chat_id, "message_id": msg_id, "text": "❌ Запит скасовано."},
            )
        return {"ok": True}

    await db.refresh(sess)
    sess.telegram_id = int(tg_id)
    sess.telegram_username = clean_tg_username
    sess.telegram_full_name = tg_full_name[:255]

    if sess.purpose == "link" and sess.initiator_user_id:
        conflict = await _find_user_by_telegram_id(db, int(tg_id), include_inactive=True)
        if conflict and conflict.id != sess.initiator_user_id:
            sess.status = "cancelled"
            await db.commit()
            if chat_id and msg_id:
                await call_telegram_api(
                    "editMessageText",
                    {
                        "chat_id": chat_id,
                        "message_id": msg_id,
                        "text": "⚠️ Цей Telegram уже прив'язано до іншого облікового запису в SD-GEN016. Зверніться до адміністратора.",
                    },
                )
            return {"ok": True}
        target_user = await db.get(User, sess.initiator_user_id)
        if not target_user or not target_user.is_active:
            sess.status = "cancelled"
            await db.commit()
            if chat_id and msg_id:
                await call_telegram_api(
                    "editMessageText",
                    {
                        "chat_id": chat_id,
                        "message_id": msg_id,
                        "text": "⛔ Цільовий обліковий запис недоступний або деактивований адміністратором.",
                    },
                )
            return {"ok": True}
        target_user.telegram_id = int(tg_id)
        target_user.telegram_username = sess.telegram_username
        sess.resolved_user_id = target_user.id
        sess.status = "confirmed"
        await log_audit(
            db=db,
            action="TELEGRAM_LINKED",
            entity_type="User",
            entity_id=str(target_user.id),
            user_id=target_user.id,
            details={"telegram_username": sess.telegram_username},
            ip_address=sess.client_ip,
        )
        await db.commit()
        if chat_id and msg_id:
            is_apk_sess = "android apk" in str(sess.client_device or "").lower()
            return_btn = (
                {"text": "📱 Повернутися в додаток SD-GEN016", "url": f"{_public_app_url()}/api/v1/auth/return-app"}
                if is_apk_sess
                else {"text": "⚡ Повернутися на сайт SD-GEN016", "url": _public_app_url()}
            )
            await call_telegram_api(
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": msg_id,
                    "parse_mode": "HTML",
                    "text": (
                        f"✅ <b>Telegram успішно прив'язано!</b>\n"
                        f"Профіль: <b>{_esc_html(target_user.full_name)}</b> (@{_esc_html(target_user.login)})\n\n"
                        "Тепер ви можете входити в SD-GEN016 в 1 клік без пароля."
                    ),
                    "reply_markup": {
                        "inline_keyboard": [
                            [return_btn],
                            [{"text": "🏠 Головне меню", "callback_data": "menu"}],
                        ]
                    },
                },
            )
        return {"ok": True}

    user = await _find_user_by_telegram_id(db, int(tg_id), include_inactive=True)
    is_new_user = False
    if user:
        if not user.is_active:
            sess.status = "cancelled"
            await db.commit()
            if chat_id and msg_id:
                await call_telegram_api(
                    "editMessageText",
                    {"chat_id": chat_id, "message_id": msg_id, "text": "⛔ Ваш обліковий запис деактивовано адміністратором."},
                )
            return {"ok": True}
        if sess.telegram_username and user.telegram_username != sess.telegram_username:
            user.telegram_username = sess.telegram_username
    else:
        if not bool(get_runtime_setting("allow_external_self_registration", True)):
            sess.status = "cancelled"
            await log_audit(
                db=db,
                action="AUTH_SELF_REGISTRATION_BLOCKED",
                entity_type="User",
                entity_id="telegram",
                user_id=None,
                details={"provider": "telegram", "telegram_id": int(tg_id), "telegram_username": sess.telegram_username},
                ip_address=sess.client_ip,
            )
            await db.commit()
            if chat_id and msg_id:
                await call_telegram_api(
                    "editMessageText",
                    {
                        "chat_id": chat_id,
                        "message_id": msg_id,
                        "text": "🔒 Самореєстрацію нових користувачів вимкнено адміністратором. Зверніться до адміністратора для прив'язки вашого Telegram до робочого профілю.",
                    },
                )
            return {"ok": True}
        user = await _auto_register_telegram_viewer(db, int(tg_id), sess.telegram_username, tg_full_name)
        is_new_user = True

    sess.resolved_user_id = user.id
    sess.status = "confirmed"
    await db.commit()

    if is_new_user:
        try:
            from backend.app.services.notification_service import send_push_notification
            await send_push_notification(
                db=db,
                event_type="SYSTEM_ALERT",
                title="✈️ Новий користувач із Telegram",
                body=f"{user.full_name} (@{user.telegram_username or user.login}) очікує прив'язки до об'єкта або робочого акаунта.",
                url="/",
            )
        except Exception:
            pass
        try:
            from backend.app.services.email_service import send_new_user_registered_email
            await send_new_user_registered_email(
                db=db,
                user=user,
                registration_method="Вхід через Telegram (самореєстрація)",
                ip_address=sess.client_ip,
                device_info=sess.client_device,
            )
        except Exception as mail_err:
            logger.warning("Failed to send new Telegram user registration email: %s", mail_err)

    if chat_id and msg_id:
        extra_note = (
            "\n\n⏳ Створено акаунт <b>Спостерігача</b>. Очікуйте прив'язки до об'єкта адміністратором."
            if is_new_user
            else ""
        )
        is_apk_sess = "android apk" in str(sess.client_device or "").lower()
        return_btn = (
            {"text": "📱 Повернутися в додаток SD-GEN016", "url": f"{_public_app_url()}/api/v1/auth/return-app"}
            if is_apk_sess
            else {"text": "⚡ Повернутися на сайт SD-GEN016", "url": _public_app_url()}
        )
        await call_telegram_api(
            "editMessageText",
            {
                "chat_id": chat_id,
                "message_id": msg_id,
                "parse_mode": "HTML",
                "text": (
                    f"✅ <b>Вхід підтверджено!</b>\n"
                    f"Поверніться в {'додаток' if is_apk_sess else 'браузер'} SD-GEN016 — сесія активується автоматично.{extra_note}"
                ),
                "reply_markup": {
                    "inline_keyboard": [
                        [return_btn],
                        [{"text": "🏠 Головне меню", "callback_data": "menu"}],
                    ]
                },
            },
        )
    return {"ok": True}


async def handle_start_deep_link(db: AsyncSession, chat_id: int, payload_arg: str) -> bool:
    """Обробляє /start auth_<token> та /start link_<token>. Повертає True, якщо це був deep-link."""
    raw_token = None
    if payload_arg.startswith("auth_"):
        raw_token = payload_arg[5:].strip()
    elif payload_arg.startswith("link_"):
        raw_token = payload_arg[5:].strip()
    if not raw_token:
        return False

    tok_hash = hash_auth_token(raw_token)
    sess = (
        await db.execute(select(TelegramAuthSession).where(TelegramAuthSession.token_hash == tok_hash))
    ).scalars().first()
    now = now_utc(naive=True)
    if not sess or sess.status != "pending" or sess.expires_at < now:
        await send_telegram_dm(
            chat_id,
            "⏱️ Посилання для входу вже недійсне або застаріло.\nПоверніться в SD-GEN016 та натисніть кнопку входу ще раз.",
            reply_markup={"inline_keyboard": [[{"text": "⚡ Відкрити SD-GEN016", "url": _smart_open_app_url()}]]},
        )
        return True

    dev_line = f"\n📱 Пристрій: <code>{_esc_html(sess.client_device)}</code>" if sess.client_device else ""
    ip_line = f"\n🌐 IP: <code>{_esc_html(sess.client_ip)}</code>" if sess.client_ip else ""
    if sess.purpose == "link":
        prompt_text = (
            f"🔗 <b>Запит на прив'язку Telegram до SD-GEN016</b>{dev_line}{ip_line}\n\n"
            "Натисніть кнопку нижче для підтвердження:"
        )
        ok_btn_label = "✅ Прив'язати Telegram"
    else:
        prompt_text = (
            f"🔐 <b>Запит на вхід у SD-GEN016</b>{dev_line}{ip_line}\n\n"
            "Якщо це ви — натисніть кнопку нижче:"
        )
        ok_btn_label = "✅ Підтвердити вхід"

    kb = {
        "inline_keyboard": [
            [
                {"text": ok_btn_label, "callback_data": f"auth_ok:{sess.id}"},
                {"text": "❌ Скасувати", "callback_data": f"auth_no:{sess.id}"},
            ]
        ]
    }
    await send_telegram_dm(chat_id, prompt_text, reply_markup=kb)
    return True

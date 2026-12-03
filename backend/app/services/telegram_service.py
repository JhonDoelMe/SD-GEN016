# -*- coding: utf-8 -*-
"""
Сучасний кнопковий Telegram-бот SD-GEN016 (без /команд, Webhook + Inline Keyboard):
- Безшовний вхід та прив'язка акаунта через Deep-Link (`?start=auth_<token>`) для Web/PWA та Android APK.
- Варіант Б для нових користувачів: автоматичне створення акаунта з роллю `viewer` (Спостерігач)
  та `facility_id = None` (очікує прив'язки до об'єкта або існуючого співробітника адміністратором).
- Інтерактивні кнопки швидкого перегляду стану генераторів і палива для прив'язаних користувачів.
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import logging
import re
import secrets
from typing import Any, Dict, List, Optional, Tuple

import httpx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core.security import get_password_hash
from backend.app.core.timezone import now_utc
from backend.app.models.facility import Facility
from backend.app.models.fuel import FuelStock
from backend.app.models.generator import Generator
from backend.app.models.user import Role, TelegramAuthSession, User
from backend.app.services.audit_service import log_audit
from backend.app.services.settings_service import (
    get_effective_primary_domain,
    get_effective_str_setting,
    get_runtime_setting,
    update_system_settings,
)

logger = logging.getLogger("sd_gen016.telegram")

TELEGRAM_API_BASE = "https://api.telegram.org"
AUTH_SESSION_TTL_SECONDS = 300  # 5 minutes


def hash_auth_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def get_telegram_bot_token() -> str:
    return get_effective_str_setting("telegram_bot_token", "TELEGRAM_BOT_TOKEN", "").strip()


def get_telegram_bot_username() -> str:
    return get_effective_str_setting("telegram_bot_username", "TELEGRAM_BOT_USERNAME", "").strip().lstrip("@")


def get_telegram_webhook_secret() -> str:
    return get_effective_str_setting("telegram_webhook_secret", "TELEGRAM_WEBHOOK_SECRET", "").strip()


def is_telegram_auth_enabled() -> bool:
    return bool(get_telegram_bot_token()) and bool(get_runtime_setting("telegram_auth_enabled", True))


def verify_webhook_secret(header_secret: Optional[str]) -> bool:
    expected = get_telegram_webhook_secret()
    if not expected:
        return False
    return bool(header_secret) and hmac.compare_digest(str(header_secret), expected)


def _public_app_url() -> str:
    dom = get_effective_primary_domain() or "sdgen.pp.ua"
    if dom.startswith("http://") or dom.startswith("https://"):
        return dom.rstrip("/")
    return f"https://{dom}"


def _smart_open_app_url() -> str:
    """Розумне посилання: на Android відкриває встановлений APK, інакше веб-сайт."""
    return f"{_public_app_url()}/api/v1/auth/open-app"


def _latest_apk_download_url() -> str:
    """Пряме посилання на останню версію Android APK з OTA-сервера."""
    return f"{_public_app_url()}/ota/download/latest.apk"


async def telegram_api_call(
    method: str,
    payload: Optional[Dict[str, Any]] = None,
    bot_token_override: Optional[str] = None,
    timeout: float = 8.0,
) -> Dict[str, Any]:
    token = (bot_token_override or "").strip() or get_telegram_bot_token()
    if not token:
        return {"ok": False, "description": "Telegram Bot Token не налаштовано"}
    url = f"{TELEGRAM_API_BASE}/bot{token}/{method}"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, json=payload or {})
            data = resp.json()
            if not isinstance(data, dict):
                return {"ok": False, "description": f"Unexpected response HTTP {resp.status_code}"}
            return data
    except Exception as exc:
        logger.warning("Telegram API %s error: %s", method, exc)
        return {"ok": False, "description": str(exc)}


async def send_telegram_dm(
    chat_id: int,
    text: str,
    reply_markup: Optional[Dict[str, Any]] = None,
    parse_mode: str = "HTML",
) -> bool:
    payload: Dict[str, Any] = {
        "chat_id": int(chat_id),
        "text": text,
        "parse_mode": parse_mode,
        "disable_web_page_preview": True,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    res = await telegram_api_call("sendMessage", payload)
    return bool(res.get("ok"))


async def setup_telegram_bot_webhook(
    db: AsyncSession,
    bot_token_override: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Перевіряє токен (getMe), очищує застарілі /команди (deleteMyCommands),
    налаштовує сучасну кнопку меню WebApp та реєструє захищений Webhook.
    """
    token = (bot_token_override or "").strip() or get_telegram_bot_token()
    if not token:
        return {"ok": False, "message": "Telegram Bot Token не вказано"}

    me = await telegram_api_call("getMe", bot_token_override=token)
    if not me.get("ok") or not isinstance(me.get("result"), dict):
        return {"ok": False, "message": f"Telegram API відхилив токен: {me.get('description', 'невідома помилка')}"}

    bot_info = me["result"]
    bot_username = str(bot_info.get("username") or "").strip().lstrip("@")
    bot_first_name = str(bot_info.get("first_name") or bot_username or "SD-GEN016 Bot")

    webhook_secret = get_telegram_webhook_secret()
    if not webhook_secret:
        webhook_secret = secrets.token_urlsafe(24)

    updates_to_save: Dict[str, Any] = {
        "telegram_bot_username": bot_username,
        "telegram_webhook_secret": webhook_secret,
    }
    if bot_token_override and bot_token_override.strip():
        updates_to_save["telegram_bot_token"] = bot_token_override.strip()
    await update_system_settings(db=db, updates=updates_to_save)

    app_url = _public_app_url()
    webhook_url = f"{app_url}/api/v1/telegram/webhook"

    # 1. Remove legacy slash commands menu for a clean modern button-first bot
    await telegram_api_call("deleteMyCommands", {}, bot_token_override=token)

    # 2. Set modern WebApp menu button
    await telegram_api_call(
        "setChatMenuButton",
        {
            "menu_button": {
                "type": "web_app",
                "text": "⚡ SD-GEN016",
                "web_app": {"url": app_url},
            }
        },
        bot_token_override=token,
    )

    # 3. Configure Webhook with secret token
    wh = await telegram_api_call(
        "setWebhook",
        {
            "url": webhook_url,
            "secret_token": webhook_secret,
            "allowed_updates": ["message", "callback_query"],
            "drop_pending_updates": False,
        },
        bot_token_override=token,
    )
    if not wh.get("ok"):
        return {
            "ok": False,
            "bot_username": bot_username,
            "message": f"Бот @{bot_username} підключено, але не вдалося встановити Webhook: {wh.get('description')}",
        }

    return {
        "ok": True,
        "bot_username": bot_username,
        "bot_name": bot_first_name,
        "webhook_url": webhook_url,
        "message": f"Бот @{bot_username} ({bot_first_name}) активний, меню оновлено, Webhook встановлено.",
    }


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
        me = await telegram_api_call("getMe")
        if me.get("ok") and isinstance(me.get("result"), dict):
            bot_username = str(me["result"].get("username") or "").strip().lstrip("@")
            if bot_username:
                await update_system_settings(db=db, updates={"telegram_bot_username": bot_username})

    if not bot_username:
        raise ValueError("Telegram-бот ще не налаштований адміністратором")

    now = now_utc(naive=True)
    # Opportunistic cleanup of old expired sessions (> 1 hour ago)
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


def _esc_html(val: Any) -> str:
    s = str(val or "")
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# In-memory short-lived draft state for reporting a fault via bot (tg_id -> draft dict, 10 min TTL)
_PENDING_FAULT_DRAFT: Dict[int, Dict[str, Any]] = {}
_FAULT_DRAFT_TTL_SEC = 600

_ROLE_LABELS_UA = {
    "superadmin": "Суперадміністратор",
    "admin": "Адміністратор",
    "operator": "Оператор",
    "viewer": "Спостерігач",
}

_PRIORITY_LABELS_UA = {
    "MEDIUM": "🟡 Середня",
    "HIGH": "🟠 Висока",
    "CRITICAL": "🔴 Критична",
}


def _is_admin_or_super(user: Optional[User]) -> bool:
    if not user:
        return False
    return bool(user.is_superadmin) or any(
        (r.name or "").lower() in ("admin", "superadmin") for r in (user.roles or [])
    )


def _user_has_permission(user: Optional[User], perm_code: str) -> bool:
    if not user or not user.is_active:
        return False
    if user.is_superadmin:
        return True
    for r in (user.roles or []):
        for p in (getattr(r, "permissions", None) or []):
            if getattr(p, "code", "") == perm_code:
                return True
    return False


async def _get_accessible_generators(db: AsyncSession, user: User) -> List[Generator]:
    q = select(Generator).options(selectinload(Generator.facility)).where(Generator.is_active == True)
    if not _is_admin_or_super(user):
        if user.facility_id is None:
            return []
        q = q.where(Generator.facility_id == user.facility_id)
    return list((await db.execute(q.order_by(Generator.id.asc()).limit(10))).scalars().all())


def _build_main_menu_payload(user: Optional[User]) -> Tuple[str, Dict[str, Any]]:
    open_url = _smart_open_app_url()
    apk_url = _latest_apk_download_url()
    if not user:
        text = (
            "⚡ <b>SD-GEN016 — Service Desk Генератора</b>\n\n"
            "Ваш Telegram ще не прив'язаний до системи.\n"
            "Натисніть кнопку нижче, відкрийте систему та оберіть <b>«✈️ Увійти через Telegram»</b>."
        )
        kb = {
            "inline_keyboard": [
                [{"text": "⚡ Відкрити SD-GEN016", "url": open_url}],
                [{"text": "📲 Скачати APK", "url": apk_url}],
            ]
        }
        return text, kb

    is_admin_or_super = _is_admin_or_super(user)
    if not is_admin_or_super and user.facility_id is None:
        text = (
            f"👋 Вітаємо, <b>{_esc_html(user.full_name)}</b>!\n\n"
            "⏳ Ваш обліковий запис створено з роллю <b>Спостерігач</b>.\n"
            "Очікуйте, поки адміністратор прив'яже вас до об'єкта або до вашого робочого профілю.\n"
            "Як тільки доступ буде надано — я одразу напишу вам сюди!"
        )
        kb = {
            "inline_keyboard": [
                [{"text": "⚡ Відкрити SD-GEN016", "url": open_url}],
                [{"text": "🔄 Перевірити статус доступу", "callback_data": "menu"}],
                [{"text": "📲 Скачати APK", "url": apk_url}],
            ]
        }
        return text, kb

    fac_name = user.facility.name if getattr(user, "facility", None) else "Усі об'єкти"
    text = (
        f"⚡ <b>SD-GEN016</b> · <b>{_esc_html(user.full_name)}</b>\n"
        f"🏢 Об'єкт: <b>{_esc_html(fac_name)}</b>\n\n"
        "Оберіть дію кнопкою нижче:"
    )
    rows: List[List[Dict[str, Any]]] = [
        [{"text": "⚡ Відкрити SD-GEN016", "url": open_url}],
    ]
    can_operate = _user_has_permission(user, "generator:operate")
    can_fault = _user_has_permission(user, "faults:create")
    ops_row: List[Dict[str, Any]] = []
    if can_operate:
        ops_row.append({"text": "⚡ Старт / Стоп", "callback_data": "gen_ctrl"})
    if can_fault:
        ops_row.append({"text": "⚠️ Поломка", "callback_data": "fault_new"})
    if ops_row:
        rows.append(ops_row)

    rows.append([
        {"text": "📊 Поточний стан", "callback_data": "gen_status"},
        {"text": "⛽ Залишки палива", "callback_data": "fuel_status"},
    ])
    rows.append([
        {"text": "👤 Мій профіль", "callback_data": "my_profile"},
        {"text": "📲 Скачати APK", "url": apk_url},
    ])
    kb = {"inline_keyboard": rows}
    return text, kb


def _render_profile_payload(user: User) -> Tuple[str, Dict[str, Any]]:
    from backend.app.core.timezone import now_facility
    roles_ua = ", ".join(
        _ROLE_LABELS_UA.get((r.name or "").lower(), r.name) for r in (user.roles or [])
    ) or "—"
    fac_name = user.facility.name if getattr(user, "facility", None) else (
        "Усі об'єкти" if _is_admin_or_super(user) else "Не призначено"
    )
    tg_notif = bool(getattr(user, "telegram_notifications_enabled", False))
    quiet_on = bool(getattr(user, "quiet_mode_outside_work_hours", False))
    google_linked = bool(getattr(user, "google_sub", None))
    tg_label = f"@{user.telegram_username}" if user.telegram_username else f"ID {user.telegram_id}"

    text = (
        f"👤 <b>Профіль користувача</b>\n\n"
        f"• <b>ПІБ:</b> {_esc_html(user.full_name)}\n"
        f"• <b>Логін:</b> <code>{_esc_html(user.login)}</code>\n"
        f"• <b>Роль:</b> {_esc_html(roles_ua)}\n"
        f"• <b>Об'єкт:</b> {_esc_html(fac_name)}\n"
        f"• <b>Telegram:</b> {_esc_html(tg_label)}\n"
        f"• <b>Google:</b> {'✅ Прив\'язано' if google_linked else '⚪ Не прив\'язано'}\n\n"
        f"🔔 <b>Сповіщення в Telegram-бот:</b> {'✅ Увімкнено' if tg_notif else '🔕 Вимкнено'}\n"
        f"🌙 <b>Тихий режим (поза графіком):</b> {'✅ Увімкнено' if quiet_on else '☀️ Вимкнено'}\n"
        f"\n<i>🕒 {now_facility().strftime('%H:%M:%S')}</i>"
    )
    kb = {
        "inline_keyboard": [
            [{"text": "🔕 Вимкнути сповіщення в бот" if tg_notif else "🔔 Увімкнути сповіщення в бот", "callback_data": "toggle_tg_notif"}],
            [{"text": "☀️ Вимкнути тихий режим" if quiet_on else "🌙 Увімкнути тихий режим", "callback_data": "toggle_quiet_mode"}],
            [{"text": "🏠 Меню", "callback_data": "menu"}, {"text": "⚡ Відкрити", "url": _smart_open_app_url()}],
        ]
    }
    return text, kb


async def _render_gen_ctrl_payload(db: AsyncSession, user: User) -> Tuple[str, Dict[str, Any]]:
    from backend.app.core.timezone import now_facility
    if not _user_has_permission(user, "generator:operate"):
        return (
            "🔒 <b>Недостатньо прав</b>\n\nКерування запуском/зупинкою доступне лише для ролей Оператор, Адміністратор або Суперадміністратор.",
            {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]},
        )
    gens = await _get_accessible_generators(db, user)
    if not gens:
        return (
            "📊 Активних генераторів на вашому об'єкті не знайдено.",
            {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]},
        )
    lines = ["⚡ <b>Керування генераторами (Старт / Стоп):</b>\n"]
    rows: List[List[Dict[str, Any]]] = []
    for g in gens:
        st = str(g.status or "STOPPED").upper()
        fac = f" ({_esc_html(g.facility.name)})" if g.facility else ""
        fuel_l = float(getattr(g, "fuel_tank_level_l", 0) or 0)
        cap_l = float(getattr(g, "tank_capacity_l", 0) or 0)
        if st == "RUNNING":
            lines.append(f"• 🟢 <b>{_esc_html(g.name)}</b>{fac} — ПРАЦЮЄ (⛽ {fuel_l:.1f}/{cap_l:.0f} л)")
            rows.append([{"text": f"⏹️ Зупинити {g.name}", "callback_data": f"gen_ask_stop:{g.id}"}])
        elif st in ("FAULTY", "BLOCKED"):
            lines.append(f"• 🔴 <b>{_esc_html(g.name)}</b>{fac} — НЕСПРАВНИЙ (запуск заблоковано)")
        elif st in ("MAINTENANCE", "MAINTENANCE_REQUIRED"):
            lines.append(f"• 🔧 <b>{_esc_html(g.name)}</b>{fac} — ПОТРІБНЕ ТО (запуск через веб-інтерфейс)")
        else:
            lines.append(f"• ⚪ <b>{_esc_html(g.name)}</b>{fac} — ЗУПИНЕНО (⛽ {fuel_l:.1f}/{cap_l:.0f} л)")
            rows.append([{"text": f"▶️ Запустити {g.name}", "callback_data": f"gen_ask_start:{g.id}"}])
    lines.append(f"\n<i>🕒 Оновлено: {now_facility().strftime('%H:%M:%S')}</i>")
    rows.append([
        {"text": "🔄 Оновити", "callback_data": "gen_ctrl"},
        {"text": "🏠 Меню", "callback_data": "menu"},
    ])
    return "\n".join(lines), {"inline_keyboard": rows}


send_telegram_message = send_telegram_dm


async def _find_user_by_telegram_id(db: AsyncSession, tg_id: int) -> Optional[User]:
    res = await db.execute(
        select(User)
        .options(selectinload(User.roles), selectinload(User.facility))
        .where(User.telegram_id == int(tg_id))
    )
    return res.scalars().first()


async def _auto_register_telegram_viewer(
    db: AsyncSession,
    tg_id: int,
    tg_username: Optional[str],
    tg_full_name: str,
) -> User:
    """
    Варіант Б: створює нового користувача з роллю `viewer` (Спостерігач) і `facility_id = None`
    (мінімум прав, без доступу до об'єктів до прив'язки адміністратором).
    """
    viewer_role = (await db.execute(select(Role).where(Role.name == "viewer"))).scalars().first()
    clean_uname = re.sub(r"[^a-zA-Z0-9_.\-]", "", str(tg_username or "").strip())[:32]
    base_login = f"tg_{clean_uname}" if len(clean_uname) >= 2 else f"tg_{tg_id}"
    candidate_login = base_login[:50]

    # Guarantee unique login
    existing = (await db.execute(select(User).where(User.login == candidate_login))).scalars().first()
    if existing:
        candidate_login = f"tg_{tg_id}"[:50]

    random_pwd_hash = get_password_hash(secrets.token_urlsafe(24) + "A1")
    new_user = User(
        login=candidate_login,
        full_name=(tg_full_name or f"Telegram #{tg_id}")[:150],
        email=None,
        password_hash=random_pwd_hash,
        is_active=True,
        is_superadmin=False,
        email_notifications_enabled=False,
        facility_id=None,  # Variant B: unassigned until Admin/SuperAdmin approves or links
        telegram_id=int(tg_id),
        telegram_username=(tg_username or "").strip().lstrip("@")[:100] or None,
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


async def _render_generators_status_text(db: AsyncSession, user: User) -> str:
    is_admin_or_super = bool(user.is_superadmin) or any(
        r.name.lower() in ("admin", "superadmin") for r in (user.roles or [])
    )
    q = select(Generator).options(selectinload(Generator.facility)).where(Generator.is_active == True)
    if not is_admin_or_super:
        if user.facility_id is None:
            return "⏳ Об'єкт ще не призначено адміністратором."
        q = q.where(Generator.facility_id == user.facility_id)
    gens = list((await db.execute(q.order_by(Generator.id.asc()).limit(10))).scalars().all())
    if not gens:
        return "📊 Активних генераторів не знайдено."
    lines = ["📊 <b>Стан генераторів:</b>\n"]
    for g in gens:
        st = str(g.status or "STOPPED").upper()
        if st == "RUNNING":
            icon = "🟢 ПРАЦЮЄ"
        elif st in ("MAINTENANCE", "MAINTENANCE_REQUIRED"):
            icon = "🔧 ПОТРІБНЕ ТО"
        elif st in ("FAULTY", "BLOCKED"):
            icon = "🔴 НЕСПРАВНИЙ"
        else:
            icon = "⚪ ЗУПИНЕНО"
        fac = g.facility.name if g.facility else ""
        fuel_l = float(getattr(g, "fuel_tank_level_l", 0) or 0)
        cap_l = float(getattr(g, "tank_capacity_l", 0) or 0)
        hrs = float(getattr(g, "current_operating_hours", 0) or 0)
        lines.append(
            f"• <b>{_esc_html(g.name)}</b>" + (f" ({_esc_html(fac)})" if fac else "") + "\n"
            f"  {icon} · ⛽ {fuel_l:.1f}/{cap_l:.0f} л · ⏱ {hrs:.1f} год"
        )
    from backend.app.core.timezone import now_facility
    lines.append(f"\n<i>🕒 Оновлено: {now_facility().strftime('%H:%M:%S')}</i>")
    return "\n".join(lines)


async def _render_fuel_status_text(db: AsyncSession, user: User) -> str:
    is_admin_or_super = bool(user.is_superadmin) or any(
        r.name.lower() in ("admin", "superadmin") for r in (user.roles or [])
    )
    q = select(FuelStock).options(selectinload(FuelStock.facility)).where(FuelStock.is_active == True)
    if not is_admin_or_super:
        if user.facility_id is None:
            return "⏳ Об'єкт ще не призначено адміністратором."
        q = q.where(FuelStock.facility_id == user.facility_id)
    stocks = list((await db.execute(q.order_by(FuelStock.id.asc()).limit(10))).scalars().all())
    if not stocks:
        return "⛽ Складів ПММ не знайдено."
    lines = ["⛽ <b>Залишки на складах ПММ:</b>\n"]
    for st in stocks:
        fac = st.facility.name if st.facility else ""
        bal = float(st.current_balance_l or 0)
        lines.append(
            f"• <b>{_esc_html(st.name)}</b>" + (f" ({_esc_html(fac)})" if fac else "") +
            f": <b>{bal:.1f} л</b> ({_esc_html(st.fuel_type)})"
        )
    from backend.app.core.timezone import now_facility
    lines.append(f"\n<i>🕒 Оновлено: {now_facility().strftime('%H:%M:%S')}</i>")
    return "\n".join(lines)


async def handle_telegram_update(db: AsyncSession, update: Dict[str, Any]) -> Dict[str, Any]:
    """Main Telegram Webhook update dispatcher (modern button-driven UX, zero commands)."""
    if not isinstance(update, dict):
        return {"ok": True}

    # 1. Handle Inline Button Callbacks
    cb = update.get("callback_query")
    if isinstance(cb, dict):
        cb_id = str(cb.get("id") or "")
        cb_data = str(cb.get("data") or "")
        from_user = cb.get("from") or {}
        tg_id = from_user.get("id")
        tg_username = from_user.get("username")
        tg_full_name = " ".join(
            p for p in [from_user.get("first_name"), from_user.get("last_name")] if p
        ).strip() or (f"@{tg_username}" if tg_username else f"User {tg_id}")
        msg = cb.get("message") or {}
        chat_id = (msg.get("chat") or {}).get("id") or tg_id
        msg_id = msg.get("message_id")

        if cb_id:
            await telegram_api_call("answerCallbackQuery", {"callback_query_id": cb_id})

        if cb_data.startswith("auth_ok:") or cb_data.startswith("auth_no:"):
            is_confirm = cb_data.startswith("auth_ok:")
            try:
                sess_id = int(cb_data.split(":", 1)[1])
            except ValueError:
                return {"ok": True}

            sess = await db.get(TelegramAuthSession, sess_id)
            now = now_utc(naive=True)
            if not sess or sess.status != "pending" or sess.expires_at < now:
                if chat_id and msg_id:
                    await telegram_api_call(
                        "editMessageText",
                        {
                            "chat_id": chat_id,
                            "message_id": msg_id,
                            "text": "⏱️ Термін дії цього запиту вичерпано. Спробуйте ще раз у SD-GEN016.",
                            "reply_markup": {"inline_keyboard": [[{"text": "⚡ Відкрити SD-GEN016", "url": _smart_open_app_url()}]]},
                        },
                    )
                return {"ok": True}

            if not is_confirm:
                sess.status = "cancelled"
                await db.commit()
                if chat_id and msg_id:
                    await telegram_api_call(
                        "editMessageText",
                        {
                            "chat_id": chat_id,
                            "message_id": msg_id,
                            "text": "❌ Запит скасовано.",
                        },
                    )
                return {"ok": True}

            # Confirmed!
            sess.telegram_id = int(tg_id)
            sess.telegram_username = (tg_username or "").strip().lstrip("@")[:100] or None
            sess.telegram_full_name = tg_full_name[:255]

            if sess.purpose == "link" and sess.initiator_user_id:
                conflict = await _find_user_by_telegram_id(db, int(tg_id))
                if conflict and conflict.id != sess.initiator_user_id:
                    sess.status = "cancelled"
                    await db.commit()
                    if chat_id and msg_id:
                        await telegram_api_call(
                            "editMessageText",
                            {
                                "chat_id": chat_id,
                                "message_id": msg_id,
                                "text": "⚠️ Цей Telegram уже прив'язано до іншого облікового запису в SD-GEN016. Зверніться до адміністратора.",
                            },
                        )
                    return {"ok": True}
                target_user = await db.get(User, sess.initiator_user_id)
                if target_user:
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
                        await telegram_api_call(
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

            # Login flow
            user = await _find_user_by_telegram_id(db, int(tg_id))
            is_new_user = False
            if user:
                if not user.is_active:
                    sess.status = "cancelled"
                    await db.commit()
                    if chat_id and msg_id:
                        await telegram_api_call(
                            "editMessageText",
                            {
                                "chat_id": chat_id,
                                "message_id": msg_id,
                                "text": "⛔ Ваш обліковий запис деактивовано адміністратором.",
                            },
                        )
                    return {"ok": True}
                # Keep username fresh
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
                        await telegram_api_call(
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
                await telegram_api_call(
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

        # Interactive menu callbacks (zero commands!)
        linked_user = await _find_user_by_telegram_id(db, int(tg_id)) if tg_id else None

        async def _edit_or_send(msg_text: str, reply_kb: Dict[str, Any]):
            if chat_id and msg_id:
                await telegram_api_call(
                    "editMessageText",
                    {"chat_id": chat_id, "message_id": msg_id, "text": msg_text, "parse_mode": "HTML", "reply_markup": reply_kb},
                )
            elif chat_id:
                await send_telegram_dm(chat_id, msg_text, reply_markup=reply_kb)

        if cb_data == "fault_cancel":
            if tg_id:
                _PENDING_FAULT_DRAFT.pop(int(tg_id), None)
            txt, kb = _build_main_menu_payload(linked_user)
            await _edit_or_send(txt, kb)
            return {"ok": True}

        if cb_data == "my_profile" and linked_user:
            txt, kb = _render_profile_payload(linked_user)
            await _edit_or_send(txt, kb)
            return {"ok": True}

        if cb_data == "toggle_tg_notif" and linked_user:
            linked_user.telegram_notifications_enabled = not bool(getattr(linked_user, "telegram_notifications_enabled", False))
            await db.commit()
            txt, kb = _render_profile_payload(linked_user)
            await _edit_or_send(txt, kb)
            return {"ok": True}

        if cb_data == "toggle_quiet_mode" and linked_user:
            linked_user.quiet_mode_outside_work_hours = not bool(getattr(linked_user, "quiet_mode_outside_work_hours", False))
            await db.commit()
            txt, kb = _render_profile_payload(linked_user)
            await _edit_or_send(txt, kb)
            return {"ok": True}

        if cb_data == "gen_ctrl" and linked_user:
            txt, kb = await _render_gen_ctrl_payload(db, linked_user)
            await _edit_or_send(txt, kb)
            return {"ok": True}

        if (cb_data.startswith("gen_ask_start:") or cb_data.startswith("gen_ask_stop:")) and linked_user:
            if not _user_has_permission(linked_user, "generator:operate"):
                await _edit_or_send("🔒 Недостатньо прав для керування генератором.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})
                return {"ok": True}
            is_start = cb_data.startswith("gen_ask_start:")
            try:
                gid = int(cb_data.split(":", 1)[1])
            except ValueError:
                return {"ok": True}
            gens = await _get_accessible_generators(db, linked_user)
            gen = next((g for g in gens if g.id == gid), None)
            if not gen:
                await _edit_or_send("⚠️ Генератор не знайдено або немає доступу.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})
                return {"ok": True}
            action_word = "запустити" if is_start else "зупинити"
            confirm_cb = f"gen_do_start:{gen.id}" if is_start else f"gen_do_stop:{gen.id}"
            confirm_btn = "✅ Так, запустити" if is_start else "✅ Так, зупинити"
            await _edit_or_send(
                f"⚡ <b>Підтвердження дії</b>\n\nВи дійсно хочете <b>{action_word}</b> генератор <b>{_esc_html(gen.name)}</b>?\n"
                f"⛽ Бак: {float(gen.fuel_tank_level_l or 0):.1f} / {float(gen.tank_capacity_l or 0):.0f} л · ⏱ {float(gen.current_operating_hours or 0):.1f} год",
                {
                    "inline_keyboard": [
                        [{"text": confirm_btn, "callback_data": confirm_cb}, {"text": "❌ Скасувати", "callback_data": "gen_ctrl"}],
                    ]
                },
            )
            return {"ok": True}

        if (cb_data.startswith("gen_do_start:") or cb_data.startswith("gen_do_stop:")) and linked_user:
            if not _user_has_permission(linked_user, "generator:operate"):
                await _edit_or_send("🔒 Недостатньо прав для керування генератором.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})
                return {"ok": True}
            is_start = cb_data.startswith("gen_do_start:")
            try:
                gid = int(cb_data.split(":", 1)[1])
            except ValueError:
                return {"ok": True}
            gens = await _get_accessible_generators(db, linked_user)
            gen = next((g for g in gens if g.id == gid), None)
            if not gen:
                await _edit_or_send("⚠️ Генератор не знайдено або немає доступу.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})
                return {"ok": True}
            from fastapi import HTTPException
            from backend.app.services.generator_service import start_generator, stop_generator
            fac_scope = None if _is_admin_or_super(linked_user) else linked_user.facility_id
            try:
                if is_start:
                    await start_generator(
                        db=db,
                        generator_id=gen.id,
                        user_id=linked_user.id,
                        ip_address="telegram-bot",
                        facility_id=fac_scope,
                    )
                    res_txt = f"🟢 <b>Генератор {_esc_html(gen.name)} ЗАПУЩЕНО!</b>"
                else:
                    await stop_generator(
                        db=db,
                        generator_id=gen.id,
                        user_id=linked_user.id,
                        ip_address="telegram-bot",
                        reason="MANUAL",
                        facility_id=fac_scope,
                    )
                    res_txt = f"⚪ <b>Генератор {_esc_html(gen.name)} ЗУПИНЕНО!</b>"
            except HTTPException as he:
                await db.rollback()
                res_txt = f"⚠️ <b>Не вдалося виконати дію:</b>\n{_esc_html(he.detail)}"
            except Exception as exc:
                await db.rollback()
                res_txt = f"⚠️ <b>Помилка:</b> {_esc_html(str(exc))}"
            await _edit_or_send(
                res_txt,
                {
                    "inline_keyboard": [
                        [{"text": "⚡ Старт / Стоп", "callback_data": "gen_ctrl"}, {"text": "📊 Стан", "callback_data": "gen_status"}],
                        [{"text": "🏠 Меню", "callback_data": "menu"}],
                    ]
                },
            )
            return {"ok": True}

        if cb_data == "fault_new" and linked_user:
            if not _user_has_permission(linked_user, "faults:create"):
                await _edit_or_send("🔒 Недостатньо прав для реєстрації несправностей.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})
                return {"ok": True}
            gens = await _get_accessible_generators(db, linked_user)
            if not gens:
                await _edit_or_send("⚠️ Активних генераторів не знайдено.", {"inline_keyboard": [[{"text": "🏠 Меню", "callback_data": "menu"}]]})
                return {"ok": True}
            if len(gens) == 1:
                g = gens[0]
                await _edit_or_send(
                    f"⚠️ <b>Повідомити про несправність</b>\nГенератор: <b>{_esc_html(g.name)}</b>\n\nОберіть рівень критичності:",
                    {
                        "inline_keyboard": [
                            [{"text": "🟡 Середня (попередження)", "callback_data": f"fault_sev:{g.id}:MEDIUM"}],
                            [{"text": "🟠 Висока", "callback_data": f"fault_sev:{g.id}:HIGH"}],
                            [{"text": "🔴 Критична (блокує запуск)", "callback_data": f"fault_sev:{g.id}:CRITICAL"}],
                            [{"text": "❌ Скасувати", "callback_data": "fault_cancel"}],
                        ]
                    },
                )
                return {"ok": True}
            rows = [[{"text": f"⚡ {g.name}", "callback_data": f"fault_gen:{g.id}"}] for g in gens]
            rows.append([{"text": "❌ Скасувати", "callback_data": "fault_cancel"}])
            await _edit_or_send("⚠️ <b>Повідомити про несправність</b>\n\nОберіть генератор:", {"inline_keyboard": rows})
            return {"ok": True}

        if cb_data.startswith("fault_gen:") and linked_user:
            if not _user_has_permission(linked_user, "faults:create"):
                return {"ok": True}
            try:
                gid = int(cb_data.split(":", 1)[1])
            except ValueError:
                return {"ok": True}
            gens = await _get_accessible_generators(db, linked_user)
            g = next((x for x in gens if x.id == gid), None)
            if not g:
                return {"ok": True}
            await _edit_or_send(
                f"⚠️ <b>Повідомити про несправність</b>\nГенератор: <b>{_esc_html(g.name)}</b>\n\nОберіть рівень критичності:",
                {
                    "inline_keyboard": [
                        [{"text": "🟡 Середня (попередження)", "callback_data": f"fault_sev:{g.id}:MEDIUM"}],
                        [{"text": "🟠 Висока", "callback_data": f"fault_sev:{g.id}:HIGH"}],
                        [{"text": "🔴 Критична (блокує запуск)", "callback_data": f"fault_sev:{g.id}:CRITICAL"}],
                        [{"text": "❌ Скасувати", "callback_data": "fault_cancel"}],
                    ]
                },
            )
            return {"ok": True}

        if cb_data.startswith("fault_sev:") and linked_user:
            if not _user_has_permission(linked_user, "faults:create"):
                return {"ok": True}
            parts = cb_data.split(":")
            if len(parts) != 3:
                return {"ok": True}
            try:
                gid = int(parts[1])
            except ValueError:
                return {"ok": True}
            prio = parts[2].upper()
            if prio not in ("MEDIUM", "HIGH", "CRITICAL"):
                prio = "MEDIUM"
            gens = await _get_accessible_generators(db, linked_user)
            g = next((x for x in gens if x.id == gid), None)
            if not g:
                return {"ok": True}
            _PENDING_FAULT_DRAFT[int(tg_id)] = {
                "generator_id": g.id,
                "generator_name": g.name,
                "priority": prio,
                "expires_at": now_utc(naive=True) + datetime.timedelta(seconds=_FAULT_DRAFT_TTL_SEC),
            }
            await _edit_or_send(
                f"⚠️ <b>Реєстрація несправності</b>\n"
                f"• Генератор: <b>{_esc_html(g.name)}</b>\n"
                f"• Критичність: <b>{_PRIORITY_LABELS_UA.get(prio, prio)}</b>\n\n"
                "✍️ Надішліть <b>короткий опис поломки</b> наступним повідомленням у цей чат:",
                {"inline_keyboard": [[{"text": "❌ Скасувати", "callback_data": "fault_cancel"}]]},
            )
            return {"ok": True}

        if cb_data == "gen_status" and linked_user:
            txt = await _render_generators_status_text(db, linked_user)
            kb = {
                "inline_keyboard": [
                    [
                        {"text": "🔄 Оновити", "callback_data": "gen_status"},
                        {"text": "⛽ Паливо", "callback_data": "fuel_status"},
                    ],
                    [{"text": "🏠 Меню", "callback_data": "menu"}, {"text": "⚡ Відкрити", "url": _smart_open_app_url()}],
                ]
            }
            await _edit_or_send(txt, kb)
            return {"ok": True}

        if cb_data == "fuel_status" and linked_user:
            txt = await _render_fuel_status_text(db, linked_user)
            kb = {
                "inline_keyboard": [
                    [
                        {"text": "🔄 Оновити", "callback_data": "fuel_status"},
                        {"text": "📊 Генератори", "callback_data": "gen_status"},
                    ],
                    [{"text": "🏠 Меню", "callback_data": "menu"}, {"text": "⚡ Відкрити", "url": _smart_open_app_url()}],
                ]
            }
            await _edit_or_send(txt, kb)
            return {"ok": True}

        # Default: main menu
        txt, kb = _build_main_menu_payload(linked_user)
        await _edit_or_send(txt, kb)
        return {"ok": True}

    # 2. Handle incoming Messages (deep-link /start auth_... or plain message -> button menu)
    msg = update.get("message")
    if isinstance(msg, dict):
        chat = msg.get("chat") or {}
        if chat.get("type") != "private":
            return {"ok": True}
        chat_id = chat.get("id")
        from_user = msg.get("from") or {}
        tg_id = from_user.get("id")
        text = str(msg.get("text") or "").strip()

        if text.startswith("/start "):
            payload_arg = text[len("/start "):].strip()
            raw_token = None
            if payload_arg.startswith("auth_"):
                raw_token = payload_arg[5:].strip()
            elif payload_arg.startswith("link_"):
                raw_token = payload_arg[5:].strip()

            if raw_token:
                tok_hash = hash_auth_token(raw_token)
                sess = (
                    await db.execute(
                        select(TelegramAuthSession).where(TelegramAuthSession.token_hash == tok_hash)
                    )
                ).scalars().first()
                now = now_utc(naive=True)
                if not sess or sess.status != "pending" or sess.expires_at < now:
                    await send_telegram_dm(
                        chat_id,
                        "⏱️ Посилання для входу вже недійсне або застаріло.\nПоверніться в SD-GEN016 та натисніть кнопку входу ще раз.",
                        reply_markup={"inline_keyboard": [[{"text": "⚡ Відкрити SD-GEN016", "url": _smart_open_app_url()}]]},
                    )
                    return {"ok": True}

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
                return {"ok": True}

        # Check if user is replying to an active Fault Report draft
        linked_user = await _find_user_by_telegram_id(db, int(tg_id)) if tg_id else None
        if linked_user and tg_id and int(tg_id) in _PENDING_FAULT_DRAFT and text and not text.startswith("/"):
            draft = _PENDING_FAULT_DRAFT.pop(int(tg_id), None)
            if draft and draft.get("expires_at") and draft["expires_at"] >= now_utc(naive=True):
                if _user_has_permission(linked_user, "faults:create"):
                    from fastapi import HTTPException
                    from backend.app.schemas.fault import FaultCreate
                    from backend.app.services.fault_service import create_fault
                    clean_desc = text[:1000]
                    title = clean_desc[:80] if len(clean_desc) > 80 else clean_desc
                    fac_scope = None if _is_admin_or_super(linked_user) else linked_user.facility_id
                    try:
                        fault = await create_fault(
                            db=db,
                            fault_data=FaultCreate(
                                generator_id=int(draft["generator_id"]),
                                title=title,
                                description=clean_desc,
                                priority=str(draft.get("priority") or "MEDIUM"),
                            ),
                            user_id=linked_user.id,
                            ip_address="telegram-bot",
                            facility_id=fac_scope,
                        )
                        await send_telegram_dm(
                            chat_id,
                            f"✅ <b>Несправність #{fault.id} зареєстровано!</b>\n"
                            f"• Генератор: <b>{_esc_html(draft.get('generator_name'))}</b>\n"
                            f"• Критичність: <b>{_PRIORITY_LABELS_UA.get(fault.priority, fault.priority)}</b>\n"
                            f"• Опис: {_esc_html(clean_desc)}",
                            reply_markup={
                                "inline_keyboard": [
                                    [{"text": "📊 Поточний стан", "callback_data": "gen_status"}, {"text": "🏠 Меню", "callback_data": "menu"}],
                                ]
                            },
                        )
                        return {"ok": True}
                    except HTTPException as he:
                        await db.rollback()
                        await send_telegram_dm(chat_id, f"⚠️ Помилка реєстрації: {_esc_html(he.detail)}")
                        return {"ok": True}

        # Plain /start or any message -> modern button-driven menu
        txt, kb = _build_main_menu_payload(linked_user)
        if chat_id:
            await send_telegram_dm(chat_id, txt, reply_markup=kb)

    return {"ok": True}

# -*- coding: utf-8 -*-
"""
Telegram Bot Client, Config, RBAC Helpers & Shared Draft State (SD-GEN016).
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import logging
import secrets
import sys
from typing import Any, Dict, List, Optional, Tuple

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core.timezone import now_utc
from backend.app.models.facility import Facility
from backend.app.models.generator import Generator
from backend.app.models.user import Role, User
from backend.app.services.settings_service import (
    get_effective_primary_domain,
    get_effective_str_setting,
    get_runtime_setting,
    update_system_settings,
)

logger = logging.getLogger("sd_gen016.telegram")

TELEGRAM_API_BASE = "https://api.telegram.org"
AUTH_SESSION_TTL_SECONDS = 300  # 5 minutes

# Short-lived interactive draft state (tg_id -> draft dict, 10 min TTL)
# Supports: kind="fault_create" | "fault_resolve" | "refuel_custom"
_PENDING_DRAFT: Dict[int, Dict[str, Any]] = {}
_PENDING_FAULT_DRAFT = _PENDING_DRAFT  # Backward-compatible alias
_DRAFT_TTL_SEC = 600
_FAULT_DRAFT_TTL_SEC = _DRAFT_TTL_SEC

_ROLE_LABELS_UA: Dict[str, str] = {
    "superadmin": "Суперадміністратор",
    "admin": "Адміністратор",
    "operator": "Оператор",
    "viewer": "Спостерігач",
}

_PRIORITY_LABELS_UA: Dict[str, str] = {
    "LOW": "🟢 Низька",
    "MEDIUM": "🟡 Середня",
    "HIGH": "🟠 Висока",
    "CRITICAL": "🔴 Критична",
}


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


def _esc_html(val: Any) -> str:
    s = str(val or "")
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _resolve_api_caller():
    """Respects monkeypatch.setattr(telegram_service, 'telegram_api_call', ...) in tests."""
    facade = sys.modules.get("backend.app.services.telegram_service")
    if facade is not None:
        fn = getattr(facade, "telegram_api_call", None)
        if fn is not None and fn is not telegram_api_call:
            return fn
    return telegram_api_call


def report_telegram_error(
    exc: BaseException,
    *,
    action: str,
    tg_id: Optional[int] = None,
    user: Optional[User] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    """Передає несподівані помилки Telegram-бота в опціональний TraceBox SDK (без пробросу винятків)."""
    try:
        from backend.app.core import tracebox as tracebox_sdk

        user_ctx: Optional[Dict[str, Any]] = None
        if user is not None:
            user_ctx = {"id": str(user.id), "username": str(user.login)}
        elif tg_id is not None:
            user_ctx = {"id": f"tg:{tg_id}"}

        tracebox_sdk.capture_exception(
            exc,
            tags={"component": "telegram-bot", "action": str(action)[:64]},
            user=user_ctx,
            extra=extra,
        )
    except Exception:
        pass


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
        report_telegram_error(exc, action=f"api:{method}", extra={"method": method})
        return {"ok": False, "description": str(exc)}


async def call_telegram_api(
    method: str,
    payload: Optional[Dict[str, Any]] = None,
    bot_token_override: Optional[str] = None,
    timeout: float = 8.0,
) -> Dict[str, Any]:
    caller = _resolve_api_caller()
    return await caller(method, payload, bot_token_override=bot_token_override, timeout=timeout)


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
    res = await call_telegram_api("sendMessage", payload)
    return bool(res.get("ok"))


send_telegram_message = send_telegram_dm


async def send_telegram_document(
    chat_id: int,
    filename: str,
    file_bytes: bytes,
    caption: str = "",
    reply_markup: Optional[Dict[str, Any]] = None,
    parse_mode: str = "HTML",
    content_type: str = "application/pdf",
    timeout: float = 25.0,
) -> bool:
    """Надсилає файл (наприклад, підписаний PDF-звіт PAdES) напряму в чат Telegram."""
    # If telegram_api_call is monkeypatched in tests, delegate metadata to it cleanly
    caller = _resolve_api_caller()
    if caller is not telegram_api_call:
        res = await caller(
            "sendDocument",
            {
                "chat_id": int(chat_id),
                "filename": filename,
                "file_size": len(file_bytes),
                "caption": caption,
                "parse_mode": parse_mode,
                "reply_markup": reply_markup,
            },
            timeout=timeout,
        )
        return bool(res.get("ok"))

    token = get_telegram_bot_token()
    if not token:
        return False
    url = f"{TELEGRAM_API_BASE}/bot{token}/sendDocument"
    form_data: Dict[str, str] = {
        "chat_id": str(int(chat_id)),
        "parse_mode": parse_mode,
    }
    if caption:
        form_data["caption"] = caption[:1024]
    if reply_markup:
        form_data["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                url,
                data=form_data,
                files={"document": (filename, file_bytes, content_type)},
            )
            data = resp.json()
            return bool(isinstance(data, dict) and data.get("ok"))
    except Exception as exc:
        logger.warning("Telegram sendDocument error: %s", exc)
        report_telegram_error(exc, action="api:sendDocument", extra={"filename": filename})
        return False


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

    me = await call_telegram_api("getMe", bot_token_override=token)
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

    await call_telegram_api("deleteMyCommands", {}, bot_token_override=token)
    await call_telegram_api(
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

    wh = await call_telegram_api(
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


def _is_admin_or_super(user: Optional[User]) -> bool:
    if not user or not user.is_active:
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


def _is_pending_viewer(user: Optional[User]) -> bool:
    if not user:
        return True
    return not _is_admin_or_super(user) and user.facility_id is None


async def _find_user_by_telegram_id(
    db: AsyncSession,
    telegram_id: int,
    *,
    include_inactive: bool = False,
) -> Optional[User]:
    q = (
        select(User)
        .options(
            selectinload(User.roles).selectinload(Role.permissions),
            selectinload(User.facility),
        )
        .where(User.telegram_id == telegram_id)
    )
    if not include_inactive:
        q = q.where(User.is_active == True)
    res = await db.execute(q)
    return res.scalars().first()


async def _get_accessible_generators(db: AsyncSession, user: User, limit: int = 12) -> List[Generator]:
    q = select(Generator).options(selectinload(Generator.facility)).where(Generator.is_active == True)
    if not _is_admin_or_super(user):
        if user.facility_id is None:
            return []
        q = q.where(Generator.facility_id == user.facility_id)
    return list((await db.execute(q.order_by(Generator.id.asc()).limit(limit))).scalars().all())


async def _get_accessible_facilities(db: AsyncSession, user: User, limit: int = 12) -> List[Facility]:
    q = select(Facility)
    if not _is_admin_or_super(user):
        if user.facility_id is None:
            return []
        q = q.where(Facility.id == user.facility_id)
    return list((await db.execute(q.order_by(Facility.id.asc()).limit(limit))).scalars().all())


def set_pending_draft(tg_id: int, draft: Dict[str, Any]) -> None:
    payload = dict(draft)
    payload["expires_at"] = now_utc(naive=True) + datetime.timedelta(seconds=_DRAFT_TTL_SEC)
    _PENDING_DRAFT[int(tg_id)] = payload


def pop_pending_draft(tg_id: int) -> Optional[Dict[str, Any]]:
    draft = _PENDING_DRAFT.pop(int(tg_id), None)
    if not draft:
        return None
    exp = draft.get("expires_at")
    if exp and exp < now_utc(naive=True):
        return None
    return draft


def clear_pending_draft(tg_id: Optional[int]) -> None:
    if tg_id:
        _PENDING_DRAFT.pop(int(tg_id), None)


def build_notification_keyboard(
    event_type: str,
    user: Optional[User] = None,
    generator_id: Optional[int] = None,
    facility_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Формує контекстні inline-кнопки дії для сповіщень у Telegram із урахуванням RBAC."""
    ev = str(event_type or "").upper()
    can_operate = _user_has_permission(user, "generator:operate") if user else False
    can_refuel = _user_has_permission(user, "fuel:transfer") if user else False

    action_row: List[Dict[str, Any]] = []
    if ev in ("GENERATOR_START", "OUTSIDE_WORK_HOURS", "RUNNING_HEARTBEAT", "GENERATOR_HEARTBEAT"):
        if can_operate and generator_id:
            action_row.append({"text": "⏹️ Зупинити", "callback_data": f"gen_ask_stop:{int(generator_id)}"})
        action_row.append({"text": "📊 Стан", "callback_data": "gen_status"})
    elif ev in ("LOW_FUEL", "EMPTY_TANK"):
        if can_refuel and generator_id:
            action_row.append({"text": "⛽ Заправити бак", "callback_data": f"refuel_gen:{int(generator_id)}"})
        elif can_refuel:
            action_row.append({"text": "⛽ Заправити бак", "callback_data": "refuel_menu"})
        action_row.append({"text": "⛽ Паливо", "callback_data": "fuel_status"})
    elif ev in ("CRITICAL_FAULT", "MAINTENANCE_DUE"):
        action_row.append({"text": "🔧 Поломки / ТО", "callback_data": "faults_hub"})
        action_row.append({"text": "📊 Стан", "callback_data": "gen_status"})
    elif ev in ("YASNO_OUTAGE", "YASNO_OUTAGE_ALERT", "AIR_ALERT_START", "AIR_ALERT_END", "WEATHER_WARNING"):
        env_cb = f"env_fac:{int(facility_id)}" if facility_id else "env_status"
        action_row.append({"text": "🌤️ Обстановка", "callback_data": env_cb})
        action_row.append({"text": "📊 Стан", "callback_data": "gen_status"})
    elif ev == "GENERATOR_STOP":
        action_row.append({"text": "📊 Стан", "callback_data": "gen_status"})
        action_row.append({"text": "⛽ Паливо", "callback_data": "fuel_status"})

    rows: List[List[Dict[str, Any]]] = []
    if action_row:
        rows.append(action_row)
    rows.append([
        {"text": "⚡ Відкрити SD-GEN016", "url": _smart_open_app_url()},
        {"text": "🏠 Меню", "callback_data": "menu"},
    ])
    return {"inline_keyboard": rows}

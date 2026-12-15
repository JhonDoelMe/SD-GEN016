# -*- coding: utf-8 -*-
"""Modular Telegram Bot service package for SD-GEN016."""

from backend.app.services.telegram.auth import (
    _auto_register_telegram_viewer,
    create_telegram_auth_session,
)
from backend.app.services.telegram.client import (
    AUTH_SESSION_TTL_SECONDS,
    TELEGRAM_API_BASE,
    _DRAFT_TTL_SEC,
    _FAULT_DRAFT_TTL_SEC,
    _PENDING_DRAFT,
    _PENDING_FAULT_DRAFT,
    _PRIORITY_LABELS_UA,
    _ROLE_LABELS_UA,
    _esc_html,
    _find_user_by_telegram_id,
    _get_accessible_facilities,
    _get_accessible_generators,
    _is_admin_or_super,
    _latest_apk_download_url,
    _public_app_url,
    _smart_open_app_url,
    _user_has_permission,
    build_notification_keyboard,
    get_telegram_bot_token,
    get_telegram_bot_username,
    get_telegram_webhook_secret,
    hash_auth_token,
    is_telegram_auth_enabled,
    send_telegram_dm,
    send_telegram_document,
    send_telegram_message,
    setup_telegram_bot_webhook,
    telegram_api_call,
    verify_webhook_secret,
)
from backend.app.services.telegram.handlers import handle_telegram_update
from backend.app.services.telegram.menus import (
    _build_main_menu_payload,
    _render_gen_ctrl_payload,
    _render_profile_payload,
)
from backend.app.services.telegram.operations import (
    _render_faults_hub_payload,
    _render_refuel_gen_payload,
    _render_refuel_menu_payload,
)
from backend.app.services.telegram.reports import (
    _render_report_summary_payload,
    _render_reports_menu_payload,
    _send_signed_pdf_report_to_chat,
)
from backend.app.services.telegram.status import (
    _render_environment_payload,
    _render_fuel_status_text,
    _render_generators_status_text,
    _render_network_summary_payload,
)

__all__ = [
    "AUTH_SESSION_TTL_SECONDS",
    "TELEGRAM_API_BASE",
    "build_notification_keyboard",
    "create_telegram_auth_session",
    "get_telegram_bot_token",
    "get_telegram_bot_username",
    "get_telegram_webhook_secret",
    "handle_telegram_update",
    "hash_auth_token",
    "is_telegram_auth_enabled",
    "send_telegram_dm",
    "send_telegram_document",
    "send_telegram_message",
    "setup_telegram_bot_webhook",
    "telegram_api_call",
    "verify_webhook_secret",
]

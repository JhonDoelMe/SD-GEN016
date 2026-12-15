# -*- coding: utf-8 -*-
"""Telegram Bot Webhook router (Zero-Command modern button bot)."""

import logging
from typing import Any, Dict, Optional
from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.database import get_db
from backend.app.services.settings_service import load_system_settings
from backend.app.services.telegram_service import handle_telegram_update, verify_webhook_secret

logger = logging.getLogger("sd_gen016.telegram_webhook")
router = APIRouter(prefix="/telegram", tags=["Telegram Bot"])


@router.post("/webhook")
async def telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: Optional[str] = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Приймає оновлення від Telegram Bot API з перевіркою криптографічного secret_token."""
    await load_system_settings(db)
    if not verify_webhook_secret(x_telegram_bot_api_secret_token):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid Telegram webhook secret")
    try:
        update = await request.json()
    except Exception:
        return {"ok": True}
    try:
        return await handle_telegram_update(db, update)
    except Exception as exc:
        logger.exception("Unhandled error while processing Telegram webhook update")
        from backend.app.services.telegram.client import report_telegram_error

        update_type = "callback_query" if "callback_query" in (update or {}) else (
            "message" if "message" in (update or {}) else "unknown"
        )
        cb_obj = (update or {}).get("callback_query") or {}
        msg_obj = (update or {}).get("message") or {}
        from_obj = cb_obj.get("from") or msg_obj.get("from") or {}
        tg_uid = from_obj.get("id")
        cb_action = str(cb_obj.get("data") or "").split(":", 1)[0][:48] if cb_obj else None
        report_telegram_error(
            exc,
            action="webhook",
            tg_id=int(tg_uid) if isinstance(tg_uid, int) else None,
            extra={"update_type": update_type, "callback_action": cb_action},
        )
        return {"ok": True}

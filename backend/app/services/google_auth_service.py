# -*- coding: utf-8 -*-
"""
Google OAuth 2.0 / OIDC Authentication & Account Linking Service for SD-GEN016.
Works identically across Web, PWA, and Android APK (via system browser + session polling,
avoiding Android WebView OAuth blocks).
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import logging
import re
import secrets
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlencode

import httpx
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core.security import get_password_hash
from backend.app.core.timezone import now_utc
from backend.app.models.user import Role, TelegramAuthSession, User
from backend.app.services.audit_service import log_audit
from backend.app.services.settings_service import (
    get_effective_primary_domain,
    get_effective_str_setting,
    get_runtime_setting,
)
from backend.app.services.telegram_service import hash_auth_token

logger = logging.getLogger("sd_gen016.google_auth")

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
GOOGLE_SESSION_TTL_SECONDS = 300  # 5 minutes

# Short-lived PKCE code_verifier store keyed by token_hash (auto-pruned on access)
_GOOGLE_PKCE_VERIFIERS: Dict[str, Tuple[str, datetime.datetime]] = {}


def _generate_pkce_pair() -> Tuple[str, str]:
    """Generates OAuth 2.1 PKCE (code_verifier, S256 code_challenge)."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _pop_pkce_verifier(token_hash: str) -> Optional[str]:
    now = now_utc(naive=True)
    expired = [k for k, (_, exp) in _GOOGLE_PKCE_VERIFIERS.items() if exp < now]
    for k in expired:
        _GOOGLE_PKCE_VERIFIERS.pop(k, None)
    entry = _GOOGLE_PKCE_VERIFIERS.pop(token_hash, None)
    return entry[0] if entry else None


def get_google_client_id() -> str:
    return get_effective_str_setting("google_client_id", "GOOGLE_CLIENT_ID", "").strip()


def get_google_client_secret() -> str:
    return get_effective_str_setting("google_client_secret", "GOOGLE_CLIENT_SECRET", "").strip()


def is_google_auth_enabled() -> bool:
    return (
        bool(get_google_client_id())
        and bool(get_google_client_secret())
        and bool(get_runtime_setting("google_auth_enabled", True))
    )


def get_google_redirect_uri() -> str:
    dom = get_effective_primary_domain() or "sdgen.pp.ua"
    base = dom.rstrip("/") if (dom.startswith("http://") or dom.startswith("https://")) else f"https://{dom}"
    return f"{base}/api/v1/auth/google/callback"


async def create_google_auth_session(
    db: AsyncSession,
    purpose: str = "google_login",
    initiator_user_id: Optional[int] = None,
    client_device: Optional[str] = None,
    client_ip: Optional[str] = None,
) -> Tuple[str, str, int]:
    """Creates a 5-minute OAuth 2.0 state session and returns (raw_token, google_auth_url, ttl)."""
    client_id = get_google_client_id()
    client_secret = get_google_client_secret()
    if not client_id or not client_secret:
        raise ValueError("Google OAuth ще не налаштований адміністратором (Client ID / Secret)")

    now = now_utc(naive=True)
    try:
        stale_cutoff = now - datetime.timedelta(hours=1)
        await db.execute(delete(TelegramAuthSession).where(TelegramAuthSession.expires_at < stale_cutoff))
    except Exception:
        pass

    raw_token = secrets.token_urlsafe(24)
    tok_hash = hash_auth_token(raw_token)
    expires_at = now + datetime.timedelta(seconds=GOOGLE_SESSION_TTL_SECONDS)
    code_verifier, code_challenge = _generate_pkce_pair()
    _GOOGLE_PKCE_VERIFIERS[tok_hash] = (code_verifier, expires_at)

    sess = TelegramAuthSession(
        token_hash=tok_hash,
        purpose=purpose,
        initiator_user_id=initiator_user_id,
        status="pending",
        client_device=(client_device or "")[:120] or None,
        client_ip=(client_ip or "")[:45] or None,
        expires_at=expires_at,
        created_at=now,
    )
    db.add(sess)
    await db.commit()

    params = {
        "client_id": client_id,
        "redirect_uri": get_google_redirect_uri(),
        "response_type": "code",
        "scope": "openid email profile",
        "state": raw_token,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
        "access_type": "online",
    }
    auth_url = f"{GOOGLE_AUTH_URL}?{urlencode(params)}"
    return raw_token, auth_url, GOOGLE_SESSION_TTL_SECONDS


async def exchange_google_code_for_profile(code: str, code_verifier: Optional[str] = None) -> Dict[str, Any]:
    """Exchanges Google OAuth authorization code (with PKCE S256) for verified OIDC userinfo profile."""
    client_id = get_google_client_id()
    client_secret = get_google_client_secret()
    if not client_id or not client_secret:
        raise ValueError("Google OAuth не налаштовано")

    token_payload: Dict[str, str] = {
        "code": code,
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": get_google_redirect_uri(),
        "grant_type": "authorization_code",
    }
    if code_verifier:
        token_payload["code_verifier"] = code_verifier

    async with httpx.AsyncClient(timeout=10.0) as client:
        tok_resp = await client.post(
            GOOGLE_TOKEN_URL,
            data=token_payload,
            headers={"Accept": "application/json"},
        )
        if tok_resp.status_code != 200:
            raise ValueError(f"Google token exchange failed (HTTP {tok_resp.status_code})")
        tok_data = tok_resp.json()
        access_token = tok_data.get("access_token")
        if not access_token:
            raise ValueError("Google не повернув access_token")

        ui_resp = await client.get(
            GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        )
        if ui_resp.status_code != 200:
            raise ValueError(f"Google userinfo failed (HTTP {ui_resp.status_code})")
        profile = ui_resp.json()
        if not isinstance(profile, dict) or not profile.get("sub"):
            raise ValueError("Некоректний профіль Google (відсутній sub)")
        return profile


async def _auto_register_google_viewer(
    db: AsyncSession,
    google_sub: str,
    email: Optional[str],
    full_name: str,
) -> User:
    """
    Варіант Б: створює нового користувача Google з роллю `viewer` (Спостерігач)
    та `facility_id = None` (очікує прив'язки до об'єкта або робочого профілю адміністратором).
    """
    viewer_role = (await db.execute(select(Role).where(Role.name == "viewer"))).scalars().first()
    email_prefix = (email or "").split("@")[0]
    clean_prefix = re.sub(r"[^a-zA-Z0-9_.\-]", "", email_prefix)[:28]
    base_login = f"g_{clean_prefix}" if len(clean_prefix) >= 2 else f"g_{google_sub[:16]}"
    candidate_login = base_login[:50]

    existing = (await db.execute(select(User).where(User.login == candidate_login))).scalars().first()
    if existing:
        candidate_login = f"g_{google_sub[:20]}"[:50]

    random_pwd_hash = get_password_hash(secrets.token_urlsafe(24) + "A1")
    new_user = User(
        login=candidate_login,
        full_name=(full_name or email or f"Google {google_sub[:8]}")[:150],
        email=email[:150] if email else None,
        password_hash=random_pwd_hash,
        is_active=True,
        is_superadmin=False,
        email_notifications_enabled=True,
        facility_id=None,  # Variant B: unassigned until Admin/SuperAdmin approves or links
        google_sub=str(google_sub)[:128],
        auth_provider="google",
    )
    if viewer_role:
        new_user.roles = [viewer_role]
    db.add(new_user)
    await db.flush()

    await log_audit(
        db=db,
        action="USER_SELF_REGISTERED_GOOGLE",
        entity_type="User",
        entity_id=str(new_user.id),
        user_id=new_user.id,
        details={
            "login": new_user.login,
            "email": new_user.email,
            "role": "viewer",
            "facility_id": None,
        },
    )
    return new_user


async def complete_google_oauth_callback(
    db: AsyncSession,
    state_token: str,
    code: str,
) -> Tuple[bool, str, bool]:
    """
    Processes Google OAuth callback: verifies state session, exchanges code for profile,
    links or resolves/auto-creates user, and marks session `confirmed`.
    Returns (success, ua_message, is_apk).
    """
    if not state_token or not code:
        return False, "Неповні параметри авторизації Google.", False

    sess = (
        await db.execute(
            select(TelegramAuthSession).where(
                TelegramAuthSession.token_hash == hash_auth_token(state_token),
                TelegramAuthSession.purpose.in_(("google_login", "google_link")),
            )
        )
    ).scalars().first()
    now = now_utc(naive=True)
    if not sess or sess.status != "pending" or sess.expires_at < now:
        return False, "Термін дії запиту Google вичерпано. Спробуйте ще раз у SD-GEN016.", False

    is_apk = "android apk" in str(sess.client_device or "").lower()
    pkce_verifier = _pop_pkce_verifier(sess.token_hash)

    try:
        import inspect
        sig = inspect.signature(exchange_google_code_for_profile)
        if "code_verifier" in sig.parameters:
            profile = await exchange_google_code_for_profile(code, code_verifier=pkce_verifier)
        else:
            profile = await exchange_google_code_for_profile(code)
    except Exception as exc:
        sess.status = "cancelled"
        await db.commit()
        return False, f"Помилка перевірки Google: {exc}", is_apk

    g_sub = str(profile.get("sub") or "").strip()[:128]
    g_email = str(profile.get("email") or "").strip().lower() or None
    g_email_verified = bool(profile.get("email_verified", False))
    g_name = str(profile.get("name") or "").strip() or (g_email or "Google User")

    if sess.purpose == "google_link" and sess.initiator_user_id:
        conflict = (
            await db.execute(select(User).where(User.google_sub == g_sub))
        ).scalars().first()
        if conflict and conflict.id != sess.initiator_user_id:
            sess.status = "cancelled"
            await db.commit()
            return False, "Цей Google-акаунт уже прив'язано до іншого користувача в SD-GEN016.", is_apk
        target = await db.get(User, sess.initiator_user_id)
        if not target:
            sess.status = "cancelled"
            await db.commit()
            return False, "Користувача не знайдено.", is_apk
        target.google_sub = g_sub
        if not target.email and g_email:
            target.email = g_email
        sess.resolved_user_id = target.id
        sess.status = "confirmed"
        await log_audit(
            db=db,
            action="GOOGLE_LINKED",
            entity_type="User",
            entity_id=str(target.id),
            user_id=target.id,
            details={"email": g_email},
            ip_address=sess.client_ip,
        )
        await db.commit()
        return True, f"Google-акаунт ({g_email or g_name}) успішно прив'язано! Поверніться в SD-GEN016.", is_apk

    # google_login flow
    user = (
        await db.execute(
            select(User).options(selectinload(User.roles)).where(User.google_sub == g_sub)
        )
    ).scalars().first()

    is_new_user = False
    if not user and g_email and g_email_verified:
        # Seamless match with existing active non-superadmin employee by verified email
        # Security: SuperAdmin MUST link Google explicitly from their authenticated profile (never auto-link by email)
        email_match = (
            await db.execute(
                select(User)
                .options(selectinload(User.roles))
                .where(func.lower(User.email) == g_email)
            )
        ).scalars().first()
        if email_match and not email_match.google_sub and not email_match.is_superadmin:
            email_match.google_sub = g_sub
            user = email_match

    if user:
        if not user.is_active:
            sess.status = "cancelled"
            await db.commit()
            return False, "Ваш обліковий запис деактивовано адміністратором.", is_apk
    else:
        if not bool(get_runtime_setting("allow_external_self_registration", True)):
            sess.status = "cancelled"
            await log_audit(
                db=db,
                action="AUTH_SELF_REGISTRATION_BLOCKED",
                entity_type="User",
                entity_id="google",
                user_id=None,
                details={"provider": "google", "email": g_email},
                ip_address=sess.client_ip,
            )
            await db.commit()
            return (
                False,
                "Самореєстрацію нових користувачів вимкнено адміністратором. Зверніться до адміністратора для прив'язки вашого профілю.",
                is_apk,
            )
        user = await _auto_register_google_viewer(db, g_sub, g_email, g_name)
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
                title="🔵 Новий користувач із Google",
                body=f"{user.full_name} ({user.email or user.login}) очікує прив'язки до об'єкта або робочого акаунта.",
                url="/",
            )
        except Exception:
            pass
        try:
            from backend.app.services.email_service import send_new_user_registered_email
            await send_new_user_registered_email(
                db=db,
                user=user,
                registration_method="Вхід через Google (самореєстрація)",
                ip_address=sess.client_ip,
                device_info=sess.client_device,
            )
        except Exception as mail_err:
            logger.warning("Failed to send new Google user registration email: %s", mail_err)

    if is_new_user:
        return True, "Вхід через Google підтверджено! Створено акаунт Спостерігача — поверніться в SD-GEN016.", is_apk
    return True, "Вхід через Google підтверджено! Поверніться в SD-GEN016 — сесія активується автоматично.", is_apk

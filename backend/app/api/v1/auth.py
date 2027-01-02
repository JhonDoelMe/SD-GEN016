import asyncio
import datetime
import logging
from typing import Optional
from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.config import settings
from backend.app.database import get_db
import secrets
import hashlib
from sqlalchemy import or_, update
from backend.app.core.timezone import now_utc
from backend.app.core.security import (
    get_password_hash,
    verify_password,
    verify_dummy_password,
    create_access_token,
    decode_access_token,
)
from backend.app.services.auth_security_service import (
    revoke_access_token_db,
    check_login_rate_limit_db,
    record_failed_login_db,
    reset_login_attempts_db,
    check_password_reset_rate_limit_db,
    record_password_reset_attempt_db,
)
from backend.app.models.user import User, PasswordResetToken, EmailVerificationToken
from backend.app.schemas.auth import (
    LoginRequest,
    ChangePasswordRequest,
    ProfileUpdateRequest,
    AlertLocationUpdateRequest,
    TokenResponse,
    UserSummary,
    ForgotPasswordRequest,
    ResetPasswordRequest
)
from backend.app.services.avatar_service import delete_avatar_file, save_user_avatar
from backend.app.services.settings_service import get_runtime_setting
from backend.app.services.email_service import (
    send_password_reset_email,
    send_password_changed_email,
    send_email_verification_email,
    get_public_base_url,
)
from backend.app.api.deps import get_current_user, get_client_ip, security_scheme
from backend.app.services.audit_service import log_audit

logger = logging.getLogger("auth")
router = APIRouter(prefix="/auth", tags=["Автентифікація"])

# Lightweight sliding-window IP rate limiter for OAuth / Telegram public start & poll endpoints
_OAUTH_RATE_BUCKETS: dict[tuple[str, str], list[float]] = {}


def _check_oauth_rate_limit(request: Request, bucket: str, max_requests: int, window_sec: int = 60) -> None:
    import time as _time
    ip = get_client_ip(request) or "unknown"
    now_ts = _time.monotonic()
    key = (bucket, ip)
    hits = _OAUTH_RATE_BUCKETS.get(key, [])
    cutoff = now_ts - window_sec
    hits = [t for t in hits if t > cutoff]
    if len(hits) >= max_requests:
        _OAUTH_RATE_BUCKETS[key] = hits
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Занадто багато запитів авторизації. Спробуйте через хвилину.",
        )
    hits.append(now_ts)
    _OAUTH_RATE_BUCKETS[key] = hits
    if len(_OAUTH_RATE_BUCKETS) > 5000:
        stale_keys = [k for k, v in _OAUTH_RATE_BUCKETS.items() if not v or v[-1] < cutoff]
        for k in stale_keys:
            _OAUTH_RATE_BUCKETS.pop(k, None)


def parse_device_label(user_agent: Optional[str]) -> str:
    """Extracts a privacy-friendly platform/browser summary from User-Agent (no fingerprinting)."""
    ua = str(user_agent or "").strip()
    if not ua:
        return "Невідомий пристрій"
    low = ua.lower()
    if "capacitor" in low or "; wv)" in low or "sdgen" in low:
        return "Android APK (SD-GEN016)"
    if "android" in low:
        os_name = "Android"
    elif "iphone" in low or "ipad" in low or "ios" in low:
        os_name = "iOS"
    elif "windows" in low:
        os_name = "Windows"
    elif "mac os" in low or "macintosh" in low:
        os_name = "macOS"
    elif "linux" in low:
        os_name = "Linux"
    else:
        os_name = "Інша ОС"

    if "edg/" in low or "edge/" in low:
        browser = "Edge"
    elif "opr/" in low or "opera" in low:
        browser = "Opera"
    elif "firefox/" in low:
        browser = "Firefox"
    elif "chrome/" in low or "crios/" in low:
        browser = "Chrome"
    elif "safari/" in low:
        browser = "Safari"
    else:
        browser = "Браузер"
    return f"{os_name} · {browser}"


def _build_user_summary(user: User) -> UserSummary:
    role_names = [r.name for r in user.roles]
    permissions_set = {p.code for r in user.roles for p in r.permissions}
    return UserSummary(
        id=user.id,
        login=user.login,
        full_name=user.full_name,
        email=user.email,
        email_verified=bool(getattr(user, "email_verified", False)),
        pending_email=getattr(user, "pending_email", None),
        facility_id=user.facility_id,
        avatar_url=user.avatar_url,
        is_active=user.is_active,
        is_superadmin=user.is_superadmin,
        email_notifications_enabled=bool(getattr(user, "email_notifications_enabled", True)),
        telegram_notifications_enabled=bool(getattr(user, "telegram_notifications_enabled", False)),
        quiet_mode_outside_work_hours=bool(getattr(user, "quiet_mode_outside_work_hours", False)),
        alert_region=getattr(user, "alert_region", None),
        alert_district=getattr(user, "alert_district", None),
        alert_city=getattr(user, "alert_city", None),
        telegram_id=getattr(user, "telegram_id", None),
        telegram_username=getattr(user, "telegram_username", None),
        google_linked=bool(getattr(user, "google_sub", None)),
        auth_provider=getattr(user, "auth_provider", None),
        roles=role_names,
        permissions=sorted(permissions_set),
    )


@router.put("/me/alert-location", response_model=UserSummary)
async def update_my_alert_location(
    payload: AlertLocationUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Save or clear the user's confirmed administrative location for weather & air-alert pushes.

    Raw GPS coordinates are never stored. Pass all nulls/empty strings to reset to the facility location.
    """
    current_user.alert_region = payload.region
    current_user.alert_district = payload.district
    current_user.alert_city = payload.city
    await db.commit()
    await db.refresh(current_user)
    return _build_user_summary(current_user)


@router.post("/login", response_model=TokenResponse)
async def login(
    login_data: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db)
):
    ip = get_client_ip(request)
    login_clean = login_data.login.strip()

    # Check brute-force rate limit before querying or hashing
    retry_after = await check_login_rate_limit_db(db, ip, login_clean)
    if retry_after:
        await log_audit(
            db=db,
            action="AUTH_LOGIN_LOCKED",
            entity_type="User",
            entity_id=login_clean[:64],
            details={"reason": "Забагато невдалих спроб входу", "retry_after_sec": retry_after},
            ip_address=ip
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Забагато невдалих спроб входу. Спробуйте знову через {retry_after} сек.",
            headers={"Retry-After": str(retry_after)}
        )

    res = await db.execute(select(User).where(func.lower(User.login) == func.lower(login_clean)))
    user = res.scalars().first()

    if not user:
        # Constant-time dummy bcrypt check to prevent username enumeration via timing
        await asyncio.to_thread(verify_dummy_password, login_data.password)
        await record_failed_login_db(db, ip, login_clean)
        await log_audit(
            db=db,
            action="AUTH_LOGIN_FAILED",
            entity_type="User",
            entity_id=login_clean[:64],
            details={"reason": "Невірний логін або пароль"},
            ip_address=ip
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Невірний логін або пароль"
        )

    is_pwd_valid = await asyncio.to_thread(verify_password, login_data.password, user.password_hash)
    if not is_pwd_valid:
        await record_failed_login_db(db, ip, login_clean)
        await log_audit(
            db=db,
            action="AUTH_LOGIN_FAILED",
            entity_type="User",
            entity_id=login_clean[:64],
            user_id=user.id,
            details={"reason": "Невірний логін або пароль"},
            ip_address=ip
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Невірний логін або пароль"
        )

    if not user.is_active:
        await record_failed_login_db(db, ip, login_clean)
        await log_audit(
            db=db,
            action="AUTH_LOGIN_BLOCKED",
            entity_type="User",
            entity_id=str(user.id),
            user_id=user.id,
            details={"reason": "Обліковий запис деактивовано / заблоковано"},
            ip_address=ip
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Обліковий запис заблокований адміністратором"
        )

    await reset_login_attempts_db(db, ip, login_clean)

    # Configure token lifetime and cookie duration based on remember_me
    if login_data.remember_me:
        token_delta = datetime.timedelta(days=60)
        cookie_max_age = 60 * 86400  # 60 days
    else:
        from backend.app.services.settings_service import get_effective_int_setting
        exp_min = get_effective_int_setting("access_token_expire_minutes", "ACCESS_TOKEN_EXPIRE_MINUTES", settings.ACCESS_TOKEN_EXPIRE_MINUTES, min_value=5)
        token_delta = datetime.timedelta(minutes=exp_min)
        cookie_max_age = None  # Session cookie

    token = create_access_token(
        {"sub": str(user.id), "login": user.login, "rem": bool(login_data.remember_me)},
        expires_delta=token_delta,
        password_hash=user.password_hash
    )

    is_https = (
        settings.is_production
        or request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )

    # Set secure HTTP-only cookie
    cookie_kwargs = {
        "key": "access_token",
        "value": token,
        "httponly": True,
        "samesite": "lax",
        "secure": is_https,
        "path": "/",
    }
    if cookie_max_age is not None:
        cookie_kwargs["max_age"] = cookie_max_age

    response.set_cookie(**cookie_kwargs)

    device_label = parse_device_label(request.headers.get("user-agent"))
    await log_audit(
        db=db,
        action="AUTH_LOGIN_SUCCESS",
        entity_type="User",
        entity_id=str(user.id),
        user_id=user.id,
        details={"device": device_label, "remember_me": bool(login_data.remember_me)},
        ip_address=ip
    )
    await db.commit()

    return TokenResponse(
        access_token=token,
        token_type="bearer",
        user=_build_user_summary(user),
    )


@router.get("/me", response_model=UserSummary)
async def get_me(current_user: User = Depends(get_current_user)):
    return _build_user_summary(current_user)


@router.put("/me", response_model=UserSummary)
async def update_my_profile(
    payload: ProfileUpdateRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Оновлення власного ПІБ та email поточного користувача."""
    if payload.full_name is not None:
        current_user.full_name = payload.full_name
    email_verification_token_to_send: Optional[str] = None
    email_verification_target: Optional[str] = None
    if "email" in payload.model_fields_set:
        new_email = (payload.email or "").strip() or None
        cur_email = (current_user.email or "").strip() or None
        if new_email is None:
            current_user.email = None
            current_user.pending_email = None
            current_user.email_verified = False
            await db.execute(
                update(EmailVerificationToken)
                .where(EmailVerificationToken.user_id == current_user.id, EmailVerificationToken.used == False)
                .values(used=True)
            )
        elif cur_email is None or new_email.lower() != cur_email.lower():
            # Soft verification: keep existing verified email until new email is confirmed
            current_user.pending_email = new_email
            await db.execute(
                update(EmailVerificationToken)
                .where(EmailVerificationToken.user_id == current_user.id, EmailVerificationToken.used == False)
                .values(used=True)
            )
            raw_token = secrets.token_urlsafe(32)
            token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
            db.add(EmailVerificationToken(
                user_id=current_user.id,
                email=new_email,
                token_hash=token_hash,
                expires_at=now_utc() + datetime.timedelta(hours=24),
                used=False,
            ))
            email_verification_token_to_send = raw_token
            email_verification_target = new_email
    if payload.email_notifications_enabled is not None:
        current_user.email_notifications_enabled = bool(payload.email_notifications_enabled)
    if payload.telegram_notifications_enabled is not None:
        current_user.telegram_notifications_enabled = bool(payload.telegram_notifications_enabled)
    if payload.quiet_mode_outside_work_hours is not None:
        current_user.quiet_mode_outside_work_hours = bool(payload.quiet_mode_outside_work_hours)

    await db.flush()
    await log_audit(
        db=db,
        action="PROFILE_UPDATED",
        entity_type="User",
        entity_id=str(current_user.id),
        user_id=current_user.id,
        details={
            "full_name": current_user.full_name,
            "email": current_user.email,
            "pending_email": current_user.pending_email,
            "email_notifications_enabled": bool(current_user.email_notifications_enabled),
            "telegram_notifications_enabled": bool(current_user.telegram_notifications_enabled),
            "quiet_mode_outside_work_hours": bool(current_user.quiet_mode_outside_work_hours),
        },
        ip_address=get_client_ip(request),
    )
    await db.commit()
    if email_verification_token_to_send and email_verification_target:
        try:
            base_url = get_public_base_url(str(request.base_url))
            await send_email_verification_email(
                to_addr=email_verification_target,
                user_name=current_user.full_name,
                verify_token=email_verification_token_to_send,
                base_url=base_url,
                db=db,
            )
        except Exception as mail_err:
            logger.warning("Failed to dispatch email verification to %s: %s", email_verification_target, mail_err)
    return _build_user_summary(current_user)


@router.post("/me/resend-email-verification")
async def resend_my_email_verification(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Повторне надсилання листа підтвердження email."""
    _check_oauth_rate_limit(request, "email_verify_resend", max_requests=3, window_sec=300)
    target = (current_user.pending_email or "").strip() or (
        (current_user.email or "").strip() if not current_user.email_verified else ""
    )
    if not target:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Немає email-адреси, що потребує підтвердження.",
        )
    await db.execute(
        update(EmailVerificationToken)
        .where(EmailVerificationToken.user_id == current_user.id, EmailVerificationToken.used == False)
        .values(used=True)
    )
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    db.add(EmailVerificationToken(
        user_id=current_user.id,
        email=target,
        token_hash=token_hash,
        expires_at=now_utc() + datetime.timedelta(hours=24),
        used=False,
    ))
    await db.commit()
    try:
        base_url = get_public_base_url(str(request.base_url))
        await send_email_verification_email(
            to_addr=target,
            user_name=current_user.full_name,
            verify_token=raw_token,
            base_url=base_url,
            db=db,
        )
    except Exception as mail_err:
        logger.warning("Failed to resend email verification to %s: %s", target, mail_err)
    return {"status": "ok", "message": "Лист для підтвердження надіслано."}


async def _consume_email_verification_token(
    token: str,
    request: Request,
    db: AsyncSession,
) -> User:
    clean_tok = (token or "").strip()
    if not clean_tok:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Відсутній токен підтвердження.")
    token_hash = hashlib.sha256(clean_tok.encode("utf-8")).hexdigest()
    res = await db.execute(
        select(EmailVerificationToken).where(
            EmailVerificationToken.token_hash == token_hash,
            EmailVerificationToken.used == False,
            EmailVerificationToken.expires_at > now_utc(),
        )
    )
    rec = res.scalars().first()
    if not rec:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Недійсне або прострочене посилання для підтвердження email.",
        )
    user = await db.get(User, rec.user_id)
    if not user or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Користувача не знайдено або деактивовано.",
        )
    claim_res = await db.execute(
        update(EmailVerificationToken)
        .where(EmailVerificationToken.id == rec.id, EmailVerificationToken.used == False)
        .values(used=True)
    )
    if (claim_res.rowcount or 0) != 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Недійсне або вже використане посилання для підтвердження email.",
        )
    user.email = rec.email
    user.email_verified = True
    user.pending_email = None
    await db.flush()
    await log_audit(
        db=db,
        action="EMAIL_VERIFIED",
        entity_type="User",
        entity_id=str(user.id),
        user_id=user.id,
        details={"email": rec.email},
        ip_address=get_client_ip(request),
    )
    await db.commit()
    return user


@router.get("/verify-email")
async def verify_email_get(
    token: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Підтвердження email за одноразовим посиланням з листа."""
    user = await _consume_email_verification_token(token, request, db)
    return {"status": "ok", "message": "Email успішно підтверджено.", "email": user.email}


@router.post("/verify-email")
async def verify_email_post(
    payload: dict,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Підтвердження email (POST API)."""
    token = str((payload or {}).get("token") or "")
    user = await _consume_email_verification_token(token, request, db)
    return {"status": "ok", "message": "Email успішно підтверджено.", "email": user.email}


@router.post("/me/avatar", response_model=UserSummary)
async def upload_my_avatar(
    request: Request,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Завантаження або заміна власного аватара користувача (256x256 WebP)."""
    old_path = current_user.avatar_path
    new_path = await save_user_avatar(file, current_user.id)
    current_user.avatar_path = new_path

    try:
        await db.flush()
        await log_audit(
            db=db,
            action="AVATAR_UPDATED",
            entity_type="User",
            entity_id=str(current_user.id),
            user_id=current_user.id,
            details={"avatar_path": new_path},
            ip_address=get_client_ip(request),
        )
        await db.commit()
    except Exception:
        await db.rollback()
        delete_avatar_file(new_path)
        raise
    if old_path and old_path != new_path:
        delete_avatar_file(old_path)
    return _build_user_summary(current_user)


@router.delete("/me/avatar", response_model=UserSummary)
async def delete_my_avatar(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Видалення власного аватара користувача."""
    old_path = current_user.avatar_path
    current_user.avatar_path = None

    await db.flush()
    await log_audit(
        db=db,
        action="AVATAR_DELETED",
        entity_type="User",
        entity_id=str(current_user.id),
        user_id=current_user.id,
        ip_address=get_client_ip(request),
    )
    await db.commit()
    if old_path:
        delete_avatar_file(old_path)
    return _build_user_summary(current_user)


@router.post("/change-password")
async def change_own_password(
    payload: ChangePasswordRequest,
    request: Request,
    response: Response,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security_scheme),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Зміна власного пароля будь-яким авторизованим користувачем (включно з SuperAdmin)."""
    is_cur_valid = await asyncio.to_thread(verify_password, payload.current_password, current_user.password_hash)
    if not is_cur_valid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Поточний пароль вказано невірно"
        )

    old_tokens = []
    if credentials and credentials.credentials:
        old_tokens.append(credentials.credentials)
    cookie_token = request.cookies.get("access_token")
    if cookie_token and cookie_token not in old_tokens:
        old_tokens.append(cookie_token)

    is_remember = False
    for tok in old_tokens:
        decoded_old = decode_access_token(tok)
        if decoded_old and decoded_old.get("rem"):
            is_remember = True
            break
    for tok in old_tokens:
        await revoke_access_token_db(db, tok)

    current_user.password_hash = await asyncio.to_thread(get_password_hash, payload.new_password)
    await db.flush()

    from backend.app.services.settings_service import get_effective_int_setting
    exp_min = get_effective_int_setting("access_token_expire_minutes", "ACCESS_TOKEN_EXPIRE_MINUTES", settings.ACCESS_TOKEN_EXPIRE_MINUTES, min_value=5)
    token_delta = (
        datetime.timedelta(days=60)
        if is_remember
        else datetime.timedelta(minutes=exp_min)
    )
    # Issue a fresh access token with the new password signature so current session stays valid
    new_token = create_access_token(
        {"sub": str(current_user.id), "login": current_user.login, "rem": is_remember},
        expires_delta=token_delta,
        password_hash=current_user.password_hash
    )

    is_https = (
        settings.is_production
        or request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )
    cookie_kwargs = {
        "key": "access_token",
        "value": new_token,
        "httponly": True,
        "samesite": "lax",
        "secure": is_https,
        "path": "/",
    }
    if is_remember:
        cookie_kwargs["max_age"] = 60 * 86400
    response.set_cookie(**cookie_kwargs)

    await log_audit(
        db=db,
        action="USER_CHANGED_OWN_PASSWORD",
        entity_type="User",
        entity_id=str(current_user.id),
        user_id=current_user.id,
        ip_address=get_client_ip(request)
    )
    await db.commit()
    if current_user.email and get_runtime_setting("email_notify_password_change", True):
        try:
            await send_password_changed_email(
                to_addr=current_user.email,
                user_name=current_user.full_name,
                ip_address=get_client_ip(request),
                db=db
            )
        except Exception as mail_err:
            logger.warning(f"Failed to dispatch password changed notice to {current_user.email}: {mail_err}")
    return {
        "message": "Пароль успішно змінено",
        "access_token": new_token,
        "token_type": "bearer"
    }


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security_scheme),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    # Revoke active JWT token (from Authorization header or cookie)
    if credentials and credentials.credentials:
        await revoke_access_token_db(db, credentials.credentials)
    cookie_token = request.cookies.get("access_token")
    if cookie_token:
        await revoke_access_token_db(db, cookie_token)

    response.delete_cookie(key="access_token", path="/")
    await log_audit(
        db=db,
        action="AUTH_LOGOUT",
        entity_type="User",
        entity_id=str(current_user.id),
        user_id=current_user.id,
        details={"device": parse_device_label(request.headers.get("user-agent"))},
        ip_address=get_client_ip(request)
    )
    await db.commit()
    return {"message": "Успішний вихід із системи"}


@router.post("/forgot-password")
async def forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    db: AsyncSession = Depends(get_db)
):
    """
    Ініціалізація скидання пароля через email.
    Захищено від timing attacks, перебору логінів та brute-force (max 3 спроби на 15 хв).
    """
    ip = get_client_ip(request)
    ident = payload.login_or_email.strip()

    retry_after = await check_password_reset_rate_limit_db(db, ip, ident)
    if retry_after:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Забагато запитів на відновлення пароля. Спробуйте через {retry_after} сек.",
            headers={"Retry-After": str(retry_after)}
        )

    await record_password_reset_attempt_db(db, ip, ident)
    await db.commit()

    res = await db.execute(
        select(User).where(
            or_(
                func.lower(User.login) == func.lower(ident),
                func.lower(User.email) == func.lower(ident)
            )
        )
    )
    user = res.scalars().first()

    generic_response = {
        "status": "ok",
        "message": "Якщо вказаний логін або email зареєстровано в системі та має прив'язану адресу електронної пошти, інструкції для відновлення надіслано на вашу пошту."
    }

    if not user or not user.is_active or not user.email:
        return generic_response

    # Invalidate any existing unused reset tokens for this user
    await db.execute(
        update(PasswordResetToken)
        .where(PasswordResetToken.user_id == user.id, PasswordResetToken.used == False)
        .values(used=True)
    )

    # Generate cryptographically secure token & SHA-256 hash
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    expires_at = now_utc() + datetime.timedelta(minutes=20)

    db.add(PasswordResetToken(
        user_id=user.id,
        token_hash=token_hash,
        expires_at=expires_at,
        used=False
    ))

    await log_audit(
        db=db,
        action="USER_PASSWORD_RESET_REQUESTED",
        entity_type="User",
        entity_id=str(user.id),
        user_id=user.id,
        details={"login": user.login, "email": user.email},
        ip_address=ip
    )
    await db.commit()

    # Dispatch email
    try:
        base_url = get_public_base_url(str(request.base_url))
        await send_password_reset_email(
            to_addr=user.email,
            user_name=user.full_name,
            reset_token=raw_token,
            base_url=base_url,
            db=db
        )
    except Exception as mail_err:
        logger.warning(f"Failed to dispatch password reset email to {user.email}: {mail_err}")

    return generic_response


@router.post("/reset-password")
async def reset_password(
    payload: ResetPasswordRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db)
):
    """
    Завершення відновлення пароля за одноразовим токеном.
    Перевіряє валідність токена, оновлює пароль, інвалідує старі сесії та надсилає підтвердження на email.
    """
    token_hash = hashlib.sha256(payload.token.strip().encode("utf-8")).hexdigest()
    current_time = now_utc()

    res = await db.execute(
        select(PasswordResetToken).where(
            PasswordResetToken.token_hash == token_hash,
            PasswordResetToken.used == False,
            PasswordResetToken.expires_at > current_time
        )
    )
    reset_record = res.scalars().first()

    if not reset_record:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Недійсне посилання або термін дії посилання для відновлення пароля (20 хв) вичерпано."
        )

    user = await db.get(User, reset_record.user_id)
    if not user or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Користувач не активний або заблокований адміністратором"
        )

    claim_res = await db.execute(
        update(PasswordResetToken)
        .where(PasswordResetToken.id == reset_record.id, PasswordResetToken.used == False)
        .values(used=True)
    )
    if (claim_res.rowcount or 0) != 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Посилання для відновлення пароля вже було використано.",
        )
    user.password_hash = await asyncio.to_thread(get_password_hash, payload.new_password)
    await db.flush()

    ip = get_client_ip(request)
    await log_audit(
        db=db,
        action="USER_PASSWORD_RESET_COMPLETED",
        entity_type="User",
        entity_id=str(user.id),
        user_id=user.id,
        details={"login": user.login},
        ip_address=ip
    )
    await db.commit()

    if user.email and get_runtime_setting("email_notify_password_change", True):
        try:
            await send_password_changed_email(
                to_addr=user.email,
                user_name=user.full_name,
                ip_address=ip,
                db=db
            )
        except Exception as mail_err:
            logger.warning(f"Failed to dispatch password changed notice to {user.email}: {mail_err}")

    return {"message": "Пароль успішно змінено. Тепер ви можете увійти з новим паролем."}


# ---------------------------------------------------------------------------
# ✈️ Telegram Deep-Link Auth & Linking (Web / PWA / Android APK)
# ---------------------------------------------------------------------------

@router.get("/providers")
async def get_auth_providers(db: AsyncSession = Depends(get_db)):
    """Публічний перелік доступних методів входу (Telegram / Google)."""
    from backend.app.services.google_auth_service import is_google_auth_enabled
    from backend.app.services.settings_service import load_system_settings
    from backend.app.services.telegram_service import (
        get_telegram_bot_username,
        is_telegram_auth_enabled,
    )
    await load_system_settings(db)
    return {
        "telegram_enabled": is_telegram_auth_enabled(),
        "telegram_bot_username": get_telegram_bot_username() if is_telegram_auth_enabled() else "",
        "google_enabled": is_google_auth_enabled(),
        "demo_mode_enabled": bool(get_runtime_setting("allow_demo_mode_for_pending", True)),
    }


@router.post("/telegram/start")
async def start_telegram_login(
    request: Request,
    client: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    """Створює одноразову сесію входу/реєстрації через Telegram-бота (діє 5 хв)."""
    _check_oauth_rate_limit(request, "oauth_start", max_requests=15, window_sec=60)
    from backend.app.services.settings_service import load_system_settings
    from backend.app.services.telegram_service import (
        create_telegram_auth_session,
        is_telegram_auth_enabled,
    )
    await load_system_settings(db)
    if not is_telegram_auth_enabled():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Вхід через Telegram вимкнено або бот не налаштований адміністратором",
        )
    device_label = (
        "Android APK (SD-GEN016)"
        if str(client or "").lower() == "apk"
        else parse_device_label(request.headers.get("user-agent"))
    )
    try:
        raw_token, bot_url, expires_in = await create_telegram_auth_session(
            db=db,
            purpose="login",
            client_device=device_label,
            client_ip=get_client_ip(request),
        )
    except ValueError as ve:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(ve))
    return {"session_token": raw_token, "bot_url": bot_url, "expires_in": expires_in}


@router.get("/telegram/poll")
async def poll_telegram_login(
    token: str,
    request: Request,
    response: Response,
    remember_me: bool = True,
    db: AsyncSession = Depends(get_db),
):
    """Перевіряє статус підтвердження входу в Telegram-боті та видає JWT при підтвердженні."""
    _check_oauth_rate_limit(request, "oauth_poll", max_requests=120, window_sec=60)
    from sqlalchemy.orm import selectinload
    from backend.app.models.user import TelegramAuthSession
    from backend.app.services.telegram_service import hash_auth_token

    if not token or len(token) < 16:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Некоректний токен сесії")

    tok_hash = hash_auth_token(token)
    sess = (
        await db.execute(
            select(TelegramAuthSession).where(
                TelegramAuthSession.token_hash == tok_hash,
                TelegramAuthSession.purpose == "login",
            )
        )
    ).scalars().first()
    if not sess:
        return {"status": "expired"}

    now = now_utc(naive=True)
    if sess.status == "pending" and sess.expires_at < now:
        sess.status = "expired"
        await db.commit()
        return {"status": "expired"}

    if sess.status in ("pending", "cancelled", "expired", "consumed"):
        return {"status": sess.status}

    if sess.status == "confirmed" and sess.resolved_user_id:
        user_res = await db.execute(
            select(User)
            .options(selectinload(User.roles))
            .where(User.id == sess.resolved_user_id)
        )
        user = user_res.scalars().first()
        if not user or not user.is_active:
            sess.status = "cancelled"
            await db.commit()
            return {"status": "cancelled"}

        claim_res = await db.execute(
            update(TelegramAuthSession)
            .where(TelegramAuthSession.id == sess.id, TelegramAuthSession.status == "confirmed")
            .values(status="consumed")
        )
        if (claim_res.rowcount or 0) != 1:
            return {"status": "consumed"}
        if remember_me:
            token_delta = datetime.timedelta(days=60)
            cookie_max_age = 60 * 24 * 60 * 60
        else:
            expire_min = int(get_runtime_setting("access_token_expire_minutes", settings.ACCESS_TOKEN_EXPIRE_MINUTES) or settings.ACCESS_TOKEN_EXPIRE_MINUTES)
            token_delta = datetime.timedelta(minutes=max(5, expire_min))
            cookie_max_age = None

        jwt_token = create_access_token(
            {"sub": str(user.id), "login": user.login, "rem": bool(remember_me)},
            expires_delta=token_delta,
            password_hash=user.password_hash,
        )
        is_https = (
            settings.is_production
            or request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").lower() == "https"
        )
        cookie_kwargs = {
            "key": "access_token",
            "value": jwt_token,
            "httponly": True,
            "samesite": "lax",
            "secure": is_https,
            "path": "/",
        }
        if cookie_max_age is not None:
            cookie_kwargs["max_age"] = cookie_max_age
        response.set_cookie(**cookie_kwargs)

        await log_audit(
            db=db,
            action="AUTH_LOGIN_SUCCESS",
            entity_type="User",
            entity_id=str(user.id),
            user_id=user.id,
            details={
                "device": parse_device_label(request.headers.get("user-agent")),
                "method": "telegram",
                "telegram_username": user.telegram_username,
                "remember_me": bool(remember_me),
            },
            ip_address=get_client_ip(request),
        )
        await db.commit()

        return {
            "status": "confirmed",
            "access_token": jwt_token,
            "token_type": "bearer",
            "user": _build_user_summary(user),
        }

    return {"status": "expired"}


@router.post("/me/telegram/link-start")
async def start_link_my_telegram(
    request: Request,
    client: Optional[str] = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Створює одноразову сесію прив'язки Telegram до поточного акаунта."""
    from backend.app.services.settings_service import load_system_settings
    from backend.app.services.telegram_service import (
        create_telegram_auth_session,
        is_telegram_auth_enabled,
    )
    await load_system_settings(db)
    if not is_telegram_auth_enabled():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Telegram-бот не налаштований адміністратором",
        )
    device_label = (
        "Android APK (SD-GEN016)"
        if str(client or "").lower() == "apk"
        else parse_device_label(request.headers.get("user-agent"))
    )
    try:
        raw_token, bot_url, expires_in = await create_telegram_auth_session(
            db=db,
            purpose="link",
            initiator_user_id=current_user.id,
            client_device=device_label,
            client_ip=get_client_ip(request),
        )
    except ValueError as ve:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(ve))
    return {"session_token": raw_token, "bot_url": bot_url, "expires_in": expires_in}


@router.get("/me/telegram/link-poll")
async def poll_link_my_telegram(
    token: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from backend.app.models.user import TelegramAuthSession
    from backend.app.services.telegram_service import hash_auth_token

    if not token or len(token) < 16:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Некоректний токен")
    sess = (
        await db.execute(
            select(TelegramAuthSession).where(
                TelegramAuthSession.token_hash == hash_auth_token(token),
                TelegramAuthSession.purpose == "link",
                TelegramAuthSession.initiator_user_id == current_user.id,
            )
        )
    ).scalars().first()
    if not sess:
        return {"status": "expired"}
    if sess.status == "pending" and sess.expires_at < now_utc(naive=True):
        sess.status = "expired"
        await db.commit()
        return {"status": "expired"}
    if sess.status == "confirmed":
        claim_res = await db.execute(
            update(TelegramAuthSession)
            .where(TelegramAuthSession.id == sess.id, TelegramAuthSession.status == "confirmed")
            .values(status="consumed")
        )
        if (claim_res.rowcount or 0) != 1:
            return {"status": "consumed"}
        await db.commit()
        await db.refresh(current_user)
        return {"status": "confirmed", "user": _build_user_summary(current_user)}
    return {"status": sess.status}


@router.delete("/me/telegram", response_model=UserSummary)
async def unlink_my_telegram(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Відв'язує Telegram від власного облікового запису."""
    if getattr(current_user, "auth_provider", None) == "telegram" and not getattr(current_user, "google_sub", None):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Неможливо відв'язати Telegram — це ваш єдиний спосіб входу. Спочатку прив'яжіть Google або встановіть пароль.",
        )
    old_uname = current_user.telegram_username
    current_user.telegram_id = None
    current_user.telegram_username = None
    await db.flush()
    await log_audit(
        db=db,
        action="TELEGRAM_UNLINKED",
        entity_type="User",
        entity_id=str(current_user.id),
        user_id=current_user.id,
        details={"previous_telegram_username": old_uname},
        ip_address=get_client_ip(request),
    )
    await db.commit()
    return _build_user_summary(current_user)


# ---------------------------------------------------------------------------
# 🔵 Google OAuth 2.0 / OIDC Auth & Linking (Web / PWA / Android APK)
# ---------------------------------------------------------------------------

ANDROID_APP_INTENT_URI = (
    "intent://auth-done#Intent;"
    "package=ua.pp.sdgen.app;"
    "action=android.intent.action.MAIN;"
    "category=android.intent.category.LAUNCHER;"
    "S.browser_fallback_url=https%3A%2F%2Fsdgen.pp.ua%2F;end"
)


def _render_google_callback_html(ok: bool, message: str, is_apk: bool = False) -> str:
    import html as _html
    safe_msg = _html.escape(message or "")
    icon = "✅" if ok else "⚠️"
    title = "Авторизацію підтверджено" if ok else "Помилка авторизації"
    accent = "#10b981" if ok else "#ef4444"
    if is_apk:
        primary_href = ANDROID_APP_INTENT_URI
        primary_label = "📱 Повернутися в додаток SD-GEN016"
        secondary_html = '<div style="margin-top:12px;"><a href="/" style="color:#94a3b8;font-size:12px;">Або відкрити веб-версію</a></div>'
        auto_action_js = (
            f"<script>setTimeout(function(){{try{{window.location.href={ANDROID_APP_INTENT_URI!r};}}catch(e){{}}}}, 350);</script>"
            if ok
            else ""
        )
    else:
        primary_href = "/"
        primary_label = "⚡ Повернутися на сайт SD-GEN016"
        secondary_html = ""
        auto_action_js = "<script>setTimeout(function(){try{window.close();}catch(e){}}, 1800);</script>" if ok else ""

    return f"""<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>SD-GEN016 — {title}</title>
  <style>
    :root {{ color-scheme: dark light; }}
    body {{
      margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: #0f172a; color: #f8fafc; padding: 20px; box-sizing: border-box;
    }}
    .card {{
      max-width: 420px; width: 100%; background: #1e293b; border: 1px solid rgba(148,163,184,0.22);
      border-radius: 16px; padding: 28px 24px; text-align: center;
      box-shadow: 0 20px 50px rgba(0,0,0,0.4);
    }}
    .icon {{ font-size: 46px; line-height: 1; margin-bottom: 14px; }}
    h1 {{ margin: 0 0 10px; font-size: 20px; color: {accent}; }}
    p {{ margin: 0 0 22px; font-size: 14px; line-height: 1.5; color: #cbd5e1; }}
    a.btn {{
      display: inline-block; padding: 11px 22px; border-radius: 10px; text-decoration: none;
      font-weight: 600; font-size: 14px; background: #2563eb; color: #fff;
    }}
    a.btn:hover {{ background: #1d4ed8; }}
  </style>
</head>
<body>
  <div class="card">
    <div class="icon">{icon}</div>
    <h1>{title}</h1>
    <p>{safe_msg}</p>
    <a class="btn" href="{primary_href}">{primary_label}</a>
    {secondary_html}
  </div>
  {auto_action_js}
</body>
</html>"""


@router.get("/return-app", include_in_schema=False)
async def return_to_android_app():
    """Проміжна HTTPS-сторінка для миттєвого повернення з Telegram/браузера назад у Android APK."""
    from fastapi.responses import HTMLResponse
    return HTMLResponse(
        _render_google_callback_html(
            True,
            "Перенаправляємо назад у додаток SD-GEN016...",
            is_apk=True,
        ),
        status_code=200,
    )


@router.get("/open-app", include_in_schema=False)
async def smart_open_app(request: Request):
    """
    Розумний перехід із Telegram-бота:
    - Desktop / iOS: миттєвий HTTP 302 редирект на веб-сайт.
    - Android: спроба прямого запуску встановленого APK (ua.pp.sdgen.app) через Android Intent
      з автоматичним fallback на веб-сайт, якщо додаток не встановлено.
    """
    from urllib.parse import quote
    from fastapi.responses import HTMLResponse, RedirectResponse
    from backend.app.services.settings_service import get_effective_primary_domain

    dom = (get_effective_primary_domain() or "sdgen.pp.ua").strip()
    if dom.startswith("http://") or dom.startswith("https://"):
        public_url = dom.rstrip("/") + "/"
    else:
        public_url = f"https://{dom}/"

    ua = (request.headers.get("user-agent") or "").lower()
    if "android" not in ua:
        return RedirectResponse(url=public_url, status_code=302)

    fallback_encoded = quote(public_url, safe="")
    intent_uri = (
        "intent://open#Intent;"
        "package=ua.pp.sdgen.app;"
        "action=android.intent.action.MAIN;"
        "category=android.intent.category.LAUNCHER;"
        f"S.browser_fallback_url={fallback_encoded};end"
    )
    html_body = f"""<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>SD-GEN016 — Відкриття...</title>
  <style>
    :root {{ color-scheme: dark light; }}
    body {{
      margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: #0f172a; color: #f8fafc; padding: 20px; box-sizing: border-box;
    }}
    .card {{
      max-width: 380px; width: 100%; background: #1e293b; border: 1px solid rgba(148,163,184,0.22);
      border-radius: 16px; padding: 26px 22px; text-align: center;
      box-shadow: 0 20px 50px rgba(0,0,0,0.4);
    }}
    .icon {{ font-size: 42px; line-height: 1; margin-bottom: 12px; }}
    h1 {{ margin: 0 0 8px; font-size: 19px; color: #38bdf8; }}
    p {{ margin: 0 0 20px; font-size: 13.5px; line-height: 1.45; color: #cbd5e1; }}
    a.btn {{
      display: block; padding: 11px 18px; border-radius: 10px; text-decoration: none;
      font-weight: 600; font-size: 14px; background: #2563eb; color: #fff; margin-bottom: 10px;
    }}
    a.btn-sec {{
      display: block; padding: 10px 18px; border-radius: 10px; text-decoration: none;
      font-weight: 600; font-size: 13.5px; background: rgba(148,163,184,0.14); color: #e2e8f0;
    }}
  </style>
</head>
<body>
  <div class="card">
    <div class="icon">⚡</div>
    <h1>Відкриваємо SD-GEN016...</h1>
    <p>Якщо встановлено Android-додаток — він відкриється автоматично, інакше перейдемо на веб-версію.</p>
    <a class="btn" href="{intent_uri}">📱 Відкрити в додатку</a>
    <a class="btn-sec" href="{public_url}">🌐 Відкрити веб-версію</a>
  </div>
  <script>
    (function () {{
      var appOpened = false;
      function markOpened() {{ appOpened = true; }}
      document.addEventListener("visibilitychange", function () {{
        if (document.hidden) markOpened();
      }});
      window.addEventListener("pagehide", markOpened);
      window.addEventListener("blur", markOpened);
      try {{ window.location.replace({intent_uri!r}); }} catch (e) {{}}
      setTimeout(function () {{
        if (!appOpened && !document.hidden) {{
          window.location.replace({public_url!r});
        }}
      }}, 1300);
    }})();
  </script>
</body>
</html>"""
    return HTMLResponse(html_body, status_code=200)


@router.post("/google/start")
async def start_google_login(
    request: Request,
    client: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    """Створює одноразову OAuth 2.0 сесію входу/реєстрації через Google (діє 5 хв)."""
    _check_oauth_rate_limit(request, "oauth_start", max_requests=15, window_sec=60)
    from backend.app.services.google_auth_service import (
        create_google_auth_session,
        is_google_auth_enabled,
    )
    from backend.app.services.settings_service import load_system_settings

    await load_system_settings(db)
    if not is_google_auth_enabled():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Вхід через Google вимкнено або ще не налаштовано адміністратором",
        )
    device_label = (
        "Android APK (SD-GEN016)"
        if str(client or "").lower() == "apk"
        else parse_device_label(request.headers.get("user-agent"))
    )
    try:
        raw_token, auth_url, expires_in = await create_google_auth_session(
            db=db,
            purpose="google_login",
            client_device=device_label,
            client_ip=get_client_ip(request),
        )
    except ValueError as ve:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(ve))
    return {"session_token": raw_token, "auth_url": auth_url, "expires_in": expires_in}


@router.get("/google/callback")
async def google_oauth_callback(
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    """OAuth 2.0 Redirect URI від Google: перевіряє код і підтверджує сесію входу або прив'язки."""
    from fastapi.responses import HTMLResponse
    from backend.app.services.google_auth_service import complete_google_oauth_callback
    from backend.app.services.settings_service import load_system_settings

    await load_system_settings(db)
    if error:
        msg = "Авторизацію через Google скасовано користувачем." if error == "access_denied" else f"Google повернув помилку: {error}"
        return HTMLResponse(_render_google_callback_html(False, msg), status_code=200)
    if not code or not state:
        return HTMLResponse(
            _render_google_callback_html(False, "Неповні параметри відповіді Google. Спробуйте увійти ще раз."),
            status_code=400,
        )

    ok, msg, is_apk = await complete_google_oauth_callback(db=db, state_token=state, code=code)
    return HTMLResponse(_render_google_callback_html(ok, msg, is_apk=is_apk), status_code=200)


@router.get("/google/poll")
async def poll_google_login(
    token: str,
    request: Request,
    response: Response,
    remember_me: bool = True,
    db: AsyncSession = Depends(get_db),
):
    """Перевіряє статус підтвердження Google OAuth та видає JWT при підтвердженні."""
    _check_oauth_rate_limit(request, "oauth_poll", max_requests=120, window_sec=60)
    from sqlalchemy.orm import selectinload
    from backend.app.models.user import TelegramAuthSession
    from backend.app.services.telegram_service import hash_auth_token

    if not token or len(token) < 16:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Некоректний токен сесії")

    tok_hash = hash_auth_token(token)
    sess = (
        await db.execute(
            select(TelegramAuthSession).where(
                TelegramAuthSession.token_hash == tok_hash,
                TelegramAuthSession.purpose == "google_login",
            )
        )
    ).scalars().first()
    if not sess:
        return {"status": "expired"}

    now = now_utc(naive=True)
    if sess.status == "pending" and sess.expires_at < now:
        sess.status = "expired"
        await db.commit()
        return {"status": "expired"}

    if sess.status in ("pending", "cancelled", "expired", "consumed"):
        return {"status": sess.status}

    if sess.status == "confirmed" and sess.resolved_user_id:
        user_res = await db.execute(
            select(User)
            .options(selectinload(User.roles))
            .where(User.id == sess.resolved_user_id)
        )
        user = user_res.scalars().first()
        if not user or not user.is_active:
            sess.status = "cancelled"
            await db.commit()
            return {"status": "cancelled"}

        claim_res = await db.execute(
            update(TelegramAuthSession)
            .where(TelegramAuthSession.id == sess.id, TelegramAuthSession.status == "confirmed")
            .values(status="consumed")
        )
        if (claim_res.rowcount or 0) != 1:
            return {"status": "consumed"}
        if remember_me:
            token_delta = datetime.timedelta(days=60)
            cookie_max_age = 60 * 24 * 60 * 60
        else:
            expire_min = int(get_runtime_setting("access_token_expire_minutes", settings.ACCESS_TOKEN_EXPIRE_MINUTES) or settings.ACCESS_TOKEN_EXPIRE_MINUTES)
            token_delta = datetime.timedelta(minutes=max(5, expire_min))
            cookie_max_age = None

        jwt_token = create_access_token(
            {"sub": str(user.id), "login": user.login, "rem": bool(remember_me)},
            expires_delta=token_delta,
            password_hash=user.password_hash,
        )
        is_https = (
            settings.is_production
            or request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").lower() == "https"
        )
        cookie_kwargs = {
            "key": "access_token",
            "value": jwt_token,
            "httponly": True,
            "samesite": "lax",
            "secure": is_https,
            "path": "/",
        }
        if cookie_max_age is not None:
            cookie_kwargs["max_age"] = cookie_max_age
        response.set_cookie(**cookie_kwargs)

        await log_audit(
            db=db,
            action="AUTH_LOGIN_SUCCESS",
            entity_type="User",
            entity_id=str(user.id),
            user_id=user.id,
            details={
                "device": parse_device_label(request.headers.get("user-agent")),
                "method": "google",
                "email": user.email,
                "remember_me": bool(remember_me),
            },
            ip_address=get_client_ip(request),
        )
        await db.commit()

        return {
            "status": "confirmed",
            "access_token": jwt_token,
            "token_type": "bearer",
            "user": _build_user_summary(user),
        }

    return {"status": "expired"}


@router.post("/me/google/link-start")
async def start_link_my_google(
    request: Request,
    client: Optional[str] = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Створює одноразову OAuth 2.0 сесію прив'язки Google до поточного акаунта."""
    from backend.app.services.google_auth_service import (
        create_google_auth_session,
        is_google_auth_enabled,
    )
    from backend.app.services.settings_service import load_system_settings

    await load_system_settings(db)
    if not is_google_auth_enabled():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Google OAuth не налаштований адміністратором",
        )
    device_label = (
        "Android APK (SD-GEN016)"
        if str(client or "").lower() == "apk"
        else parse_device_label(request.headers.get("user-agent"))
    )
    try:
        raw_token, auth_url, expires_in = await create_google_auth_session(
            db=db,
            purpose="google_link",
            initiator_user_id=current_user.id,
            client_device=device_label,
            client_ip=get_client_ip(request),
        )
    except ValueError as ve:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(ve))
    return {"session_token": raw_token, "auth_url": auth_url, "expires_in": expires_in}


@router.get("/me/google/link-poll")
async def poll_link_my_google(
    token: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from backend.app.models.user import TelegramAuthSession
    from backend.app.services.telegram_service import hash_auth_token

    if not token or len(token) < 16:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Некоректний токен")
    sess = (
        await db.execute(
            select(TelegramAuthSession).where(
                TelegramAuthSession.token_hash == hash_auth_token(token),
                TelegramAuthSession.purpose == "google_link",
                TelegramAuthSession.initiator_user_id == current_user.id,
            )
        )
    ).scalars().first()
    if not sess:
        return {"status": "expired"}
    if sess.status == "pending" and sess.expires_at < now_utc(naive=True):
        sess.status = "expired"
        await db.commit()
        return {"status": "expired"}
    if sess.status == "confirmed":
        claim_res = await db.execute(
            update(TelegramAuthSession)
            .where(TelegramAuthSession.id == sess.id, TelegramAuthSession.status == "confirmed")
            .values(status="consumed")
        )
        if (claim_res.rowcount or 0) != 1:
            return {"status": "consumed"}
        await db.commit()
        await db.refresh(current_user)
        return {"status": "confirmed", "user": _build_user_summary(current_user)}
    return {"status": sess.status}


@router.delete("/me/google", response_model=UserSummary)
async def unlink_my_google(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Відв'язує Google-акаунт від власного облікового запису."""
    if getattr(current_user, "auth_provider", None) == "google" and not getattr(current_user, "telegram_id", None):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Неможливо відв'язати Google — це ваш єдиний спосіб входу. Спочатку прив'яжіть Telegram або встановіть пароль.",
        )
    current_user.google_sub = None
    await db.flush()
    await log_audit(
        db=db,
        action="GOOGLE_UNLINKED",
        entity_type="User",
        entity_id=str(current_user.id),
        user_id=current_user.id,
        details={"email": current_user.email},
        ip_address=get_client_ip(request),
    )
    await db.commit()
    return _build_user_summary(current_user)

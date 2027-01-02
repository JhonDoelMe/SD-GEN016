import asyncio
import datetime
import json
from typing import Any, Dict, List, Literal, Optional
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from sqlalchemy import select, func
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.database import get_db
from backend.app.core.security import get_password_hash
from backend.app.core.timezone import now_utc
from backend.app.models.user import User, Role
from backend.app.models.facility import Facility
from backend.app.models.audit import AuditLog
from backend.app.models.notification import PushSubscription
from backend.app.schemas.auth import UserCreate, UserUpdate, UserPasswordReset, UserOut, RoleOut
from backend.app.api.deps import get_current_superadmin, require_permission, get_client_ip
from backend.app.api.v1.auth import parse_device_label
from backend.app.services.audit_service import log_audit
from backend.app.services.avatar_service import delete_avatar_file, save_user_avatar

router = APIRouter(prefix="/users", tags=["Користувачі та Ролі"])


def _classify_audit_action(action: str) -> str:
    act = str(action or "").upper()
    if act.startswith("AUTH_") or act in ("PASSWORD_CHANGED", "USER_PASSWORD_RESET"):
        return "auth"
    if act.startswith("GENERATOR_") or act.startswith("MEASUREMENT_"):
        return "generator"
    if act.startswith("FUEL_") or act.startswith("CANISTER_"):
        return "fuel"
    if act.startswith("MAINTENANCE_") or act.startswith("FAULT_"):
        return "maintenance"
    return "other"


@router.get("", response_model=List[UserOut])
async def list_users(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("users:manage"))
):
    stmt = select(User).options(selectinload(User.roles))
    if not current_user.is_superadmin:
        if current_user.facility_id is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Адміністратор не прив'язаний до об'єкта",
            )
        stmt = stmt.where(User.facility_id == current_user.facility_id)
    res = await db.execute(stmt.order_by(User.id.asc()))
    users = list(res.scalars().all())
    if users:
        user_ids = [u.id for u in users]
        login_res = await db.execute(
            select(AuditLog.user_id, func.max(AuditLog.created_at))
            .where(
                AuditLog.user_id.in_(user_ids),
                AuditLog.action == "AUTH_LOGIN_SUCCESS",
            )
            .group_by(AuditLog.user_id)
        )
        last_login_map = {uid: ts for uid, ts in login_res.all()}
        for u in users:
            u.last_login_at = last_login_map.get(u.id)
    return users


@router.get("/{user_id}/analytics")
async def get_user_analytics(
    user_id: int,
    days: int = Query(30, ge=0, le=3650, description="Період у днях (0 = за весь час)"),
    category: Literal["all", "auth", "generator", "fuel", "maintenance", "other"] = "all",
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("users:manage")),
) -> Dict[str, Any]:
    """
    Персональна аналітика активності користувача (входи/виходи, IP, пристрої, службові дії).
    RBAC: SuperAdmin бачить усіх; Admin — лише користувачів свого об'єкта (без SuperAdmin).
    Без експорту, без зберігання чи видачі чутливих токенів/ключів.
    """
    target_res = await db.execute(
        select(User)
        .options(selectinload(User.roles), selectinload(User.facility))
        .where(User.id == user_id)
    )
    target_user = target_res.scalars().first()
    if not target_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Користувача не знайдено")

    if not current_user.is_superadmin:
        if target_user.is_superadmin:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Доступ до аналітики суперадміністратора заборонено",
            )
        if current_user.facility_id is None or target_user.facility_id != current_user.facility_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Доступ дозволено лише до користувачів вашого об'єкта",
            )

    # All-time last login & last activity timestamps
    last_login_at = (
        await db.execute(
            select(func.max(AuditLog.created_at)).where(
                AuditLog.user_id == target_user.id,
                AuditLog.action == "AUTH_LOGIN_SUCCESS",
            )
        )
    ).scalar()
    last_activity_at = (
        await db.execute(
            select(func.max(AuditLog.created_at)).where(AuditLog.user_id == target_user.id)
        )
    ).scalar()

    # Load audit events for the selected period (capped safely at 2000 for aggregation)
    q_logs = select(AuditLog).where(AuditLog.user_id == target_user.id)
    if days > 0:
        cutoff = now_utc(naive=True) - datetime.timedelta(days=days)
        q_logs = q_logs.where(AuditLog.created_at >= cutoff)
    q_logs = q_logs.order_by(AuditLog.id.desc()).limit(2000)
    period_logs = list((await db.execute(q_logs)).scalars().all())

    summary = {
        "total_actions": len(period_logs),
        "logins_success": 0,
        "logins_failed": 0,
        "logouts": 0,
        "generator_actions": 0,
        "fuel_actions": 0,
        "maintenance_fault_actions": 0,
    }
    ip_stats: Dict[str, Dict[str, Any]] = {}
    filtered_events: List[Dict[str, Any]] = []

    for lg in period_logs:
        act = str(lg.action or "")
        cat = _classify_audit_action(act)
        details: Dict[str, Any] = {}
        if lg.details_json:
            try:
                parsed = json.loads(lg.details_json)
                if isinstance(parsed, dict):
                    details = parsed
            except Exception:
                details = {}

        if act == "AUTH_LOGIN_SUCCESS":
            summary["logins_success"] += 1
        elif act in ("AUTH_LOGIN_FAILED", "AUTH_LOGIN_LOCKED", "AUTH_LOGIN_BLOCKED"):
            summary["logins_failed"] += 1
        elif act == "AUTH_LOGOUT":
            summary["logouts"] += 1
        if cat == "generator":
            summary["generator_actions"] += 1
        elif cat == "fuel":
            summary["fuel_actions"] += 1
        elif cat == "maintenance":
            summary["maintenance_fault_actions"] += 1

        device_str = str(details.get("device") or "").strip() or None
        ip_str = str(lg.ip_address or "").strip()
        if ip_str:
            entry = ip_stats.get(ip_str)
            if not entry:
                ip_stats[ip_str] = {
                    "ip_address": ip_str,
                    "events_count": 1,
                    "last_seen_at": lg.created_at.isoformat() if lg.created_at else None,
                    "last_device": device_str,
                }
            else:
                entry["events_count"] += 1
                if not entry["last_device"] and device_str:
                    entry["last_device"] = device_str

        if category == "all" or cat == category:
            filtered_events.append({
                "id": lg.id,
                "action": act,
                "category": cat,
                "entity_type": lg.entity_type,
                "entity_id": lg.entity_id,
                "ip_address": lg.ip_address,
                "device": device_str,
                "details": details,
                "created_at": lg.created_at.isoformat() if lg.created_at else None,
            })

    # Sanitized registered devices from PushSubscription (never expose endpoints/keys/tokens)
    subs_res = await db.execute(
        select(PushSubscription)
        .where(PushSubscription.user_id == target_user.id)
        .order_by(PushSubscription.is_active.desc(), PushSubscription.updated_at.desc())
        .limit(20)
    )
    devices: List[Dict[str, Any]] = []
    for sub in subs_res.scalars().all():
        is_fcm = bool(sub.endpoint and str(sub.endpoint).startswith("fcm://"))
        devices.append({
            "channel": "Android APK (FCM)" if is_fcm else "Web Push",
            "device_label": parse_device_label(sub.user_agent) if sub.user_agent else ("Android APK (SD-GEN016)" if is_fcm else "Веб-браузер"),
            "is_active": bool(sub.is_active),
            "last_seen_at": (sub.updated_at or sub.created_at).isoformat() if (sub.updated_at or sub.created_at) else None,
        })

    recent_ips = list(ip_stats.values())[:10]
    page_events = filtered_events[offset : offset + limit]

    return {
        "user": {
            "id": target_user.id,
            "login": target_user.login,
            "full_name": target_user.full_name,
            "email": target_user.email,
            "facility_id": target_user.facility_id,
            "facility_name": target_user.facility.name if target_user.facility else None,
            "avatar_url": target_user.avatar_url,
            "is_active": bool(target_user.is_active),
            "is_superadmin": bool(target_user.is_superadmin),
            "roles": [r.name for r in (target_user.roles or [])],
            "created_at": target_user.created_at.isoformat() if target_user.created_at else None,
        },
        "period_days": days,
        "category": category,
        "last_login_at": last_login_at.isoformat() if last_login_at else None,
        "last_activity_at": last_activity_at.isoformat() if last_activity_at else None,
        "summary": summary,
        "devices": devices,
        "recent_ips": recent_ips,
        "events_total": len(filtered_events),
        "events": page_events,
    }


@router.get("/roles", response_model=List[RoleOut])
async def list_roles(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("users:manage"))
):
    res = await db.execute(
        select(Role).options(selectinload(Role.permissions)).order_by(Role.id.asc())
    )
    roles = res.scalars().all()
    return roles


@router.post("", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def create_user(
    data: UserCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superadmin)
):
    clean_login = data.login.strip()
    existing = await db.execute(select(User).where(func.lower(User.login) == func.lower(clean_login)))
    if existing.scalars().first():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Користувач із логіном '{clean_login}' вже існує"
        )

    # Fetch roles
    roles = []
    if data.role_ids:
        roles_res = await db.execute(select(Role).where(Role.id.in_(data.role_ids)))
        roles = list(roles_res.scalars().all())

    target_facility_id = data.facility_id if "facility_id" in data.model_fields_set else 1
    if target_facility_id is not None:
        if not await db.get(Facility, target_facility_id):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Об'єкт не знайдено")

    pwd_hash = await asyncio.to_thread(get_password_hash, data.password)
    new_user = User(
        login=clean_login,
        email=data.email.strip() if data.email else None,
        full_name=data.full_name.strip(),
        password_hash=pwd_hash,
        facility_id=target_facility_id,
        is_active=True,
        is_superadmin=False,
    )
    new_user.roles = roles
    db.add(new_user)
    await db.flush()

    await log_audit(
        db=db,
        action="USER_CREATED",
        entity_type="User",
        entity_id=str(new_user.id),
        user_id=current_user.id,
        details={
            "login": new_user.login,
            "facility_id": new_user.facility_id,
            "roles": [r.name for r in roles]
        },
        ip_address=get_client_ip(request)
    )
    await db.commit()
    try:
        from backend.app.services.email_service import send_new_user_registered_email
        fac_name = None
        if target_facility_id is not None:
            fac_obj = await db.get(Facility, target_facility_id)
            fac_name = fac_obj.name if fac_obj else None
        await send_new_user_registered_email(
            db=db,
            user=new_user,
            registration_method="Створено адміністратором",
            ip_address=get_client_ip(request),
            device_info=request.headers.get("user-agent"),
            created_by=f"{current_user.full_name} ({current_user.login})",
            facility_name=fac_name,
        )
    except Exception:
        pass
    return new_user


@router.put("/{user_id}", response_model=UserOut)
async def update_user(
    user_id: int,
    data: UserUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superadmin)
):
    target_user_res = await db.execute(
        select(User).options(selectinload(User.roles)).where(User.id == user_id)
    )
    target_user = target_user_res.scalars().first()
    if not target_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Користувача не знайдено")

    if target_user.is_superadmin:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Редагування облікового запису головного суперадміністратора заборонено"
        )

    # Login uniqueness check
    if data.login is not None:
        clean_login = data.login.strip()
        if clean_login.lower() != target_user.login.lower():
            dup_res = await db.execute(
                select(User).where(func.lower(User.login) == func.lower(clean_login), User.id != user_id)
            )
            if dup_res.scalars().first():
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Користувач із логіном '{clean_login}' вже існує"
                )
            target_user.login = clean_login

    if data.full_name is not None:
        target_user.full_name = data.full_name.strip()
    if data.email is not None:
        target_user.email = data.email.strip() if data.email else None
    if "facility_id" in data.model_fields_set:
        if data.facility_id is not None and not await db.get(Facility, data.facility_id):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Об'єкт не знайдено")
        target_user.facility_id = data.facility_id
    if data.is_active is not None:
        target_user.is_active = data.is_active
    if data.email_notifications_enabled is not None:
        target_user.email_notifications_enabled = bool(data.email_notifications_enabled)

    if data.role_ids is not None:
        roles_res = await db.execute(select(Role).where(Role.id.in_(data.role_ids)))
        target_user.roles = list(roles_res.scalars().all())

    if data.password:
        target_user.password_hash = await asyncio.to_thread(get_password_hash, data.password)

    await db.flush()

    await log_audit(
        db=db,
        action="USER_UPDATED",
        entity_type="User",
        entity_id=str(target_user.id),
        user_id=current_user.id,
        details={
            "login": target_user.login,
            "full_name": target_user.full_name,
            "email": target_user.email,
            "facility_id": target_user.facility_id,
            "is_active": target_user.is_active,
            "roles": [r.name for r in target_user.roles]
        },
        ip_address=get_client_ip(request)
    )
    await db.commit()
    return target_user


@router.post("/{user_id}/reset-password")
async def reset_password(
    user_id: int,
    data: UserPasswordReset,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superadmin)
):
    target_user = await db.get(User, user_id)
    if not target_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Користувача не знайдено")

    if target_user.is_superadmin:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Скидання пароля головного суперадміністратора заборонено"
        )

    target_user.password_hash = await asyncio.to_thread(get_password_hash, data.new_password)
    await db.flush()

    await log_audit(
        db=db,
        action="USER_PASSWORD_RESET",
        entity_type="User",
        entity_id=str(target_user.id),
        user_id=current_user.id,
        ip_address=get_client_ip(request)
    )
    await db.commit()
    return {"message": f"Пароль для користувача '{target_user.login}' успішно змінено"}


@router.delete("/{user_id}")
async def delete_user(
    user_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superadmin)
):
    target_user = await db.get(User, user_id)
    if not target_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Користувача не знайдено")

    if target_user.is_superadmin:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Неможливо видалити головного суперадміністратора")
    if target_user.id == current_user.id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Неможливо видалити власний обліковий запис")

    user_login = target_user.login
    old_avatar_path = target_user.avatar_path
    hard_deleted = False

    # Preserve audit & adjustment history even when DB FK enforcement is off (e.g. SQLite)
    from backend.app.models.audit import SystemAdjustment
    has_adj = (
        await db.execute(select(SystemAdjustment.id).where(SystemAdjustment.user_id == user_id).limit(1))
    ).scalar_one_or_none() is not None
    has_aud = (
        await db.execute(select(AuditLog.id).where(AuditLog.user_id == user_id).limit(1))
    ).scalar_one_or_none() is not None

    if has_adj or has_aud:
        target_user.is_active = False
        await db.flush()
        action_msg = f"Користувач '{user_login}' має пов'язані записи в системі, тому його акаунт деактивовано для збереження історії"
        audit_action = "USER_DEACTIVATED"
    else:
        try:
            async with db.begin_nested():
                await db.delete(target_user)
                await db.flush()
            action_msg = f"Користувача '{user_login}' успішно видалено з системи"
            audit_action = "USER_DELETED"
            hard_deleted = True
        except Exception:
            target_user.is_active = False
            await db.flush()
            action_msg = f"Користувач '{user_login}' має пов'язані записи в системі, тому його акаунт деактивовано для збереження історії"
            audit_action = "USER_DEACTIVATED"

    await log_audit(
        db=db,
        action=audit_action,
        entity_type="User",
        entity_id=str(user_id),
        user_id=current_user.id,
        details={"login": user_login},
        ip_address=get_client_ip(request)
    )
    await db.commit()
    if hard_deleted and old_avatar_path:
        delete_avatar_file(old_avatar_path)
    return {"message": action_msg}


async def _get_managed_avatar_target(
    db: AsyncSession,
    user_id: int,
    current_user: User,
) -> User:
    target_user = (
        await db.execute(select(User).options(selectinload(User.roles)).where(User.id == user_id))
    ).scalars().first()
    if not target_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Користувача не знайдено")
    if target_user.is_superadmin and target_user.id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Редагування головного суперадміністратора заборонено",
        )
    return target_user


@router.post("/{user_id}/avatar", response_model=UserOut)
async def admin_upload_user_avatar(
    user_id: int,
    request: Request,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superadmin),
):
    target_user = await _get_managed_avatar_target(db, user_id, current_user)
    old_path = target_user.avatar_path
    new_path = await save_user_avatar(file, target_user.id)
    target_user.avatar_path = new_path

    try:
        await db.flush()
        await log_audit(
            db=db,
            action="USER_AVATAR_UPDATED",
            entity_type="User",
            entity_id=str(target_user.id),
            user_id=current_user.id,
            details={"login": target_user.login, "avatar_path": new_path},
            ip_address=get_client_ip(request),
        )
        await db.commit()
    except Exception:
        await db.rollback()
        delete_avatar_file(new_path)
        raise
    if old_path and old_path != new_path:
        delete_avatar_file(old_path)
    return target_user


@router.delete("/{user_id}/avatar", response_model=UserOut)
async def admin_delete_user_avatar(
    user_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_superadmin),
):
    target_user = await _get_managed_avatar_target(db, user_id, current_user)
    old_path = target_user.avatar_path
    target_user.avatar_path = None

    await db.flush()
    await log_audit(
        db=db,
        action="USER_AVATAR_DELETED",
        entity_type="User",
        entity_id=str(target_user.id),
        user_id=current_user.id,
        details={"login": target_user.login},
        ip_address=get_client_ip(request),
    )
    await db.commit()
    if old_path:
        delete_avatar_file(old_path)
    return target_user


@router.post("/{source_user_id}/link-to/{target_user_id}", response_model=UserOut)
async def link_external_user_to_existing(
    source_user_id: int,
    target_user_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("users:manage")),
):
    """
    Прив'язує стороннього користувача (Telegram/Google) до існуючого облікового запису співробітника:
    - переносить telegram_id/telegram_username/google_sub на target_user;
    - переносить аудит-логи на target_user та видаляє тимчасовий viewer-акаунт source_user;
    - надсилає підтвердження користувачу в Telegram.
    RBAC: SuperAdmin може об'єднувати будь-які акаунти; Admin — лише нерозподіленого стороннього
    користувача (facility_id is None) зі співробітником свого об'єкта (без SuperAdmin).
    """
    from sqlalchemy import update as sa_update

    if source_user_id == target_user_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Оберіть інший цільовий обліковий запис")

    source_user = (
        await db.execute(select(User).options(selectinload(User.roles)).where(User.id == source_user_id))
    ).scalars().first()
    target_user = (
        await db.execute(select(User).options(selectinload(User.roles)).where(User.id == target_user_id))
    ).scalars().first()
    if not source_user or not target_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Користувача не знайдено")
    if source_user.is_superadmin:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Неможливо об'єднати головного суперадміністратора")
    if not source_user.telegram_id and not source_user.google_sub:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Вихідний акаунт не має прив'язки Telegram або Google")

    if not current_user.is_superadmin:
        if target_user.is_superadmin:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Прив'язка до суперадміністратора заборонена")
        if source_user.facility_id is not None and source_user.facility_id != current_user.facility_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Користувач належить іншому об'єкту")
        if current_user.facility_id is None or target_user.facility_id != current_user.facility_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Можна прив'язувати лише до користувачів вашого об'єкта")

    tg_id = source_user.telegram_id
    tg_uname = source_user.telegram_username
    g_sub = source_user.google_sub
    src_login = source_user.login

    # Clear unique columns on source_user first to avoid unique constraint collision
    source_user.telegram_id = None
    source_user.telegram_username = None
    source_user.google_sub = None
    await db.flush()

    if tg_id:
        target_user.telegram_id = tg_id
        target_user.telegram_username = tg_uname
    if g_sub:
        target_user.google_sub = g_sub

    # Re-assign any audit logs from temporary source_user to target_user, then remove temp user
    await db.execute(
        sa_update(AuditLog).where(AuditLog.user_id == source_user.id).values(user_id=target_user.id)
    )
    await db.delete(source_user)
    await db.flush()

    await log_audit(
        db=db,
        action="USER_EXTERNAL_LINKED",
        entity_type="User",
        entity_id=str(target_user.id),
        user_id=current_user.id,
        details={
            "merged_from_login": src_login,
            "target_login": target_user.login,
            "telegram_username": tg_uname,
        },
        ip_address=get_client_ip(request),
    )
    await db.commit()
    await db.refresh(target_user)

    if tg_id:
        try:
            from backend.app.services.telegram_service import send_telegram_dm, _public_app_url
            await send_telegram_dm(
                int(tg_id),
                f"✅ <b>Ваш Telegram прив'язано до робочого профілю!</b>\n"
                f"Акаунт: <b>{target_user.full_name}</b> (@{target_user.login})\n\n"
                f"Оновіть сторінку або відкрийте SD-GEN016 — доступ уже активний.",
                reply_markup={"inline_keyboard": [[{"text": "⚡ Відкрити SD-GEN016", "url": _public_app_url()}]]},
            )
        except Exception:
            pass

    return target_user


@router.post("/{user_id}/assign-external", response_model=UserOut)
async def assign_external_user_access(
    user_id: int,
    payload: Dict[str, Any],
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("users:manage")),
):
    """
    Призначає об'єкт та роль новому користувачу, який самостійно зареєструвався через Telegram/Google.
    RBAC: SuperAdmin — будь-який об'єкт і роль; Admin — свій об'єкт та роль `viewer` або `operator`.
    """
    target_user = (
        await db.execute(select(User).options(selectinload(User.roles)).where(User.id == user_id))
    ).scalars().first()
    if not target_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Користувача не знайдено")
    if target_user.is_superadmin:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Редагування суперадміністратора заборонено")

    raw_fac_id = payload.get("facility_id")
    role_name = str(payload.get("role_name") or "viewer").strip().lower()
    full_name = str(payload.get("full_name") or "").strip()

    if not current_user.is_superadmin:
        if current_user.facility_id is None:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Адміністратор не прив'язаний до об'єкта")
        if target_user.facility_id is not None and target_user.facility_id != current_user.facility_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Користувач належить іншому об'єкту")
        eff_facility_id = current_user.facility_id
        if role_name not in ("viewer", "operator"):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Адміністратор може призначати лише роль Спостерігача або Оператора")
    else:
        eff_facility_id = int(raw_fac_id) if raw_fac_id not in (None, "") else None

    if eff_facility_id is not None:
        fac_obj = await db.get(Facility, eff_facility_id)
        if not fac_obj:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Об'єкт не знайдено")
    else:
        fac_obj = None

    role_obj = (await db.execute(select(Role).where(func.lower(Role.name) == role_name))).scalars().first()
    if not role_obj:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Роль '{role_name}' не знайдено")

    target_user.facility_id = eff_facility_id
    target_user.roles = [role_obj]
    if full_name:
        target_user.full_name = full_name[:150]
    target_user.is_active = True
    await db.flush()

    await log_audit(
        db=db,
        action="USER_EXTERNAL_APPROVED",
        entity_type="User",
        entity_id=str(target_user.id),
        user_id=current_user.id,
        details={
            "login": target_user.login,
            "facility_id": eff_facility_id,
            "role": role_obj.name,
        },
        ip_address=get_client_ip(request),
    )
    await db.commit()
    await db.refresh(target_user)

    if target_user.telegram_id:
        try:
            from backend.app.services.telegram_service import send_telegram_dm, _public_app_url
            role_ua = {"viewer": "Спостерігач", "operator": "Оператор", "admin": "Адміністратор"}.get(role_obj.name.lower(), role_obj.name)
            fac_label = fac_obj.name if fac_obj else "Усі об'єкти"
            await send_telegram_dm(
                int(target_user.telegram_id),
                f"✅ <b>Доступ до SD-GEN016 надано!</b>\n"
                f"🏢 Об'єкт: <b>{fac_label}</b>\n"
                f"👤 Роль: <b>{role_ua}</b>\n\n"
                f"Натисніть кнопку нижче, щоб відкрити систему.",
                reply_markup={"inline_keyboard": [[{"text": "⚡ Відкрити SD-GEN016", "url": _public_app_url()}]]},
            )
        except Exception:
            pass

    return target_user


@router.delete("/{user_id}/unlink/{provider}", response_model=UserOut)
async def admin_unlink_external_account(
    user_id: int,
    provider: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission("users:manage")),
):
    """Відв'язує Telegram або Google від облікового запису користувача (для адміністратора)."""
    prov = (provider or "").strip().lower()
    if prov not in ("telegram", "google"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Непідтримуваний тип прив'язки. Дозволено: telegram, google.",
        )

    res = await db.execute(
        select(User).options(selectinload(User.roles)).where(User.id == user_id)
    )
    target_user = res.scalars().first()
    if not target_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Користувача не знайдено")

    if target_user.is_superadmin and not current_user.is_superadmin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Недостатньо прав для зміни облікового запису Головного адміністратора.",
        )
    if (
        not current_user.is_superadmin
        and target_user.facility_id is not None
        and current_user.facility_id is not None
        and target_user.facility_id != current_user.facility_id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Недостатньо прав для керування користувачами іншого об'єкта.",
        )

    if prov == "telegram":
        if not target_user.telegram_id:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Telegram не прив'язано до цього користувача.")
        old_val = target_user.telegram_username or str(target_user.telegram_id)
        target_user.telegram_id = None
        target_user.telegram_username = None
        action_name = "TELEGRAM_UNLINKED_BY_ADMIN"
        audit_details = {"target_login": target_user.login, "previous_telegram": old_val}
    else:
        if not target_user.google_sub:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Google-акаунт не прив'язано до цього користувача.")
        target_user.google_sub = None
        action_name = "GOOGLE_UNLINKED_BY_ADMIN"
        audit_details = {"target_login": target_user.login, "email": target_user.email}

    await db.flush()
    await log_audit(
        db=db,
        action=action_name,
        entity_type="User",
        entity_id=str(target_user.id),
        user_id=current_user.id,
        details=audit_details,
        ip_address=get_client_ip(request),
    )
    await db.commit()
    await db.refresh(target_user)
    return target_user

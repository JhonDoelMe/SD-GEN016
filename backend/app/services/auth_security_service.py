"""Database-backed persistence for revoked JWTs and auth brute-force rate limits."""

import hashlib
import time
from typing import Dict, List, Optional, Tuple
from sqlalchemy import case, delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.security import (
    _LOGIN_ATTEMPTS,
    _RESET_ATTEMPTS,
    _REVOKED_TOKENS,
    extract_token_revocation_info,
    is_token_revoked as _is_token_revoked_mem,
    reset_login_attempts as _reset_login_mem,
)
from backend.app.models.security import AuthAttempt, RevokedToken


def _make_safe_key(prefix: str, raw_value: str) -> str:
    """Build a bounded-length DB key (<= 255 chars), hashing oversized inputs."""
    full = f"{prefix}:{raw_value}"
    if len(full) <= 255:
        return full
    digest = hashlib.sha256(raw_value.encode("utf-8", errors="ignore")).hexdigest()[:32]
    head = raw_value[: 255 - len(prefix) - len(digest) - 2]
    return f"{prefix}:{head}:{digest}"


def _build_login_keys(ip: Optional[str], login: str) -> List[Tuple[str, str]]:
    """Return list of (mem_key, db_key) pairs for login brute-force tracking."""
    login_norm = login.lower().strip()
    mem_ip = f"ip:{ip or 'unknown'}:{login_norm}"
    mem_acct = f"acct:{login_norm}"
    return [
        (mem_ip, _make_safe_key("login", mem_ip)),
        (mem_acct, _make_safe_key("login", mem_acct)),
    ]


def _build_reset_keys(ip: Optional[str], identifier: str) -> List[Tuple[str, str]]:
    """Return list of (mem_key, db_key) pairs for password-reset rate limiting."""
    ident_norm = identifier.lower().strip()
    mem_ip = f"reset:ip:{ip or 'unknown'}"
    mem_id = f"reset:id:{ident_norm}"
    return [
        (mem_ip, _make_safe_key("reset", mem_ip)),
        (mem_id, _make_safe_key("reset", mem_id)),
    ]


async def _check_rate_limit_db(
    db: AsyncSession,
    mem_store: Dict[str, Tuple[int, float, float]],
    key_pairs: List[Tuple[str, str]],
    window_sec: float,
) -> Optional[int]:
    """Check whether any key is currently locked out in DB or memory cache."""
    now = time.time()
    db_keys = [db_key for _, db_key in key_pairs]
    mem_by_db = {db_key: mem_key for mem_key, db_key in key_pairs}

    res = await db.execute(select(AuthAttempt).where(AuthAttempt.attempt_key.in_(db_keys)))
    rows = res.scalars().all()

    max_remaining = 0
    stale_keys: List[str] = []

    for row in rows:
        mem_key = mem_by_db.get(row.attempt_key)
        if row.locked_until > now:
            rem = max(1, int(row.locked_until - now))
            if rem > max_remaining:
                max_remaining = rem
            if mem_key:
                mem_store[mem_key] = (row.failed_count, row.first_attempt_at, row.locked_until)
        elif row.expires_at <= now or (now - row.first_attempt_at > window_sec and row.locked_until <= now):
            stale_keys.append(row.attempt_key)
            if mem_key:
                mem_store.pop(mem_key, None)

    if stale_keys:
        await db.execute(delete(AuthAttempt).where(AuthAttempt.attempt_key.in_(stale_keys)))

    return max_remaining if max_remaining > 0 else None


async def _record_attempt_db(
    db: AsyncSession,
    mem_store: Dict[str, Tuple[int, float, float]],
    key_pairs: List[Tuple[str, str]],
    max_attempts: int,
    window_sec: float,
    lockout_sec: float,
) -> Optional[int]:
    """Increment brute-force counters atomically in DB via UPSERT (no lost updates under concurrency)."""
    now = time.time()
    bind = db.get_bind()
    dialect_name = bind.dialect.name if bind is not None else ""
    insert_fn = pg_insert if dialect_name == "postgresql" else sqlite_insert

    initial_locked = (now + lockout_sec) if max_attempts <= 1 else 0.0
    initial_expires = max(now + window_sec, initial_locked)
    new_lock_ts = now + lockout_sec
    tbl = AuthAttempt.__table__

    is_expired_expr = (
        ((tbl.c.locked_until <= now) & (now - tbl.c.first_attempt_at > window_sec))
        | ((tbl.c.locked_until > 0) & (tbl.c.locked_until <= now))
    )
    next_count_expr = case((is_expired_expr, 1), else_=tbl.c.failed_count + 1)
    next_first_expr = case((is_expired_expr, now), else_=tbl.c.first_attempt_at)
    next_locked_expr = case(
        (is_expired_expr, initial_locked),
        (
            tbl.c.failed_count + 1 >= max_attempts,
            case((tbl.c.locked_until > new_lock_ts, tbl.c.locked_until), else_=new_lock_ts),
        ),
        else_=tbl.c.locked_until,
    )
    next_expires_expr = case(
        (next_first_expr + window_sec > next_locked_expr, next_first_expr + window_sec),
        else_=next_locked_expr,
    )

    blocked_sec: Optional[int] = None
    for _, db_key in key_pairs:
        if dialect_name in ("postgresql", "sqlite"):
            stmt = (
                insert_fn(tbl)
                .values(
                    attempt_key=db_key,
                    failed_count=1,
                    first_attempt_at=now,
                    locked_until=initial_locked,
                    expires_at=initial_expires,
                )
                .on_conflict_do_update(
                    index_elements=[tbl.c.attempt_key],
                    set_={
                        "failed_count": next_count_expr,
                        "first_attempt_at": next_first_expr,
                        "locked_until": next_locked_expr,
                        "expires_at": next_expires_expr,
                    },
                )
            )
            await db.execute(stmt)
        else:
            # Generic dialect fallback with FOR UPDATE row lock
            row = (
                await db.execute(
                    select(AuthAttempt).where(AuthAttempt.attempt_key == db_key).with_for_update()
                )
            ).scalars().first()
            if row is None:
                db.add(AuthAttempt(
                    attempt_key=db_key,
                    failed_count=1,
                    first_attempt_at=now,
                    locked_until=initial_locked,
                    expires_at=initial_expires,
                ))
            else:
                expired = (
                    (now - float(row.first_attempt_at) > window_sec and float(row.locked_until) <= now)
                    or (float(row.locked_until) > 0 and float(row.locked_until) <= now)
                )
                if expired:
                    row.failed_count = 1
                    row.first_attempt_at = now
                    row.locked_until = initial_locked
                else:
                    row.failed_count = int(row.failed_count) + 1
                    if row.failed_count >= max_attempts:
                        row.locked_until = max(float(row.locked_until), new_lock_ts)
                row.expires_at = max(float(row.first_attempt_at) + window_sec, float(row.locked_until))

    await db.flush()
    db_keys = [db_key for _, db_key in key_pairs]
    rows_by_key = {
        r.attempt_key: r
        for r in (
            await db.execute(
                select(AuthAttempt).where(AuthAttempt.attempt_key.in_(db_keys)).execution_options(populate_existing=True)
            )
        ).scalars().all()
    }
    for mem_key, db_key in key_pairs:
        row = rows_by_key.get(db_key)
        if row is not None:
            locked = float(row.locked_until)
            mem_store[mem_key] = (int(row.failed_count), float(row.first_attempt_at), locked)
            if locked > now:
                rem = max(1, int(locked - now))
                blocked_sec = max(blocked_sec or 0, rem)

    return blocked_sec


async def check_login_rate_limit_db(db: AsyncSession, ip: Optional[str], login: str) -> Optional[int]:
    """Persistent login lockout check (survives worker/container restarts)."""
    from backend.app.core.security import _get_login_lockout_seconds
    return await _check_rate_limit_db(
        db=db,
        mem_store=_LOGIN_ATTEMPTS,
        key_pairs=_build_login_keys(ip, login),
        window_sec=float(_get_login_lockout_seconds()),
    )


async def record_failed_login_db(db: AsyncSession, ip: Optional[str], login: str) -> Optional[int]:
    """Record a failed login attempt in both DB and in-memory cache."""
    from backend.app.core.security import _get_login_lockout_seconds, _get_login_max_attempts
    lockout = float(_get_login_lockout_seconds())
    res = await _record_attempt_db(
        db=db,
        mem_store=_LOGIN_ATTEMPTS,
        key_pairs=_build_login_keys(ip, login),
        max_attempts=int(_get_login_max_attempts()),
        window_sec=lockout,
        lockout_sec=lockout,
    )
    return res


async def reset_login_attempts_db(db: AsyncSession, ip: Optional[str], login: str) -> None:
    """Clear login failure counters on successful login from DB and memory."""
    _reset_login_mem(ip, login)
    db_keys = [db_key for _, db_key in _build_login_keys(ip, login)]
    await db.execute(delete(AuthAttempt).where(AuthAttempt.attempt_key.in_(db_keys)))
    await db.flush()


async def check_password_reset_rate_limit_db(
    db: AsyncSession, ip: Optional[str], identifier: str
) -> Optional[int]:
    """Persistent password reset lockout check (max 3 requests per 15 min)."""
    return await _check_rate_limit_db(
        db=db,
        mem_store=_RESET_ATTEMPTS,
        key_pairs=_build_reset_keys(ip, identifier),
        window_sec=900.0,
    )


async def record_password_reset_attempt_db(
    db: AsyncSession,
    ip: Optional[str],
    identifier: str,
    max_attempts: int = 3,
    window_sec: float = 900.0,
) -> Optional[int]:
    """Record a password reset request attempt in both DB and in-memory cache."""
    return await _record_attempt_db(
        db=db,
        mem_store=_RESET_ATTEMPTS,
        key_pairs=_build_reset_keys(ip, identifier),
        max_attempts=max_attempts,
        window_sec=window_sec,
        lockout_sec=window_sec,
    )


async def revoke_access_token_db(db: AsyncSession, token: str) -> None:
    """Persist JWT token revocation to DB and memory cache."""
    info = extract_token_revocation_info(token)
    if not info:
        return
    token_hash, exp_ts = info
    _REVOKED_TOKENS[token_hash] = exp_ts

    existing = await db.get(RevokedToken, token_hash)
    if existing is None:
        try:
            async with db.begin_nested():
                db.add(RevokedToken(token_hash=token_hash, expires_at=exp_ts))
                await db.flush()
        except IntegrityError:
            raced = await db.get(RevokedToken, token_hash)
            if raced is not None:
                raced.expires_at = max(float(raced.expires_at), exp_ts)
    else:
        existing.expires_at = max(float(existing.expires_at), exp_ts)
    await db.flush()


async def is_token_revoked_db(db: AsyncSession, token: str) -> bool:
    """Check token revocation via in-memory fast path first, falling back to DB."""
    if not token:
        return False
    if _is_token_revoked_mem(token):
        return True

    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    row = await db.get(RevokedToken, token_hash)
    if row is None:
        return False

    now_ts = time.time()
    if float(row.expires_at) <= now_ts:
        await db.delete(row)
        await db.flush()
        return False

    _REVOKED_TOKENS[token_hash] = float(row.expires_at)
    return True


async def cleanup_expired_security_state_db(db: AsyncSession) -> None:
    """Prune expired revoked tokens / lockouts on startup and warm memory cache."""
    now_ts = time.time()
    await db.execute(delete(RevokedToken).where(RevokedToken.expires_at <= now_ts))
    await db.execute(delete(AuthAttempt).where(AuthAttempt.expires_at <= now_ts))

    active_tokens = (
        await db.execute(select(RevokedToken).where(RevokedToken.expires_at > now_ts))
    ).scalars().all()
    for tok in active_tokens:
        _REVOKED_TOKENS[tok.token_hash] = float(tok.expires_at)

    await db.commit()

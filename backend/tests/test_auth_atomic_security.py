# -*- coding: utf-8 -*-
"""Regression tests for atomic brute-force UPSERT counters and single-use token/session claims."""

import datetime
import hashlib
import secrets
import pytest

from backend.app.core.security import get_password_hash
from backend.app.core.timezone import now_utc
from backend.app.models.user import (
    EmailVerificationToken,
    PasswordResetToken,
    TelegramAuthSession,
    User,
)
from backend.app.services.auth_security_service import (
    check_login_rate_limit_db,
    check_password_reset_rate_limit_db,
    record_failed_login_db,
    record_password_reset_attempt_db,
    reset_login_attempts_db,
)
from backend.app.services.telegram_service import hash_auth_token


@pytest.mark.asyncio
async def test_atomic_login_and_reset_rate_limit_upsert(db_session):
    ip = "198.51.100.42"
    login = "atomic_bf_user"

    await reset_login_attempts_db(db_session, ip, login)
    await db_session.commit()

    # 4 attempts below default max (5) -> not locked yet
    for _ in range(4):
        await record_failed_login_db(db_session, ip, login)
        await db_session.commit()
    assert await check_login_rate_limit_db(db_session, ip, login) is None

    # 5th attempt triggers lockout
    rem = await record_failed_login_db(db_session, ip, login)
    await db_session.commit()
    assert rem is not None and rem > 0
    assert (await check_login_rate_limit_db(db_session, ip, login)) is not None

    # Reset clears lockout cleanly
    await reset_login_attempts_db(db_session, ip, login)
    await db_session.commit()
    assert await check_login_rate_limit_db(db_session, ip, login) is None

    # Password reset rate limit (max 3 per 15 min)
    reset_ip = "198.51.100.99"
    ident = "atomic_reset_user@example.com"
    for i in range(3):
        res_rem = await record_password_reset_attempt_db(db_session, reset_ip, ident, max_attempts=3, window_sec=900.0)
        await db_session.commit()
        if i < 2:
            assert res_rem is None
        else:
            assert res_rem is not None and res_rem > 0
    assert (await check_password_reset_rate_limit_db(db_session, reset_ip, ident)) is not None


@pytest.mark.asyncio
async def test_single_use_reset_and_verify_email_tokens(client, db_session):
    user = User(
        login="atomic_tok_user",
        full_name="Atomic Token User",
        email="atomic_old@example.com",
        password_hash=get_password_hash("OldPass123!"),
        facility_id=1,
        is_active=True,
        is_superadmin=False,
    )
    db_session.add(user)
    await db_session.flush()

    raw_reset = secrets.token_urlsafe(32)
    db_session.add(PasswordResetToken(
        user_id=user.id,
        token_hash=hashlib.sha256(raw_reset.encode("utf-8")).hexdigest(),
        expires_at=now_utc() + datetime.timedelta(minutes=20),
        used=False,
    ))
    raw_verify = secrets.token_urlsafe(32)
    db_session.add(EmailVerificationToken(
        user_id=user.id,
        email="atomic_new@example.com",
        token_hash=hashlib.sha256(raw_verify.encode("utf-8")).hexdigest(),
        expires_at=now_utc() + datetime.timedelta(hours=24),
        used=False,
    ))
    await db_session.commit()

    # Password reset works once, replay rejected
    r1 = await client.post("/api/v1/auth/reset-password", json={"token": raw_reset, "new_password": "NewStrongPass123!"})
    assert r1.status_code == 200
    r2 = await client.post("/api/v1/auth/reset-password", json={"token": raw_reset, "new_password": "AnotherPass123!"})
    assert r2.status_code == 400

    # Email verification works once, replay rejected
    v1 = await client.post("/api/v1/auth/verify-email", json={"token": raw_verify})
    assert v1.status_code == 200
    v2 = await client.post("/api/v1/auth/verify-email", json={"token": raw_verify})
    assert v2.status_code == 400


@pytest.mark.asyncio
async def test_single_use_telegram_and_google_poll_sessions(client, db_session):
    user = User(
        login="atomic_oauth_user",
        full_name="Atomic OAuth User",
        password_hash=get_password_hash("OAuthPass123!"),
        facility_id=1,
        is_active=True,
        is_superadmin=False,
    )
    db_session.add(user)
    await db_session.flush()

    now = now_utc(naive=True)
    for purpose, url in (
        ("login", "/api/v1/auth/telegram/poll"),
        ("google_login", "/api/v1/auth/google/poll"),
    ):
        raw_tok = secrets.token_urlsafe(24)
        db_session.add(TelegramAuthSession(
            token_hash=hash_auth_token(raw_tok),
            purpose=purpose,
            status="confirmed",
            resolved_user_id=user.id,
            expires_at=now + datetime.timedelta(minutes=5),
        ))
        await db_session.commit()

        first = await client.get(url, params={"token": raw_tok, "remember_me": "false"})
        assert first.status_code == 200
        assert first.json()["status"] == "confirmed"
        assert first.json().get("access_token")

        replay = await client.get(url, params={"token": raw_tok, "remember_me": "false"})
        assert replay.status_code == 200
        assert replay.json()["status"] == "consumed"
        assert "access_token" not in replay.json()

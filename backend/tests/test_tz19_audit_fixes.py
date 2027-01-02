"""Regression tests for TZ #19 fixes: Telegram, Email & Setup Wizard."""

from __future__ import annotations

import asyncio
import datetime
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from backend.app.api.v1 import setup as setup_api
from backend.app.core import bootstrap
from backend.app.core.security import get_password_hash
from backend.app.core.timezone import now_utc
from backend.app.database import Base
from backend.app.main import app
from backend.app.models.facility import Facility
from backend.app.models.generator import Generator
from backend.app.models.user import Permission, Role, TelegramAuthSession, User
from backend.app.services import email_service
from backend.app.services.telegram import auth as tg_auth
from backend.app.services.telegram import client as tg_client
from backend.app.services.telegram import handlers as tg_handlers


@pytest.fixture
def isolated_db():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SessionLocal = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    async def _seed():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with SessionLocal() as db:
            db.add_all([Facility(id=1, name="F1"), Facility(id=2, name="F2")])
            p_op = Permission(id=1, code="generator:operate", description="op")
            r_admin = Role(id=1, name="admin")
            r_admin.permissions = [p_op]
            db.add_all([p_op, r_admin])
            await db.flush()

            pw = get_password_hash("Pass12345!")
            u_inactive = User(
                id=10, login="fired_admin", email="fired@t.local", password_hash=pw,
                full_name="Fired Admin", is_active=False, is_superadmin=False,
                facility_id=1, telegram_id=10010,
            )
            u_inactive.roles.append(r_admin)
            u_active = User(
                id=11, login="active_u", email="act@t.local", password_hash=pw,
                full_name="Active User", is_active=True, is_superadmin=False,
                facility_id=1,
            )
            db.add_all([u_inactive, u_active])
            db.add_all([
                Generator(id=1, name="Gen 1", model="M1", manufacturer="Test", serial_number="SN-1", facility_id=1, tank_capacity_l=100.0, fuel_tank_level_l=50.0),
                Generator(id=2, name="Gen 2", model="M2", manufacturer="Test", serial_number="SN-2", facility_id=2, tank_capacity_l=100.0, fuel_tank_level_l=50.0),
            ])
            await db.commit()

    asyncio.run(_seed())
    try:
        yield SessionLocal
    finally:
        asyncio.run(engine.dispose())


def test_k1_deactivated_admin_blocked_in_telegram(isolated_db):
    async def _run():
        async with isolated_db() as db:
            user = await tg_client._find_user_by_telegram_id(db, 10010)
            assert user is None
            user_raw = await tg_client._find_user_by_telegram_id(db, 10010, include_inactive=True)
            assert user_raw is not None and tg_client._is_admin_or_super(user_raw) is False

            sent = []
            async def _fake(method, payload=None, **kw):
                if payload and "text" in payload:
                    sent.append(payload["text"])
                return {"ok": True}

            with patch.object(tg_handlers, "call_telegram_api", side_effect=_fake):
                await tg_handlers.handle_telegram_update(db, {
                    "callback_query": {
                        "id": "cb1",
                        "data": "gen_status",
                        "from": {"id": 10010, "first_name": "Fired"},
                        "message": {"chat": {"id": 10010}, "message_id": 1},
                    }
                })
            assert not any("Gen 1" in t or "Gen 2" in t for t in sent)

    asyncio.run(_run())


def test_k2_link_callback_rejects_deactivated_user(isolated_db):
    async def _run():
        async with isolated_db() as db:
            sess = TelegramAuthSession(
                token_hash="h_k2",
                purpose="link",
                initiator_user_id=10,
                status="pending",
                expires_at=now_utc(naive=True) + datetime.timedelta(minutes=5),
                created_at=now_utc(naive=True),
            )
            db.add(sess)
            await db.commit()
            await db.refresh(sess)

            with patch.object(tg_auth, "call_telegram_api", new=AsyncMock(return_value={"ok": True})):
                await tg_auth.handle_auth_callback(db, f"auth_ok:{sess.id}", 99910, "tg", "TG", 99910, 1)

            s_after = await db.get(TelegramAuthSession, sess.id)
            u_after = await db.get(User, 10)
            assert s_after.status == "cancelled"
            assert u_after.telegram_id == 10010  # Unchanged!

    asyncio.run(_run())


def test_k3_concurrent_link_callbacks_only_first_wins(tmp_path):
    async def _run():
        db_file = tmp_path / "k3_race.db"
        eng = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", connect_args={"timeout": 10})
        SL = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False)
        async with eng.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with SL() as db:
            db.add(Facility(id=1, name="F1"))
            await db.flush()
            db.add(User(
                id=11, login="active_u", email="act@t.local",
                password_hash=get_password_hash("Pass12345!"),
                full_name="Active User", is_active=True, is_superadmin=False, facility_id=1,
            ))
            sess = TelegramAuthSession(
                token_hash="h_k3",
                purpose="link",
                initiator_user_id=11,
                status="pending",
                expires_at=now_utc(naive=True) + datetime.timedelta(minutes=5),
                created_at=now_utc(naive=True),
            )
            db.add(sess)
            await db.commit()
            await db.refresh(sess)
            sid = sess.id

        async def _confirm(tg_id: int):
            async with SL() as s:
                with patch.object(tg_auth, "call_telegram_api", new=AsyncMock(return_value={"ok": True})):
                    return await tg_auth.handle_auth_callback(s, f"auth_ok:{sid}", tg_id, f"u{tg_id}", f"U{tg_id}", tg_id, 1)

        await asyncio.gather(_confirm(77701), _confirm(77702))

        async with SL() as db:
            s_final = await db.get(TelegramAuthSession, sid)
            u_final = await db.get(User, 11)
            assert s_final.status == "confirmed"
            assert u_final.telegram_id == s_final.telegram_id
            assert u_final.telegram_id in (77701, 77702)
        await eng.dispose()

    asyncio.run(_run())


def test_k4_setup_pg_host_and_db_reject_uri_injection():
    with pytest.raises(HTTPException) as ei1:
        setup_api.SetupDatabaseConfig(
            db_type="postgresql",
            pg_host="evil.example.com:5432/otherdb?sslmode=disable#",
            pg_user="admin",
            pg_password="secret",
            pg_db="sd_gen016",
        ).build_database_url()
    assert ei1.value.status_code == 400

    with pytest.raises(HTTPException) as ei2:
        setup_api.SetupDatabaseConfig(
            db_type="postgresql",
            pg_host="db.internal",
            pg_user="admin",
            pg_password="secret",
            pg_db="sd_gen016?sslmode=disable",
        ).build_database_url()
    assert ei2.value.status_code == 400

    dsn = setup_api.SetupDatabaseConfig(
        db_type="postgresql",
        pg_host="db.internal",
        pg_user="admin",
        pg_password="p@ssword",
        pg_db="sd_gen016",
    ).build_database_url()
    assert dsn == "postgresql+asyncpg://admin:p%40ssword@db.internal:5432/sd_gen016"


def test_setup_token_rejected_in_query_param_accepted_in_header(monkeypatch):
    monkeypatch.setenv("SDGEN_SETUP_TOKEN", "tz19-setup-secret-123456")
    bootstrap.set_setup_required(True)
    try:
        client = TestClient(app)
        with patch.object(setup_api, "probe_database_connection", new=AsyncMock(return_value=(True, "ok"))):
            r_query = client.post(
                "/api/v1/setup/test-db?setup_token=tz19-setup-secret-123456",
                json={"db_type": "sqlite", "sqlite_filename": "test.db"},
            )
            assert r_query.status_code == 403

            r_hdr = client.post(
                "/api/v1/setup/test-db",
                headers={"X-Setup-Token": "tz19-setup-secret-123456"},
                json={"db_type": "sqlite", "sqlite_filename": "test.db"},
            )
            assert r_hdr.status_code == 200
    finally:
        bootstrap.set_setup_required(False)


def test_email_unsubscribe_token_enforces_ttl():
    tok = email_service.generate_unsubscribe_token("u@example.com", user_id=5, action="unsub")
    assert email_service.verify_unsubscribe_token(tok, expected_action="unsub") is not None
    assert email_service.verify_unsubscribe_token(tok, expected_action="resub") is None
    # Simulated expiry when max_age_seconds exceeded
    future_ts = int(datetime.datetime.now(datetime.timezone.utc).timestamp()) + 10
    with patch.object(email_service, "datetime") as mock_dt:
        mock_dt.datetime.now.return_value = datetime.datetime.fromtimestamp(future_ts, tz=datetime.timezone.utc)
        mock_dt.timezone = datetime.timezone
        assert email_service.verify_unsubscribe_token(tok, expected_action="unsub", max_age_seconds=5) is None

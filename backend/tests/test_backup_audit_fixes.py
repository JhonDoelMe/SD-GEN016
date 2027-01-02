import asyncio
import datetime
import io
import json
import shutil
import zipfile
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import select, func, text, event
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession

import backend.app.models  # noqa: F401
from backend.app.config import settings
from backend.app.database import Base
from backend.app.models.facility import Facility
from backend.app.models.user import (
    User,
    Role,
    Permission,
    PasswordResetToken,
    EmailVerificationToken,
    TelegramAuthSession,
)
from backend.app.models.generator import Generator
from backend.app.models.fuel import FuelStock
from backend.app.models.settings import SystemSetting
from backend.app.models.issued_report import IssuedReport
from backend.app.models.security import RevokedToken, AuthAttempt
from backend.app.core.secrets import is_encrypted_secret, decrypt_secret
from backend.app.services import backup_service
from backend.app.services.backup_service import (
    TABLE_ORDER,
    M2M_TABLES,
    _safe_extract_zip,
    _is_env_secret_filename,
    create_backup,
    dump_all_tables_to_dict,
    list_backups,
    model_row_to_dict,
    restore_backup,
    rotate_backups,
    run_backup_scheduler,
)
from backend.app.services.notification_service import get_or_create_vapid_keys
from backend.app.services.settings_service import SECRET_SETTING_KEYS, set_runtime_setting


async def _make_isolated_db(tmp_path: Path):
    db_file = tmp_path / "tz10_test.db"
    eng = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", future=True)

    @event.listens_for(eng.sync_engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False, autoflush=False)
    return eng, sm


async def _seed_basic(session: AsyncSession):
    perm = Permission(id=1, code="users:manage", description="Manage")
    role = Role(id=1, name="SuperAdmin", description="Super")
    role.permissions.append(perm)
    fac = Facility(id=1, name="Об'єкт 1", city="Київ", timezone="Europe/Kyiv")
    user = User(
        id=1,
        login="superadmin",
        password_hash="hash_test",
        full_name="Admin",
        is_active=True,
        is_superadmin=True,
        facility_id=1,
    )
    user.roles.append(role)
    gen = Generator(
        id=1,
        facility_id=1,
        name="GEN-1",
        model="EU22i",
        manufacturer="Honda",
        serial_number="SN-1",
        fuel_type="А-95",
        tank_capacity_l=25.0,
        fuel_tank_level_l=10.0,
        nominal_consumption_l_per_h=2.0,
        current_operating_hours=10.0,
    )
    stock = FuelStock(id=1, facility_id=1, name="Склад 1", fuel_type="А-95", current_balance_l=50.0)
    session.add_all([perm, role, fac, user, gen, stock])
    await session.commit()


def test_k1_table_order_matches_all_metadata_tables():
    order_names = {n for n, _ in TABLE_ORDER} | {n for n, _ in M2M_TABLES}
    meta_names = set(Base.metadata.tables.keys())
    assert meta_names == order_names


@pytest.mark.asyncio
async def test_k1_dump_and_restore_new_tables_and_legacy_password_reset_key(tmp_path):
    eng, sm = await _make_isolated_db(tmp_path)
    bdir, udir = tmp_path / "b", tmp_path / "u"
    bdir.mkdir(); udir.mkdir()
    orig_b, orig_u = settings.BACKUP_DIR, settings.UPLOAD_DIR
    settings.BACKUP_DIR, settings.UPLOAD_DIR = str(bdir), str(udir)
    try:
        async with sm() as s:
            await _seed_basic(s)
            s.add_all([
                PasswordResetToken(id=1, user_id=1, token_hash="a" * 64, expires_at=datetime.datetime(2030, 1, 1)),
                EmailVerificationToken(id=1, user_id=1, email="a@b.c", token_hash="b" * 64, expires_at=datetime.datetime(2030, 1, 1)),
                TelegramAuthSession(id=1, token_hash="c" * 64, purpose="login", status="pending", expires_at=datetime.datetime(2030, 1, 1)),
                RevokedToken(token_hash="d" * 64, expires_at=9999999999.0),
                AuthAttempt(attempt_key="ip:1.2.3.4", failed_count=2, first_attempt_at=100.0, locked_until=200.0, expires_at=300.0),
                IssuedReport(id=1, report_uid="RPT-1", title="T", sha256_hash="e" * 64, file_size_bytes=100),
            ])
            await s.commit()
            dump = await dump_all_tables_to_dict(s)
            for tbl in (
                "password_resets",
                "email_verification_tokens",
                "telegram_auth_sessions",
                "revoked_tokens",
                "auth_attempts",
                "issued_reports",
            ):
                assert dump["counts"][tbl] == 1

            m = await create_backup(s, backup_type="partial", creator="test")
            assert f"дамп {len(dump['counts'])} таблиць БД" in m["included_components"][0]

        z_path = bdir / m["filename"]
        # Clear new tables and restore to verify they come back
        async with sm() as s:
            await s.execute(IssuedReport.__table__.delete())
            await s.execute(RevokedToken.__table__.delete())
            await s.commit()
            await restore_backup(s, z_path, restore_files=False, creator="test")
            assert (await s.execute(select(func.count(IssuedReport.id)))).scalar() == 1
            assert (await s.execute(select(func.count(RevokedToken.token_hash)))).scalar() == 1
    finally:
        settings.BACKUP_DIR, settings.UPLOAD_DIR = orig_b, orig_u
        await eng.dispose()


@pytest.mark.asyncio
async def test_k2_restore_rejects_tampered_sha256(tmp_path):
    eng, sm = await _make_isolated_db(tmp_path)
    bdir, udir = tmp_path / "b", tmp_path / "u"
    bdir.mkdir(); udir.mkdir()
    orig_b, orig_u = settings.BACKUP_DIR, settings.UPLOAD_DIR
    settings.BACKUP_DIR, settings.UPLOAD_DIR = str(bdir), str(udir)
    try:
        async with sm() as s:
            await _seed_basic(s)
            m = await create_backup(s, backup_type="partial", creator="test")
        z_orig = bdir / m["filename"]
        sha_orig = z_orig.with_suffix(".sha256")
        tampered = bdir / "backup_partial_tampered.zip"
        tampered.with_suffix(".sha256").write_text(sha_orig.read_text(encoding="utf-8"), encoding="utf-8")
        with zipfile.ZipFile(z_orig, "r") as zin, zipfile.ZipFile(tampered, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "database_export.json":
                    obj = json.loads(data.decode("utf-8"))
                    obj["facilities"][0]["name"] = "TAMPERED"
                    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                zout.writestr(item, data)

        # list_backups reads companion .sha256
        listed = [b for b in list_backups() if b["filename"] == m["filename"]]
        assert listed and listed[0]["sha256"] == m["sha256"]

        async with sm() as s:
            with pytest.raises(ValueError, match="SHA-256"):
                await restore_backup(s, tampered, restore_files=False, creator="test")
            fac = (await s.execute(select(Facility).where(Facility.id == 1))).scalar_one()
            assert fac.name == "Об'єкт 1"
    finally:
        settings.BACKUP_DIR, settings.UPLOAD_DIR = orig_b, orig_u
        await eng.dispose()


@pytest.mark.asyncio
async def test_k3_uploads_failure_rolls_back_db_atomically(tmp_path):
    eng, sm = await _make_isolated_db(tmp_path)
    bdir, udir = tmp_path / "b", tmp_path / "u"
    bdir.mkdir(); udir.mkdir()
    orig_b, orig_u = settings.BACKUP_DIR, settings.UPLOAD_DIR
    settings.BACKUP_DIR, settings.UPLOAD_DIR = str(bdir), str(udir)
    try:
        async with sm() as s:
            await _seed_basic(s)
            m = await create_backup(s, backup_type="partial", creator="test")
        z_orig = bdir / m["filename"]
        z_full = bdir / "backup_full_uf.zip"
        with zipfile.ZipFile(z_orig, "r") as zin, zipfile.ZipFile(z_full, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                d = zin.read(item.filename)
                if item.filename == "database_export.json":
                    o = json.loads(d.decode("utf-8"))
                    o["facilities"][0]["name"] = "SHOULD_ROLLBACK"
                    d = json.dumps(o, ensure_ascii=False).encode("utf-8")
                zout.writestr(item, d)
            zout.writestr("server_files/uploads/new.jpg", b"IMGDATA")

        real_copy2 = shutil.copy2

        def fail_on_final_upload(src, dst, *a, **kw):
            if str(udir.resolve()) in str(Path(dst).resolve()):
                raise OSError("Simulated ENOSPC")
            return real_copy2(src, dst, *a, **kw)

        with patch("backend.app.services.backup_service.shutil.copy2", side_effect=fail_on_final_upload):
            async with sm() as s:
                with pytest.raises(OSError, match="Simulated ENOSPC"):
                    await restore_backup(s, z_full, restore_files=True, creator="test")

        async with sm() as s:
            fac = (await s.execute(select(Facility).where(Facility.id == 1))).scalar_one()
            assert fac.name == "Об'єкт 1"
            assert not (udir / "new.jpg").exists()
    finally:
        settings.BACKUP_DIR, settings.UPLOAD_DIR = orig_b, orig_u
        await eng.dispose()


@pytest.mark.asyncio
async def test_k4_concurrent_create_backup_unique_filenames(tmp_path):
    eng, sm = await _make_isolated_db(tmp_path)
    bdir, udir = tmp_path / "b", tmp_path / "u"
    bdir.mkdir(); udir.mkdir()
    orig_b, orig_u = settings.BACKUP_DIR, settings.UPLOAD_DIR
    settings.BACKUP_DIR, settings.UPLOAD_DIR = str(bdir), str(udir)
    try:
        async with sm() as s:
            await _seed_basic(s)
        fixed_now = datetime.datetime(2027, 1, 2, 10, 0, 0)
        with patch("backend.app.services.backup_service.now_facility", return_value=fixed_now):
            async def _one(i):
                async with sm() as s:
                    return await create_backup(s, backup_type="partial", creator=f"a{i}")
            r1, r2 = await asyncio.gather(_one(1), _one(2))
        assert r1["filename"] != r2["filename"]
        assert (bdir / r1["filename"]).exists()
        assert (bdir / r2["filename"]).exists()
    finally:
        settings.BACKUP_DIR, settings.UPLOAD_DIR = orig_b, orig_u
        await eng.dispose()


@pytest.mark.asyncio
async def test_k5_sqlite_foreign_keys_reenabled_after_insert_error(tmp_path):
    eng, sm = await _make_isolated_db(tmp_path)
    bdir, udir = tmp_path / "b", tmp_path / "u"
    bdir.mkdir(); udir.mkdir()
    orig_b, orig_u = settings.BACKUP_DIR, settings.UPLOAD_DIR
    settings.BACKUP_DIR, settings.UPLOAD_DIR = str(bdir), str(udir)
    try:
        async with sm() as s:
            await _seed_basic(s)
            m = await create_backup(s, backup_type="partial", creator="test")
        z_orig = bdir / m["filename"]
        bad = bdir / "backup_partial_dup.zip"
        with zipfile.ZipFile(z_orig, "r") as zin, zipfile.ZipFile(bad, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                d = zin.read(item.filename)
                if item.filename == "database_export.json":
                    o = json.loads(d.decode("utf-8"))
                    o["facilities"].append({"id": 1, "name": "DUP", "city": "Київ", "timezone": "Europe/Kyiv"})
                    d = json.dumps(o, ensure_ascii=False).encode("utf-8")
                zout.writestr(item, d)

        async with sm() as s:
            with pytest.raises(Exception):
                await restore_backup(s, bad, restore_files=False, creator="test")
            await s.rollback()
            assert (await s.execute(text("PRAGMA foreign_keys;"))).scalar() == 1
            assert (await s.execute(select(func.count(Facility.id)))).scalar() == 1
    finally:
        settings.BACKUP_DIR, settings.UPLOAD_DIR = orig_b, orig_u
        await eng.dispose()


@pytest.mark.asyncio
async def test_k6_vapid_encrypted_and_ota_env_redacted(tmp_path):
    assert "vapid_private_key_pem" in SECRET_SETTING_KEYS
    assert _is_env_secret_filename(".env") is True
    assert _is_env_secret_filename(".ota.env") is True
    assert _is_env_secret_filename(".env.production") is True
    assert _is_env_secret_filename(".env.example") is False

    eng, sm = await _make_isolated_db(tmp_path)
    try:
        async with sm() as s:
            pub, priv, _ = await get_or_create_vapid_keys(s)
            assert pub and "BEGIN PRIVATE KEY" in priv
            row = (await s.execute(select(SystemSetting).where(SystemSetting.key == "vapid_private_key_pem"))).scalar_one()
            raw_val = json.loads(row.value_json)
            assert is_encrypted_secret(raw_val)
            assert decrypt_secret(raw_val) == priv
    finally:
        await eng.dispose()


@pytest.mark.asyncio
async def test_k7_scheduler_retries_after_failure():
    set_runtime_setting("backup_auto_enabled", True)
    set_runtime_setting("backup_schedule_time", "03:00")
    set_runtime_setting("backup_frequency", "daily")
    set_runtime_setting("backup_last_auto_run_date", "")

    calls = 0

    async def _fail_first_then_ok(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("Transient disk error")
        return {"filename": "ok.zip"}

    t1 = datetime.datetime(2027, 1, 2, 3, 1, 0)
    t2 = datetime.datetime(2027, 1, 2, 3, 5, 0)
    t3 = datetime.datetime(2027, 1, 2, 3, 8, 0)
    with patch("backend.app.services.backup_service.now_facility", side_effect=[t1, t1, t2, t3]), \
         patch("backend.app.services.backup_service.create_backup", side_effect=_fail_first_then_ok), \
         patch("backend.app.services.backup_service.rotate_backups"), \
         patch("asyncio.sleep", side_effect=[None, None, None, None, asyncio.CancelledError()]):
        try:
            await run_backup_scheduler()
        except asyncio.CancelledError:
            pass
    assert calls == 2


def test_mp1_duplicate_zip_entries_rejected_and_mp2_decimal_preserved(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("database_export.json", '{"a": 1}')
        zf.writestr("database_export.json", '{"a": 2}')
    buf.seek(0)
    with zipfile.ZipFile(buf, "r") as zf:
        with pytest.raises(ValueError, match="дублікат"):
            _safe_extract_zip(zf, tmp_path / "ex")

    class _Col:
        def __init__(self, n): self.name = n
    class _Tbl:
        columns = [_Col("amt")]
    class _Row:
        __table__ = _Tbl()
        amt = Decimal("12345678901234567890.12345")
    assert model_row_to_dict(_Row())["amt"] == "12345678901234567890.12345"


def test_mp10_rotate_backups_skips_active_file(tmp_path):
    orig_b = settings.BACKUP_DIR
    settings.BACKUP_DIR = str(tmp_path)
    try:
        for fname, btype, ts in [
            ("backup_full_20270101_000001.zip", "full", "2027-01-01T00:00:01"),
            ("backup_partial_20270102_000001.zip", "partial", "2027-01-02T00:00:01"),
            ("backup_partial_20270102_000002.zip", "partial", "2027-01-02T00:00:02"),
        ]:
            with zipfile.ZipFile(tmp_path / fname, "w") as zf:
                zf.writestr("manifest.json", json.dumps({"backup_type": btype, "created_at": ts}))
        backup_service._active_backup_files.add("backup_partial_20270102_000001.zip")
        try:
            deleted = rotate_backups(keep_count=1)
        finally:
            backup_service._active_backup_files.discard("backup_partial_20270102_000001.zip")
        assert "backup_partial_20270102_000001.zip" not in deleted
        assert (tmp_path / "backup_partial_20270102_000001.zip").exists()
        assert (tmp_path / "backup_full_20270101_000001.zip").exists()
    finally:
        settings.BACKUP_DIR = orig_b

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession

import backend.app.models  # noqa: F401
from backend.app.database import Base
from backend.app.models.user import User
from backend.app.services.idempotency_service import run_idempotent_endpoint

REPO_ROOT = Path(__file__).resolve().parents[2]


async def _make_db(tmp_path: Path):
    db_file = tmp_path / "tz11_test.db"
    eng = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", future=True)
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False)
    async with sm() as s:
        s.add(User(id=1, login="u1", password_hash="h", full_name="U1", is_active=True, is_superadmin=False))
        await s.commit()
    return eng, sm


@pytest.mark.asyncio
async def test_k1_concurrent_identical_idempotency_executes_once(tmp_path):
    eng, sm = await _make_db(tmp_path)
    try:
        executions = []
        user_stub = SimpleNamespace(id=1)
        body = SimpleNamespace(
            idempotency_key="TZ11-CONC-1",
            model_dump=lambda mode="json": {"amount": 42, "idempotency_key": "TZ11-CONC-1"},
        )

        async def worker(idx: int):
            async with sm() as s:
                async def action():
                    executions.append(idx)
                    await asyncio.sleep(0.05)
                    await s.commit()
                    return {"worker": idx, "amount": 42}

                return await run_idempotent_endpoint(
                    db=s,
                    request=None,
                    current_user=user_stub,
                    endpoint="POST /test/tz11",
                    body_data=body,
                    success_status=200,
                    action_fn=action,
                )

        r1, r2 = await asyncio.gather(worker(1), worker(2))
        assert len(executions) == 1
        replayed = [r for r in (r1, r2) if isinstance(r, JSONResponse)]
        assert len(replayed) == 1
        assert replayed[0].headers.get("X-Idempotency-Replayed") == "true"
    finally:
        await eng.dispose()


@pytest.mark.asyncio
async def test_k1_concurrent_same_key_different_payload_returns_409(tmp_path):
    eng, sm = await _make_db(tmp_path)
    try:
        executions = []
        user_stub = SimpleNamespace(id=1)

        async def worker(amount: int):
            body = SimpleNamespace(
                idempotency_key="TZ11-CONFLICT-1",
                model_dump=lambda mode="json": {"amount": amount, "idempotency_key": "TZ11-CONFLICT-1"},
            )
            async with sm() as s:
                async def action():
                    executions.append(amount)
                    await asyncio.sleep(0.05)
                    await s.commit()
                    return {"amount": amount}

                return await run_idempotent_endpoint(
                    db=s,
                    request=None,
                    current_user=user_stub,
                    endpoint="POST /test/tz11",
                    body_data=body,
                    success_status=200,
                    action_fn=action,
                )

        results = await asyncio.gather(worker(10), worker(99), return_exceptions=True)
        assert len(executions) == 1
        conflicts = [r for r in results if isinstance(r, HTTPException) and r.status_code == 409]
        assert len(conflicts) == 1
    finally:
        await eng.dispose()


def test_k2_to_k6_android_and_pwa_guards_present():
    java_dir = REPO_ROOT / "android/app/src/main/java/ua/pp/sdgen/app"
    engine_src = (java_dir / "OfflineSyncEngine.java").read_text(encoding="utf-8")
    store_src = (java_dir / "OfflineQueueStore.java").read_text(encoding="utf-8")
    plugin_src = (java_dir / "OfflineSyncPlugin.java").read_text(encoding="utf-8")
    worker_src = (java_dir / "OfflineSyncWorker.java").read_text(encoding="utf-8")
    vault_src = (java_dir / "OfflineAuthVault.java").read_text(encoding="utf-8")
    js_src = (REPO_ROOT / "frontend/js/offline-queue.js").read_text(encoding="utf-8")

    # K-2: 429 and 500 treated as transient NETWORK_ERROR / network_error
    assert "status == 429 || status == 500" in engine_src
    assert "res.status === 429 || res.status === 500" in js_src

    # K-3: user_scope column, migration, filtering, and clear on scope switch
    assert "DB_VERSION = 2" in store_src
    assert "user_scope TEXT" in store_src
    assert "getPendingForScope" in store_src
    assert "clearForOtherScopes" in store_src
    assert "getPendingForScope(currentScope)" in engine_src
    assert "clearForOtherScopes(nextScope)" in plugin_src
    assert "editor.remove(PREF_TOKEN_ENC)" in vault_src

    # K-4: recoverStuckSyncing executes under SYNC_LOCK
    assert "recoverStuckSyncingLocked" in engine_src
    assert "OfflineSyncEngine.recoverStuckSyncingLocked" in plugin_src

    # K-5: corrupted payload flagged instead of silent empty object
    assert "payload_corrupted" in store_src
    assert "payload_corrupted" in engine_src

    # K-6: PWA retryItem lock + Web Locks API + canonical JSON compare
    assert "_inFlightItemIds" in js_src
    assert "navigator.locks.request" in js_src
    assert "_canonicalJson" in js_src

    # MP-4: WorkManager retry ceiling
    assert "getRunAttemptCount() >= 8" in worker_src

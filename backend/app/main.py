import os
import sys
import html
import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.config import settings
from backend.app.database import engine, Base, AsyncSessionLocal, get_db
from backend.app.models import *  # noqa: F401, F403 Ensure all models loaded
from backend.app.services.init_service import seed_initial_data, ensure_permissions_and_roles
from backend.app.services.audit_service import sanitize_historical_audit_logs
from backend.app.services.auth_security_service import (
    cleanup_expired_security_state_db,
    is_token_revoked_db,
)
from backend.app.services.backup_service import run_backup_scheduler
from backend.app.services.operational_guard_service import run_operational_guard_loop
from backend.app.services.yasno_service import run_yasno_checker_loop
from backend.app.services.settings_service import (
    get_effective_allowed_hosts,
    get_effective_cors_origins,
    get_effective_primary_domain,
    get_effective_str_setting,
    get_runtime_timezone,
)
from backend.app.api.v1 import api_v1_router
from backend.app.core import tracebox as tracebox_sdk

logger = logging.getLogger("sd_gen016.main")


from sqlalchemy import func, inspect, select, text


def ensure_schema_updates(sync_conn):
    """
    MAIN-01, MAIN-02: Controlled schema updates are handled via Alembic migrations.
    This startup check only guarantees default facility record and PostgreSQL sequence synchronization.
    """
    inspector = inspect(sync_conn)
    tables = inspector.get_table_names()

    # 1. Facilities default record
    default_facility_id = None
    if "facilities" in tables:
        fac_cols = [c["name"] for c in inspector.get_columns("facilities")]
        bool_def = "FALSE" if sync_conn.dialect.name == "postgresql" else "0"
        if "yasno_enabled" not in fac_cols:
            sync_conn.execute(text(f"ALTER TABLE facilities ADD COLUMN yasno_enabled BOOLEAN DEFAULT {bool_def}"))
        if "yasno_region_id" not in fac_cols:
            sync_conn.execute(text("ALTER TABLE facilities ADD COLUMN yasno_region_id INTEGER DEFAULT 3"))
        if "yasno_dso_id" not in fac_cols:
            sync_conn.execute(text("ALTER TABLE facilities ADD COLUMN yasno_dso_id INTEGER DEFAULT 301"))
        if "yasno_group" not in fac_cols:
            sync_conn.execute(text("ALTER TABLE facilities ADD COLUMN yasno_group VARCHAR(10)"))
        if "default_fuel_provider" not in fac_cols:
            sync_conn.execute(text("ALTER TABLE facilities ADD COLUMN default_fuel_provider VARCHAR(30) DEFAULT 'wog'"))
        if "city" not in fac_cols:
            sync_conn.execute(text("ALTER TABLE facilities ADD COLUMN city VARCHAR(100)"))

        res = sync_conn.execute(text("SELECT COUNT(*) FROM facilities")).scalar()
        if res == 0:
            sync_conn.execute(
                text(
                    "INSERT INTO facilities (name, address, description, timezone, yasno_enabled, yasno_region_id, yasno_dso_id, yasno_group, created_at, updated_at) "
                    "VALUES (:name, :address, :desc, :tz, :yasno_enabled, :region_id, :dso_id, :group, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {
                    "name": "Основний об'єкт",
                    "address": "Головна локація",
                    "desc": "Базовий об'єкт генератора",
                    "tz": "Europe/Kyiv",
                    "yasno_enabled": False,
                    "region_id": 3,
                    "dso_id": 301,
                    "group": None,
                }
            )
        default_facility_id = sync_conn.execute(text("SELECT id FROM facilities ORDER BY id ASC LIMIT 1")).scalar()

    # 3. Add facility_id to related tables (strictly whitelisted identifiers)
    allowed_facility_tables = ("generators", "fuel_stocks", "fuel_receipts", "fuel_transfers", "users", "system_adjustments")
    for table_name in allowed_facility_tables:
        if table_name in tables:
            cols = [c["name"] for c in inspector.get_columns(table_name)]
            if "facility_id" not in cols:
                sync_conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN facility_id INTEGER REFERENCES facilities(id) ON DELETE SET NULL"))
            # Only associate generators & fuel_stocks if facility_id is null and an existing facility exists
            if default_facility_id is not None and table_name in ("generators", "fuel_stocks"):
                sync_conn.execute(
                    text(f"UPDATE {table_name} SET facility_id = :fid WHERE facility_id IS NULL"),
                    {"fid": default_facility_id}
                )

    # Ensure PostgreSQL constraints have ON DELETE SET NULL for foreign keys referencing facilities(id)
    if sync_conn.dialect.name == "postgresql":
        fk_set_null_tables = ("system_adjustments", "fuel_receipts", "fuel_transfers", "users", "push_subscriptions", "notification_logs")
        for tbl in fk_set_null_tables:
            if tbl in tables:
                try:
                    with sync_conn.begin_nested():
                        sync_conn.execute(text(f"""
                            DO $$
                            BEGIN
                                IF EXISTS (
                                    SELECT 1 FROM information_schema.table_constraints 
                                    WHERE constraint_name = '{tbl}_facility_id_fkey' 
                                    AND table_name = '{tbl}'
                                ) THEN
                                    ALTER TABLE {tbl} DROP CONSTRAINT {tbl}_facility_id_fkey;
                                    ALTER TABLE {tbl} ADD CONSTRAINT {tbl}_facility_id_fkey 
                                        FOREIGN KEY (facility_id) REFERENCES facilities(id) ON DELETE SET NULL;
                                END IF;
                            END $$;
                        """))
                except Exception as ex:
                    print(f"[DB] FK upgrade notice for {tbl}: {ex}", flush=True)

    if "system_adjustments" in tables:
        cols = [c["name"] for c in inspector.get_columns("system_adjustments")]
        if "target_name" not in cols:
            sync_conn.execute(text("ALTER TABLE system_adjustments ADD COLUMN target_name VARCHAR(200)"))

    if sync_conn.dialect.name == "postgresql":
        sync_conn.execute(text("ALTER TABLE fuel_stocks ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE"))
        sync_conn.execute(text("ALTER TABLE fuel_receipts ADD COLUMN IF NOT EXISTS fuel_provider VARCHAR(50) DEFAULT 'wog'"))
        sync_conn.execute(text("ALTER TABLE fuel_receipts ADD COLUMN IF NOT EXISTS idempotency_key VARCHAR(64)"))
        sync_conn.execute(text("ALTER TABLE fuel_transfers ADD COLUMN IF NOT EXISTS idempotency_key VARCHAR(64)"))
        sync_conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_fuel_receipts_idempotency_key ON fuel_receipts(idempotency_key)"))
        sync_conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_fuel_transfers_idempotency_key ON fuel_transfers(idempotency_key)"))
        sync_conn.execute(text("ALTER TABLE generators ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE"))
        sync_conn.execute(text("ALTER TABLE generators ADD COLUMN IF NOT EXISTS archived_at TIMESTAMP"))
        sync_conn.execute(text("ALTER TABLE generator_runs ADD COLUMN IF NOT EXISTS idempotency_key VARCHAR(64)"))
        sync_conn.execute(text("ALTER TABLE generator_runs ADD COLUMN IF NOT EXISTS is_test BOOLEAN NOT NULL DEFAULT FALSE"))
        sync_conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_generator_runs_idempotency_key ON generator_runs(idempotency_key)"))
        sync_conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS email_notifications_enabled BOOLEAN NOT NULL DEFAULT TRUE"))
        sync_conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS telegram_notifications_enabled BOOLEAN NOT NULL DEFAULT FALSE"))
        sync_conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS notifications_read_at TIMESTAMP"))
        sync_conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified BOOLEAN NOT NULL DEFAULT FALSE"))
        sync_conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS pending_email VARCHAR(255)"))
        dup_fix = sync_conn.execute(text(
            "UPDATE generator_runs SET status = 'COMPLETED', end_time = COALESCE(end_time, start_time), "
            "end_hours = COALESCE(end_hours, start_hours), duration_seconds = COALESCE(duration_seconds, 0), "
            "duration_hours = COALESCE(duration_hours, 0.0), calculated_consumption_l = COALESCE(calculated_consumption_l, 0.0) "
            "WHERE status = 'RUNNING' AND id NOT IN (SELECT MAX(id) FROM generator_runs WHERE status = 'RUNNING' GROUP BY generator_id)"
        ))
        if (dup_fix.rowcount or 0) > 0:
            logger.warning("Startup reconciliation closed %s duplicate RUNNING generator_runs row(s).", dup_fix.rowcount)
        sync_conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_generator_runs_one_active ON generator_runs(generator_id) WHERE status = 'RUNNING'"))
    else:
        if "fuel_stocks" in tables:
            cols = [c["name"] for c in inspector.get_columns("fuel_stocks")]
            if "is_active" not in cols:
                sync_conn.execute(text("ALTER TABLE fuel_stocks ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT 1"))

        if "fuel_receipts" in tables:
            cols = [c["name"] for c in inspector.get_columns("fuel_receipts")]
            if "fuel_provider" not in cols:
                sync_conn.execute(text("ALTER TABLE fuel_receipts ADD COLUMN fuel_provider VARCHAR(50) DEFAULT 'wog'"))
            if "idempotency_key" not in cols:
                sync_conn.execute(text("ALTER TABLE fuel_receipts ADD COLUMN idempotency_key VARCHAR(64)"))
                try:
                    sync_conn.execute(text("CREATE UNIQUE INDEX ix_fuel_receipts_idempotency_key ON fuel_receipts(idempotency_key)"))
                except Exception:
                    pass

        if "fuel_transfers" in tables:
            cols = [c["name"] for c in inspector.get_columns("fuel_transfers")]
            if "idempotency_key" not in cols:
                sync_conn.execute(text("ALTER TABLE fuel_transfers ADD COLUMN idempotency_key VARCHAR(64)"))
                try:
                    sync_conn.execute(text("CREATE UNIQUE INDEX ix_fuel_transfers_idempotency_key ON fuel_transfers(idempotency_key)"))
                except Exception:
                    pass

        if "generators" in tables:
            cols = [c["name"] for c in inspector.get_columns("generators")]
            if "is_active" not in cols:
                sync_conn.execute(text("ALTER TABLE generators ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT 1"))
            if "archived_at" not in cols:
                sync_conn.execute(text("ALTER TABLE generators ADD COLUMN archived_at TIMESTAMP"))

        if "users" in tables:
            cols = [c["name"] for c in inspector.get_columns("users")]
            if "email_notifications_enabled" not in cols:
                sync_conn.execute(text("ALTER TABLE users ADD COLUMN email_notifications_enabled BOOLEAN NOT NULL DEFAULT 1"))
            if "telegram_notifications_enabled" not in cols:
                sync_conn.execute(text("ALTER TABLE users ADD COLUMN telegram_notifications_enabled BOOLEAN NOT NULL DEFAULT 0"))
            if "notifications_read_at" not in cols:
                sync_conn.execute(text("ALTER TABLE users ADD COLUMN notifications_read_at TIMESTAMP"))
            if "email_verified" not in cols:
                sync_conn.execute(text("ALTER TABLE users ADD COLUMN email_verified BOOLEAN NOT NULL DEFAULT 0"))
            if "pending_email" not in cols:
                sync_conn.execute(text("ALTER TABLE users ADD COLUMN pending_email VARCHAR(255)"))

        if "generator_runs" in tables:
            cols = [c["name"] for c in inspector.get_columns("generator_runs")]
            if "is_test" not in cols:
                sync_conn.execute(text("ALTER TABLE generator_runs ADD COLUMN is_test BOOLEAN NOT NULL DEFAULT 0"))
            if "idempotency_key" not in cols:
                sync_conn.execute(text("ALTER TABLE generator_runs ADD COLUMN idempotency_key VARCHAR(64)"))
                try:
                    sync_conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_generator_runs_idempotency_key ON generator_runs(idempotency_key)"))
                except Exception:
                    pass
            try:
                sync_conn.execute(text(
                    "UPDATE generator_runs SET status = 'COMPLETED', end_time = COALESCE(end_time, start_time) "
                    "WHERE status = 'RUNNING' AND id NOT IN (SELECT MAX(id) FROM generator_runs WHERE status = 'RUNNING' GROUP BY generator_id)"
                ))
                sync_conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_generator_runs_one_active ON generator_runs(generator_id) WHERE status = 'RUNNING'"))
            except Exception:
                pass

    # 4. Removed legacy hardcoded UPDATE on maintenance_schedules (TZ13 K-1):
    # valid schedules with last_performed_hours=235.0 must never be reset on restart.

    # 5. Synchronize sequences for PostgreSQL to avoid duplicate key errors on auto-incrementing IDs
    if sync_conn.dialect.name == "postgresql":
        serial_tables = (
            "facilities", "generators", "fuel_stocks", "fuel_receipts",
            "fuel_transfers", "canister_pools", "canister_transactions",
            "users", "roles", "permissions",
            "maintenance_schedules", "maintenance_records",
            "generator_schedules", "generator_runs", "fuel_measurements", "faults",
            "audit_logs", "system_adjustments", "idempotency_records",
            "push_subscriptions", "notification_logs", "password_resets",
            "email_verification_tokens", "telegram_auth_sessions", "issued_reports",
        )
        for tbl in serial_tables:
            if tbl in tables:
                try:
                    with sync_conn.begin_nested():
                        sync_conn.execute(text(f"""
                            SELECT setval(
                                pg_get_serial_sequence('{tbl}', 'id'),
                                COALESCE((SELECT MAX(id) FROM {tbl}), 1),
                                (SELECT MAX(id) IS NOT NULL FROM {tbl})
                            ) WHERE pg_get_serial_sequence('{tbl}', 'id') IS NOT NULL;
                        """))
                except Exception as ex:
                    print(f"[DB] Sequence sync notice for {tbl}: {ex}", flush=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    from backend.app.config import DEFAULT_ADMIN_PASSWORD
    from backend.app.core.bootstrap import get_or_create_setup_token, has_env_file, is_setup_completed, set_setup_required
    from backend.app.models.user import User
    from backend.app.services.settings_service import load_system_settings

    # Detect clean Zero-.env initial setup eligibility without breaking explicit .env boot-lock
    zero_env_clean_candidate = (
        "pytest" not in sys.modules
        and not is_setup_completed()
        and not has_env_file()
        and settings.INITIAL_ADMIN_PASSWORD in (DEFAULT_ADMIN_PASSWORD, "SuperAdminSecretPass123!")
    )

    # Enable early TraceBox logging buffer so startup warnings/errors before DB load are preserved
    tracebox_sdk.install_logging(level=logging.WARNING)
    if tracebox_sdk._client is None:
        tracebox_sdk.enable_early_buffering()

    # 0. Check for insecure default secrets and fail-closed in production
    settings.check_security_warnings(has_initialized_admin=(is_setup_completed() or zero_env_clean_candidate))
    if (
        "pytest" not in sys.modules
        and settings.is_production
        and not zero_env_clean_candidate
        and (
            settings.APP_SECRET_KEY in (
                "sd_gen016_default_secret_key_needs_override_32_chars",
                "change_this_to_a_secure_random_secret_key_minimum_32_chars",
            )
            or len(settings.APP_SECRET_KEY) < 32
        )
    ):
        raise RuntimeError(
            "CRITICAL SECURITY FAILURE: APP_SECRET_KEY is unset, default, or shorter than 32 characters in production."
        )

    # 1. Create DB schema if needed and apply missing columns to existing DBs (serialized via advisory lock on PostgreSQL)
    async with engine.begin() as conn:
        if not settings.is_sqlite:
            await conn.execute(text("SELECT pg_advisory_xact_lock(78916013)"))
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(ensure_schema_updates)

    # 2. Seed initial permissions, roles, superadmin, fuel stock (or defer to Setup Wizard on clean install)
    try:
        async with AsyncSessionLocal() as session:
            user_count = int((await session.execute(select(func.count(User.id)))).scalar() or 0)
            if zero_env_clean_candidate and user_count == 0:
                set_setup_required(True)
                await ensure_permissions_and_roles(session)
                await session.commit()
                await load_system_settings(session)
                setup_tok = get_or_create_setup_token()
                print("[SETUP] Clean instance detected without .env users — Web Setup Wizard enabled at /setup", flush=True)
                if not os.getenv("SDGEN_SETUP_TOKEN"):
                    print(f"[SETUP] One-time setup token: {setup_tok}", flush=True)
            else:
                set_setup_required(False)
                await seed_initial_data(session)
                print(f"[AUTH] SuperAdmin user '{settings.INITIAL_ADMIN_LOGIN}' successfully ensured. Ready for login.", flush=True)
    except Exception as e:
        logger.error("Failed to seed initial data: %s", e, exc_info=True, extra={"component": "startup", "operation": "seed_initial_data"})
        print(f"[ERROR] Failed to seed initial data: {e}", flush=True)
        if str(getattr(settings, "APP_ENV", "")).strip().lower() in ("production", "prod"):
            raise RuntimeError(f"CRITICAL: Initial data seeding failed in production: {e}") from e

    # 2.1. Mandatory historical audit log sanitization (fail-closed)
    try:
        async with AsyncSessionLocal() as session:
            sanitized_count = await sanitize_historical_audit_logs(session)
            if sanitized_count > 0:
                print(f"[AUDIT] Sanitized {sanitized_count} historical audit records containing plaintext secrets.", flush=True)
    except Exception as e:
        logger.critical("Historical audit log sanitization failed: %s", e, exc_info=True, extra={"component": "startup", "operation": "audit_sanitization"})
        print(f"[CRITICAL] Historical audit log sanitization failed: {e}", flush=True)
        raise RuntimeError(
            f"CRITICAL SECURITY FAILURE: Historical audit log sanitization failed ({e}). "
            "Application startup aborted to prevent unredacted secret exposure."
        ) from e

    # 2.2. Prune expired auth lockouts / revoked tokens and preload active revocations
    try:
        async with AsyncSessionLocal() as session:
            await cleanup_expired_security_state_db(session)
    except Exception as e:
        logger.warning("Security persistence cleanup failed: %s", e, exc_info=True, extra={"component": "startup", "operation": "security_cleanup"})
        print(f"[AUTH] Security persistence cleanup notice: {e}", flush=True)

    # 3. Ensure uploads and backups directories exist
    os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
    os.makedirs(settings.BACKUP_DIR, exist_ok=True)

    # 3.1. Sync TraceBox SDK from effective DB/env settings (supports Zero-.env installs)
    sync_tracebox_runtime()

    # 4. Start background backup scheduler and notification loops
    from backend.app.services.alert_service import run_air_alert_checker_loop
    from backend.app.services.weather_service import run_weather_warning_checker_loop
    from backend.app.services.settings_service import run_fuel_prices_refresh_loop
    backup_scheduler_task = asyncio.create_task(run_backup_scheduler())
    guard_worker_task = asyncio.create_task(run_operational_guard_loop())
    yasno_worker_task = asyncio.create_task(run_yasno_checker_loop())
    air_alert_worker_task = asyncio.create_task(run_air_alert_checker_loop())
    weather_warning_worker_task = asyncio.create_task(run_weather_warning_checker_loop())
    fuel_prices_worker_task = asyncio.create_task(run_fuel_prices_refresh_loop())

    yield

    # Shutdown: Graceful cancellation and await background tasks before disposing engine (MAIN-05)
    backup_scheduler_task.cancel()
    guard_worker_task.cancel()
    yasno_worker_task.cancel()
    air_alert_worker_task.cancel()
    weather_warning_worker_task.cancel()
    fuel_prices_worker_task.cancel()
    await asyncio.gather(
        backup_scheduler_task,
        guard_worker_task,
        yasno_worker_task,
        air_alert_worker_task,
        weather_warning_worker_task,
        fuel_prices_worker_task,
        return_exceptions=True
    )
    await engine.dispose()
    # Flush queued monitoring events within bounded timeout before process exit
    tracebox_sdk.close(timeout=3.0)


def fastapi_docs_kwargs(is_production: bool) -> dict[str, str | None]:
    """Disable interactive API schema/docs endpoints in production."""
    if is_production:
        return {"docs_url": None, "redoc_url": None, "openapi_url": None}
    return {"docs_url": "/docs", "redoc_url": "/redoc", "openapi_url": "/openapi.json"}


app = FastAPI(
    title="Service Desk Генератора (SD-GEN016)",
    description="Система оперативного диспетчерського обліку експлуатації мережі бензинових та дизельних генераторів (Multi-site, ПММ, ТО, інвентаризація, Push/Email)",
    version="6.12.0",
    **fastapi_docs_kwargs(settings.is_production),
    lifespan=lifespan,
)

def sync_tracebox_runtime() -> None:
    """Initialize or disable TraceBox backend SDK from effective DB/.env settings."""
    tb_url = get_effective_str_setting("tracebox_url", "TRACEBOX_URL", "").strip().rstrip("/")
    tb_key = get_effective_str_setting("tracebox_api_key", "TRACEBOX_API_KEY", "").strip()
    tracebox_sdk.init(
        url=tb_url,
        api_key=tb_key,
        environment=settings.APP_ENV,
        release=app.version,
        in_app_prefixes=("backend/app",),
    )


tracebox_sdk.install_logging(level=logging.WARNING)
sync_tracebox_runtime()
tracebox_sdk.install_fastapi(app)

class DynamicTrustedHostMiddleware(TrustedHostMiddleware):
    """TrustedHostMiddleware that refreshes allowed_hosts dynamically from runtime DB settings."""

    async def __call__(self, scope, receive, send):
        from backend.app.core.bootstrap import is_setup_required

        if is_setup_required():
            self.allowed_hosts = ["*"]
            self.allow_any = True
        else:
            self.allowed_hosts = get_effective_allowed_hosts()
            self.allow_any = "*" in self.allowed_hosts
        await super().__call__(scope, receive, send)


class DynamicCORSMiddleware(CORSMiddleware):
    """CORSMiddleware that refreshes allow_origins dynamically from runtime DB settings."""

    async def __call__(self, scope, receive, send):
        dynamic_origins = get_effective_cors_origins()
        self.allow_all_origins = "*" in dynamic_origins
        self.allow_origins = dynamic_origins
        await super().__call__(scope, receive, send)


# 1. Restrict trusted hosts (prevents Host header attacks, rogue clone domains and unauthorized proxies)
app.add_middleware(
    DynamicTrustedHostMiddleware,
    allowed_hosts=settings.effective_allowed_hosts,
)

# 2. Restrict CORS origins based on configuration
app.add_middleware(
    DynamicCORSMiddleware,
    allow_origins=settings.effective_cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "Accept",
        "X-Requested-With",
        "Idempotency-Key",
        "X-Idempotency-Key",
    ],
    expose_headers=["Content-Disposition"],
)


def _tracebox_csp_origin() -> str:
    raw = get_effective_str_setting("tracebox_url", "TRACEBOX_URL", "").strip()
    if not raw:
        return ""
    from urllib.parse import urlparse

    parsed = urlparse(raw)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return f" {parsed.scheme}://{parsed.netloc}"
    return ""


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    # MAIN-09: Removed obsolete X-XSS-Protection header in favor of CSP
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
    if settings.is_production:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    connect_src = f"'self'{_tracebox_csp_origin()}"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com data:; "
        "img-src 'self' data: blob:; "
        f"connect-src {connect_src}; "
        "object-src 'none'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )
    return response


@app.get("/api/tracebox-config", tags=["Health"])
async def tracebox_client_config():
    """Public browser config for optional TraceBox error reporting (never exposes server key)."""
    url = get_effective_str_setting("tracebox_url", "TRACEBOX_URL", "").strip().rstrip("/")
    browser_key = get_effective_str_setting("tracebox_browser_api_key", "TRACEBOX_BROWSER_API_KEY", "").strip()
    if not url or not browser_key:
        return {"enabled": False}
    return {
        "enabled": True,
        "url": url,
        "api_key": browser_key,
        "environment": settings.APP_ENV,
        "release": app.version,
    }


# API routes
app.include_router(api_v1_router)


# Liveness check: confirms web process is alive
@app.get("/api/health/liveness", tags=["Health"])
async def liveness_check():
    return {"status": "alive"}


# MAIN-07: Readiness & Healthcheck with verified database connectivity test
@app.get("/api/health/readiness", tags=["Health"])
@app.get("/api/health", tags=["Health"])
async def health_check():
    db_status = "connected"
    is_healthy = True
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        db_status = "disconnected"
        is_healthy = False

    payload = {
        "status": "healthy" if is_healthy else "unhealthy",
        "facility_timezone": get_runtime_timezone(),
        "primary_domain": get_effective_primary_domain(),
        "database": db_status
    }
    if not is_healthy:
        return JSONResponse(status_code=503, content=payload)
    return payload


# Frontend and PWA static assets handling
FRONTEND_DIR = Path(__file__).resolve().parent.parent.parent / "frontend"

if FRONTEND_DIR.exists():
    # Mount frontend static directory if exists
    app.mount("/frontend", StaticFiles(directory=str(FRONTEND_DIR)), name="frontend")

    @app.get("/manifest.json")
    async def get_manifest():
        manifest_path = FRONTEND_DIR / "manifest.json"
        if manifest_path.exists():
            return FileResponse(manifest_path, media_type="application/manifest+json")
        return JSONResponse({"error": "Manifest not found"}, status_code=404)

    @app.get("/sw.js")
    async def get_service_worker():
        sw_path = FRONTEND_DIR / "sw.js"
        if sw_path.exists():
            return FileResponse(sw_path, media_type="application/javascript", headers={"Cache-Control": "no-cache, no-store, must-revalidate"})
        return JSONResponse({"error": "Service worker not found"}, status_code=404)

    @app.get("/robots.txt", include_in_schema=False)
    async def get_robots():
        return PlainTextResponse("User-agent: *\nDisallow: /api/\n")

    def _render_public_legal_page(page_title: str, modal_id: str) -> HTMLResponse:
        import re as _re
        legal_path = FRONTEND_DIR / "views" / "modals-legal.html"
        body_html = ""
        if legal_path.exists():
            raw = legal_path.read_text(encoding="utf-8")
            m = _re.search(
                rf'id="{_re.escape(modal_id)}"[\s\S]*?<div style="font-size: 0\.92rem;[\s\S]*?">([\s\S]*?)</div>\s*<div class="modal-actions">',
                raw,
            )
            if m:
                body_html = m.group(1)
        if not body_html:
            body_html = "<p>Документ доступний у системі SD-GEN016 (MAXI-UA LLC, maxiuallc@gmail.com).</p>"
        safe_title = html.escape(page_title)
        doc = f"""<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{safe_title} — SD-GEN016</title>
  <style>
    :root {{ --bg: #0f172a; --card: #1e293b; --text-primary: #f1f5f9; --text-muted: #94a3b8; --border-color: rgba(148,163,184,0.22); --bg-subtle: rgba(15,23,42,0.5); }}
    body {{ margin: 0; background: var(--bg); color: var(--text-primary); font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; line-height: 1.6; padding: 24px 16px; }}
    .wrap {{ max-width: 820px; margin: 0 auto; background: var(--card); border: 1px solid var(--border-color); border-radius: 16px; padding: 28px 24px; box-shadow: 0 20px 50px rgba(0,0,0,0.35); }}
    header {{ display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; border-bottom: 1px solid var(--border-color); padding-bottom: 14px; margin-bottom: 18px; }}
    header h1 {{ margin: 0; font-size: 1.35rem; }}
    a.back {{ display: inline-block; padding: 8px 14px; border-radius: 8px; background: #2563eb; color: #fff; text-decoration: none; font-weight: 600; font-size: 0.88rem; }}
    a.back:hover {{ background: #1d4ed8; }}
    code {{ background: rgba(148,163,184,0.16); padding: 1px 5px; border-radius: 4px; font-size: 0.88em; }}
    a {{ color: #38bdf8; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <h1>{safe_title}</h1>
      <a class="back" href="/">⚡ Перейти в SD-GEN016</a>
    </header>
    {body_html}
  </div>
</body>
</html>"""
        return HTMLResponse(content=doc, headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/privacy", include_in_schema=False)
    async def get_public_privacy_policy():
        return _render_public_legal_page("🔒 Політика конфіденційності SD-GEN016", "modalPrivacyPolicy")

    @app.get("/terms", include_in_schema=False)
    async def get_public_terms_of_service():
        return _render_public_legal_page("📄 Умови використання SD-GEN016", "modalTermsOfService")

    async def _render_verify_page(report_uid: Optional[str], db: AsyncSession) -> HTMLResponse:
        import html as _html
        import json as _json
        from sqlalchemy import select as _select
        from backend.app.models.issued_report import IssuedReport
        from backend.app.services.pdf_signing_service import serialize_issued_report

        clean_uid = (report_uid or "").strip()
        rec_data = None
        not_found_uid = False

        if clean_uid:
            res = await db.execute(_select(IssuedReport).where(IssuedReport.report_uid == clean_uid))
            rec = res.scalar_one_or_none()
            if rec:
                rec_data = serialize_issued_report(rec)
            else:
                not_found_uid = True

        meta_html = ""
        if rec_data:
            s = rec_data.get("summary") or {}
            kpi_bits = []
            if "total_hours" in s:
                kpi_bits.append(f"Мотогодини: <strong>{_html.escape(str(s['total_hours']))} год</strong>")
            if "total_fuel_consumed_l" in s:
                kpi_bits.append(f"Витрата палива: <strong>{_html.escape(str(s['total_fuel_consumed_l']))} л</strong>")
            if "runs_count" in s:
                kpi_bits.append(f"Пусків: <strong>{_html.escape(str(s['runs_count']))}</strong>")
            kpi_line = " &nbsp;•&nbsp; ".join(kpi_bits)
            meta_html = f"""
            <div class="card card-ok">
              <div class="badge badge-ok">✅ Документ зареєстровано в SD-GEN016</div>
              <h2 style="margin:10px 0 6px;font-size:1.12rem;">{_html.escape(rec_data['title'])}</h2>
              <div class="meta-grid">
                <div><span>Код документа:</span><strong>{_html.escape(rec_data['report_uid'])}</strong></div>
                <div><span>Дата формування:</span><strong>{_html.escape(rec_data['created_at_kyiv'])} (Київ)</strong></div>
                <div><span>Об'єкт:</span><strong>{_html.escape(rec_data['facility_name'])}</strong></div>
                <div><span>Генератор:</span><strong>{_html.escape(rec_data['generator_name'])}</strong></div>
                <div><span>Період звіту:</span><strong>{_html.escape(rec_data['period_label'])}</strong></div>
                <div><span>Ініціатор:</span><strong>{_html.escape(rec_data['issued_by'])}</strong></div>
              </div>
              {f'<div class="kpi-bar">{kpi_line}</div>' if kpi_line else ''}
              <div class="hash-box">
                <div><span>Еталонний SHA-256:</span> <code>{_html.escape(rec_data['sha256_hash'])}</code></div>
                <div><span>Криптопідпис PAdES:</span> <strong>{'Так (DocMDP NO_CHANGES)' if rec_data['signed_pades'] else 'Реєстр SHA-256'}</strong></div>
              </div>
            </div>"""
        elif not_found_uid:
            meta_html = f"""
            <div class="card card-err">
              <div class="badge badge-err">❌ Код документа не знайдено</div>
              <p style="margin:10px 0 0;">Звіт із кодом <code>{_html.escape(clean_uid)}</code> відсутній у реєстрі виданих звітів SD-GEN016.</p>
            </div>"""

        safe_uid_js = _json.dumps(clean_uid)
        doc = f"""<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Перевірка автентичності звіту — SD-GEN016</title>
  <style>
    :root {{ --bg:#0f172a; --card:#1e293b; --text:#f1f5f9; --muted:#94a3b8; --border:rgba(148,163,184,0.22); --ok:#10b981; --err:#ef4444; --warn:#f59e0b; }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; background:var(--bg); color:var(--text); font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; line-height:1.55; padding:20px 14px; }}
    .wrap {{ max-width:780px; margin:0 auto; }}
    header {{ display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap; margin-bottom:18px; }}
    header h1 {{ margin:0; font-size:1.28rem; }}
    a.back {{ display:inline-block; padding:8px 14px; border-radius:8px; background:#2563eb; color:#fff; text-decoration:none; font-weight:600; font-size:0.86rem; }}
    .card {{ background:var(--card); border:1px solid var(--border); border-radius:14px; padding:20px; margin-bottom:16px; box-shadow:0 16px 40px rgba(0,0,0,0.28); }}
    .card-ok {{ border-color:rgba(16,185,129,0.45); }}
    .card-err {{ border-color:rgba(239,68,68,0.5); }}
    .badge {{ display:inline-block; padding:4px 10px; border-radius:999px; font-size:0.8rem; font-weight:700; }}
    .badge-ok {{ background:rgba(16,185,129,0.16); color:#34d399; border:1px solid rgba(16,185,129,0.35); }}
    .badge-err {{ background:rgba(239,68,68,0.16); color:#f87171; border:1px solid rgba(239,68,68,0.35); }}
    .badge-warn {{ background:rgba(245,158,11,0.16); color:#fbbf24; border:1px solid rgba(245,158,11,0.35); }}
    .meta-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:10px 16px; margin-top:12px; font-size:0.9rem; }}
    .meta-grid span {{ display:block; color:var(--muted); font-size:0.78rem; }}
    .kpi-bar {{ margin-top:14px; padding:10px 12px; border-radius:10px; background:rgba(15,23,42,0.55); font-size:0.88rem; }}
    .hash-box {{ margin-top:12px; padding:10px 12px; border-radius:10px; background:rgba(15,23,42,0.55); font-size:0.8rem; color:var(--muted); word-break:break-all; }}
    .hash-box code {{ color:#38bdf8; font-size:0.78rem; }}
    .dropzone {{ border:2px dashed rgba(56,189,248,0.45); border-radius:12px; padding:26px 16px; text-align:center; cursor:pointer; background:rgba(15,23,42,0.35); transition:border-color .15s,background .15s; }}
    .dropzone:hover, .dropzone.drag {{ border-color:#38bdf8; background:rgba(56,189,248,0.08); }}
    .btn {{ display:inline-block; margin-top:10px; padding:10px 18px; border-radius:10px; border:none; background:#2563eb; color:#fff; font-weight:600; font-size:0.9rem; cursor:pointer; }}
    #verifyResult {{ margin-top:14px; display:none; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <h1>🛡️ Перевірка автентичності звіту SD-GEN016</h1>
      <a class="back" href="/">⚡ Відкрити SD-GEN016</a>
    </header>
    {meta_html}
    <div class="card">
      <h2 style="margin:0 0 6px;font-size:1.05rem;">📄 Побайтова перевірка PDF-файлу (SHA-256 + PAdES)</h2>
      <p style="margin:0 0 14px;color:var(--muted);font-size:0.88rem;">
        Завантажте отриманий PDF-звіт, щоб переконатися, що жодна цифра не була змінена після формування системою.
      </p>
      <div class="dropzone" id="dropZone">
        <div style="font-size:1.8rem;margin-bottom:6px;">📎</div>
        <div>Перетягніть PDF-файл сюди або натисніть, щоб обрати</div>
        <input type="file" id="pdfFileInput" accept="application/pdf,.pdf" style="display:none;" />
        <button type="button" class="btn" id="pickBtn">Обрати PDF-файл</button>
      </div>
      <div id="verifyResult"></div>
    </div>
  </div>
  <script>
    const expectedUid = {safe_uid_js};
    const dropZone = document.getElementById('dropZone');
    const fileInput = document.getElementById('pdfFileInput');
    const pickBtn = document.getElementById('pickBtn');
    const resBox = document.getElementById('verifyResult');

    pickBtn.addEventListener('click', (e) => {{ e.stopPropagation(); fileInput.click(); }});
    dropZone.addEventListener('click', () => fileInput.click());
    dropZone.addEventListener('dragover', (e) => {{ e.preventDefault(); dropZone.classList.add('drag'); }});
    dropZone.addEventListener('dragleave', () => dropZone.classList.remove('drag'));
    dropZone.addEventListener('drop', (e) => {{
      e.preventDefault(); dropZone.classList.remove('drag');
      if (e.dataTransfer.files && e.dataTransfer.files[0]) verifyFile(e.dataTransfer.files[0]);
    }});
    fileInput.addEventListener('change', () => {{ if (fileInput.files && fileInput.files[0]) verifyFile(fileInput.files[0]); }});

    function esc(s) {{ return String(s || '').replace(/[&<>"']/g, m => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[m])); }}

    async function verifyFile(file) {{
      resBox.style.display = 'block';
      resBox.innerHTML = '<div class="kpi-bar">⏳ Перевірка SHA-256 та криптографічного підпису PAdES...</div>';
      const fd = new FormData();
      fd.append('file', file);
      if (expectedUid) fd.append('report_uid', expectedUid);
      try {{
        const r = await fetch('/api/v1/reports/verify-file', {{ method: 'POST', body: fd }});
        const data = await r.json();
        if (!r.ok) {{
          resBox.innerHTML = '<div class="card card-err" style="margin:0;"><div class="badge badge-err">❌ Помилка</div><p style="margin:8px 0 0;">' + esc(data.detail || 'Не вдалося перевірити файл') + '</p></div>';
          return;
        }}
        const isOk = data.verified === true && data.status === 'VALID';
        const isWarn = data.status === 'NOT_FOUND' || data.status === 'MISMATCH_UID';
        const cls = isOk ? 'card-ok' : 'card-err';
        const bCls = isOk ? 'badge-ok' : (isWarn ? 'badge-warn' : 'badge-err');
        const title = isOk ? '✅ ОРИГІНАЛ ПІДТВЕРДЖЕНО' : (isWarn ? '⚠️ ФАЙЛ НЕ ЗНАЙДЕНО / ІНШИЙ ЗВІТ' : '❌ УВАГА: ФАЙЛ ЗМІНЕНО / ПІДРОБЛЕНО');
        const pades = data.pades || {{}};
        const padesLine = pades.has_signature
          ? (pades.intact && pades.valid ? 'Дійсний (цілісність збережено)' : 'ПОРУШЕНО (документ змінено після підписання)')
          : 'Відсутній у файлі';
        let repInfo = '';
        if (data.report) {{
          repInfo = '<div style="margin-top:8px;font-size:0.86rem;">Код: <strong>' + esc(data.report.report_uid) + '</strong> • ' + esc(data.report.facility_name) + ' • Період: ' + esc(data.report.period_label) + ' • ' + esc(data.report.created_at_kyiv) + '</div>';
        }}
        resBox.innerHTML = '<div class="card ' + cls + '" style="margin:0;">' +
          '<div class="badge ' + bCls + '">' + title + '</div>' +
          '<p style="margin:10px 0 4px;">' + esc(data.message) + '</p>' +
          repInfo +
          '<div class="hash-box"><div>SHA-256 файлу: <code>' + esc(data.uploaded_sha256) + '</code></div><div>Підпис PAdES: <strong>' + esc(padesLine) + '</strong></div></div>' +
        '</div>';
      }} catch (err) {{
        resBox.innerHTML = '<div class="card card-err" style="margin:0;"><div class="badge badge-err">❌ Помилка мережі</div></div>';
      }}
    }}
  </script>
</body>
</html>"""
        return HTMLResponse(content=doc, headers={"Cache-Control": "no-store"})

    @app.get("/verify", include_in_schema=False)
    async def get_public_verify_portal(db: AsyncSession = Depends(get_db)):
        return await _render_verify_page(None, db)

    @app.get("/verify/{report_uid}", include_in_schema=False)
    async def get_public_verify_report_page(report_uid: str, db: AsyncSession = Depends(get_db)):
        return await _render_verify_page(report_uid, db)

    @app.get("/favicon.ico", include_in_schema=False)
    async def get_favicon():
        fav_path = FRONTEND_DIR / "favicon.ico"
        if fav_path.exists():
            return FileResponse(fav_path, media_type="image/x-icon")
        return JSONResponse({"error": "Favicon not found"}, status_code=404)

    # INF-07: Secure authorized uploads endpoint
    @app.get("/uploads/{file_path:path}")
    async def get_uploaded_media(
        file_path: str,
        request: Request,
        db: AsyncSession = Depends(get_db),
    ):
        token = request.cookies.get("access_token")
        if not token:
            auth_header = request.headers.get("Authorization")
            if auth_header and auth_header.startswith("Bearer "):
                token = auth_header.split(" ", 1)[1]

        if not token:
            return JSONResponse({"error": "Неавторизований доступ до файлів"}, status_code=401)

        from backend.app.core.security import decode_access_token, compute_password_signature
        from backend.app.models.user import User
        payload = decode_access_token(token)
        if not payload or await is_token_revoked_db(db, token):
            return JSONResponse({"error": "Недійсний або прострочений токен"}, status_code=401)

        try:
            user_id_int = int(payload.get("sub"))
        except (ValueError, TypeError):
            return JSONResponse({"error": "Некоректний токен авторизації"}, status_code=401)

        user_res = await db.execute(select(User).where(User.id == user_id_int))
        user = user_res.scalars().first()
        if not user or not user.is_active:
            return JSONResponse({"error": "Доступ заборонено або обліковий запис деактивовано"}, status_code=401)

        token_pwd_sig = payload.get("pwd_sig")
        if token_pwd_sig and token_pwd_sig != compute_password_signature(user.password_hash):
            return JSONResponse({"error": "Сесія недійсна через зміну пароля"}, status_code=401)

        uploads_base = Path(settings.UPLOAD_DIR).resolve()
        target_file = (uploads_base / file_path).resolve()
        if not target_file.is_relative_to(uploads_base) or not target_file.is_file():
            return JSONResponse({"error": "Файл не знайдено"}, status_code=404)

        # Allowlist permitted upload subdirectories and safe raster image extensions
        rel_posix = target_file.relative_to(uploads_base).as_posix()
        allowed_upload_exts = {".webp", ".png", ".jpg", ".jpeg", ".gif", ".bmp"}
        if (
            not rel_posix.startswith(("avatars/", "receipts/"))
            or target_file.suffix.lower() not in allowed_upload_exts
        ):
            return JSONResponse({"error": "Файл не знайдено"}, status_code=404)

        # Enforce facility isolation (IDOR fix) for receipt photos (with stock.facility_id fallback)
        if rel_posix.startswith("receipts/"):
            from backend.app.api.deps import is_user_admin_or_super
            from backend.app.models.fuel import FuelReceipt, FuelStock
            if not is_user_admin_or_super(user):
                if not user.facility_id:
                    return JSONResponse({"error": "Доступ заборонено"}, status_code=403)
                cand_paths = (f"/uploads/{rel_posix}", rel_posix, f"uploads/{rel_posix}")
                receipt_res = await db.execute(
                    select(FuelReceipt.facility_id, FuelStock.facility_id)
                    .outerjoin(FuelStock, FuelReceipt.stock_id == FuelStock.id)
                    .where(FuelReceipt.photo_path.in_(cand_paths))
                )
                row = receipt_res.first()
                receipt_fac_id = (row[0] if row[0] is not None else row[1]) if row is not None else None
                if receipt_fac_id is None or int(receipt_fac_id) != int(user.facility_id):
                    return JSONResponse({"error": "Доступ заборонено"}, status_code=403)

        return FileResponse(
            target_file,
            headers={
                "X-Content-Type-Options": "nosniff",
                "Content-Disposition": "inline",
                "Cache-Control": "private, max-age=3600"
            }
        )

    @app.get("/setup", include_in_schema=False)
    async def serve_setup_wizard():
        from backend.app.core.bootstrap import is_setup_required

        if not is_setup_required():
            return RedirectResponse(url="/", status_code=302)
        setup_path = FRONTEND_DIR / "setup.html"
        if setup_path.exists():
            return HTMLResponse(
                content=setup_path.read_text(encoding="utf-8"),
                headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
            )
        return JSONResponse({"error": "Setup wizard UI not found"}, status_code=404)

    @app.api_route("/", methods=["GET", "HEAD"])
    async def serve_index():
        from backend.app.core.bootstrap import is_setup_required

        if is_setup_required():
            return RedirectResponse(url="/setup", status_code=307)
        index_path = FRONTEND_DIR / "index.html"
        if index_path.exists():
            content = index_path.read_text(encoding="utf-8")
            # Inject dynamic primary domain from DB/runtime or .env configuration
            domain_escaped = html.escape(get_effective_primary_domain(), quote=True)
            meta_tag = f'<meta name="app-primary-domain" content="{domain_escaped}">'
            if "</head>" in content and 'name="app-primary-domain"' not in content:
                content = content.replace("</head>", f"  {meta_tag}\n</head>", 1)
            return HTMLResponse(
                content=content,
                headers={"Cache-Control": "no-cache, no-store, must-revalidate"}
            )
        return {"message": "Service Desk API is running. Frontend index.html not found."}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.app.main:app", host="0.0.0.0", port=8000, reload=True)

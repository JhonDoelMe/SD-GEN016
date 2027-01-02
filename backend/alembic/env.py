import asyncio
from logging.config import fileConfig
import sqlalchemy as sa
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config
from alembic import context

from backend.app.config import settings
from backend.app.database import Base
from backend.app.models import *  # noqa: F401, F403

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def get_database_url() -> str:
    x_args = context.get_x_argument(as_dictionary=True)
    if "db_url" in x_args:
        url = x_args["db_url"]
    else:
        url = settings.DATABASE_URL
    if url.startswith("sqlite://"):
        url = url.replace("sqlite://", "sqlite+aiosqlite://", 1)
    return url


def run_migrations_offline() -> None:
    url = get_database_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    import logging as _logging
    _logger = _logging.getLogger("alembic.env")
    is_pg = connection.dialect.name == "postgresql"
    if is_pg:
        connection.execute(sa.text("SELECT pg_advisory_lock(78916014)"))
    try:
        try:
            insp = sa.inspect(connection)
            if insp.has_table("alembic_version"):
                with connection.begin_nested():
                    connection.execute(
                        sa.text(
                            "UPDATE alembic_version SET version_num = '003_multisite' "
                            "WHERE version_num = '003_add_facilities_and_multi_site'"
                        )
                    )
        except Exception as exc:
            _logger.warning("Legacy alembic_version normalization skipped: %s", exc)

        # Ensure reflection cache is clean before running migration suite
        if hasattr(connection, "info_cache"):
            connection.info_cache.clear()

        context.configure(connection=connection, target_metadata=target_metadata)

        with context.begin_transaction():
            context.run_migrations()
    finally:
        if is_pg:
            try:
                connection.execute(sa.text("SELECT pg_advisory_unlock(78916014)"))
            except Exception as unlock_err:
                _logger.warning("Failed to release PostgreSQL migration advisory lock: %s", unlock_err)


async def run_async_migrations() -> None:
    configuration = config.get_section(config.config_ini_section, {})
    url = get_database_url()
    try:
        from urllib.parse import urlparse
        p = urlparse(url)
        print(f"[ALEMBIC] Connecting to DB -> Scheme: {p.scheme}, Host: '{p.hostname}', Port: {p.port}, User: '{p.username}', DB: '{p.path}'", flush=True)
    except Exception:
        pass

    configuration["sqlalchemy.url"] = url
    connectable = async_engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    max_retries = 15
    for attempt in range(1, max_retries + 1):
        try:
            async with connectable.connect() as connection:
                await connection.run_sync(do_run_migrations)
                await connection.commit()
            break
        except Exception as e:
            if attempt == max_retries:
                raise e
            print(f"[ALEMBIC] Database connection attempt {attempt}/{max_retries} failed ({e}). Retrying in 2s...", flush=True)
            await asyncio.sleep(2)

    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

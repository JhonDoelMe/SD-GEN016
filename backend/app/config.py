import logging
import sys
import urllib.parse
from functools import lru_cache
from pathlib import Path
from typing import Optional
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger("config")

DEFAULT_SECRET_KEY = "sd_gen016_default_secret_key_needs_override_32_chars"
DEFAULT_ADMIN_PASSWORD = "SuperAdminPass123!"
DEFAULT_DATABASE_URL = "sqlite+aiosqlite:///./service_desk.db"


class Settings(BaseSettings):
    APP_ENV: str = "development"
    APP_SECRET_KEY: str = DEFAULT_SECRET_KEY
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 1440

    # Initial SuperAdmin credentials (used only for initial db seed)
    INITIAL_ADMIN_LOGIN: str = "superadmin"
    INITIAL_ADMIN_PASSWORD: str = DEFAULT_ADMIN_PASSWORD
    INITIAL_ADMIN_EMAIL: str = "admin@facility.local"
    INITIAL_ADMIN_FULL_NAME: str = "Головний Системний Адміністратор"

    # Database
    DATABASE_URL: str = DEFAULT_DATABASE_URL

    # Timezone of the facility (handles Kyiv DST winter/summer shifts)
    FACILITY_TIMEZONE: str = "Europe/Kyiv"

    # Uploads & Backups
    UPLOAD_DIR: str = "./uploads"
    BACKUP_DIR: str = "./backups"

    # Domain, Host Protection & CORS (Configured via .env)
    PRIMARY_DOMAIN: str = "sdgen.pp.ua"
    ALLOWED_HOSTS: str = ""
    CORS_ORIGINS: str = ""
    TRUSTED_PROXIES: str = "127.0.0.1,::1"
    LOGIN_MAX_ATTEMPTS: int = 5
    LOGIN_LOCKOUT_SECONDS: int = 300

    # Weather & Alerts Integration
    OPENWEATHER_API_KEY: str = ""
    ALERTS_IN_UA_TOKEN: str = ""
    UKRAINE_ALARM_API_KEY: str = ""
    WEATHER_CACHE_MINUTES: int = 20
    ALERTS_CACHE_SECONDS: int = 15
    UKRAINE_ALARM_CACHE_SECONDS: int = 60

    # Firebase Cloud Messaging (HTTP v1 API for native Android Push)
    FIREBASE_SERVICE_ACCOUNT_PATH: str = "/app/firebase/firebase-service-account.json"
    FIREBASE_SERVICE_ACCOUNT_JSON: str = ""

    # TraceBox Error Tracker (optional, decoupled external service)
    TRACEBOX_URL: str = ""
    TRACEBOX_API_KEY: str = ""
    TRACEBOX_BROWSER_API_KEY: str = ""

    # OTA package Ed25519 signature verification (private key stays offline on release machine)
    OTA_ED25519_PUBLIC_KEY: str = ""
    OTA_REQUIRE_SIGNATURE: bool = False

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def sanitize_database_url(cls, v: str) -> str:
        if not isinstance(v, str):
            return v
        v = v.strip()
        # Handle unescaped @ or special chars in password: postgresql+asyncpg://user:pass@word@host:port/dbname
        if "://" in v and v.count("@") > 1:
            scheme, rest = v.split("://", 1)
            auth, host_path = rest.rsplit("@", 1)
            if ":" in auth:
                user, password = auth.split(":", 1)
                v = f"{scheme}://{user}:{urllib.parse.quote_plus(password)}@{host_path}"
        return v

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore"
    )

    @property
    def is_sqlite(self) -> bool:
        return "sqlite" in self.DATABASE_URL

    @property
    def is_production(self) -> bool:
        return self.APP_ENV.strip().lower() in ("production", "prod")

    @property
    def has_insecure_defaults(self) -> bool:
        return (
            self.APP_SECRET_KEY in (DEFAULT_SECRET_KEY, "change_this_to_a_secure_random_secret_key_minimum_32_chars")
            or len(self.APP_SECRET_KEY) < 32
            or self.INITIAL_ADMIN_PASSWORD in (DEFAULT_ADMIN_PASSWORD, "SuperAdminSecretPass123!")
        )

    def apply_bootstrap_config(
        self,
        config_path: Optional[Path] = None,
        auto_generate_secret: bool = False,
    ) -> bool:
        """
        Load bootstrap configuration from `data/instance.config.json`.

        Explicit environment/.env overrides take precedence over instance.config.json.
        When `APP_SECRET_KEY` is still the insecure default and `auto_generate_secret=True`,
        a new 64-char secret is generated and persisted with 0o600 permissions.
        Returns True if instance.config.json contributed or generated config values.
        """
        from backend.app.core.bootstrap import (
            generate_instance_secret,
            load_instance_config,
            save_instance_config,
        )

        cfg = load_instance_config(config_path)
        applied = False
        dirty = False

        if self.APP_SECRET_KEY == DEFAULT_SECRET_KEY:
            cfg_key = str(cfg.get("app_secret_key") or "").strip()
            if len(cfg_key) >= 32:
                self.APP_SECRET_KEY = cfg_key
                applied = True
            elif auto_generate_secret:
                new_key = generate_instance_secret()
                cfg["app_secret_key"] = new_key
                cfg.setdefault("setup_completed", False)
                self.APP_SECRET_KEY = new_key
                dirty = True
                applied = True

        if self.DATABASE_URL == DEFAULT_DATABASE_URL:
            cfg_db = str(cfg.get("database_url") or "").strip()
            if cfg_db:
                self.DATABASE_URL = self.sanitize_database_url(cfg_db)
                applied = True

        if self.APP_ENV == "development":
            cfg_env = str(cfg.get("app_env") or "").strip()
            if cfg_env:
                self.APP_ENV = cfg_env
                applied = True

        if dirty:
            try:
                save_instance_config(cfg, config_path)
            except Exception as exc:
                logger.warning("Could not persist auto-generated instance.config.json: %s", type(exc).__name__)

        return applied

    def check_security_warnings(self, has_initialized_admin: bool = False) -> None:
        is_prod = self.is_production
        insecure_key = (
            self.APP_SECRET_KEY in (DEFAULT_SECRET_KEY, "change_this_to_a_secure_random_secret_key_minimum_32_chars")
            or len(self.APP_SECRET_KEY) < 32
        )
        insecure_pass = (
            not has_initialized_admin
            and self.INITIAL_ADMIN_PASSWORD in (DEFAULT_ADMIN_PASSWORD, "SuperAdminSecretPass123!")
        )

        if is_prod and (insecure_key or insecure_pass):
            reasons = []
            if insecure_key:
                reasons.append("APP_SECRET_KEY містить дефолтне/слабке значення або має довжину менше 32 символів")
            if insecure_pass:
                reasons.append("INITIAL_ADMIN_PASSWORD містить публічно відомий дефолтний пароль")
            err_msg = (
                f"[FATAL SECURITY ERROR] Запуск SD-GEN016 у режимі 'production' заблоковано з міркувань безпеки: "
                f"{'; '.join(reasons)}. Будь ласка, задайте унікальні та надійні секрети у файлі .env, instance.config.json або змінних середовища перед розгортанням."
            )
            logger.critical(err_msg)
            raise RuntimeError(err_msg)

        if insecure_key:
            logger.warning(
                "[SECURITY WARNING] APP_SECRET_KEY uses a default or weak value (<32 chars). "
                "Override APP_SECRET_KEY in .env or instance.config.json for production deployment!"
            )
        if insecure_pass:
            logger.warning(
                "[SECURITY WARNING] INITIAL_ADMIN_PASSWORD uses a default value. "
                "Change the SuperAdmin password via POST /api/v1/auth/change-password or override in .env!"
            )

    @property
    def effective_allowed_hosts(self) -> list[str]:
        """
        Dynamically derives trusted hosts list from PRIMARY_DOMAIN and ALLOWED_HOSTS.
        Always includes localhost, loopback, docker service names and test harnesses.
        """
        if self.ALLOWED_HOSTS.strip():
            hosts = [h.strip() for h in self.ALLOWED_HOSTS.split(",") if h.strip()]
        else:
            domain = self.PRIMARY_DOMAIN.strip()
            hosts = [
                domain,
                f"www.{domain}",
                "sdgen.pp.ua",
                "www.sdgen.pp.ua",
                "generator-016.pp.ua",
                "www.generator-016.pp.ua",
                "localhost",
                "127.0.0.1",
            ]
        # Always guarantee system, container, and test runners can resolve
        for def_host in ("testserver", "test", "app", "nginx"):
            if def_host not in hosts:
                hosts.append(def_host)
        return list(dict.fromkeys(hosts))

    @property
    def effective_cors_origins(self) -> list[str]:
        """
        Dynamically derives allowed CORS origins from PRIMARY_DOMAIN and CORS_ORIGINS.
        """
        if self.CORS_ORIGINS.strip():
            return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]
        domain = self.PRIMARY_DOMAIN.strip()
        origins = [
            f"https://{domain}",
            f"https://www.{domain}",
            f"http://{domain}",
            "https://sdgen.pp.ua",
            "https://www.sdgen.pp.ua",
            "http://sdgen.pp.ua",
            "https://generator-016.pp.ua",
            "https://www.generator-016.pp.ua",
            "http://generator-016.pp.ua",
            "http://localhost:8000",
            "http://127.0.0.1:8000",
        ]
        return list(dict.fromkeys(origins))


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.apply_bootstrap_config(auto_generate_secret=("pytest" not in sys.modules))
    return s


settings = get_settings()

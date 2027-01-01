"""SQLite and filesystem storage layer for the standalone SD-GEN016 OTA service."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import threading
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO

from signing import SignatureVerificationError, extract_apk_signing_cert_sha256, verify_package_signature

APK_ZIP_MAGIC = b"PK\x03\x04"
MAX_APK_BYTES = 150 * 1024 * 1024  # 150 MiB hard ceiling
MAX_WEB_BUNDLE_BYTES = 50 * 1024 * 1024  # 50 MiB hard ceiling for Web-OTA ZIP
MAX_SERVER_PACKAGE_BYTES = 100 * 1024 * 1024  # 100 MiB hard ceiling for server install ZIP
VERSION_NAME_RE = re.compile(r"^[0-9]+(?:\.[0-9]+){1,3}(?:-[A-Za-z0-9._-]+)?$")


class OtaValidationError(ValueError):
    """Raised when uploaded APK metadata or content violates validation rules."""


class OtaConflictError(RuntimeError):
    """Raised when version_code conflicts with an existing release."""


class OtaNotFoundError(LookupError):
    """Raised when requested release does not exist."""


class OtaStorage:
    """Thread-safe SQLite + local disk storage for APK releases and update policy."""

    def __init__(
        self,
        data_dir: str | Path,
        public_base_url: str = "https://sdgen.pp.ua/ota",
        app_id: str = "ua.pp.sdgen.app",
        app_name: str = "SD-GEN016",
        max_releases: int = 15,
        public_keyring: dict[str, bytes] | None = None,
        require_server_signature: bool = False,
        require_web_signature: bool = False,
        expected_apk_cert_sha256: str = "",
    ) -> None:
        self.data_dir = Path(data_dir).resolve()
        self.apks_dir = self.data_dir / "apks"
        self.web_bundles_dir = (self.data_dir / "web_bundles").resolve()
        self.server_packages_dir = (self.data_dir / "server_packages").resolve()
        self.staging_dir = (self.data_dir / ".staging").resolve()
        self.db_path = self.data_dir / "ota.db"
        self.public_base_url = public_base_url.rstrip("/")
        self.app_id = app_id
        self.app_name = app_name
        self.max_releases = max(1, int(max_releases))
        self.public_keyring: dict[str, bytes] = dict(public_keyring or {})
        self.require_server_signature = bool(require_server_signature)
        self.require_web_signature = bool(require_web_signature)
        self.expected_apk_cert_sha256 = (expected_apk_cert_sha256 or "").strip().lower().replace(":", "")
        self._lock = threading.RLock()

        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.apks_dir.mkdir(parents=True, exist_ok=True)
        self.web_bundles_dir.mkdir(parents=True, exist_ok=True)
        self.server_packages_dir.mkdir(parents=True, exist_ok=True)
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS releases (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    version_code INTEGER NOT NULL UNIQUE,
                    version_name TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    stored_name TEXT NOT NULL,
                    file_size INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    changelog TEXT NOT NULL DEFAULT '',
                    is_mandatory INTEGER NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 0,
                    download_count INTEGER NOT NULL DEFAULT 0,
                    published_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS policy (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    min_supported_version_code INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS web_bundles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    web_build INTEGER NOT NULL UNIQUE,
                    version_name TEXT NOT NULL,
                    min_native_version_code INTEGER NOT NULL DEFAULT 0,
                    file_name TEXT NOT NULL,
                    stored_name TEXT NOT NULL,
                    file_size INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    changelog TEXT NOT NULL DEFAULT '',
                    is_mandatory INTEGER NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 0,
                    download_count INTEGER NOT NULL DEFAULT 0,
                    published_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS server_packages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    version_code INTEGER NOT NULL UNIQUE,
                    version_name TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    stored_name TEXT NOT NULL,
                    file_size INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    signature_ed25519 TEXT NOT NULL DEFAULT '',
                    changelog TEXT NOT NULL DEFAULT '',
                    is_active INTEGER NOT NULL DEFAULT 0,
                    download_count INTEGER NOT NULL DEFAULT 0,
                    published_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    action TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    version TEXT NOT NULL DEFAULT '',
                    outcome TEXT NOT NULL DEFAULT 'ok',
                    client_ip TEXT NOT NULL DEFAULT '',
                    detail TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS ci_reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'local',
                    status TEXT NOT NULL,
                    commit_sha TEXT NOT NULL DEFAULT '',
                    version_name TEXT NOT NULL DEFAULT '',
                    version_code INTEGER NOT NULL DEFAULT 0,
                    summary TEXT NOT NULL DEFAULT '',
                    checks_json TEXT NOT NULL DEFAULT '{}'
                );
                """
            )
            self._ensure_column(conn, "releases", "apk_cert_sha256", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "releases", "signature_verified", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "releases", "signature_status", "TEXT NOT NULL DEFAULT 'unknown'")

            self._ensure_column(conn, "web_bundles", "signature_ed25519", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "web_bundles", "key_id", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "web_bundles", "signed_manifest", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "web_bundles", "signature_verified", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "web_bundles", "signature_status", "TEXT NOT NULL DEFAULT 'unsigned'")

            self._ensure_column(conn, "server_packages", "signature_ed25519", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "server_packages", "key_id", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "server_packages", "signed_manifest", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "server_packages", "signature_verified", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "server_packages", "signature_status", "TEXT NOT NULL DEFAULT 'unsigned'")

            self._ensure_column(conn, "ci_reports", "report_json", "TEXT NOT NULL DEFAULT '{}'")
            self._ensure_column(conn, "ci_reports", "branch", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "ci_reports", "working_tree_clean", "INTEGER NOT NULL DEFAULT 1")
            self._ensure_column(conn, "ci_reports", "tests_total", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "ci_reports", "tests_passed", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "ci_reports", "tests_failed", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "ci_reports", "tests_skipped", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "ci_reports", "duration_seconds", "REAL NOT NULL DEFAULT 0")
            self._ensure_column(conn, "ci_reports", "runner", "TEXT NOT NULL DEFAULT 'local'")
            self._ensure_column(conn, "ci_reports", "report_version", "TEXT NOT NULL DEFAULT '1'")
            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute(
                """
                INSERT INTO policy (id, min_supported_version_code, updated_at)
                VALUES (1, 0, ?)
                ON CONFLICT(id) DO NOTHING
                """,
                (now_iso,),
            )

    @staticmethod
    def _ensure_column(conn: sqlite3.Connection, table: str, col: str, ddl: str) -> None:
        cols = {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if col not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

    def log_audit(
        self,
        *,
        action: str,
        channel: str,
        version: str = "",
        outcome: str = "ok",
        client_ip: str = "",
        detail: str = "",
    ) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_logs (created_at, action, channel, version, outcome, client_ip, detail)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (now_iso, action, channel, version, outcome, client_ip, detail[:500]),
            )

    def list_audit_logs(self, limit: int = 100) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 500))
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?",
                (safe_limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def save_ci_report(
        self,
        *,
        status: str,
        commit_sha: str = "",
        branch: str = "",
        version_name: str = "",
        version_code: int = 0,
        source: str = "local",
        summary: str = "",
        checks: dict[str, Any] | None = None,
        started_at: str = "",
        finished_at: str = "",
        duration_seconds: float = 0.0,
        working_tree_clean: bool = True,
        tests_total: int = 0,
        tests_passed: int = 0,
        tests_failed: int = 0,
        tests_skipped: int = 0,
        runner: str = "local",
        report_version: str = "1",
    ) -> dict[str, Any]:
        import json

        raw_status = str(status or "").strip().upper()
        norm_map = {"OK": "PASS", "ERROR": "FAIL", "PASS": "PASS", "FAIL": "FAIL", "UNKNOWN": "UNKNOWN", "WARNING": "UNKNOWN"}
        if raw_status not in norm_map:
            raise OtaValidationError("status має бути одним із: PASS, FAIL, UNKNOWN (або legacy OK, ERROR).")
        norm_status = norm_map[raw_status]
        now_iso = datetime.now(timezone.utc).isoformat()
        checks_obj = checks or {}
        checks_str = json.dumps(checks_obj, ensure_ascii=False)
        full_payload = {
            "report_version": str(report_version or "1")[:16],
            "status": norm_status,
            "commit_sha": (commit_sha or "").strip()[:40],
            "branch": (branch or "").strip()[:64],
            "version": (version_name or "").strip()[:32],
            "android_version_code": int(version_code or 0),
            "started_at": (started_at or now_iso)[:40],
            "finished_at": (finished_at or now_iso)[:40],
            "duration_seconds": round(float(duration_seconds or 0.0), 3),
            "working_tree_clean": bool(working_tree_clean),
            "tests_total": int(tests_total or 0),
            "tests_passed": int(tests_passed or 0),
            "tests_failed": int(tests_failed or 0),
            "tests_skipped": int(tests_skipped or 0),
            "runner": (runner or "local").strip()[:64],
            "summary": (summary or "").strip()[:500],
            "checks": checks_obj,
        }
        report_json_str = json.dumps(full_payload, ensure_ascii=False)
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO ci_reports (
                    created_at, source, status, commit_sha, branch, version_name, version_code,
                    summary, checks_json, report_json, working_tree_clean,
                    tests_total, tests_passed, tests_failed, tests_skipped,
                    duration_seconds, runner, report_version
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now_iso,
                    (source or "local").strip()[:32],
                    norm_status,
                    full_payload["commit_sha"],
                    full_payload["branch"],
                    full_payload["version"],
                    full_payload["android_version_code"],
                    full_payload["summary"],
                    checks_str,
                    report_json_str,
                    1 if working_tree_clean else 0,
                    full_payload["tests_total"],
                    full_payload["tests_passed"],
                    full_payload["tests_failed"],
                    full_payload["tests_skipped"],
                    full_payload["duration_seconds"],
                    full_payload["runner"],
                    full_payload["report_version"],
                ),
            )
            row_id = cur.lastrowid
            # Keep last 50 CI reports
            conn.execute(
                "DELETE FROM ci_reports WHERE id NOT IN (SELECT id FROM ci_reports ORDER BY id DESC LIMIT 50)"
            )
            row = conn.execute("SELECT * FROM ci_reports WHERE id = ?", (row_id,)).fetchone()
        return self._ci_row_to_dict(row)

    def get_latest_ci_report(self) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM ci_reports ORDER BY id DESC LIMIT 1").fetchone()
        return self._ci_row_to_dict(row) if row else None

    @staticmethod
    def _ci_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        import json

        keys = set(row.keys())
        try:
            checks = json.loads(str(row["checks_json"] or "{}"))
        except Exception:
            checks = {}
        try:
            extra = json.loads(str(row["report_json"] or "{}")) if "report_json" in keys else {}
        except Exception:
            extra = {}
        return {
            "id": int(row["id"]),
            "created_at": str(row["created_at"]),
            "source": str(row["source"]),
            "status": str(row["status"]),
            "commit_sha": str(row["commit_sha"]),
            "branch": str(row["branch"]) if "branch" in keys else str(extra.get("branch") or ""),
            "version_name": str(row["version_name"]),
            "version": str(row["version_name"]),
            "version_code": int(row["version_code"]),
            "android_version_code": int(row["version_code"]),
            "started_at": str(extra.get("started_at") or row["created_at"]),
            "finished_at": str(extra.get("finished_at") or row["created_at"]),
            "duration_seconds": float(row["duration_seconds"]) if "duration_seconds" in keys else float(extra.get("duration_seconds") or 0.0),
            "working_tree_clean": bool(row["working_tree_clean"]) if "working_tree_clean" in keys else bool(extra.get("working_tree_clean", True)),
            "tests_total": int(row["tests_total"]) if "tests_total" in keys else int(extra.get("tests_total") or 0),
            "tests_passed": int(row["tests_passed"]) if "tests_passed" in keys else int(extra.get("tests_passed") or 0),
            "tests_failed": int(row["tests_failed"]) if "tests_failed" in keys else int(extra.get("tests_failed") or 0),
            "tests_skipped": int(row["tests_skipped"]) if "tests_skipped" in keys else int(extra.get("tests_skipped") or 0),
            "runner": str(row["runner"]) if "runner" in keys else str(extra.get("runner") or "local"),
            "report_version": str(row["report_version"]) if "report_version" in keys else str(extra.get("report_version") or "1"),
            "summary": str(row["summary"]),
            "checks": checks,
        }

    def _get_min_supported(self, conn: sqlite3.Connection) -> int:
        row = conn.execute(
            "SELECT min_supported_version_code FROM policy WHERE id = 1"
        ).fetchone()
        return int(row["min_supported_version_code"]) if row else 0

    def _row_to_dict(self, row: sqlite3.Row, min_supported: int) -> dict[str, Any]:
        version_code = int(row["version_code"])
        version_name = str(row["version_name"])
        return {
            "app_id": self.app_id,
            "app_name": self.app_name,
            "has_release": True,
            "version_code": version_code,
            "version_name": version_name,
            "min_supported_version_code": min_supported,
            "is_mandatory": bool(row["is_mandatory"]),
            "is_active": bool(row["is_active"]),
            "file_name": str(row["file_name"]),
            "file_size": int(row["file_size"]),
            "sha256": str(row["sha256"]),
            "signature_ed25519": str(row["signature_ed25519"] or "") if "signature_ed25519" in row.keys() else "",
            "apk_cert_sha256": str(row["apk_cert_sha256"] or "") if "apk_cert_sha256" in row.keys() else "",
            "signature_verified": bool(row["signature_verified"]) if "signature_verified" in row.keys() else False,
            "signature_status": str(row["signature_status"] or "unknown") if "signature_status" in row.keys() else "unknown",
            "changelog": str(row["changelog"] or ""),
            "download_count": int(row["download_count"] or 0),
            "published_at": str(row["published_at"]),
            "download_url": f"{self.public_base_url}/download/latest.apk",
            "version_download_url": f"{self.public_base_url}/download/{version_code}.apk",
            "landing_url": f"{self.public_base_url}/",
        }

    def get_latest_manifest(self, current_code: int | None = None) -> dict[str, Any]:
        """Return latest active release metadata and update flags for the given client build."""
        with self._connect() as conn:
            min_supported = self._get_min_supported(conn)
            row = conn.execute(
                "SELECT * FROM releases WHERE is_active = 1 ORDER BY version_code DESC LIMIT 1"
            ).fetchone()
            if row is None:
                manifest: dict[str, Any] = {
                    "app_id": self.app_id,
                    "app_name": self.app_name,
                    "has_release": False,
                    "version_code": 0,
                    "version_name": "",
                    "min_supported_version_code": min_supported,
                    "is_mandatory": False,
                    "file_name": "",
                    "file_size": 0,
                    "sha256": "",
                    "changelog": "",
                    "download_url": f"{self.public_base_url}/download/latest.apk",
                    "landing_url": f"{self.public_base_url}/",
                    "published_at": None,
                }
                if current_code is not None:
                    manifest["update_available"] = False
                    manifest["force_update"] = False
                return manifest

            manifest = self._row_to_dict(row, min_supported)
            if current_code is not None:
                update_available = current_code < manifest["version_code"]
                force_update = update_available and (
                    current_code < min_supported or manifest["is_mandatory"]
                )
                manifest["update_available"] = update_available
                manifest["force_update"] = force_update
            return manifest

    def list_releases(self) -> dict[str, Any]:
        """List all releases ordered newest-first alongside current policy."""
        with self._connect() as conn:
            min_supported = self._get_min_supported(conn)
            rows = conn.execute(
                "SELECT * FROM releases ORDER BY version_code DESC"
            ).fetchall()
            return {
                "min_supported_version_code": min_supported,
                "releases": [self._row_to_dict(r, min_supported) for r in rows],
            }

    def save_release(
        self,
        file_stream: BinaryIO,
        version_code: int,
        version_name: str,
        changelog: str = "",
        is_mandatory: bool = False,
        min_supported_version_code: int | None = None,
        apk_cert_sha256: str = "",
        replace: bool = False,
    ) -> dict[str, Any]:
        """Validate, stream to disk, hash, store metadata, and prune old releases."""
        if version_code < 1:
            raise OtaValidationError("version_code має бути цілим числом >= 1.")
        clean_ver = (version_name or "").strip()
        if not VERSION_NAME_RE.match(clean_ver):
            raise OtaValidationError("Некоректний формат version_name (очікується напр. 5.6.3).")
        if min_supported_version_code is not None and min_supported_version_code < 0:
            raise OtaValidationError("min_supported_version_code не може бути від'ємним.")

        stored_name = f"sd-gen016-v{clean_ver}-b{version_code}.apk"
        public_file_name = f"sd-gen016-v{clean_ver}.apk"
        final_path = (self.apks_dir / stored_name).resolve()
        if final_path.parent != self.apks_dir:
            raise OtaValidationError("Неприпустиме ім'я файлу.")
        tmp_path = self.staging_dir / f".upload-apk-{uuid.uuid4().hex}-{version_code}.tmp"

        hasher = hashlib.sha256()
        total_bytes = 0
        first_chunk = True
        try:
            with open(tmp_path, "wb") as out_fp:
                while True:
                    chunk = file_stream.read(1024 * 1024)
                    if not chunk:
                        break
                    if first_chunk:
                        first_chunk = False
                        if len(chunk) < 4 or chunk[:4] != APK_ZIP_MAGIC:
                            raise OtaValidationError(
                                "Файл не є валідним APK/ZIP-архівом (відсутня сигнатура PK)."
                            )
                    total_bytes += len(chunk)
                    if total_bytes > MAX_APK_BYTES:
                        raise OtaValidationError(
                            f"Файл перевищує максимальний розмір {MAX_APK_BYTES // (1024 * 1024)} МБ."
                        )
                    hasher.update(chunk)
                    out_fp.write(chunk)

            if total_bytes < 1024:
                raise OtaValidationError("APK файл занадто малий або порожній.")

            try:
                with zipfile.ZipFile(tmp_path, "r") as zf:
                    if "AndroidManifest.xml" not in zf.namelist():
                        raise OtaValidationError(
                            "Архів APK не містить AndroidManifest.xml."
                        )
            except zipfile.BadZipFile as exc:
                raise OtaValidationError(
                    "Пошкоджений APK/ZIP-архів."
                ) from exc

            sha256_hex = hasher.hexdigest()
            client_cert = (apk_cert_sha256 or "").strip().lower().replace(":", "")
            binary_certs = extract_apk_signing_cert_sha256(str(tmp_path))

            if client_cert and binary_certs and client_cert not in binary_certs:
                raise OtaValidationError(
                    "Переданий клієнтом apk_cert_sha256 не збігається із сертифікатом усередині APK!"
                )

            if self.expected_apk_cert_sha256:
                if not binary_certs:
                    raise OtaValidationError(
                        "APK не містить валідного сертифіката підпису (v1/v2/v3) у бінарному файлі."
                    )
                if self.expected_apk_cert_sha256 not in binary_certs:
                    raise OtaValidationError(
                        "Сертифікат підпису всередині APK не збігається з OTA_EXPECTED_APK_CERT_SHA256."
                    )
                clean_cert = self.expected_apk_cert_sha256
                apk_sig_verified = 1
                apk_sig_status = "verified"
            elif binary_certs:
                clean_cert = binary_certs[0]
                apk_sig_verified = 1
                apk_sig_status = "verified"
            else:
                if client_cert:
                    raise OtaValidationError(
                        "Неможливо підтвердити переданий apk_cert_sha256: APK не містить сертифіката підпису."
                    )
                clean_cert = ""
                apk_sig_verified = 0
                apk_sig_status = "unknown"
            now_iso = datetime.now(timezone.utc).isoformat()

            with self._lock:
                pruned_to_remove: list[str] = []
                old_stored_to_remove: str | None = None
                with self._connect() as conn:
                    existing = conn.execute(
                        "SELECT version_code, stored_name FROM releases WHERE version_code = ?",
                        (version_code,),
                    ).fetchone()
                    max_row = conn.execute(
                        "SELECT COALESCE(MAX(version_code), 0) AS max_code FROM releases"
                    ).fetchone()
                    max_code = int(max_row["max_code"]) if max_row else 0

                    if not replace and version_code <= max_code:
                        raise OtaConflictError(
                            f"version_code={version_code} має бути строго більшим за поточний максимум ({max_code})."
                        )

                    if existing and existing["stored_name"] != stored_name:
                        old_stored_to_remove = str(existing["stored_name"])

                    conn.execute("UPDATE releases SET is_active = 0")
                    if existing:
                        conn.execute(
                            """
                            UPDATE releases
                            SET version_name = ?, file_name = ?, stored_name = ?,
                                file_size = ?, sha256 = ?, apk_cert_sha256 = ?,
                                signature_verified = ?, signature_status = ?, changelog = ?,
                                is_mandatory = ?, is_active = 1, published_at = ?
                            WHERE version_code = ?
                            """,
                            (
                                clean_ver,
                                public_file_name,
                                stored_name,
                                total_bytes,
                                sha256_hex,
                                clean_cert,
                                apk_sig_verified,
                                apk_sig_status,
                                (changelog or "").strip(),
                                1 if is_mandatory else 0,
                                now_iso,
                                version_code,
                            ),
                        )
                    else:
                        conn.execute(
                            """
                            INSERT INTO releases (
                                version_code, version_name, file_name, stored_name,
                                file_size, sha256, apk_cert_sha256, signature_verified, signature_status,
                                changelog, is_mandatory, is_active, download_count, published_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?)
                            """,
                            (
                                version_code,
                                clean_ver,
                                public_file_name,
                                stored_name,
                                total_bytes,
                                sha256_hex,
                                clean_cert,
                                apk_sig_verified,
                                apk_sig_status,
                                (changelog or "").strip(),
                                1 if is_mandatory else 0,
                                now_iso,
                            ),
                        )

                    if min_supported_version_code is not None:
                        conn.execute(
                            "UPDATE policy SET min_supported_version_code = ?, updated_at = ? WHERE id = 1",
                            (int(min_supported_version_code), now_iso),
                        )

                    pruned_to_remove = self._prune_old_releases(conn)
                    min_supported = self._get_min_supported(conn)
                    saved = conn.execute(
                        "SELECT * FROM releases WHERE version_code = ?",
                        (version_code,),
                    ).fetchone()
                    os.replace(tmp_path, final_path)

                if old_stored_to_remove:
                    self._safe_unlink(self.apks_dir / old_stored_to_remove)
                for pruned_name in pruned_to_remove:
                    self._safe_unlink(self.apks_dir / pruned_name)

            return self._row_to_dict(saved, min_supported)
        except Exception:
            self._safe_unlink(tmp_path)
            raise

    def _prune_old_releases(self, conn: sqlite3.Connection) -> list[str]:
        rows = conn.execute(
            "SELECT version_code, stored_name, is_active FROM releases ORDER BY version_code DESC"
        ).fetchall()
        if len(rows) <= self.max_releases:
            return []
        removed_names: list[str] = []
        for row in rows[self.max_releases :]:
            if int(row["is_active"]) == 1:
                continue
            conn.execute(
                "DELETE FROM releases WHERE version_code = ?",
                (int(row["version_code"]),),
            )
            removed_names.append(str(row["stored_name"]))
        return removed_names

    def _safe_unlink(self, path: Path) -> None:
        try:
            resolved = path.resolve()
            allowed_parents = (
                self.apks_dir,
                self.web_bundles_dir,
                self.server_packages_dir,
                self.staging_dir,
            )
            if resolved.parent in allowed_parents and resolved.exists():
                resolved.unlink()
        except OSError:
            pass

    def get_release_for_download(self, version_code: int | None = None) -> tuple[Path, dict[str, Any]]:
        """Resolve APK file path on disk for active release or explicit version_code."""
        with self._connect() as conn:
            min_supported = self._get_min_supported(conn)
            if version_code is None:
                row = conn.execute(
                    "SELECT * FROM releases WHERE is_active = 1 ORDER BY version_code DESC LIMIT 1"
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM releases WHERE version_code = ?",
                    (version_code,),
                ).fetchone()
            if row is None:
                raise OtaNotFoundError("Реліз APK не знайдено.")
            apk_path = (self.apks_dir / os.path.basename(str(row["stored_name"]))).resolve()
            if apk_path.parent != self.apks_dir or not apk_path.is_file():
                raise OtaNotFoundError("Файл APK відсутній на диску сервера.")
            conn.execute(
                "UPDATE releases SET download_count = download_count + 1 WHERE version_code = ?",
                (int(row["version_code"]),),
            )
            return apk_path, self._row_to_dict(row, min_supported)

    def update_policy(
        self,
        min_supported_version_code: int | None = None,
        active_version_code: int | None = None,
        is_mandatory: bool | None = None,
        changelog: str | None = None,
    ) -> dict[str, Any]:
        """Update minimum supported build version, switch active release (rollback), or update flags."""
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            if active_version_code is not None:
                target = conn.execute(
                    "SELECT version_code FROM releases WHERE version_code = ?",
                    (active_version_code,),
                ).fetchone()
                if target is None:
                    raise OtaNotFoundError(f"Реліз build {active_version_code} не знайдено.")
                conn.execute("UPDATE releases SET is_active = 0")
                conn.execute(
                    "UPDATE releases SET is_active = 1 WHERE version_code = ?",
                    (active_version_code,),
                )

            if min_supported_version_code is not None:
                if min_supported_version_code < 0:
                    raise OtaValidationError("min_supported_version_code не може бути від'ємним.")
                conn.execute(
                    "UPDATE policy SET min_supported_version_code = ?, updated_at = ? WHERE id = 1",
                    (int(min_supported_version_code), now_iso),
                )

            if is_mandatory is not None or changelog is not None:
                active = conn.execute(
                    "SELECT version_code FROM releases WHERE is_active = 1 LIMIT 1"
                ).fetchone()
                if active is not None:
                    if is_mandatory is not None:
                        conn.execute(
                            "UPDATE releases SET is_mandatory = ? WHERE version_code = ?",
                            (1 if is_mandatory else 0, int(active["version_code"])),
                        )
                    if changelog is not None:
                        conn.execute(
                            "UPDATE releases SET changelog = ? WHERE version_code = ?",
                            (changelog.strip(), int(active["version_code"])),
                        )

        return self.get_latest_manifest()

    def delete_release(self, version_code: int) -> None:
        """Delete a release by version_code (refuses deleting active release when others exist)."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT stored_name, is_active FROM releases WHERE version_code = ?",
                (version_code,),
            ).fetchone()
            if row is None:
                raise OtaNotFoundError(f"Реліз build {version_code} не знайдено.")
            total = conn.execute("SELECT COUNT(*) AS cnt FROM releases").fetchone()["cnt"]
            if int(row["is_active"]) == 1 and int(total) > 1:
                raise OtaConflictError(
                    "Спочатку активуйте інший реліз (rollback), перш ніж видаляти поточний активний."
                )
            conn.execute("DELETE FROM releases WHERE version_code = ?", (version_code,))
            stored_name = str(row["stored_name"])
        self._safe_unlink(self.apks_dir / stored_name)

    # ------------------------------------------------------------------
    # Web-Bundle OTA (Capacitor ZIP bundles for silent JS/HTML/CSS OTA)
    # ------------------------------------------------------------------

    def _web_row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        web_build = int(row["web_build"])
        return {
            "app_id": self.app_id,
            "app_name": self.app_name,
            "has_web_bundle": True,
            "web_build": web_build,
            "version_name": str(row["version_name"]),
            "min_native_version_code": int(row["min_native_version_code"] or 0),
            "is_mandatory": bool(row["is_mandatory"]),
            "is_active": bool(row["is_active"]),
            "file_name": str(row["file_name"]),
            "file_size": int(row["file_size"]),
            "sha256": str(row["sha256"]),
            "signature_ed25519": str(row["signature_ed25519"] or "") if "signature_ed25519" in row.keys() else "",
            "key_id": str(row["key_id"] or "") if "key_id" in row.keys() else "",
            "signed_manifest": str(row["signed_manifest"] or "") if "signed_manifest" in row.keys() else "",
            "signature_verified": bool(row["signature_verified"]) if "signature_verified" in row.keys() else False,
            "signature_status": str(row["signature_status"] or "unsigned") if "signature_status" in row.keys() else "unsigned",
            "changelog": str(row["changelog"] or ""),
            "download_count": int(row["download_count"] or 0),
            "published_at": str(row["published_at"]),
            "download_url": f"{self.public_base_url}/download/web/latest.zip",
            "version_download_url": f"{self.public_base_url}/download/web/{web_build}.zip",
            "landing_url": f"{self.public_base_url}/",
        }

    def get_latest_web_manifest(
        self,
        current_native_code: int | None = None,
        current_web_build: int | None = None,
    ) -> dict[str, Any]:
        """Return latest active Web-OTA bundle + native APK compatibility summary."""
        apk_manifest = self.get_latest_manifest(current_code=current_native_code)
        native_summary = {
            "has_release": bool(apk_manifest.get("has_release")),
            "version_code": int(apk_manifest.get("version_code") or 0),
            "version_name": str(apk_manifest.get("version_name") or ""),
            "min_supported_version_code": int(apk_manifest.get("min_supported_version_code") or 0),
            "is_mandatory": bool(apk_manifest.get("is_mandatory")),
            "changelog": str(apk_manifest.get("changelog") or ""),
            "landing_url": str(apk_manifest.get("landing_url") or f"{self.public_base_url}/"),
            "download_url": str(apk_manifest.get("download_url") or f"{self.public_base_url}/download/latest.apk"),
            "update_available": bool(apk_manifest.get("update_available", False)),
            "force_update": bool(apk_manifest.get("force_update", False)),
        }

        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM web_bundles WHERE is_active = 1 ORDER BY web_build DESC LIMIT 1"
            ).fetchone()

        if row is None:
            manifest: dict[str, Any] = {
                "app_id": self.app_id,
                "app_name": self.app_name,
                "has_web_bundle": False,
                "web_build": 0,
                "version_name": "",
                "min_native_version_code": 0,
                "is_mandatory": False,
                "file_name": "",
                "file_size": 0,
                "sha256": "",
                "signature_ed25519": "",
                "changelog": "",
                "download_url": f"{self.public_base_url}/download/web/latest.zip",
                "landing_url": f"{self.public_base_url}/",
                "published_at": None,
                "native": native_summary,
            }
            if current_native_code is not None or current_web_build is not None:
                manifest["web_update_available"] = False
                manifest["web_force_update"] = False
                manifest["native_update_required"] = bool(native_summary["force_update"])
            return manifest

        manifest = self._web_row_to_dict(row)
        manifest["native"] = native_summary

        if current_native_code is not None or current_web_build is not None:
            native_code = int(current_native_code or 0)
            eff_web = max(native_code, int(current_web_build or 0))
            req_native = max(
                int(native_summary["min_supported_version_code"]),
                int(manifest["min_native_version_code"]),
            )
            native_required = native_code < req_native or bool(native_summary["force_update"])
            web_available = (not native_required) and (eff_web < int(manifest["web_build"]))
            manifest["native_update_required"] = native_required
            manifest["web_update_available"] = web_available
            manifest["web_force_update"] = bool(web_available and manifest["is_mandatory"])
            if native_required:
                manifest["native"]["update_available"] = True
                manifest["native"]["force_update"] = True

        return manifest

    def list_web_bundles(self) -> dict[str, Any]:
        """List all Web-OTA bundles ordered newest-first."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM web_bundles ORDER BY web_build DESC"
            ).fetchall()
            return {"bundles": [self._web_row_to_dict(r) for r in rows]}

    def save_web_bundle(
        self,
        file_stream: BinaryIO,
        web_build: int,
        version_name: str,
        min_native_version_code: int = 0,
        changelog: str = "",
        is_mandatory: bool = False,
        signature_ed25519: str = "",
        key_id: str = "",
        signed_manifest: str = "",
        replace: bool = False,
    ) -> dict[str, Any]:
        """Validate Web-OTA ZIP bundle, compute SHA-256, verify Ed25519 if provided/required, store on disk and activate."""
        if web_build < 1:
            raise OtaValidationError("web_build має бути цілим числом >= 1.")
        clean_ver = (version_name or "").strip()
        if not VERSION_NAME_RE.match(clean_ver):
            raise OtaValidationError("Некоректний формат version_name (очікується напр. 5.8.1).")
        if min_native_version_code < 0:
            raise OtaValidationError("min_native_version_code не може бути від'ємним.")

        stored_name = f"sd-gen016-web-v{clean_ver}-b{web_build}.zip"
        public_file_name = f"sd-gen016-web-v{clean_ver}.zip"
        final_path = (self.web_bundles_dir / stored_name).resolve()
        if final_path.parent != self.web_bundles_dir:
            raise OtaValidationError("Неприпустиме ім'я файлу.")
        tmp_path = self.staging_dir / f".upload-web-{uuid.uuid4().hex}-{web_build}.tmp"

        hasher = hashlib.sha256()
        total_bytes = 0
        first_chunk = True
        try:
            with open(tmp_path, "wb") as out_fp:
                while True:
                    chunk = file_stream.read(1024 * 1024)
                    if not chunk:
                        break
                    if first_chunk:
                        first_chunk = False
                        if len(chunk) < 4 or chunk[:4] != APK_ZIP_MAGIC:
                            raise OtaValidationError("Файл не є валідним ZIP-архівом (відсутня сигнатура PK).")
                    total_bytes += len(chunk)
                    if total_bytes > MAX_WEB_BUNDLE_BYTES:
                        raise OtaValidationError(
                            f"Web-бандл перевищує максимальний розмір {MAX_WEB_BUNDLE_BYTES // (1024 * 1024)} МБ."
                        )
                    hasher.update(chunk)
                    out_fp.write(chunk)

            if total_bytes < 128:
                raise OtaValidationError("ZIP-архів Web-бандлу занадто малий або порожній.")

            try:
                with zipfile.ZipFile(tmp_path, "r") as zf:
                    names = zf.namelist()
                    if "index.html" not in names:
                        raise OtaValidationError("Web-бандл ZIP повинен містити index.html у корені.")
                    for entry_name in names:
                        norm = entry_name.replace("\\", "/")
                        if norm.startswith("/") or ".." in norm.split("/") or (len(norm) > 1 and norm[1] == ":"):
                            raise OtaValidationError(f"Небезпечний шлях у ZIP-архіві: {entry_name}")
            except zipfile.BadZipFile as exc:
                raise OtaValidationError("Пошкоджений ZIP-архів Web-бандлу.") from exc

            sha256_hex = hasher.hexdigest()
            try:
                ver_res = verify_package_signature(
                    file_path=str(tmp_path),
                    expected_channel="web",
                    expected_version_name=clean_ver,
                    expected_version_code=web_build,
                    expected_sha256=sha256_hex,
                    expected_file_size=total_bytes,
                    expected_min_native=int(min_native_version_code),
                    signature_b64=signature_ed25519,
                    key_id=key_id,
                    signed_manifest_json=signed_manifest,
                    keyring=self.public_keyring,
                    require_signature=self.require_web_signature,
                )
            except SignatureVerificationError as exc:
                raise OtaValidationError(str(exc)) from exc
            now_iso = datetime.now(timezone.utc).isoformat()

            with self._lock:
                pruned_to_remove: list[str] = []
                old_stored_to_remove: str | None = None
                with self._connect() as conn:
                    existing = conn.execute(
                        "SELECT web_build, stored_name FROM web_bundles WHERE web_build = ?",
                        (web_build,),
                    ).fetchone()
                    max_row = conn.execute(
                        "SELECT COALESCE(MAX(web_build), 0) AS max_build FROM web_bundles"
                    ).fetchone()
                    max_build = int(max_row["max_build"]) if max_row else 0

                    if not replace and web_build <= max_build:
                        raise OtaConflictError(
                            f"web_build={web_build} має бути строго більшим за поточний максимум ({max_build})."
                        )

                    if existing and existing["stored_name"] != stored_name:
                        old_stored_to_remove = str(existing["stored_name"])

                    conn.execute("UPDATE web_bundles SET is_active = 0")
                    if existing:
                        conn.execute(
                            """
                            UPDATE web_bundles
                            SET version_name = ?, min_native_version_code = ?, file_name = ?, stored_name = ?,
                                file_size = ?, sha256 = ?, signature_ed25519 = ?, key_id = ?,
                                signed_manifest = ?, signature_verified = ?, signature_status = ?,
                                changelog = ?, is_mandatory = ?, is_active = 1, published_at = ?
                            WHERE web_build = ?
                            """,
                            (
                                clean_ver,
                                int(min_native_version_code),
                                public_file_name,
                                stored_name,
                                total_bytes,
                                sha256_hex,
                                (signature_ed25519 or "").strip(),
                                ver_res.key_id,
                                (signed_manifest or "").strip(),
                                1 if ver_res.verified else 0,
                                ver_res.status,
                                (changelog or "").strip(),
                                1 if is_mandatory else 0,
                                now_iso,
                                web_build,
                            ),
                        )
                    else:
                        conn.execute(
                            """
                            INSERT INTO web_bundles (
                                web_build, version_name, min_native_version_code, file_name, stored_name,
                                file_size, sha256, signature_ed25519, key_id, signed_manifest,
                                signature_verified, signature_status, changelog, is_mandatory,
                                is_active, download_count, published_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?)
                            """,
                            (
                                web_build,
                                clean_ver,
                                int(min_native_version_code),
                                public_file_name,
                                stored_name,
                                total_bytes,
                                sha256_hex,
                                (signature_ed25519 or "").strip(),
                                ver_res.key_id,
                                (signed_manifest or "").strip(),
                                1 if ver_res.verified else 0,
                                ver_res.status,
                                (changelog or "").strip(),
                                1 if is_mandatory else 0,
                                now_iso,
                            ),
                        )

                    pruned_to_remove = self._prune_old_web_bundles(conn)
                    saved = conn.execute(
                        "SELECT * FROM web_bundles WHERE web_build = ?",
                        (web_build,),
                    ).fetchone()
                    os.replace(tmp_path, final_path)

                if old_stored_to_remove:
                    self._safe_unlink(self.web_bundles_dir / old_stored_to_remove)
                for pruned_name in pruned_to_remove:
                    self._safe_unlink(self.web_bundles_dir / pruned_name)

            return self._web_row_to_dict(saved)
        except Exception:
            self._safe_unlink(tmp_path)
            raise

    def _prune_old_web_bundles(self, conn: sqlite3.Connection) -> list[str]:
        rows = conn.execute(
            "SELECT web_build, stored_name, is_active FROM web_bundles ORDER BY web_build DESC"
        ).fetchall()
        if len(rows) <= self.max_releases:
            return []
        removed_names: list[str] = []
        for row in rows[self.max_releases :]:
            if int(row["is_active"]) == 1:
                continue
            conn.execute(
                "DELETE FROM web_bundles WHERE web_build = ?",
                (int(row["web_build"]),),
            )
            removed_names.append(str(row["stored_name"]))
        return removed_names

    def get_web_bundle_for_download(self, web_build: int | None = None) -> tuple[Path, dict[str, Any]]:
        """Resolve Web-OTA ZIP file path on disk for active bundle or explicit web_build."""
        with self._connect() as conn:
            if web_build is None:
                row = conn.execute(
                    "SELECT * FROM web_bundles WHERE is_active = 1 ORDER BY web_build DESC LIMIT 1"
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM web_bundles WHERE web_build = ?",
                    (web_build,),
                ).fetchone()
            if row is None:
                raise OtaNotFoundError("Web-OTA бандл не знайдено.")
            bundle_path = (self.web_bundles_dir / os.path.basename(str(row["stored_name"]))).resolve()
            if bundle_path.parent != self.web_bundles_dir or not bundle_path.is_file():
                raise OtaNotFoundError("Файл Web-OTA бандлу відсутній на диску сервера.")
            conn.execute(
                "UPDATE web_bundles SET download_count = download_count + 1 WHERE web_build = ?",
                (int(row["web_build"]),),
            )
            return bundle_path, self._web_row_to_dict(row)

    def update_web_policy(
        self,
        active_web_build: int | None = None,
        is_mandatory: bool | None = None,
        min_native_version_code: int | None = None,
        changelog: str | None = None,
    ) -> dict[str, Any]:
        """Switch active Web-OTA bundle (rollback) or update flags on active bundle."""
        with self._connect() as conn:
            if active_web_build is not None:
                target = conn.execute(
                    "SELECT web_build FROM web_bundles WHERE web_build = ?",
                    (active_web_build,),
                ).fetchone()
                if target is None:
                    raise OtaNotFoundError(f"Web-OTA бандл build {active_web_build} не знайдено.")
                conn.execute("UPDATE web_bundles SET is_active = 0")
                conn.execute(
                    "UPDATE web_bundles SET is_active = 1 WHERE web_build = ?",
                    (active_web_build,),
                )

            if is_mandatory is not None or min_native_version_code is not None or changelog is not None:
                active = conn.execute(
                    "SELECT web_build FROM web_bundles WHERE is_active = 1 LIMIT 1"
                ).fetchone()
                if active is not None:
                    active_id = int(active["web_build"])
                    if is_mandatory is not None:
                        conn.execute(
                            "UPDATE web_bundles SET is_mandatory = ? WHERE web_build = ?",
                            (1 if is_mandatory else 0, active_id),
                        )
                    if min_native_version_code is not None:
                        if min_native_version_code < 0:
                            raise OtaValidationError("min_native_version_code не може бути від'ємним.")
                        conn.execute(
                            "UPDATE web_bundles SET min_native_version_code = ? WHERE web_build = ?",
                            (int(min_native_version_code), active_id),
                        )
                    if changelog is not None:
                        conn.execute(
                            "UPDATE web_bundles SET changelog = ? WHERE web_build = ?",
                            (changelog.strip(), active_id),
                        )

        return self.get_latest_web_manifest()

    def delete_web_bundle(self, web_build: int) -> None:
        """Delete a Web-OTA bundle (refuses deleting active bundle when others exist)."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT stored_name, is_active FROM web_bundles WHERE web_build = ?",
                (web_build,),
            ).fetchone()
            if row is None:
                raise OtaNotFoundError(f"Web-OTA бандл build {web_build} не знайдено.")
            total = conn.execute("SELECT COUNT(*) AS cnt FROM web_bundles").fetchone()["cnt"]
            if int(row["is_active"]) == 1 and int(total) > 1:
                raise OtaConflictError(
                    "Спочатку активуйте інший Web-OTA бандл (rollback), перш ніж видаляти поточний."
                )
            conn.execute("DELETE FROM web_bundles WHERE web_build = ?", (web_build,))
            stored_name = str(row["stored_name"])
        self._safe_unlink(self.web_bundles_dir / stored_name)

    # ------------------------------------------------------------------
    # Server Install ZIP Packages Storage (`server_packages`)
    # ------------------------------------------------------------------

    def _server_row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        version_code = int(row["version_code"])
        return {
            "app_id": self.app_id,
            "app_name": self.app_name,
            "has_server_package": True,
            "version_code": version_code,
            "version_name": str(row["version_name"]),
            "is_active": bool(row["is_active"]),
            "file_name": str(row["file_name"]),
            "file_size": int(row["file_size"]),
            "sha256": str(row["sha256"]),
            "signature_ed25519": str(row["signature_ed25519"] or "") if "signature_ed25519" in row.keys() else "",
            "key_id": str(row["key_id"] or "") if "key_id" in row.keys() else "",
            "signed_manifest": str(row["signed_manifest"] or "") if "signed_manifest" in row.keys() else "",
            "signature_verified": bool(row["signature_verified"]) if "signature_verified" in row.keys() else False,
            "signature_status": str(row["signature_status"] or "unsigned") if "signature_status" in row.keys() else "unsigned",
            "changelog": str(row["changelog"] or ""),
            "download_count": int(row["download_count"] or 0),
            "published_at": str(row["published_at"]),
            "download_url": f"{self.public_base_url}/download/server/latest.zip",
            "version_download_url": f"{self.public_base_url}/download/server/{version_code}.zip",
            "landing_url": f"{self.public_base_url}/",
        }

    def get_latest_server_manifest(self) -> dict[str, Any]:
        """Return latest active server install ZIP package metadata."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM server_packages WHERE is_active = 1 ORDER BY version_code DESC LIMIT 1"
            ).fetchone()
        if row is None:
            return {
                "app_id": self.app_id,
                "app_name": self.app_name,
                "has_server_package": False,
                "version_code": 0,
                "version_name": "",
                "is_active": False,
                "file_name": "",
                "file_size": 0,
                "sha256": "",
                "signature_ed25519": "",
                "changelog": "",
                "download_count": 0,
                "published_at": None,
                "download_url": f"{self.public_base_url}/download/server/latest.zip",
                "landing_url": f"{self.public_base_url}/",
            }
        return self._server_row_to_dict(row)

    def list_server_packages(self, limit: int | None = None) -> dict[str, Any]:
        """List server install ZIP packages ordered newest-first."""
        with self._connect() as conn:
            if limit is not None and limit > 0:
                rows = conn.execute(
                    "SELECT * FROM server_packages ORDER BY version_code DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM server_packages ORDER BY version_code DESC"
                ).fetchall()
            return {"packages": [self._server_row_to_dict(r) for r in rows]}

    def save_server_package(
        self,
        file_stream: BinaryIO,
        version_code: int,
        version_name: str,
        changelog: str = "",
        signature_ed25519: str = "",
        key_id: str = "",
        signed_manifest: str = "",
        replace: bool = False,
    ) -> dict[str, Any]:
        """Validate server distribution ZIP archive, compute SHA-256, verify Ed25519 signature, store on disk and activate."""
        if version_code < 1:
            raise OtaValidationError("version_code має бути цілим числом >= 1.")
        clean_ver = (version_name or "").strip()
        if not VERSION_NAME_RE.match(clean_ver):
            raise OtaValidationError("Некоректний формат version_name (очікується напр. 5.9.1).")

        stored_name = f"sd-gen016-server-v{clean_ver}-b{version_code}.zip"
        public_file_name = f"sd-gen016-v{clean_ver}-install.zip"
        final_path = (self.server_packages_dir / stored_name).resolve()
        if final_path.parent != self.server_packages_dir:
            raise OtaValidationError("Неприпустиме ім'я файлу.")
        tmp_path = self.staging_dir / f".upload-server-{uuid.uuid4().hex}-{version_code}.tmp"

        hasher = hashlib.sha256()
        total_bytes = 0
        first_chunk = True
        try:
            with open(tmp_path, "wb") as out_fp:
                while True:
                    chunk = file_stream.read(1024 * 1024)
                    if not chunk:
                        break
                    if first_chunk:
                        first_chunk = False
                        if len(chunk) < 4 or chunk[:4] != APK_ZIP_MAGIC:
                            raise OtaValidationError("Файл не є валідним ZIP-архівом (відсутня сигнатура PK).")
                    total_bytes += len(chunk)
                    if total_bytes > MAX_SERVER_PACKAGE_BYTES:
                        raise OtaValidationError(
                            f"Інсталяційний ZIP перевищує максимальний розмір {MAX_SERVER_PACKAGE_BYTES // (1024 * 1024)} МБ."
                        )
                    hasher.update(chunk)
                    out_fp.write(chunk)

            if total_bytes < 512:
                raise OtaValidationError("Інсталяційний ZIP-архів занадто малий або порожній.")

            try:
                with zipfile.ZipFile(tmp_path, "r") as zf:
                    names = zf.namelist()
                    has_app_marker = False
                    for entry_name in names:
                        norm = entry_name.replace("\\", "/")
                        if norm.startswith("/") or ".." in norm.split("/") or (len(norm) > 1 and norm[1] == ":"):
                            raise OtaValidationError(f"Небезпечний шлях у ZIP-архіві: {entry_name}")
                        if norm.endswith("backend/app/main.py") or norm.endswith("docker-compose.yml"):
                            has_app_marker = True
                    if not has_app_marker:
                        raise OtaValidationError(
                            "Архів не схожий на інсталяційний пакет SD-GEN016 (відсутні backend/app/main.py або docker-compose.yml)."
                        )
            except zipfile.BadZipFile as exc:
                raise OtaValidationError("Пошкоджений інсталяційний ZIP-архів.") from exc

            sha256_hex = hasher.hexdigest()
            try:
                ver_res = verify_package_signature(
                    file_path=str(tmp_path),
                    expected_channel="server",
                    expected_version_name=clean_ver,
                    expected_version_code=version_code,
                    expected_sha256=sha256_hex,
                    expected_file_size=total_bytes,
                    signature_b64=signature_ed25519,
                    key_id=key_id,
                    signed_manifest_json=signed_manifest,
                    keyring=self.public_keyring,
                    require_signature=self.require_server_signature,
                )
            except SignatureVerificationError as exc:
                raise OtaValidationError(str(exc)) from exc
            now_iso = datetime.now(timezone.utc).isoformat()

            with self._lock:
                pruned_to_remove: list[str] = []
                old_stored_to_remove: str | None = None
                with self._connect() as conn:
                    existing = conn.execute(
                        "SELECT version_code, stored_name FROM server_packages WHERE version_code = ?",
                        (version_code,),
                    ).fetchone()
                    max_row = conn.execute(
                        "SELECT COALESCE(MAX(version_code), 0) AS max_code FROM server_packages"
                    ).fetchone()
                    max_code = int(max_row["max_code"]) if max_row else 0

                    if not replace and version_code <= max_code:
                        raise OtaConflictError(
                            f"version_code={version_code} має бути строго більшим за поточний максимум ({max_code})."
                        )

                    if existing and existing["stored_name"] != stored_name:
                        old_stored_to_remove = str(existing["stored_name"])

                    conn.execute("UPDATE server_packages SET is_active = 0")
                    if existing:
                        conn.execute(
                            """
                            UPDATE server_packages
                            SET version_name = ?, file_name = ?, stored_name = ?,
                                file_size = ?, sha256 = ?, signature_ed25519 = ?, key_id = ?,
                                signed_manifest = ?, signature_verified = ?, signature_status = ?,
                                changelog = ?, is_active = 1, published_at = ?
                            WHERE version_code = ?
                            """,
                            (
                                clean_ver,
                                public_file_name,
                                stored_name,
                                total_bytes,
                                sha256_hex,
                                (signature_ed25519 or "").strip(),
                                ver_res.key_id,
                                (signed_manifest or "").strip(),
                                1 if ver_res.verified else 0,
                                ver_res.status,
                                (changelog or "").strip(),
                                now_iso,
                                version_code,
                            ),
                        )
                    else:
                        conn.execute(
                            """
                            INSERT INTO server_packages (
                                version_code, version_name, file_name, stored_name,
                                file_size, sha256, signature_ed25519, key_id, signed_manifest,
                                signature_verified, signature_status, changelog, is_active, download_count, published_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?)
                            """,
                            (
                                version_code,
                                clean_ver,
                                public_file_name,
                                stored_name,
                                total_bytes,
                                sha256_hex,
                                (signature_ed25519 or "").strip(),
                                ver_res.key_id,
                                (signed_manifest or "").strip(),
                                1 if ver_res.verified else 0,
                                ver_res.status,
                                (changelog or "").strip(),
                                now_iso,
                            ),
                        )

                    pruned_to_remove = self._prune_old_server_packages(conn)
                    saved = conn.execute(
                        "SELECT * FROM server_packages WHERE version_code = ?",
                        (version_code,),
                    ).fetchone()
                    os.replace(tmp_path, final_path)

                if old_stored_to_remove:
                    self._safe_unlink(self.server_packages_dir / old_stored_to_remove)
                for pruned_name in pruned_to_remove:
                    self._safe_unlink(self.server_packages_dir / pruned_name)

            return self._server_row_to_dict(saved)
        except Exception:
            self._safe_unlink(tmp_path)
            raise

    def _prune_old_server_packages(self, conn: sqlite3.Connection) -> list[str]:
        rows = conn.execute(
            "SELECT version_code, stored_name, is_active FROM server_packages ORDER BY version_code DESC"
        ).fetchall()
        if len(rows) <= self.max_releases:
            return []
        removed_names: list[str] = []
        for row in rows[self.max_releases :]:
            if int(row["is_active"]) == 1:
                continue
            conn.execute(
                "DELETE FROM server_packages WHERE version_code = ?",
                (int(row["version_code"]),),
            )
            removed_names.append(str(row["stored_name"]))
        return removed_names

    def get_server_package_for_download(self, version_code: int | None = None) -> tuple[Path, dict[str, Any]]:
        """Resolve server install ZIP file path on disk for active release or explicit version_code."""
        with self._connect() as conn:
            if version_code is None:
                row = conn.execute(
                    "SELECT * FROM server_packages WHERE is_active = 1 ORDER BY version_code DESC LIMIT 1"
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM server_packages WHERE version_code = ?",
                    (version_code,),
                ).fetchone()
            if row is None:
                raise OtaNotFoundError("Серверний інсталяційний ZIP-пакет не знайдено.")
            pkg_path = (self.server_packages_dir / os.path.basename(str(row["stored_name"]))).resolve()
            if pkg_path.parent != self.server_packages_dir or not pkg_path.is_file():
                raise OtaNotFoundError("Файл інсталяційного пакета відсутній на диску сервера.")
            conn.execute(
                "UPDATE server_packages SET download_count = download_count + 1 WHERE version_code = ?",
                (int(row["version_code"]),),
            )
            return pkg_path, self._server_row_to_dict(row)

    def update_server_policy(
        self,
        active_version_code: int | None = None,
        changelog: str | None = None,
    ) -> dict[str, Any]:
        """Switch active server install package or update changelog on active package."""
        with self._connect() as conn:
            if active_version_code is not None:
                target = conn.execute(
                    "SELECT version_code FROM server_packages WHERE version_code = ?",
                    (active_version_code,),
                ).fetchone()
                if target is None:
                    raise OtaNotFoundError(f"Серверний пакет build {active_version_code} не знайдено.")
                conn.execute("UPDATE server_packages SET is_active = 0")
                conn.execute(
                    "UPDATE server_packages SET is_active = 1 WHERE version_code = ?",
                    (active_version_code,),
                )
            if changelog is not None:
                active = conn.execute(
                    "SELECT version_code FROM server_packages WHERE is_active = 1 LIMIT 1"
                ).fetchone()
                if active is not None:
                    conn.execute(
                        "UPDATE server_packages SET changelog = ? WHERE version_code = ?",
                        (changelog.strip(), int(active["version_code"])),
                    )
        return self.get_latest_server_manifest()

    def delete_server_package(self, version_code: int) -> None:
        """Delete a server install ZIP package (refuses deleting active one when others exist)."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT stored_name, is_active FROM server_packages WHERE version_code = ?",
                (version_code,),
            ).fetchone()
            if row is None:
                raise OtaNotFoundError(f"Серверний пакет build {version_code} не знайдено.")
            total = conn.execute("SELECT COUNT(*) AS cnt FROM server_packages").fetchone()["cnt"]
            if int(row["is_active"]) == 1 and int(total) > 1:
                raise OtaConflictError(
                    "Спочатку активуйте інший серверний пакет, перш ніж видаляти поточний."
                )
            conn.execute("DELETE FROM server_packages WHERE version_code = ?", (version_code,))
            stored_name = str(row["stored_name"])
        self._safe_unlink(self.server_packages_dir / stored_name)

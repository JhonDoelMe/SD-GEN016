"""Standalone FastAPI OTA server for SD-GEN016 Android APK distribution."""

from __future__ import annotations

import hmac
import os
import threading
import time
from collections import defaultdict, deque
from typing import Optional

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from monitor import ReleaseMonitor
from signing import load_keyring_from_env
from storage import (
    OtaConflictError,
    OtaNotFoundError,
    OtaStorage,
    OtaValidationError,
)
from templates import render_admin_page, render_landing_page

NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}


class PolicyUpdateRequest(BaseModel):
    min_supported_version_code: Optional[int] = Field(default=None, ge=0)
    active_version_code: Optional[int] = Field(default=None, ge=1)
    is_mandatory: Optional[bool] = None
    changelog: Optional[str] = Field(default=None, max_length=4000)


class WebPolicyUpdateRequest(BaseModel):
    active_web_build: Optional[int] = Field(default=None, ge=1)
    min_native_version_code: Optional[int] = Field(default=None, ge=0)
    is_mandatory: Optional[bool] = None
    changelog: Optional[str] = Field(default=None, max_length=4000)


class ServerPolicyUpdateRequest(BaseModel):
    active_version_code: Optional[int] = Field(default=None, ge=1)
    changelog: Optional[str] = Field(default=None, max_length=4000)


class CiReportRequest(BaseModel):
    status: str = Field(..., pattern=r"^(PASS|FAIL|OK|WARNING|ERROR|UNKNOWN)$")
    commit_sha: str = Field(default="", max_length=40, pattern=r"^([0-9a-fA-F]{7,40}|unknown|)$")
    branch: str = Field(default="", max_length=64)
    version_name: str = Field(default="", max_length=32)
    version: str = Field(default="", max_length=32)
    version_code: int = Field(default=0, ge=0)
    android_version_code: int = Field(default=0, ge=0)
    source: str = Field(default="local", max_length=32)
    started_at: str = Field(default="", max_length=40)
    finished_at: str = Field(default="", max_length=40)
    duration_seconds: float = Field(default=0.0, ge=0.0, le=86400.0)
    working_tree_clean: bool = True
    tests_total: int = Field(default=0, ge=0, le=100000)
    tests_passed: int = Field(default=0, ge=0, le=100000)
    tests_failed: int = Field(default=0, ge=0, le=100000)
    tests_skipped: int = Field(default=0, ge=0, le=100000)
    runner: str = Field(default="local", max_length=64)
    report_version: str = Field(default="1", max_length=16)
    summary: str = Field(default="", max_length=500)
    checks: dict = Field(default_factory=dict)


def _parse_cors_origins(raw: str) -> list[str]:
    defaults = [
        "https://sdgen.pp.ua",
        "https://www.sdgen.pp.ua",
        "https://localhost",
        "http://localhost",
        "capacitor://localhost",
    ]
    extra = [item.strip() for item in raw.split(",") if item.strip()]
    seen: list[str] = []
    for origin in defaults + extra:
        if origin not in seen:
            seen.append(origin)
    return seen


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def create_ota_app(
    data_dir: Optional[str] = None,
    admin_token: Optional[str] = None,
    ci_report_token: Optional[str] = None,
    public_base_url: Optional[str] = None,
    app_id: Optional[str] = None,
    app_name: Optional[str] = None,
    max_releases: Optional[int] = None,
    public_keyring: Optional[dict[str, bytes]] = None,
    require_server_signature: Optional[bool] = None,
    require_web_signature: Optional[bool] = None,
    expected_apk_cert_sha256: Optional[str] = None,
    strict_startup: Optional[bool] = None,
    monitor: Optional[ReleaseMonitor] = None,
) -> FastAPI:
    """Create configured FastAPI OTA application instance."""
    resolved_data_dir = data_dir or os.getenv("OTA_DATA_DIR", "/data")
    resolved_token = (admin_token if admin_token is not None else os.getenv("OTA_ADMIN_TOKEN", "")).strip()
    resolved_ci_token = (ci_report_token if ci_report_token is not None else os.getenv("OTA_CI_REPORT_TOKEN", "")).strip()
    resolved_base_url = (public_base_url or os.getenv("OTA_PUBLIC_BASE_URL", "https://sdgen.pp.ua/ota")).rstrip("/")
    resolved_app_id = app_id or os.getenv("OTA_APP_ID", "ua.pp.sdgen.app")
    resolved_app_name = app_name or os.getenv("OTA_APP_NAME", "SD-GEN016")
    resolved_max = max_releases if max_releases is not None else int(os.getenv("OTA_MAX_RELEASES", "15"))
    resolved_keyring = public_keyring if public_keyring is not None else load_keyring_from_env()
    resolved_req_srv_sig = (
        require_server_signature
        if require_server_signature is not None
        else _env_bool("OTA_REQUIRE_SERVER_SIGNATURE", default=bool(resolved_keyring))
    )
    resolved_req_web_sig = (
        require_web_signature
        if require_web_signature is not None
        else _env_bool("OTA_REQUIRE_WEB_SIGNATURE", default=False)
    )
    resolved_expected_cert = (
        expected_apk_cert_sha256
        if expected_apk_cert_sha256 is not None
        else os.getenv("OTA_EXPECTED_APK_CERT_SHA256", "")
    ).strip()
    resolved_strict = (
        strict_startup
        if strict_startup is not None
        else os.getenv("OTA_ENV", "").strip().lower() == "production"
    )
    if resolved_strict:
        if not resolved_req_srv_sig:
            raise RuntimeError(
                "У режимі production (OTA_ENV=production) обов'язково потрібно OTA_REQUIRE_SERVER_SIGNATURE=true."
            )
        if not resolved_keyring:
            raise RuntimeError(
                "У режимі production (OTA_ENV=production) відсутні публічні ключі Ed25519 (OTA_ED25519_PUBLIC_KEYS)."
            )
    resolved_monitor = monitor if monitor is not None else ReleaseMonitor()

    storage = OtaStorage(
        data_dir=resolved_data_dir,
        public_base_url=resolved_base_url,
        app_id=resolved_app_id,
        app_name=resolved_app_name,
        max_releases=resolved_max,
        public_keyring=resolved_keyring,
        require_server_signature=resolved_req_srv_sig,
        require_web_signature=resolved_req_web_sig,
        expected_apk_cert_sha256=resolved_expected_cert,
    )

    app = FastAPI(
        title="SD-GEN016 OTA Service",
        version="1.1.0",
        docs_url=None,
        redoc_url=None,
    )
    app.state.storage = storage
    app.state.monitor = resolved_monitor

    app.add_middleware(
        CORSMiddleware,
        allow_origins=_parse_cors_origins(os.getenv("OTA_CORS_ORIGINS", "")),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-OTA-Admin-Token", "Accept"],
    )

    auth_fail_lock = threading.Lock()
    auth_failures: dict[str, deque[float]] = defaultdict(deque)
    auth_max_fails = 10
    auth_window_sec = 300.0

    def require_admin(
        request: Request,
        x_ota_admin_token: Optional[str] = Header(default=None),
        authorization: Optional[str] = Header(default=None),
    ) -> None:
        if not resolved_token:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="OTA_ADMIN_TOKEN не налаштований на сервері.",
            )
        client_ip = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip() or (
            request.client.host if request.client else "unknown"
        )
        now_ts = time.monotonic()
        with auth_fail_lock:
            q = auth_failures[client_ip]
            while q and (now_ts - q[0]) > auth_window_sec:
                q.popleft()
            if len(q) >= auth_max_fails:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Забагато невдалих спроб авторизації. Спробуйте пізніше.",
                )

        candidate = (x_ota_admin_token or "").strip()
        if not candidate and authorization and authorization.lower().startswith("bearer "):
            candidate = authorization[7:].strip()
        if not candidate or not hmac.compare_digest(candidate, resolved_token):
            with auth_fail_lock:
                q = auth_failures[client_ip]
                while q and (now_ts - q[0]) > auth_window_sec:
                    q.popleft()
                q.append(now_ts)
                if len(auth_failures) > 2048:
                    stale = [k for k, dq in auth_failures.items() if not dq or (now_ts - dq[-1]) > auth_window_sec]
                    for k in stale:
                        del auth_failures[k]
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Невірний або відсутній токен адміністратора OTA.",
            )
        with auth_fail_lock:
            auth_failures.pop(client_ip, None)

    refresh_lock = threading.Lock()
    refresh_timestamps: dict[str, float] = {}

    def _client_ip(request: Request) -> str:
        return (request.headers.get("x-forwarded-for") or "").split(",")[0].strip() or (
            request.client.host if request.client else "unknown"
        )

    def _build_status_report(force_refresh: bool = False) -> dict:
        return resolved_monitor.build_status_report(
            apk_manifest=storage.get_latest_manifest(),
            web_manifest=storage.get_latest_web_manifest(),
            server_manifest=storage.get_latest_server_manifest(),
            local_ci_report=storage.get_latest_ci_report(),
            force_refresh=force_refresh,
        )

    def require_ci_token(
        request: Request,
        x_ota_ci_token: Optional[str] = Header(default=None),
        x_ota_admin_token: Optional[str] = Header(default=None),
        authorization: Optional[str] = Header(default=None),
    ) -> None:
        # Dedicated OTA_CI_REPORT_TOKEN takes priority; falls back to OTA_ADMIN_TOKEN for backward compatibility
        allowed = [t for t in (resolved_ci_token, resolved_token) if t]
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="OTA_CI_REPORT_TOKEN / OTA_ADMIN_TOKEN не налаштований на сервері.",
            )
        candidate = (x_ota_ci_token or "").strip()
        if not candidate:
            candidate = (x_ota_admin_token or "").strip()
        if not candidate and authorization and authorization.lower().startswith("bearer "):
            candidate = authorization[7:].strip()
        if not candidate or not any(hmac.compare_digest(candidate, secret) for secret in allowed):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Невірний або відсутній токен звіту CI.",
            )

    @app.get("/ota/api/ci/latest")
    def ota_ci_latest() -> JSONResponse:
        report = storage.get_latest_ci_report()
        return JSONResponse(content=report or {"status": "UNKNOWN"}, headers=NO_CACHE_HEADERS)

    @app.post("/ota/api/ci/report", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_ci_token)])
    def ota_ci_report(request: Request, payload: CiReportRequest) -> JSONResponse:
        content_len = request.headers.get("content-length")
        if content_len and content_len.isdigit() and int(content_len) > 65536:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail="Розмір JSON-звіту CI перевищує ліміт 64 КБ.",
            )
        eff_ver = (payload.version or payload.version_name or "").strip()
        eff_code = int(payload.android_version_code or payload.version_code or 0)
        saved = storage.save_ci_report(
            status=payload.status,
            commit_sha=payload.commit_sha,
            branch=payload.branch,
            version_name=eff_ver,
            version_code=eff_code,
            source=payload.source,
            summary=payload.summary,
            checks=payload.checks,
            started_at=payload.started_at,
            finished_at=payload.finished_at,
            duration_seconds=payload.duration_seconds,
            working_tree_clean=payload.working_tree_clean,
            tests_total=payload.tests_total,
            tests_passed=payload.tests_passed,
            tests_failed=payload.tests_failed,
            tests_skipped=payload.tests_skipped,
            runner=payload.runner,
            report_version=payload.report_version,
        )
        storage.log_audit(
            action="ci_report",
            channel="ci",
            version=f"{eff_ver} ({eff_code})".strip(),
            outcome=saved["status"].lower(),
            client_ip=_client_ip(request),
            detail=f"{payload.commit_sha[:12]} clean={payload.working_tree_clean} {payload.summary}"[:240],
        )
        return JSONResponse(content=saved, status_code=status.HTTP_201_CREATED, headers=NO_CACHE_HEADERS)

    @app.get("/ota/api/status")
    def ota_monitor_status(
        request: Request,
        refresh: bool = Query(default=False),
    ) -> JSONResponse:
        allow_refresh = False
        if refresh:
            ip = _client_ip(request)
            now_m = time.monotonic()
            with refresh_lock:
                last = refresh_timestamps.get(ip, 0.0)
                if (now_m - last) >= 30.0:
                    refresh_timestamps[ip] = now_m
                    allow_refresh = True
                if len(refresh_timestamps) > 1024:
                    stale = [k for k, v in refresh_timestamps.items() if (now_m - v) > 300.0]
                    for k in stale:
                        del refresh_timestamps[k]
        report = _build_status_report(force_refresh=allow_refresh)
        return JSONResponse(content=report, headers=NO_CACHE_HEADERS)

    @app.get("/ota/api/audit", dependencies=[Depends(require_admin)])
    def ota_audit_logs(limit: int = Query(default=100, ge=1, le=500)) -> JSONResponse:
        return JSONResponse(content={"logs": storage.list_audit_logs(limit=limit)}, headers=NO_CACHE_HEADERS)

    @app.get("/ota/health")
    def ota_health() -> JSONResponse:
        manifest = storage.get_latest_manifest()
        web_manifest = storage.get_latest_web_manifest()
        server_manifest = storage.get_latest_server_manifest()
        return JSONResponse(
            content={
                "status": "healthy",
                "service": "sdgen-ota",
                "app_id": manifest["app_id"],
                "has_release": manifest["has_release"],
                "latest_version_code": manifest["version_code"],
                "latest_version_name": manifest["version_name"],
                "has_web_bundle": web_manifest["has_web_bundle"],
                "latest_web_build": web_manifest["web_build"],
                "latest_web_version": web_manifest["version_name"],
                "has_server_package": server_manifest["has_server_package"],
                "latest_server_code": server_manifest["version_code"],
                "latest_server_version": server_manifest["version_name"],
                "require_server_signature": storage.require_server_signature,
                "require_web_signature": storage.require_web_signature,
                "configured_key_count": len(storage.public_keyring),
            },
            headers=NO_CACHE_HEADERS,
        )

    @app.get("/ota", include_in_schema=False)
    def ota_redirect() -> RedirectResponse:
        return RedirectResponse(url="/ota/", status_code=status.HTTP_307_TEMPORARY_REDIRECT)

    @app.get("/ota/", response_class=HTMLResponse)
    def ota_landing() -> HTMLResponse:
        manifest = storage.get_latest_manifest()
        web_manifest = storage.get_latest_web_manifest()
        server_manifest = storage.get_latest_server_manifest()
        server_history = storage.list_server_packages(limit=8).get("packages", [])
        apk_history = storage.list_releases().get("releases", [])[:8]
        web_history = storage.list_web_bundles().get("bundles", [])[:8]
        status_report = _build_status_report(force_refresh=False)
        return HTMLResponse(
            content=render_landing_page(
                manifest,
                web_manifest=web_manifest,
                server_manifest=server_manifest,
                server_history=server_history,
                status_report=status_report,
                apk_history=apk_history,
                web_history=web_history,
            ),
            headers=NO_CACHE_HEADERS,
        )

    @app.get("/ota/admin", response_class=HTMLResponse)
    def ota_admin() -> HTMLResponse:
        return HTMLResponse(content=render_admin_page(resolved_base_url), headers=NO_CACHE_HEADERS)

    @app.get("/ota/api/latest")
    def ota_latest(current_code: Optional[int] = Query(default=None, ge=0)) -> JSONResponse:
        manifest = storage.get_latest_manifest(current_code=current_code)
        return JSONResponse(content=manifest, headers=NO_CACHE_HEADERS)

    @app.get("/ota/download/latest.apk")
    def ota_download_latest() -> FileResponse:
        try:
            apk_path, meta = storage.get_release_for_download(version_code=None)
        except OtaNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        headers = {
            **NO_CACHE_HEADERS,
            "Content-Disposition": f'attachment; filename="{meta["file_name"]}"',
            "X-OTA-Version-Code": str(meta["version_code"]),
            "X-OTA-Version-Name": str(meta["version_name"]),
            "X-OTA-SHA256": str(meta["sha256"]),
        }
        return FileResponse(
            path=apk_path,
            media_type="application/vnd.android.package-archive",
            filename=meta["file_name"],
            headers=headers,
        )

    @app.get("/ota/download/{version_code}.apk")
    def ota_download_version(version_code: int) -> FileResponse:
        try:
            apk_path, meta = storage.get_release_for_download(version_code=version_code)
        except OtaNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        headers = {
            **NO_CACHE_HEADERS,
            "Content-Disposition": f'attachment; filename="{meta["file_name"]}"',
            "X-OTA-Version-Code": str(meta["version_code"]),
            "X-OTA-Version-Name": str(meta["version_name"]),
            "X-OTA-SHA256": str(meta["sha256"]),
        }
        return FileResponse(
            path=apk_path,
            media_type="application/vnd.android.package-archive",
            filename=meta["file_name"],
            headers=headers,
        )

    @app.get("/ota/api/releases", dependencies=[Depends(require_admin)])
    def ota_list_releases() -> JSONResponse:
        return JSONResponse(content=storage.list_releases(), headers=NO_CACHE_HEADERS)

    @app.post("/ota/api/releases", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_admin)])
    def ota_upload_release(
        request: Request,
        file: UploadFile = File(...),
        version_code: int = Form(...),
        version_name: str = Form(...),
        changelog: str = Form(default=""),
        is_mandatory: bool = Form(default=False),
        min_supported_version_code: Optional[int] = Form(default=None),
        apk_cert_sha256: str = Form(default=""),
        replace: bool = Form(default=False),
    ) -> JSONResponse:
        filename = (file.filename or "").lower()
        if filename and not filename.endswith(".apk"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Дозволено завантажувати лише файли .apk.",
            )
        ip = _client_ip(request)
        try:
            release = storage.save_release(
                file_stream=file.file,
                version_code=version_code,
                version_name=version_name,
                changelog=changelog,
                is_mandatory=is_mandatory,
                min_supported_version_code=min_supported_version_code,
                apk_cert_sha256=apk_cert_sha256,
                replace=replace,
            )
            storage.log_audit(action="upload", channel="android", version=f"{version_name} ({version_code})", outcome="ok", client_ip=ip)
        except OtaValidationError as exc:
            storage.log_audit(action="upload", channel="android", version=f"{version_name} ({version_code})", outcome="rejected", client_ip=ip, detail=str(exc))
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        except OtaConflictError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        finally:
            file.file.close()
        return JSONResponse(content=release, status_code=status.HTTP_201_CREATED, headers=NO_CACHE_HEADERS)

    @app.patch("/ota/api/policy", dependencies=[Depends(require_admin)])
    def ota_update_policy(request: Request, payload: PolicyUpdateRequest) -> JSONResponse:
        try:
            manifest = storage.update_policy(
                min_supported_version_code=payload.min_supported_version_code,
                active_version_code=payload.active_version_code,
                is_mandatory=payload.is_mandatory,
                changelog=payload.changelog,
            )
            storage.log_audit(action="policy_update", channel="android", version=str(payload.active_version_code or manifest.get("version_code") or ""), client_ip=_client_ip(request))
        except OtaValidationError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        except OtaNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        return JSONResponse(content=manifest, headers=NO_CACHE_HEADERS)

    @app.delete("/ota/api/releases/{version_code}", dependencies=[Depends(require_admin)])
    def ota_delete_release(request: Request, version_code: int) -> JSONResponse:
        try:
            storage.delete_release(version_code=version_code)
            storage.log_audit(action="delete", channel="android", version=str(version_code), client_ip=_client_ip(request))
        except OtaNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except OtaConflictError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        return JSONResponse(content={"deleted": version_code}, headers=NO_CACHE_HEADERS)

    # ------------------------------------------------------------------
    # Web-Bundle OTA routes (ZIP of Capacitor frontend assets)
    # ------------------------------------------------------------------

    @app.get("/ota/api/web/latest")
    def ota_web_latest(
        current_native_code: Optional[int] = Query(default=None, ge=0),
        current_web_build: Optional[int] = Query(default=None, ge=0),
    ) -> JSONResponse:
        manifest = storage.get_latest_web_manifest(
            current_native_code=current_native_code,
            current_web_build=current_web_build,
        )
        return JSONResponse(content=manifest, headers=NO_CACHE_HEADERS)

    @app.get("/ota/download/web/latest.zip")
    def ota_web_download_latest() -> FileResponse:
        try:
            bundle_path, meta = storage.get_web_bundle_for_download(web_build=None)
        except OtaNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        headers = {
            **NO_CACHE_HEADERS,
            "Content-Disposition": f'attachment; filename="{meta["file_name"]}"',
            "X-OTA-Web-Build": str(meta["web_build"]),
            "X-OTA-Version-Name": str(meta["version_name"]),
            "X-OTA-SHA256": str(meta["sha256"]),
        }
        return FileResponse(
            path=bundle_path,
            media_type="application/zip",
            filename=meta["file_name"],
            headers=headers,
        )

    @app.get("/ota/download/web/{web_build}.zip")
    def ota_web_download_version(web_build: int) -> FileResponse:
        try:
            bundle_path, meta = storage.get_web_bundle_for_download(web_build=web_build)
        except OtaNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        headers = {
            **NO_CACHE_HEADERS,
            "Content-Disposition": f'attachment; filename="{meta["file_name"]}"',
            "X-OTA-Web-Build": str(meta["web_build"]),
            "X-OTA-Version-Name": str(meta["version_name"]),
            "X-OTA-SHA256": str(meta["sha256"]),
        }
        return FileResponse(
            path=bundle_path,
            media_type="application/zip",
            filename=meta["file_name"],
            headers=headers,
        )

    @app.get("/ota/api/web/releases", dependencies=[Depends(require_admin)])
    def ota_list_web_releases() -> JSONResponse:
        return JSONResponse(content=storage.list_web_bundles(), headers=NO_CACHE_HEADERS)

    @app.post("/ota/api/web/releases", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_admin)])
    def ota_upload_web_release(
        request: Request,
        file: UploadFile = File(...),
        web_build: int = Form(...),
        version_name: str = Form(...),
        min_native_version_code: int = Form(default=0),
        changelog: str = Form(default=""),
        is_mandatory: bool = Form(default=False),
        signature_ed25519: str = Form(default=""),
        key_id: str = Form(default=""),
        signed_manifest: str = Form(default=""),
        replace: bool = Form(default=False),
    ) -> JSONResponse:
        filename = (file.filename or "").lower()
        if filename and not filename.endswith(".zip"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Дозволено завантажувати лише файли .zip.",
            )
        ip = _client_ip(request)
        try:
            bundle = storage.save_web_bundle(
                file_stream=file.file,
                web_build=web_build,
                version_name=version_name,
                min_native_version_code=min_native_version_code,
                changelog=changelog,
                is_mandatory=is_mandatory,
                signature_ed25519=signature_ed25519,
                key_id=key_id,
                signed_manifest=signed_manifest,
                replace=replace,
            )
            storage.log_audit(action="upload", channel="web", version=f"{version_name} ({web_build})", outcome="ok", client_ip=ip, detail=f"sig={bundle.get('signature_status')}")
        except OtaValidationError as exc:
            storage.log_audit(action="upload", channel="web", version=f"{version_name} ({web_build})", outcome="rejected", client_ip=ip, detail=str(exc))
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        except OtaConflictError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        finally:
            file.file.close()
        return JSONResponse(content=bundle, status_code=status.HTTP_201_CREATED, headers=NO_CACHE_HEADERS)

    @app.patch("/ota/api/web/policy", dependencies=[Depends(require_admin)])
    def ota_update_web_policy(request: Request, payload: WebPolicyUpdateRequest) -> JSONResponse:
        try:
            manifest = storage.update_web_policy(
                active_web_build=payload.active_web_build,
                is_mandatory=payload.is_mandatory,
                min_native_version_code=payload.min_native_version_code,
                changelog=payload.changelog,
            )
            storage.log_audit(action="policy_update", channel="web", version=str(payload.active_web_build or manifest.get("web_build") or ""), client_ip=_client_ip(request))
        except OtaValidationError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        except OtaNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        return JSONResponse(content=manifest, headers=NO_CACHE_HEADERS)

    @app.delete("/ota/api/web/releases/{web_build}", dependencies=[Depends(require_admin)])
    def ota_delete_web_release(request: Request, web_build: int) -> JSONResponse:
        try:
            storage.delete_web_bundle(web_build=web_build)
            storage.log_audit(action="delete", channel="web", version=str(web_build), client_ip=_client_ip(request))
        except OtaNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except OtaConflictError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        return JSONResponse(content={"deleted": web_build}, headers=NO_CACHE_HEADERS)

    # ------------------------------------------------------------------
    # Server Install ZIP Packages routes (Zero-.env full backend+web ZIP)
    # ------------------------------------------------------------------

    def _serve_server_package(version_code: Optional[int]) -> FileResponse:
        try:
            pkg_path, meta = storage.get_server_package_for_download(version_code=version_code)
        except OtaNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        headers = {
            **NO_CACHE_HEADERS,
            "Content-Disposition": f'attachment; filename="{meta["file_name"]}"',
            "X-OTA-Version-Code": str(meta["version_code"]),
            "X-OTA-Version-Name": str(meta["version_name"]),
            "X-OTA-SHA256": str(meta["sha256"]),
        }
        return FileResponse(
            path=pkg_path,
            media_type="application/zip",
            filename=meta["file_name"],
            headers=headers,
        )

    @app.get("/ota/api/server/latest")
    def ota_server_latest() -> JSONResponse:
        return JSONResponse(content=storage.get_latest_server_manifest(), headers=NO_CACHE_HEADERS)

    @app.get("/ota/download/server/latest.zip")
    def ota_server_download_latest() -> FileResponse:
        return _serve_server_package(version_code=None)

    @app.get("/ota/download/server/{version_code}.zip")
    def ota_server_download_version(version_code: int) -> FileResponse:
        return _serve_server_package(version_code=version_code)

    @app.get("/ota/api/server/releases", dependencies=[Depends(require_admin)])
    def ota_list_server_releases() -> JSONResponse:
        return JSONResponse(content=storage.list_server_packages(), headers=NO_CACHE_HEADERS)

    @app.post("/ota/api/server/releases", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_admin)])
    def ota_upload_server_release(
        request: Request,
        file: UploadFile = File(...),
        version_code: int = Form(...),
        version_name: str = Form(...),
        changelog: str = Form(default=""),
        signature_ed25519: str = Form(default=""),
        key_id: str = Form(default=""),
        signed_manifest: str = Form(default=""),
        replace: bool = Form(default=False),
    ) -> JSONResponse:
        filename = (file.filename or "").lower()
        if filename and not filename.endswith(".zip"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Дозволено завантажувати лише файли .zip.",
            )
        ip = _client_ip(request)
        try:
            pkg = storage.save_server_package(
                file_stream=file.file,
                version_code=version_code,
                version_name=version_name,
                changelog=changelog,
                signature_ed25519=signature_ed25519,
                key_id=key_id,
                signed_manifest=signed_manifest,
                replace=replace,
            )
            storage.log_audit(action="upload", channel="server", version=f"{version_name} ({version_code})", outcome="ok", client_ip=ip, detail=f"sig={pkg.get('signature_status')}")
        except OtaValidationError as exc:
            storage.log_audit(action="upload", channel="server", version=f"{version_name} ({version_code})", outcome="rejected", client_ip=ip, detail=str(exc))
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        except OtaConflictError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        finally:
            file.file.close()
        return JSONResponse(content=pkg, status_code=status.HTTP_201_CREATED, headers=NO_CACHE_HEADERS)

    @app.patch("/ota/api/server/policy", dependencies=[Depends(require_admin)])
    def ota_update_server_policy(request: Request, payload: ServerPolicyUpdateRequest) -> JSONResponse:
        try:
            manifest = storage.update_server_policy(
                active_version_code=payload.active_version_code,
                changelog=payload.changelog,
            )
            storage.log_audit(action="policy_update", channel="server", version=str(payload.active_version_code or manifest.get("version_code") or ""), client_ip=_client_ip(request))
        except OtaValidationError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        except OtaNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        return JSONResponse(content=manifest, headers=NO_CACHE_HEADERS)

    @app.delete("/ota/api/server/releases/{version_code}", dependencies=[Depends(require_admin)])
    def ota_delete_server_release(request: Request, version_code: int) -> JSONResponse:
        try:
            storage.delete_server_package(version_code=version_code)
            storage.log_audit(action="delete", channel="server", version=str(version_code), client_ip=_client_ip(request))
        except OtaNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except OtaConflictError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        return JSONResponse(content={"deleted": version_code}, headers=NO_CACHE_HEADERS)

    return app


app = create_ota_app()

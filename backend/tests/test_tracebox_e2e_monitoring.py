"""End-to-end integration tests for SD-GEN016 <-> TraceBox monitoring (Scenarios A-H).

Spins up a real local TraceBox FastAPI/Uvicorn instance backed by a temporary SQLite WAL
database when the sibling TraceBox repository is present, verifying real HTTP delivery
from both SD-GEN016's Python SDK/logging handler and Frontend JS SDK into TraceBox.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from backend.app.core import tracebox as tracebox_sdk

TRACEBOX_BACKEND_DIR = Path(__file__).resolve().parents[3] / "TraceBox" / "backend"
SDGEN_JS_SDK = Path(__file__).resolve().parents[2] / "frontend" / "js" / "tracebox.js"


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_json(url: str, *, method: str = "GET", headers: dict[str, str] | None = None, body: Any = None) -> tuple[int, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req_headers = {"Accept": "application/json", **(headers or {})}
    if data is not None:
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = raw
        return exc.code, parsed


@pytest.fixture(scope="module")
def live_tracebox():
    """Start a real local TraceBox server on an ephemeral port with isolated temp SQLite DB."""
    if not TRACEBOX_BACKEND_DIR.is_dir():
        pytest.skip("Sibling TraceBox repository not present")

    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="tbx_e2e_") as tmpdir:
        db_file = Path(tmpdir) / "tracebox_e2e.db"
        cfg_file = Path(tmpdir) / "instance.config.json"
        env = os.environ.copy()
        env.update(
            {
                "APP_ENV": "development",
                "SECRET_KEY": "e2e-integration-test-secret-key-at-least-32-chars",
                "ADMIN_USERNAME": "e2eadmin",
                "ADMIN_PASSWORD": "E2EAdminPassword!2026",
                "DATABASE_URL": f"sqlite+aiosqlite:///{db_file.as_posix()}",
                "TRACEBOX_INSTANCE_CONFIG": str(cfg_file),
                "REDIS_URL": "",
                "PYTHONUNBUFFERED": "1",
            }
        )
        # Run alembic migrations cleanly first
        mig = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=str(TRACEBOX_BACKEND_DIR),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert mig.returncode == 0, f"Alembic failed: {mig.stderr}\n{mig.stdout}"

        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--log-level",
                "warning",
            ],
            cwd=str(TRACEBOX_BACKEND_DIR),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            # Wait for /health/ready
            deadline = time.monotonic() + 20.0
            ready = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    out, err = proc.communicate(timeout=2)
                    raise RuntimeError(f"TraceBox exited early: {err.decode()}\n{out.decode()}")
                try:
                    st, payload = _http_json(f"{base_url}/health/ready")
                    if st == 200 and isinstance(payload, dict) and payload.get("status") == "ready":
                        ready = True
                        break
                except Exception:
                    time.sleep(0.2)
            assert ready, "TraceBox failed to become ready within 20s"

            # Authenticate as admin, create project + server key + browser key
            st, login = _http_json(
                f"{base_url}/api/v1/auth/login",
                method="POST",
                body={"username": "e2eadmin", "password": "E2EAdminPassword!2026"},
            )
            assert st == 200, f"Login failed: {login}"
            auth_headers = {"Authorization": f"Bearer {login['access_token']}"}

            st, proj = _http_json(
                f"{base_url}/api/v1/projects",
                method="POST",
                headers=auth_headers,
                body={"name": "SD-GEN016 E2E", "slug": "sd-gen016-e2e", "platform": "python", "retention_days": 30},
            )
            assert st == 201, f"Project create failed: {proj}"

            st, srv_key = _http_json(
                f"{base_url}/api/v1/projects/{proj['id']}/keys",
                method="POST",
                headers=auth_headers,
                body={"label": "e2e-server", "key_type": "server", "rate_limit_rpm": 1000},
            )
            assert st == 201

            st, brw_key = _http_json(
                f"{base_url}/api/v1/projects/{proj['id']}/keys",
                method="POST",
                headers=auth_headers,
                body={
                    "label": "e2e-browser",
                    "key_type": "browser",
                    "allowed_origins": "https://sdgen.local",
                    "rate_limit_rpm": 1000,
                },
            )
            assert st == 201

            yield {
                "base_url": base_url,
                "project_id": proj["id"],
                "server_key": srv_key["raw_key"],
                "browser_key": brw_key["raw_key"],
                "auth_headers": auth_headers,
            }
        finally:
            tracebox_sdk.close(timeout=2.0)
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def _list_issues(tb: dict[str, Any], *, status: str = "all", level: str | None = None) -> list[dict[str, Any]]:
    qs = f"project_id={tb['project_id']}&status={status}&page_size=100"
    if level:
        qs += f"&level={level}"
    st, data = _http_json(f"{tb['base_url']}/api/v1/issues?{qs}", headers=tb["auth_headers"])
    assert st == 200
    return data["items"]


def _get_issue_detail(tb: dict[str, Any], issue_id: int) -> dict[str, Any]:
    st, data = _http_json(f"{tb['base_url']}/api/v1/issues/{issue_id}", headers=tb["auth_headers"])
    assert st == 200
    return data


# ---------------------------------------------------------------------------
# Scenarios A, B, C, D, G, H against REAL live TraceBox instance
# ---------------------------------------------------------------------------


def test_scenario_a_b_python_logging_warning_error_critical_and_early_buffer(live_tracebox: dict[str, Any]) -> None:
    # Close any previous client & enable early-boot buffering before init()
    tracebox_sdk.close(timeout=1.0)
    tracebox_sdk.install_logging(level=logging.WARNING)
    tracebox_sdk.enable_early_buffering()

    boot_logger = logging.getLogger("sd_gen016.e2e.bootstrap")
    boot_logger.setLevel(logging.DEBUG)
    boot_logger.debug("debug noise must not be sent")
    boot_logger.info("info noise must not be sent")
    boot_logger.warning("Early startup configuration warning before DB init")

    # Now initialize SDK (just like sync_tracebox_runtime() after DB load)
    tracebox_sdk.init(
        url=live_tracebox["base_url"],
        api_key=live_tracebox["server_key"],
        environment="test-e2e",
        release="6.6.6",
        in_app_prefixes=("backend/app",),
        dedup_window_seconds=0.0,
    )

    log_a = logging.getLogger("sd_gen016.e2e.scenario_ab")
    log_a.setLevel(logging.DEBUG)
    log_a.info("regular info log ignored")
    log_a.warning("Scenario A warning message", extra={"facility_id": 7, "operation": "fuel_check"})
    log_a.error("Scenario B error message", extra={"generator_id": 3, "operation": "start_gen"})
    log_a.critical("Scenario B critical failure", extra={"component": "database"})

    assert tracebox_sdk.flush(timeout=5.0) is True
    issues = _list_issues(live_tracebox)
    titles = [it["title"] for it in issues]

    assert not any("info noise" in t or "debug noise" in t or "regular info" in t for t in titles)

    early_issue = next((it for it in issues if "Early startup configuration warning" in it["title"]), None)
    assert early_issue is not None
    assert early_issue["level"] == "warning"

    warn_issue = next((it for it in issues if "Scenario A warning message" in it["title"]), None)
    assert warn_issue is not None
    assert warn_issue["level"] == "warning"
    warn_detail = _get_issue_detail(live_tracebox, warn_issue["id"])
    assert warn_detail["latest_event"]["tags"]["logger"] == "sd_gen016.e2e.scenario_ab"
    assert warn_detail["latest_event"]["tags"]["facility_id"] == "7"
    assert warn_detail["latest_event"]["tags"]["operation"] == "fuel_check"

    err_issue = next((it for it in issues if "Scenario B error message" in it["title"]), None)
    assert err_issue is not None
    assert err_issue["level"] == "error"

    crit_issue = next((it for it in issues if "Scenario B critical failure" in it["title"]), None)
    assert crit_issue is not None
    assert crit_issue["level"] == "fatal"


@pytest.mark.asyncio
async def test_scenario_c_exception_traceback_middleware_dedup_and_recursion_guard(
    live_tracebox: dict[str, Any],
) -> None:
    tracebox_sdk.install_logging(level=logging.WARNING)
    tracebox_sdk.init(
        url=live_tracebox["base_url"],
        api_key=live_tracebox["server_key"],
        environment="test-e2e",
        release="6.6.6",
        in_app_prefixes=("backend/app",),
        dedup_window_seconds=2.0,
    )

    # 1. logger.exception() with bind_context transmits full traceback & metadata
    exc_logger = logging.getLogger("sd_gen016.e2e.scenario_c")
    with tracebox_sdk.bind_context(facility_id=12, generator_id=4, operation="refuel_tank"):
        try:
            raise ValueError("Scenario C tank overflow sensor fault")
        except ValueError:
            exc_logger.exception("Caught tank fault")

    # 2. ASGI middleware + logger.exception() on the SAME exception instance must NOT duplicate
    mini_app = FastAPI()
    tracebox_sdk.install_fastapi(mini_app)

    @mini_app.get("/boom")
    async def boom_route():
        try:
            raise RuntimeError("Scenario C middleware single capture")
        except RuntimeError:
            exc_logger.exception("Handler logged before re-raise")
            raise

    with pytest.raises(RuntimeError):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mini_app), base_url="http://testserver") as ac:
            await ac.get("/boom?token=SuperSecretQueryTok&view=1", headers={"X-Request-ID": "req-e2e-777"})

    # 3. Recursion guard: tracebox.sdk logger MUST NOT be forwarded
    logging.getLogger("tracebox.sdk").error("Internal SDK error must not recurse")

    assert tracebox_sdk.flush(timeout=5.0) is True
    issues = _list_issues(live_tracebox)

    assert not any("Internal SDK error must not recurse" in it["title"] for it in issues)

    tank_issue = next((it for it in issues if "Scenario C tank overflow sensor fault" in it["title"]), None)
    assert tank_issue is not None
    tank_detail = _get_issue_detail(live_tracebox, tank_issue["id"])
    ev = tank_detail["latest_event"]
    assert ev["exception_type"] == "ValueError"
    assert ev["stacktrace"] and len(ev["stacktrace"]) >= 1
    assert ev["tags"]["facility_id"] == "12"
    assert ev["tags"]["generator_id"] == "4"
    assert ev["tags"]["operation"] == "refuel_tank"

    mw_issue = next((it for it in issues if "Scenario C middleware single capture" in it["title"]), None)
    assert mw_issue is not None
    # Deduplicated: logged in route + re-raised into ASGI middleware => exactly 1 event!
    assert mw_issue["events_count"] == 1
    mw_detail = _get_issue_detail(live_tracebox, mw_issue["id"])
    assert mw_detail["latest_event"]["tags"]["request_id"] == "req-e2e-777"
    assert "SuperSecretQueryTok" not in json.dumps(mw_detail["latest_event"])


@pytest.mark.asyncio
async def test_scenario_d_background_task_transient_warning_escalates_to_error(
    live_tracebox: dict[str, Any],
) -> None:
    tracebox_sdk.install_logging(level=logging.WARNING)
    tracebox_sdk.init(
        url=live_tracebox["base_url"],
        api_key=live_tracebox["server_key"],
        environment="test-e2e",
        release="6.6.6",
        dedup_window_seconds=0.0,
    )

    bg_logger = logging.getLogger("sd_gen016.e2e.bg_task")
    failures = 0

    async def _simulated_worker():
        nonlocal failures
        for tick in range(3):
            try:
                raise ConnectionError("Scenario D upstream scheduler outage")
            except Exception as exc:
                failures += 1
                if failures >= 3:
                    bg_logger.error("Persistent bg task failure: %s", exc, exc_info=True, extra={"component": "bg_worker"})
                else:
                    bg_logger.warning("Transient bg task failure: %s", exc, exc_info=True, extra={"component": "bg_worker"})
            await asyncio.sleep(0.01)

    task = asyncio.create_task(_simulated_worker())
    await task

    assert tracebox_sdk.flush(timeout=5.0) is True
    issues = _list_issues(live_tracebox)
    bg_issue = next((it for it in issues if "Scenario D upstream scheduler outage" in it["title"]), None)
    assert bg_issue is not None
    # 1st & 2nd were warning, 3rd was error -> TraceBox escalated Issue severity from warning -> error!
    assert bg_issue["level"] == "error"
    assert bg_issue["events_count"] == 3


def test_scenario_e_frontend_js_sdk_real_delivery_to_tracebox(live_tracebox: dict[str, Any]) -> None:
    script = f"""
const fs = require("fs");
const vm = require("vm");

const warnLog = [];
const errLog = [];
const listeners = {{}};
const localStore = new Map();

// Simulated app backend fetch: /api/v1/fail500 -> 500, /api/v1/missing404 -> 404,
// while calls to TraceBox ingest URL go over REAL Node fetch()!
const realFetch = globalThis.fetch;
function hostFetch(url, opts) {{
  const u = String(url);
  if (u.includes("/api/v1/fail500")) {{
    return Promise.resolve({{ status: 500, ok: false, headers: new Headers() }});
  }}
  if (u.includes("/api/v1/missing404")) {{
    return Promise.resolve({{ status: 404, ok: false, headers: new Headers() }});
  }}
  // Add Origin header matching browser key allowed_origins
  const merged = Object.assign({{}}, opts || {{}}, {{
    headers: Object.assign({{}}, (opts && opts.headers) || {{}}, {{ Origin: "https://sdgen.local" }})
  }});
  return realFetch(url, merged);
}}

const sandbox = {{
  crypto: require("crypto").webcrypto,
  console: {{
    warn: (...a) => warnLog.push(a.join(" ")),
    error: (...a) => errLog.push(a.join(" ")),
    info: () => {{}},
    log: () => {{}},
  }},
  setTimeout,
  clearTimeout,
  AbortController,
  URL,
  Blob,
  Date,
  Map,
  Math,
  JSON,
  Array,
  Object,
  String,
  Number,
  Error,
  RegExp,
  Uint8Array,
  localStorage: {{
    setItem: (k, v) => localStore.set(k, v),
    getItem: (k) => localStore.get(k) || null,
  }},
  location: {{ origin: "https://sdgen.local", href: "https://sdgen.local/dashboard?token=FrontSecret99" }},
  navigator: {{ userAgent: "E2EBrowser/1.0", onLine: true }},
  innerWidth: 1440,
  innerHeight: 900,
  addEventListener: (ev, fn) => {{ listeners[ev] = fn; }},
  fetch: hostFetch,
}};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;
vm.runInNewContext(fs.readFileSync({json.dumps(SDGEN_JS_SDK.as_posix())}, "utf8"), sandbox);

sandbox.TraceBox.init({{
  url: {json.dumps(live_tracebox["base_url"])},
  apiKey: {json.dumps(live_tracebox["browser_key"])},
  environment: "test-e2e",
  release: "6.6.6",
  captureConsole: true,
  captureFetch: true,
  dedupWindowMs: 100,
}});

// 1. window.error
listeners.error({{ error: new TypeError("Scenario E frontend crash with Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.secretSig12345") }});
// 2. unhandledrejection
listeners.unhandledrejection({{ reason: new Error("Scenario E promise rejected") }});
// 3. console.warn & console.error (originals must still execute!)
sandbox.console.warn("Scenario E console warning");
sandbox.console.error("Scenario E console error");
sandbox.console.info("Scenario E info ignored");
// 4. fetch 500 (must report) vs fetch 404 (must NOT report)
Promise.all([
  sandbox.fetch("https://sdgen.local/api/v1/fail500?api_key=SecretParam777"),
  sandbox.fetch("https://sdgen.local/api/v1/missing404"),
]).then(() => {{
  // Disable console capture and verify suppressed
  sandbox.TraceBox.setOptions({{ captureConsole: false }});
  sandbox.console.error("Scenario E suppressed after disable");
  setTimeout(() => {{
    console.log(JSON.stringify({{
      warnOrigCount: warnLog.length,
      errOrigCount: errLog.length,
      localStorageKeys: Array.from(localStore.keys()),
    }}));
  }}, 800);
}});
"""
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0, f"Node E2E failed: {proc.stderr}\n{proc.stdout}"
    meta = json.loads(proc.stdout.strip())
    assert meta["warnOrigCount"] == 1
    assert meta["errOrigCount"] == 2  # Original console.error still works even when capture disabled!
    assert meta["localStorageKeys"] == []  # Never stores API key in localStorage

    issues = _list_issues(live_tracebox)
    titles = [it["title"] for it in issues]

    assert any("Scenario E frontend crash" in t for t in titles)
    assert any("Scenario E promise rejected" in t for t in titles)
    assert any("Scenario E console warning" in t for t in titles)
    assert any("Scenario E console error" in t for t in titles)
    assert any("fail500" in t and "500" in t for t in titles)
    # 404, console.info, and disabled console.error MUST NOT appear
    assert not any("missing404" in t for t in titles)
    assert not any("Scenario E info ignored" in t for t in titles)
    assert not any("suppressed after disable" in t for t in titles)

    # Verify secret scrubbing on frontend events
    fe_crash = next(it for it in issues if "Scenario E frontend crash" in it["title"])
    fe_detail = _get_issue_detail(live_tracebox, fe_crash["id"])
    raw_dump = json.dumps(fe_detail)
    assert "secretSig12345" not in raw_dump
    assert "FrontSecret99" not in raw_dump

    fe_500 = next(it for it in issues if "fail500" in it["title"])
    fe_500_detail = _get_issue_detail(live_tracebox, fe_500["id"])
    assert "SecretParam777" not in json.dumps(fe_500_detail)


def test_scenario_f_unavailable_retry_429_401_and_queue_overflow() -> None:
    received: list[dict[str, Any]] = []
    attempts_by_id: dict[str, int] = {}
    mode = {"behavior": "flaky"}  # flaky -> 503, 429, then 202; auth_fail -> 401

    class _MockHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            eid = body["event_id"]
            attempts_by_id[eid] = attempts_by_id.get(eid, 0) + 1
            att = attempts_by_id[eid]

            if mode["behavior"] == "auth_fail":
                self.send_response(401)
                self.end_headers()
                self.wfile.write(b'{"detail":"Invalid key"}')
                return

            if mode["behavior"] == "flaky":
                if att == 1:
                    self.send_response(503)
                    self.end_headers()
                    return
                if att == 2:
                    self.send_response(429)
                    self.send_header("Retry-After", "0.05")
                    self.end_headers()
                    return

            received.append(body)
            self.send_response(202)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"accepted"}')

        def log_message(self, format, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), _MockHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        # 1. Transient 503 -> 429 (Retry-After) -> 202 succeeds with same event_id!
        tracebox_sdk.init(
            url=f"http://127.0.0.1:{port}",
            api_key="tbx_flaky_test_key",
            max_retries=3,
            retry_backoff=0.02,
            dedup_window_seconds=0.0,
        )
        eid = tracebox_sdk.capture_message("Scenario F recovered event", level="error")
        assert eid is not None
        assert tracebox_sdk.flush(timeout=5.0) is True
        st = tracebox_sdk.get_stats()
        assert st["sent"] == 1
        assert st["retried"] == 2
        assert attempts_by_id[eid] == 3
        assert len(received) == 1 and received[0]["event_id"] == eid

        # 2. HTTP 401 fails fast on attempt #1 (NO infinite retry)
        mode["behavior"] = "auth_fail"
        eid_401 = tracebox_sdk.capture_message("Scenario F unauthorized", level="error")
        assert eid_401 is not None
        assert tracebox_sdk.flush(timeout=5.0) is True
        assert attempts_by_id[eid_401] == 1
        assert tracebox_sdk.get_stats()["failed"] == 1

        # 3. Unreachable host does NOT crash or block caller + queue overflow increments dropped
        tracebox_sdk.init(
            url="http://127.0.0.1:1",
            api_key="tbx_down_key",
            timeout=0.5,
            max_queue_size=2,
            max_retries=0,
            dedup_window_seconds=0.0,
        )
        for i in range(10):
            tracebox_sdk.capture_message(f"overflow {i}", level="warning")
        assert tracebox_sdk.get_stats()["dropped"] >= 1
    finally:
        tracebox_sdk.close(timeout=2.0)
        srv.shutdown()
        srv.server_close()


def test_scenario_g_h_security_scrubbing_and_graceful_shutdown_flush(live_tracebox: dict[str, Any]) -> None:
    tracebox_sdk.init(
        url=live_tracebox["base_url"],
        api_key=live_tracebox["server_key"],
        environment="test-e2e",
        release="6.6.6",
        dedup_window_seconds=0.0,
    )

    # Scenario G: Test secrets in message, extra, and request context must NEVER appear plaintext
    eid_sec = tracebox_sdk.capture_message(
        "Scenario G db error postgresql://admin:UltraSecretDBPass99@db:5432/sdgen Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiI5OSJ9.JwtSigSecret999",
        level="error",
        request={
            "method": "POST",
            "url": "https://sdgen.local/api/v1/auth?token=QuerySecret888",
            "headers": {"Authorization": "Bearer HeaderSecret777", "Cookie": "sid=CookieSecret666"},
        },
        extra={
            "password": "ExtraPassword555",
            "api_key": "tbx_LeakedApiKey1234567890123456",
            "bot_token": "123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw",
            "safe_note": "generator_ok",
        },
    )
    # Scenario H: Enqueue right before graceful shutdown close(timeout=3.0)
    eid_shut = tracebox_sdk.capture_message("Scenario H pre-shutdown final event", level="warning")
    assert eid_sec is not None and eid_shut is not None

    clean_exit = tracebox_sdk.close(timeout=4.0)
    assert clean_exit is True
    assert tracebox_sdk._client is None

    issues = _list_issues(live_tracebox)
    sec_issue = next((it for it in issues if "Scenario G db error" in it["title"]), None)
    assert sec_issue is not None
    sec_detail = _get_issue_detail(live_tracebox, sec_issue["id"])
    dumped = json.dumps(sec_detail)
    for forbidden in (
        "UltraSecretDBPass99",
        "JwtSigSecret999",
        "QuerySecret888",
        "HeaderSecret777",
        "CookieSecret666",
        "ExtraPassword555",
        "tbx_LeakedApiKey1234567890123456",
        "AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw",
    ):
        assert forbidden not in dumped, f"Secret leaked into TraceBox: {forbidden}"
    assert "[REDACTED]" in dumped
    assert sec_detail["latest_event"]["extra"]["safe_note"] == "generator_ok"

    shut_issue = next((it for it in issues if "Scenario H pre-shutdown final event" in it["title"]), None)
    assert shut_issue is not None
    assert shut_issue["level"] == "warning"

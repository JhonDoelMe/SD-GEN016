# SD-GEN016 ↔ TraceBox — Integration Test Report (`TRACEBOX_INTEGRATION_TESTS.md`)

- **Date:** 2026-12-16
- **Host Environment:** Windows (`win32`), Python `3.14.4`, pytest `9.0.3`, Node.js `v24.15.0`
- **Test Architecture:** Real end-to-end delivery from `SD-GEN016` Python SDK (`backend/app/core/tracebox.py`) and Browser JS SDK (`frontend/js/tracebox.js`, executed in Node.js VM) to a live local `TraceBox v0.8.3` FastAPI/Uvicorn server backed by a freshly Alembic-migrated SQLite WAL database.

---

## 1. Executed Test Suites & Exact Results

| Suite | Command | Result | Duration |
| :--- | :--- | :---: | :---: |
| **SD-GEN016 ↔ TraceBox E2E (Scenarios A–H)** | `python -m pytest backend/tests/test_tracebox_integration.py backend/tests/test_tracebox_e2e_monitoring.py -v` | **8 passed, 0 failed** | `13.94s` |
| **SD-GEN016 Full Suite (Backend + OTA)** | `python -m pytest backend/tests ota-server/tests -q` | **288 passed, 0 failed** (1 third-party Starlette deprecation warning) | `260.04s` |
| **TraceBox Full Suite (incl. `v0.8.3` Severity Aggregation)** | `pytest -v` (in `TraceBox/backend`) | **61 passed, 0 failed, 0 warnings** | `60.97s` |
| **Frontend & SDK JS Syntax Validation** | `node --check` on `SD-GEN016/frontend/js/tracebox.js`, `SD-GEN016/frontend/js/core.js`, `TraceBox/sdk/js/tracebox.js` | **PASSED (`exit 0`)** | `<1s` |
| **TraceBox Standalone Package Build** | `python scripts/build_install_zip.py` | **PASSED (`tracebox-v0.8.3-install.zip`, 76 files, 193,235 bytes)** | `<1s` |

---

## 2. End-to-End Scenario Coverage (Scenarios A–H)

All 6 test functions in [`backend/tests/test_tracebox_e2e_monitoring.py`](backend/tests/test_tracebox_e2e_monitoring.py) plus 2 config/DB tests in [`backend/tests/test_tracebox_integration.py`](backend/tests/test_tracebox_integration.py) passed:

| Scenario | Test Function | Verified Assertions | Status |
| :--- | :--- | :--- | :---: |
| **Zero-`.env` Config & Masking** | `test_tracebox_config_disabled_by_default`, `test_tracebox_db_settings_zero_env_and_masking` | Disabled by default; encrypted DB storage (`Fernet`), masked admin responses (`"********"`), browser-only `/api/tracebox-config` without server key leak. | **PASSED** |
| **A & B — Python `WARNING`, `ERROR`, `CRITICAL`, Early Buffer, Noise Filter** | `test_scenario_a_b_python_logging_warning_error_critical_and_early_buffer` | Early-boot warning buffered prior to `init()` and flushed upon init; `DEBUG`/`INFO` ignored; `WARNING → warning`, `ERROR → error`, `CRITICAL → fatal`; distinct logs in same function create separate Issues with normalized fingerprints; `logger` + `module` context preserved. | **PASSED** |
| **C — Python Exception, Stacktrace, Middleware Dedup & Recursion Guard** | `test_scenario_c_exception_traceback_middleware_dedup_and_recursion_guard` | `logger.exception()` delivers `exception_type`, `message`, full `stacktrace`, `module`, `function`, `lineno`, `facility_id`, `generator_id`, `operation`; exception already captured by middleware (`_tracebox_event_id`) is not duplicated by `TraceBoxLoggingHandler`; internal `tracebox.sdk` logger and `tracebox_skip=True` are strictly suppressed. | **PASSED** |
| **D — Background Task Transient vs Persistent Escalation** | `test_scenario_d_background_task_transient_warning_escalates_to_error` | Simulated background loop emitting transient `WARNING` followed by persistent `ERROR` under the same Issue fingerprint escalates TraceBox `Issue.level` from `warning` → `error`, preserves per-event severities on stored `Event` rows, and never auto-downgrades on subsequent `warning`. | **PASSED** |
| **E — Frontend JS SDK (Real Delivery to TraceBox)** | `test_scenario_e_frontend_js_sdk_real_delivery_to_tracebox` | Executes actual `SD-GEN016/frontend/js/tracebox.js` in Node.js VM targeting live TraceBox with a `browser` key and `Origin` header: verifies `window.error`, `unhandledrejection`, `console.warn` (original console still invoked), `console.error`, `console.info` ignored, `fetch` HTTP `500` captured (`error`), handled HTTP `404` ignored (zero noise, breadcrumb only), runtime `setOptions({ captureConsole: false })`, and zero `localStorage` usage. | **PASSED** |
| **F — TraceBox Unavailable, Retry/Backoff/`429 Retry-After`, Fast-Fail `401`, Queue Cap** | `test_scenario_f_unavailable_retry_429_401_and_queue_overflow` | Mock HTTP server returns `503` → `429 (Retry-After: 0)` → `202` verifying retry with **identical `event_id`** (idempotent on TraceBox); HTTP `401` fails fast without infinite retries; queue overflow tracks `dropped > 0` without raising or blocking host application; full outage never crashes SD-GEN016. | **PASSED** |
| **G & H — Security Scrubbing & Graceful Shutdown Flush** | `test_scenario_g_h_security_scrubbing_and_graceful_shutdown_flush` | Test secrets (JWT, `Bearer`, `postgresql://user:pass@host`, `?api_key=`, `tbx_...`, password in extra, Luhn card number) are redacted to `[REDACTED]` before reaching TraceBox DB; events queued immediately before `tracebox_sdk.close(timeout=3.0)` are flushed cleanly and sender thread terminates without hanging. | **PASSED** |

---

## 3. TraceBox Severity Aggregation Tests (`v0.8.3`)

In `TraceBox/backend/tests/test_v083_severity_aggregation.py`:
- `test_severity_aggregation_escalates_never_downgrades_and_notifies` — **PASSED** (`warning → error → warning` keeps `Issue.level == "error"`, triggers notification on upward crossing to `error`, duplicate `event_id` retry does not re-notify or increment `events_count`).
- `test_severity_lifecycle_on_resolved_regression` — **PASSED** (`error` Issue resolved → regression with `warning` reopens cleanly at `warning` → subsequent `fatal` escalates to `fatal`).

---

## 4. Environment Limitations (Not Executed Locally)

The following checks could **not** be executed on this local Windows workstation and must be verified on the Linux VPS during deployment (see [`TRACEBOX_OPERATIONS.md`](TRACEBOX_OPERATIONS.md)):

1. **Live Docker Compose build & container restart test:** Docker Desktop daemon is not running on the local Windows host (`npipe` unavailable). `docker-compose.yml` and `docker/nginx.conf` were statically audited instead.
2. **Live PostgreSQL & Redis integration run:** PostgreSQL and Redis servers are not installed locally; PostgreSQL `pg_advisory_xact_lock`/pooling and Redis Lua rate-limiting paths are covered by unit/mock tests (`TraceBox/backend/tests/test_v082_audit_hardening.py`), while E2E integration ran against real SQLite WAL + Alembic migrations.
3. **Live VPS production smoke check (`https://sdgen.pp.ua` ↔ `https://fix.sdgen.pp.ua`):** Per scope rules, live production servers and `.env` were not modified during this task.

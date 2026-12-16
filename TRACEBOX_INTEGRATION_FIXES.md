# SD-GEN016 ↔ TraceBox — Integration Fixes Report (`TRACEBOX_INTEGRATION_FIXES.md`)

- **Date:** 2026-12-16
- **SD-GEN016:** `v6.6.7` (`versionCode: 65`, baseline commit `b9f578d`)
- **TraceBox:** `v0.8.3` (baseline commit `11e0c45`)
- **Audit Reference:** [TRACEBOX_INTEGRATION_AUDIT.md](TRACEBOX_INTEGRATION_AUDIT.md)

---

## 1. Summary of Resolved Findings

| Finding ID | Priority | Status | Root Cause | Resolution |
| :--- | :---: | :---: | :--- | :--- |
| **INT-01** | **P0** | Fixed | No `logging.Handler` forwarded Python `WARNING`/`ERROR`/`CRITICAL`/`logger.exception()` to TraceBox | Added `TraceBoxLoggingHandler` + idempotent `install_logging(level=logging.WARNING)` in `backend/app/core/tracebox.py` (and `TraceBox/sdk/python/tracebox.py`), enabled at boot in `main.py`. |
| **INT-02** | **P0** | Fixed | `SD-GEN016/backend/app/core/tracebox.py` was `v0.1.0` without scrubbing, retries/backoff/`Retry-After`, early-boot buffer, drop metrics, or shutdown flush | Upgraded to `v0.8.3` zero-dependency SDK with Zero-Leak client scrubber, early-boot bounded ring buffer (50 events), bounded queue (200) + drop/retry/fail stats, exponential backoff + jitter + `Retry-After`, fast-fail on `400/401/403/413/422`, safe re-`init()` cleanup, and `tracebox_sdk.close(timeout=3.0)` in `main.py` lifespan shutdown. |
| **INT-03** | **P0** | Fixed | TraceBox `Issue.level` stayed frozen at first event's severity | Added deterministic severity escalation in `TraceBox/backend/app/services/ingest.py` (`debug < info < warning < error < fatal`): active issues escalate upward and never auto-downgrade; crossing below `error` → `error`/`fatal` triggers `notify_issue_event`; regression from `resolved` resets to incoming severity. |
| **INT-04** | **P1** | Fixed | Background schedulers used bare `print()` or logged without `exc_info=True` and lacked transient vs persistent severity distinction | Upgraded all 6 background loops (`backup_service`, `operational_guard_service`, `yasno_service`, `alert_service`, `weather_service`, `settings_service`) + `main.py` startup paths to structured `logging` with `exc_info=True`, component/operation context, and transient (`1–2` failures → `WARNING`) vs persistent (`>=3` → `ERROR`) escalation without changing business logic or intervals. |
| **INT-05** | **P1** | Fixed | `frontend/js/tracebox.js` lacked client scrubbing, `event_id`, `console.warn`/`console.error`, fetch/API 5xx capture, timeout/retry, and payload cap | Upgraded `frontend/js/tracebox.js` (synced to `TraceBox/sdk/js/tracebox.js`) + wired `core.js` gateway/timeout errors and `index.html` release fallback `6.6.7`. Zero noise on handled `4xx`; zero `localStorage` key storage; `keepalive: true` + optional `beaconUrl`. |
| **INT-06** | **P2** | Fixed | Missing `request_id`, sanitized query string, and domain/module context in captured events | Added `contextvars` propagation (`_request_ctx_var` with `request_id` + sanitized URL/query/headers, `bind_context(facility_id, generator_id, operation, extra)`). |
| **INT-07** | **P2** | Fixed | Log messages inside the same function could merge into one Issue due to stackframe-only fingerprinting; idempotency + severity interaction needed E2E verification | Added explicit normalized log-template fingerprint (`["log", logger_name, culprit, normalized_msg]`) for non-exception logs; verified idempotent `event_id` does not duplicate events, re-notify, or re-fire webhooks on retry. |
| **INT-08** | **P3** | Fixed | Legacy docstring hardcoded personal URL and `0.1.0` UA in `SD-GEN016/backend/app/core/tracebox.py` | Removed hardcoded personal URL example; updated User-Agent to `tracebox-python/0.8.3` (and kept Zero-Hardcode compliance across `TraceBox`). |

---

## 2. Changed Files in `SD-GEN016`

### Backend
- **`backend/app/core/tracebox.py`** *(major upgrade, backward-compatible public API)*:
  - Client-side Zero-Leak scrubber (`scrub_string`, `scrub_object`, `scrub_query_string`, Luhn card redaction, PEM/JWT/Bearer/URL credentials/query parameters/provider keys/inline KV) + 240 KB payload size guard.
  - `TraceBoxLoggingHandler` + `install_logging(level=logging.WARNING)`:
    - Maps `WARNING → warning`, `ERROR → error`, `CRITICAL → fatal`; ignores `DEBUG`/`INFO`.
    - Captures full traceback/stacktrace for `logger.exception()` and `exc_info=True`, plus `module`, `function`, `lineno`, `logger`.
    - Attaches explicit normalized fingerprint `["log", logger, culprit, normalized_template]` for non-exception log messages so distinct log statements in the same function create distinct Issues while repeated identical logs group cleanly.
    - 4-layer recursion guard: thread-local `_in_handler`, sender thread name (`"tracebox-sender"`), logger blocklist (`"tracebox"`, `"tracebox.sdk"`, `"urllib3"`), and `extra={"tracebox_skip": True}`.
    - Middleware↔logging deduplication via `_tracebox_event_id` tag on exception instances + short-window `_EventDeduplicator`.
  - Early-boot ring buffer (`enable_early_buffering()`, `discard_early_buffer()`, max 50 events) auto-flushed upon `init()`.
  - `contextvars` support (`bind_context`, ASGI `request_id` + sanitized URL/query/headers).
  - Reliable non-blocking sender thread: bounded queue (`max_queue_size=200`), `get_stats()` (`queued`/`sent`/`dropped`/`failed`/`retried`), exponential backoff + jitter, HTTP `429 Retry-After` clamping (max 15s), fast-fail non-retry on `400/401/403/413/422`, safe re-`init()` cleanup, bounded `flush(timeout)` and `close(timeout)`.
- **`backend/app/main.py`**:
  - Calls `tracebox_sdk.install_logging(level=logging.WARNING)` and `tracebox_sdk.enable_early_buffering()` before `check_security_warnings()`, schema updates, and initial seeding.
  - Converts startup `print("[ERROR]/[CRITICAL]")` to `logger.error`/`logger.critical`/`logger.warning` with `exc_info=True`.
  - Passes `in_app_prefixes=("backend/app",)` in `sync_tracebox_runtime()`, or calls `discard_early_buffer()` when TraceBox is not configured.
  - Calls `tracebox_sdk.close(timeout=3.0)` during `lifespan` shutdown after background tasks cancel and `engine.dispose()`.
- **Background loops (`backend/app/services/`):**
  - `backup_service.py`: structured `logger.warning`/`logger.error(..., exc_info=True)` for scheduler init, state persist, and scheduled backup failure.
  - `operational_guard_service.py`: structured logging for weekly digest and guard tick errors; transient (`<3` consecutive failures → `WARNING`) vs persistent (`>=3` → `ERROR`, reset on success).
  - `yasno_service.py`, `alert_service.py`, `weather_service.py`, `settings_service.py`: added `exc_info=True`, structured `extra={"component": ..., "operation": ...}`, and transient (`1–2` → `WARNING`) vs persistent (`>=3` → `ERROR`) escalation with counter reset on recovery.

### Frontend
- **`frontend/js/tracebox.js`**:
  - Client-side Zero-Leak scrubber (sensitive keys, JWT/Bearer/provider tokens, URL credentials/query secrets, Luhn cards, `sanitizeUrl`).
  - UUIDv4 `event_id`, bounded `dedupCache` (max 100 entries, 5s window), 58 KB payload cap.
  - `AbortController` timeout (4s) + bounded retry on `429`/5xx/network errors (fast-fail on `400/401/403/413/422`).
  - Optional `console.warn` / `console.error` capture (runs original console method first, recursion-guarded, ignores `console.info`/`console.log`, toggleable via `captureConsole` / `setOptions()`).
  - Safe `fetch` wrapper capturing HTTP `>=500` (`error`) and online non-abort network errors (`warning`) without reading response bodies or creating noise for handled `4xx` (recorded only as breadcrumbs); ignores own TraceBox ingest requests.
  - `captureApiError()` helper for controlled API failures; `pagehide` delivery with `keepalive: true` (and optional `beaconUrl` `sendBeacon` without leaking `X-API-Key` in query strings); zero `localStorage` key storage.
- **`frontend/js/core.js`**:
  - Reports gateway errors (`408`/`502`/`503`/`504`) and online `AbortError` API timeouts via `window.TraceBox.captureApiError()` while leaving handled `4xx` silent.
- **`frontend/index.html`**:
  - Updated fallback release `'6.6.4'` → `'6.6.7'` and explicitly passed `captureConsole: true, captureFetch: true` in `window.TraceBox.init(...)`.

### Tests & Documentation
- **`backend/tests/test_tracebox_e2e_monitoring.py`** *(new)*: 6 end-to-end integration tests covering Scenarios A–H against a live TraceBox Uvicorn + SQLite WAL server and real Node.js VM execution of `frontend/js/tracebox.js`.
- **`TRACEBOX_INTEGRATION_AUDIT.md`**, **`TRACEBOX_INTEGRATION_FIXES.md`**, **`TRACEBOX_INTEGRATION_TESTS.md`**, **`TRACEBOX_OPERATIONS.md`** *(new)*.

---

## 3. Changed Files in `TraceBox` (`v0.8.3`)

- **`backend/app/services/ingest.py`**:
  - Added `SEVERITY_RANK = {"debug": 0, "info": 1, "warning": 2, "error": 3, "fatal": 4}` and `_severity_rank()`.
  - Updated `_upsert_issue()` to return `(issue, is_new, is_regression, escalated_to_alert)`:
    - Active (`open`/`ignored`) issue: if incoming rank > current rank, escalates `issue.level`; never auto-downgrades on lower-severity events.
    - Escalation crossing below `error` → `error`/`fatal` triggers `notify_issue_event()` (in-app + Web Push).
    - Reopen from `resolved` (regression): sets `issue.level` to incoming event's severity.
    - Duplicate `event_id` retries still return early (`status: "duplicate"`) without touching `events_count`, severity, notifications, or webhooks.
- **`sdk/python/tracebox.py`** & **`sdk/js/tracebox.js`**:
  - Synced upgraded Zero-Dependency Python and Browser SDKs (`0.8.3`) preserving strict Zero-Hardcode compliance.
- **Version synchronization (`0.8.3`):** `backend/app/config.py`, `backend/app/services/webhooks.py`, `frontend/index.html`, `frontend/sw.js`, `dist/tracebox-v0.8.3-install.zip` (+ `.sha256`).
- **`backend/tests/test_v083_severity_aggregation.py`** *(new)*: unit/API tests verifying active escalation, no auto-downgrade, notification trigger on escalation, duplicate `event_id` idempotency, and `resolved` → regression severity lifecycle.

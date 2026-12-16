# SD-GEN016 ↔ TraceBox — Integration Audit Report (`TRACEBOX_INTEGRATION_AUDIT.md`)

- **Audit Date:** 2026-12-16
- **SD-GEN016 Baseline:** branch `main`, commit `b9f578d390d1075110fd0363518805a37a6008af` (`v6.6.6`)
- **TraceBox Baseline:** branch `main`, commit `11e0c45fdd77fe875b6fe9717f8056f0c2e09053` (`v0.8.2`)

---

## 1. Current State Summary

Both repositories already have a working foundational integration:
- `SD-GEN016` stores `tracebox_url`, `tracebox_api_key` (server), and `tracebox_browser_api_key` (browser) encrypted in DB (`system_settings`) with `.env` fallback, exposes `GET /api/tracebox-config` (browser key only), dynamically updates CSP `connect-src`, and calls `sync_tracebox_runtime()` at startup and when admin saves settings.
- `TraceBox` (`v0.8.2`) already enforces streaming body size limits, atomic setup, SSRF IP-pinning, idempotent `event_id` deduplication, server-side Zero-Leak scrubbing, notifications, and PDF reports.

However, deep code inspection of both repositories confirmed **major blind spots and reliability gaps** that prevent TraceBox from acting as a complete centralized monitoring hub for SD-GEN016.

---

## 2. Verification of Suspected Issues & Additional Findings

| ID | Priority | Finding | Verified Status & Exact Evidence |
| :--- | :---: | :--- | :--- |
| **INT-01** | **P0** | Python `logging` (`WARNING` / `ERROR` / `CRITICAL` / `logger.exception()`) is NOT sent to TraceBox | **CONFIRMED.** 72 `logger.warning/error/exception/critical` call sites across `SD-GEN016/backend/app/` (auth, backups, SMTP email, push notifications, YASNO, air alerts, weather, Telegram, config security warnings) never reach TraceBox. Only unhandled HTTP exceptions in `TraceBoxASGIMiddleware` and explicit `report_telegram_error()` calls are captured. |
| **INT-02** | **P0** | `SD-GEN016/backend/app/core/tracebox.py` is outdated `v0.1.0`: no client scrubbing, no retries/backoff/jitter/`Retry-After`, no dropped-event metrics, no dedup, no early-boot buffer, no shutdown flush | **CONFIRMED.** `core/tracebox.py:91-120` has zero retry, zero client-side scrubbing (only 5 ASGI headers redacted), zero `dropped_count`, and leaks worker threads when `sync_tracebox_runtime()` is called again. `main.py:331-347` lifespan shutdown never calls `tracebox_sdk.close()`/`flush()`. `main.py:261-309` runs startup checks/seeding before `sync_tracebox_runtime()` at line 316, dropping early warnings in Zero-`.env` mode. |
| **INT-03** | **P0** | TraceBox `Issue.level` stays frozen at the first event's severity | **CONFIRMED.** `TraceBox/backend/app/services/ingest.py:194-224` (`_upsert_issue`) never updates `Issue.level` when subsequent higher-severity events arrive. An Issue created as `warning` stays `warning` even after `error` or `fatal` events arrive. |
| **INT-04** | **P1** | Background schedulers swallow/print errors without `logging` or traceback, and lack transient vs persistent classification | **CONFIRMED.** `backup_service.py:865,924,934`, `operational_guard_service.py:579,602`, and `main.py:284,297,309` use bare `print(...)`. `alert_service.py:1239`, `weather_service.py:1553`, and `settings_service.py:1782` log errors without `exc_info=True` and do not distinguish transient hiccups (`WARNING`) from persistent multi-tick failures (`ERROR`). |
| **INT-05** | **P1** | `SD-GEN016/frontend/js/tracebox.js` lacks `event_id`, client scrubbing, `console.warn`/`console.error` capture, fetch/API 5xx monitoring, timeout/retry, payload size limit, and `dedupCache` bounds | **CONFIRMED.** `frontend/js/tracebox.js:108-126` sends raw payloads without scrubbing or `event_id`, never intercepts `console.warn`/`console.error`, never monitors HTTP 5xx or network failures in `core.js:api()`, and `frontend/index.html:455` falls back to stale release `'6.6.4'`. |
| **INT-06** | **P2** | Missing structured request/domain context (`request_id`, sanitized URL/query, module, logger, facility/generator/operation) | **CONFIRMED.** `TraceBoxASGIMiddleware` sends raw `query_string` without scrubbing secret query params and does not attach `request_id` or propagate request context into `logging` records emitted during request handling. |
| **INT-07** | **P2** | TraceBox `ingest.py` idempotency already implemented in `v0.8.2`, but severity escalation + regression lifecycle interactions must be verified | **PARTIALLY RESOLVED (v0.8.2).** `event_id` idempotency and cross-project isolation are already present in TraceBox `v0.8.2`; severity escalation on `_upsert_issue` and clean regression severity handling still need implementation and verification. |
| **INT-08** | **P3** | `SD-GEN016/backend/app/core/tracebox.py` header docstring hardcodes personal URL example and old UA `0.1.0` | **CONFIRMED.** Update docstring and User-Agent during SDK upgrade. |

---

## 3. Event Loss Points Mapped

1. **Startup / Bootstrap (`main.py:260-315`):** `check_security_warnings()`, schema updates, initial seeding, audit sanitization — occur *before* DB settings load (`sync_tracebox_runtime()`).
2. **All `logger.warning/error/critical/exception` calls (72 sites):** No `logging.Handler` attached to root logger.
3. **Background Loops (`backup_service`, `operational_guard_service`):** Bare `print()` bypassed `logging` entirely.
4. **Transient Network / TraceBox Restart:** No retry/backoff/jitter/Retry-After in `SD-GEN016/backend/app/core/tracebox.py` or `frontend/js/tracebox.js`.
5. **Graceful App Shutdown (`main.py:331-347`):** No `close()`/`flush()` called before process exit.
6. **Frontend API 5xx & `console.warn`/`console.error`:** `core.js:api()` turns 5xx/timeouts into toasts without forwarding to TraceBox; `console.warn`/`console.error` are not hooked.
7. **Issue Escalation Blindness (`TraceBox`):** `warning` Issue never promotes to `error`/`fatal` on higher-severity events.

---

## 4. Planned Remediation Sequence

1. **TraceBox (`v0.8.3`):** Implement deterministic severity aggregation/escalation policy in `backend/app/services/ingest.py` (`debug < info < warning < error < fatal`, never auto-downgrade active issues, reset to incoming severity on regression reopen) + regression tests.
2. **SD-GEN016 Backend (`core/tracebox.py` + `main.py` + 6 background loops):**
   - Upgrade `core/tracebox.py` with: centralized Zero-Leak scrubber, early-boot bounded ring buffer (auto-flushed on `init()`), `TraceBoxLoggingHandler` (WARNING/ERROR/CRITICAL + `logger.exception` traceback + recursion guard via thread-local + logger blocklist), middleware↔logging deduplication, `contextvars` request context (`request_id`, sanitized URL/query, module/facility/generator/operation), bounded queue with dropped-event counter, exponential backoff + jitter + HTTP `429 Retry-After` + smart 401/403/413 non-retry handling, graceful `flush()`/`close()`.
   - Wire early handler installation at boot, `sync_tracebox_runtime()`, and bounded `tracebox_sdk.close(timeout=3.0)` in `main.py` lifespan shutdown.
   - Upgrade all 6 background loops + startup error paths to structured `logging` with `exc_info=True` and transient (`WARNING`) vs persistent (`ERROR`) escalation without altering business intervals/logic.
3. **SD-GEN016 Frontend (`frontend/js/tracebox.js`, `frontend/js/core.js`, `frontend/index.html`):**
   - Full client-side secret scrubbing, UUIDv4 `event_id`, bounded `dedupCache`, payload size guard, `AbortController` timeout + retry on 5xx/429/network, optional `console.warn`/`console.error` interception (recursion-safe, toggleable), safe `fetch` 5xx/network monitoring (zero noise on handled 4xx, never reads response bodies or leaks credentials), `pagehide` delivery with `keepalive: true` (and optional `sendBeacon` support), zero `localStorage` storage of API keys.
4. **End-to-End Integration Verification (Scenarios A–H):** Real HTTP tests sending events from SD-GEN016 backend & frontend SDKs directly into a running TraceBox FastAPI ingest server + full pytest suites on both repos.

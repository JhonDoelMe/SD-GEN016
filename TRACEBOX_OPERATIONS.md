# SD-GEN016 ↔ TraceBox — Operations & Diagnostics Guide (`TRACEBOX_OPERATIONS.md`)

## 1. Architecture & Data Flow

```text
[Browser / PWA / Android APK]
  frontend/js/tracebox.js  ──(HTTPS POST /api/v1/ingest + X-API-Key: browser key)──▶  Nginx (fix.<PRIMARY_DOMAIN>)
        ▲                                                                                     │
        │ GET /api/tracebox-config (public URL + browser key only; dynamic CSP)               ▼
[SD-GEN016 FastAPI App]                                                         [TraceBox Container :8090]
  backend/app/core/tracebox.py ──(HTTPS POST /api/v1/ingest + X-API-Key: server key)──▶  (host 127.0.0.1:8095 / 172.17.0.1:8095)
   • TraceBoxASGIMiddleware (HTTP 500 + request_id + sanitized context)
   • TraceBoxLoggingHandler (WARNING / ERROR / CRITICAL / logger.exception)
   • Early-boot buffer (50 events) + bounded queue (200) + retry/backoff + shutdown flush
```

---

## 2. Configuration (Zero-`.env` Recommended vs `.env` Fallback)

### 2.1. Creating Keys in TraceBox
1. Open TraceBox (`https://fix.<PRIMARY_DOMAIN>`) → **Проєкти та ключі** → select project (e.g. `SD-GEN016`).
2. Create **two separate keys**:
   - **Server key (`type: server`)** — used exclusively by `SD-GEN016` backend (`tracebox_api_key`). Leave `Allowed Origins` empty.
   - **Browser key (`type: browser`)** — used by Web / PWA / Android APK (`tracebox_browser_api_key`).
     - Set `Allowed Origins` to the exact frontend origins, e.g.:
       `https://<PRIMARY_DOMAIN>, https://localhost` (Capacitor Android WebView uses `https://localhost`).
3. Copy both keys within the 48-hour reveal window (or lock/rotate them later from TraceBox).

### 2.2. Configuring SD-GEN016 (Admin UI — Zero-`.env`, Runtime Update)
1. Log in as **SuperAdmin** → **Адміністрування → 🖥️ Сервер та Інтеграції → 🐞 TraceBox**.
2. Fill in:
   - **URL сервера TraceBox:** `https://fix.<PRIMARY_DOMAIN>` (public HTTPS URL reachable by both backend and browsers).
   - **Backend API Key:** `tbx_...` (server key — encrypted with Fernet `enc:v1:` in `system_settings`, masked as `"********"` on read).
   - **Browser API Key:** `tbx_...` (browser key — encrypted in DB, exposed only via `GET /api/tracebox-config` for browser telemetry).
3. Click **«Зберегти параметри TraceBox»**:
   - Backend immediately calls `sync_tracebox_runtime()` — **no container restart required**.
   - CSP `connect-src` dynamically includes the TraceBox origin.
4. Click **«🧪 Тест»** (`POST /api/v1/system/server-config/test-integration`, `provider: "tracebox"`) to verify live reachability.

### 2.3. Optional `.env` Fallback
Only needed if configuring before first DB seed (Admin UI values in DB always take priority):
```env
TRACEBOX_URL=https://fix.example.com
TRACEBOX_API_KEY=tbx_server_key_here
TRACEBOX_BROWSER_API_KEY=tbx_browser_key_here
TRACEBOX_ENVIRONMENT=production
```
> **Security Rule:** Never place a `server` key into `TRACEBOX_BROWSER_API_KEY` and never store API keys in browser `localStorage`.

---

## 3. Docker & Reverse Proxy Networking Checklist

Verified against [`docker-compose.yml`](docker-compose.yml), [`docker/nginx.conf`](docker/nginx.conf), and `TraceBox/docker-compose.yml`:

| Check | Current Production Setup | Notes |
| :--- | :--- | :--- |
| TraceBox host binding | `127.0.0.1:8095:8090` and `172.17.0.1:8095:8090` | Accessible to `SD-GEN016` Nginx via `host.docker.internal:8095`. |
| Nginx vhost (`docker/nginx.conf`) | `server_name fix.__PRIMARY_DOMAIN__;` → `proxy_pass http://tracebox_server;` | `client_max_body_size 512k;` aligns with TraceBox streaming body limits (256 KB native ingest / 512 KB Sentry envelope). |
| Public vs Internal URL | `tracebox_url` is shared between backend and browser (`/api/tracebox-config`), so it **must** be the public HTTPS URL (`https://fix.<PRIMARY_DOMAIN>`). | Do **not** set `http://host.docker.internal:8095` in `tracebox_url`, or browsers will fail to send frontend events. |
| Container restarts | `SD-GEN016` backend SDK queues up to 200 events and retries with exponential backoff + jitter on `502`/`503`/`504`/connection reset during TraceBox container restart, preserving `event_id` for idempotent deduplication. | `SD-GEN016` shutdown drains the queue via `tracebox_sdk.close(timeout=3.0)`. |
| Secrets in logs | Both client SDKs and TraceBox server scrub JWT, Bearer, passwords, URL credentials, query secrets, provider keys, PEM blocks, and Luhn cards before storage. | Never echo `TRACEBOX_API_KEY` in container logs or shell history. |

> **No mandatory changes to `.env` or `docker-compose.yml`** are required for this release (`SD-GEN016 v6.6.6` + `TraceBox v0.8.3`).

---

## 4. Event Policy (What Is Sent vs Ignored)

### Backend (`backend/app/core/tracebox.py`)
- **Sent:** Unhandled HTTP exceptions (`error`), `logger.warning()` (`warning`), `logger.error()` (`error`), `logger.critical()` (`fatal`), `logger.exception()` (`error` + full stacktrace), early-boot warnings/errors, background scheduler transient (`WARNING`) & persistent (`ERROR`, ≥3 consecutive failures) failures.
- **Ignored:** `logging.DEBUG`, `logging.INFO`, internal SDK loggers (`tracebox`, `tracebox.sdk`), events tagged with `extra={"tracebox_skip": True}`.
- **Deduplication:** Middleware exceptions are tagged with `_tracebox_event_id` so subsequent `logger.exception()` on the same exception instance does not create a duplicate event.

### Frontend (`frontend/js/tracebox.js` + `core.js`)
- **Sent:** `window.error` (`error`), `unhandledrejection` (`error`), `console.warn` (`warning`, toggleable), `console.error` (`error`, toggleable), `fetch` HTTP `>=500` (`error`), online non-abort `fetch` network errors (`warning`), controlled gateway/timeout API failures (`captureApiError`).
- **Ignored:** `console.log`/`console.info`, handled HTTP `4xx` responses (recorded only as breadcrumbs), requests to TraceBox's own `/api/v1/ingest` URL, offline `AbortError`.
- **Runtime toggle:** Console interception can be disabled without code changes via `window.TraceBox.setOptions({ captureConsole: false })`.

### TraceBox Severity Aggregation (`v0.8.3`)
- Ranking: `debug (0) < info (1) < warning (2) < error (3) < fatal (4)`.
- Active (`open`/`ignored`) Issues escalate upward when a higher-severity event arrives and **never auto-downgrade** on a lower-severity event.
- Crossing from below `error` (`debug`/`info`/`warning`) to `error`/`fatal` triggers TraceBox notifications (`new_issue` / escalation).
- Reopening a `resolved` Issue (regression) sets `Issue.level` to the incoming event's severity.

---

## 5. Post-Deployment Verification Runbook

Run these checks after deploying `TraceBox v0.8.3` and updated `SD-GEN016`:

1. **Health & Readiness (TraceBox):**
   ```bash
   curl -fsS https://fix.<PRIMARY_DOMAIN>/health/ready
   ```
   Expect HTTP `200` with `"status": "ok"`, `"version": "0.8.3"`.

2. **Public Browser Config & CSP (SD-GEN016):**
   ```bash
   curl -fsS https://<PRIMARY_DOMAIN>/api/tracebox-config
   ```
   Verify:
   - `"enabled": true`
   - `"url": "https://fix.<PRIMARY_DOMAIN>"`
   - `"api_key"` starts with `tbx_` and matches the **browser** key (never the server key!)
   - `"release"` matches `version.json` (`6.6.6`).

3. **Admin UI Live Connectivity Test:**
   - Open **Адміністрування → 🖥️ Сервер та Інтеграції → 🐞 TraceBox** → click **«🧪 Тест»** → confirm green success with latency in ms.

4. **Backend Logging Smoke Check (WARNING → ERROR Escalation):**
   - Trigger a harmless controlled test inside the `app` container (does not affect production data):
     ```bash
     docker compose exec app python -c "import logging; from app.core import tracebox; logging.getLogger('ops.smoke').warning('TraceBox deploy smoke check'); tracebox.flush(3.0); print(tracebox.get_stats())"
     ```
   - Confirm `sent >= 1`, `failed == 0`, and the `warning` Issue appears in TraceBox UI. Resolve/delete the smoke Issue afterward.

5. **Frontend Smoke Check (Browser DevTools):**
   - Open `https://<PRIMARY_DOMAIN>`, run in Console:
     `console.warn("TraceBox frontend smoke check");`
   - Verify in **Network** tab: `POST https://fix.<PRIMARY_DOMAIN>/api/v1/ingest` returns HTTP `202` with no CSP or CORS errors.
   - Verify no `tbx_` keys exist in `localStorage` (`Object.keys(localStorage)`).

6. **Container Restart Resilience Check:**
   - `docker compose restart tracebox` → verify `SD-GEN016` remains healthy (`curl -fsS https://<PRIMARY_DOMAIN>/api/health`) with zero user-facing errors.

---

## 6. Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| Browser events fail with HTTP `403` | `Allowed Origins` mismatch on `browser` key | Add `https://<PRIMARY_DOMAIN>` (and `https://localhost` for APK) to the browser key in TraceBox. |
| Browser console shows CSP violation for `fix.<PRIMARY_DOMAIN>` | Cached page or unsaved `tracebox_url` | Re-save TraceBox settings in Admin UI and hard-refresh PWA. |
| Backend `get_stats()` shows `failed > 0` or `dropped > 0` | Wrong `server` key (`401`), wrong URL, or TraceBox down | Check `docker compose logs tracebox`, verify server key in Admin UI, run `🧪 Тест`. |
| Duplicate or noisy logs from a specific library | Noisy third-party logger emitting `WARNING` | Pass `extra={"tracebox_skip": True}` on intentional calls or adjust logger level in Python `logging`. |

# SD-GEN016 — Моніторинг релізів та безпека оновлень

Цей документ описує архітектуру, налаштування, криптографічний захист і процедури публікації для всіх каналів оновлення **SD-GEN016**:
- **Android APK** (`ua.pp.sdgen.app`)
- **Web-OTA** (швидкі оновлення інтерфейсу без перевстановлення APK)
- **Server ZIP** (інсталяційний пакет для розгортання та оновлення сервера)

Публічна сторінка моніторингу та завантаження: **`https://sdgen.pp.ua/ota/`**
Програмний інтерфейс статусів: **`GET /ota/api/status`** (кешується, підтримує `?refresh=1` з обмеженням частоти запитів).

---

## 1. Моніторинг релізів (`Release Monitor`)

Сторінка `/ota/` незалежно перевіряє та відображає п'ять версій:
- `source_version` — `version.json` у гілці `main` на GitHub (разом із Commit SHA);
- `github_release_version` — останній опублікований тег у GitHub Releases;
- `ota_android_version` — активний Android APK на OTA-сервері;
- `ota_web_version` — активний пакет Web-OTA на OTA-сервері;
- `ota_server_package_version` — активний серверний пакет на OTA-сервері.

Значення статусів:
- **`OK`** — перевірка успішна, версія узгоджена, підпис підтверджено;
- **`WARNING`** — виявлено розбіжність версій, застарілий пакет або відсутній Ed25519-підпис;
- **`ERROR`** — пакет відсутній, підпис недійсний або останній запуск CI завершився помилкою;
- **`UNKNOWN`** — зовнішнє джерело (наприклад, GitHub API при HTTP 403 / ліміті запитів) недоступне.

Недоступність GitHub API **ніколи** не позначається як `OK`.

---

## 2. Генерація та ротація ключів Ed25519

Приватний ключ зберігається **поза Git-репозиторієм** (`~/.sdgen-keys/ota-ed25519.key`) і **ніколи** не завантажується на сервер або в GitHub.

### Створення нової пари ключів
```bash
python scripts/generate_ota_keys.py --key-id ed25519-2027-01
```
Скрипт виводить:
- `KEY_ID` — ідентифікатор ключа;
- `OTA_ED25519_PUBLIC_KEY` — одиночний публічний ключ (legacy);
- `OTA_ED25519_PUBLIC_KEYS` — JSON-карта для підтримки ротації ключів (`{"key_id":"base64_pubkey"}`).

### Безпечна ротація ключів
1. Згенеруйте нову пару ключів в окрему директорію з новим `--key-id`.
2. Додайте новий публічний ключ у `OTA_ED25519_PUBLIC_KEYS` на VPS, **залишивши старий ключ** у карті.
3. Перезапустіть контейнер `sdgen-ota`.
4. Підписуйте нові релізи новим ключем (через `scripts/sign_ota.py`).
5. Після переходу всіх систем на нові пакети видаліть старий публічний ключ із конфігурації.

---

## 3. Підпис пакетів (`scripts/sign_ota.py`)

Канонічний маніфест прив'язує підпис Ed25519 до каналу (`server` / `web`), `version_name`, `version_code`, контрольної суми `sha256`, розміру файлу `file_size`, `min_native_version_code` (для Web-OTA) та `key_id`:

```bash
python scripts/sign_ota.py dist/sd-gen016-v6.12.0-install.zip \
  --channel server \
  --version-name 6.12.0 \
  --version-code 74
```

---

## 4. Публікація релізів

### 4.1. Android APK (`scripts/release_android.ps1`)
Обов'язково викликає `scripts/verify_apk.ps1` та `scripts/run_release_gate.ps1 -Report`, які перевіряють:
- наявність та цілісність APK;
- `applicationId` (`ua.pp.sdgen.app`), `versionName` та `versionCode` (через обов'язковий `aapt2`);
- цифровий підпис через `apksigner` (**якщо `apksigner` або `aapt2` відсутні — реліз зупиняється з помилкою**);
- відповідність SHA-256 відбитка сертифіката (закріпленого `e2a4ec0903e020fc...` або `OTA_EXPECTED_APK_CERT_SHA256`).
- **На сервері** (`ota-server/signing.py` + `storage.py`) SHA-256 сертифіката додатково **незалежно витягується з бінарного файлу APK** (APK Signing Block v2/v3 або PKCS#7 v1) — переданому клієнтом `apk_cert_sha256` сервер **не довіряє**.

### 4.2. Web-OTA (`scripts/release_web_ota.ps1`)
Збирає ZIP-архів веб-ресурсів, підписує канонічний маніфест Ed25519 та публікує його на `/ota/api/web/releases`.
На Android-клієнті (`REQUIRE_WEB_ED25519_SIGNATURE = true`):
- перевіряється HTTPS, розмір архіву, захист від Zip Slip, SHA-256 та захист від downgrade;
- **обов'язково** перевіряється підпис Ed25519 закріпленим публічним ключем на **всіх** підтримуваних версіях Android (API 24–36: platform JCA на Android 13+ / API 33+, `net.i2p.crypto:eddsa:0.3.0` на Android 7–12 / API 24–32) — без тихого fallback на лише SHA-256.

### 4.3. Server ZIP (`scripts/release_server_zip.ps1`)
Збирає чистий інсталяційний ZIP без `.env` та БД, **обов'язково** підписує канонічний маніфест Ed25519 і публікує на `/ota/api/server/releases`.
Якщо `OTA_REQUIRE_SERVER_SIGNATURE=true` (або задані публічні ключі), сервер **відхиляє** пакет без валідного підпису (HTTP 400).

---

## 5. Безпечна публікація, staging та відкат (`rollback`)

1. Усі завантажені архіви спочатку записуються в ізольовану директорію `.staging/`.
2. Перевіряються формат ZIP/APK, захист від Zip Slip, обмеження розміру, SHA-256 та підпис Ed25519.
3. Лише після успішного проходження всіх перевірок файл атомарно переміщується в робочу директорію та активується в БД.
4. У разі помилки тимчасовий файл видаляється, а попередній робочий реліз залишається активним.
5. Для відкату використовується `PATCH /ota/api/policy`, `PATCH /ota/api/web/policy` або `PATCH /ota/api/server/policy` з попереднім `version_code` / `web_build`.
6. Усі адміністративні дії (завантаження, відхилення підпису, відкат, видалення) журналюються в таблицю `audit_logs` (`GET /ota/api/audit`).

---

## 6. Налаштування VPS (`ota-server/.env`)

```env
OTA_ADMIN_TOKEN=<мінімум 32 випадкових символи>
OTA_PUBLIC_BASE_URL=https://sdgen.pp.ua/ota
OTA_GITHUB_REPO=JhonDoelMe/SD-GEN016
OTA_GITHUB_BRANCH=main
OTA_GITHUB_CACHE_TTL_SEC=300
GITHUB_TOKEN=<опціональний read-only токен GitHub для уникнення HTTP 403>
OTA_ED25519_PUBLIC_KEYS={"ed25519-<id>":"<base64_public_key>"}
OTA_ENV=production
OTA_REQUIRE_SERVER_SIGNATURE=true
OTA_REQUIRE_WEB_SIGNATURE=true
OTA_EXPECTED_APK_CERT_SHA256=e2a4ec0903e020fc143bbaba93ed4d357fd13e134a2069c95b3d3a85291f3597
OTA_CI_MODE=local
OTA_CI_REPORT_TOKEN=<окремий токен для POST /ota/api/ci/report>
```

---

## 7. Перевірки в CI/CD

Робочий процес `.github/workflows/ci.yml` перевіряє:
- тести бекенду та `ota-server/tests` (криптопідпис, ротація ключів, tampering, staging/rollback, Release Monitor);
- статичний аналіз `ruff` та аудит залежностей `pip-audit`;
- синтаксис HTML та JavaScript;
- узгодженість версій (`python scripts/check_version_consistency.py`);
- наявність запису поточної версії в `CHANGELOG.md`;
- гігієну секретів (відсутність `.env`, `.jks`, `.keystore`, `.pem`, `.key` у Git);
- фінальний гейт **`Release Readiness Gate`**.

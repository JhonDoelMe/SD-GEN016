# ТЗ №20 — Фінальний міжмодульний критичний аудит SD-GEN016

- **Режим:** AUDIT ONLY (без змін production-коду, API, БД, міграцій, VPS, Docker, ключів чи `.env`)
- **Очікуваний SHA у постановці:** `4eed0e7a40bc5551f952a6f64249bd5bd1641b70`
- **Фактичний перевірений commit SHA:** `406cfa0ed315db2299012efa07263d6ccc16e34a` (`main`, після коміту виправлень ТЗ №19)
- **Версія проєкту:** `v6.13.0` (`versionCode: 76`)
- **Дата аудиту:** 2027-01-02

---

## 1. Карта міжмодульних залежностей

```mermaid
flowchart LR
    A["Android / PWA"] -->|"REST + Idempotency-Key"| B["FastAPI API v1"]
    T["Telegram Webhook"] -->|"verify_webhook_secret"| B
    B -->|"RBAC + Facility Isolation"| S["Domain Services"]
    S -->|"Generator / Fuel / Maintenance / Faults"| DB[("PostgreSQL / SQLite + Alembic 022")]
    S -->|"Backup / Restore (staging + PRAGMA FK)"| FS["/app/uploads & /app/backups"]
    S -->|"Email / Push / FCM / Telegram"| EXT["Зовнішні сервіси"]
    W["Background Loops (Advisory Locks)"] --> S
    REL["Local Release Gate + Ed25519"] --> OTA["OTA Server /ota/"]
    OTA -->|"APK / Web-OTA / Server ZIP"| A
```

---

## 2. Таблиця перевірених міжмодульних сценаріїв

| Контур | Що перевірено | Доказ / джерело | Статус |
|---|---|---|---|
| **A. Generator ↔ Fuel ↔ Maintenance ↔ Faults** | Запуск/зупинка, списання пального, межі ТО, блокування при `CRITICAL` несправності, `edit_run_times()`, дедуплікація `MaintenanceSchedule` (`021`), відкат транзакцій. | `test_generator_audit_fixes.py`, `test_fuel_audit_fixes.py`, `test_maintenance_faults_audit_fixes.py` (у складі прогону `82 passed`). | **OK** |
| **B. Android/PWA Offline Sync ↔ Backend** | Повторна доставка операції, `Idempotency-Key` з однаковим і зміненим payload (`409`), серіалізація конкурентних запитів (`_idem_locks` + PostgreSQL `pg_advisory_xact_lock(:lid)` у `idempotency_service.py:84`), атомарність SQLite-черги та `OfflineAuthVault`. | `test_offline_sync_audit_fixes.py` + `idempotency_service.py:50-120` (у складі прогону `82 passed`). | **OK** |
| **C. Backup/Restore ↔ Database ↔ File Storage** | Узгодженість БД і `uploads`, staging-відновлення файлів до DB commit, гарантоване повернення `PRAGMA foreign_keys = ON` після `rollback()` у SQLite, відхилення дублікатів ZIP-записів і path traversal, атомарність публікації ZIP, очищення orphan-файлів при помилці `db.commit()`, UUID-імена та allowlist `/uploads/`. | `test_backup_audit_fixes.py`, `test_file_storage_audit_fixes.py`, `test_db_lifecycle_audit_fixes.py` (у складі прогону `82 passed`). | **OK** |
| **D. OTA ↔ Signing ↔ Release Pipeline ↔ Android** | Наскрізний цикл `bump-version.js` → `check_version_consistency.py` → `verify_apk.ps1` → `run_release_gate.ps1 -Report` → Ed25519-підпис Web-OTA/Server ZIP → незалежна серверна перевірка підпису APK → `rollback` та відхилення непідписаних пакетів. | `test_system_update_audit_fixes.py`, `ota-server/tests`, жива перевірка `https://sdgen.pp.ua/ota/api/status?refresh=true` (`overall_status: "OK"`, `mismatches: []`, усі 3 канали `verified` для `v6.13.0` / `build 76`). | **OK** |
| **E. RBAC ↔ Facility Isolation ↔ API ↔ Telegram** | Фільтрація `facility_id` в API (`users`, `fuel`, `reports`, `audit`), fallback `stock.facility_id` на `/uploads/receipts/...`, блокування деактивованих користувачів у Telegram (`_find_user_by_telegram_id` + `_is_admin_or_super`), атомарний claim `TelegramAuthSession`, блокування DSN injection і query-токена в Setup Wizard. | `test_tz19_audit_fixes.py`, `test_file_storage_audit_fixes.py`, `test_notifications_audit_fixes.py` (у складі прогону `82 passed`). | **OK** |
| **F. Background Workers ↔ Multi-worker ↔ Shared State** | PostgreSQL advisory locks: `backup_service.py:1078` (`78916002`), `operational_guard_service.py:625` (`78916017`), `idempotency_service.py:84` (`pg_advisory_xact_lock`), `notification_service.py:44` (`pg_advisory_xact_lock`), `main.py:294` (`78916013`), `setup.py` (`data/.setup.lock`). | `test_background_workers_audit_fixes.py` + `Select-String` перевірка всіх advisory locks (`Dockerfile:74` додатково обмежує прод до 1 worker). | **OK** |

---

## 3. Підтверджені знахідки

- **CRITICAL:** **0** підтверджених міжмодульних дефектів.
- **HIGH:** **0** підтверджених міжмодульних дефектів.
- Усі критичні проблеми, виявлені на стиках у межах попередніх аудитів (**ТЗ №1–ТЗ №19**), виправлені, покриті регресійними тестами та підтверджені свіжим прогоном.

---

## 4. Непідтверджені підозри (`UNCONFIRMED`)

1. **Потенційний дрейф між `in-memory` `_PENDING_DRAFT` (Telegram) / `_idem_locks` (Idempotency) при майбутньому масштабуванні на >1 worker:** у поточній продакшн-конфігурації (`Dockerfile:74`) запускається 1 процес `uvicorn`, а для `idempotency_service`, `backup_service`, `operational_guard_service` і `notification_service` уже додано PostgreSQL advisory locks. Проте при переході на multi-worker `_PENDING_DRAFT` у Telegram потребуватиме виносу в БД/Redis (згадано як `UNCONFIRMED`/архітектурна примітка, не критично для поточного деплою).
2. **Попередній реліз `v6.13.0` на VPS (`4eed0e7`) vs актуальний `HEAD` (`406cfa0`):** виправлення ТЗ №19 (`406cfa0`) вже закомічено та запушено в усі 3 репозиторії (`origin`, `gitlab`, `codeberg`), але ще не перезібрано в Docker-контейнер на VPS.

---

## 5. Неперевірені сценарії та обмеження середовища

1. **Багатопроцесна конкурентність на живому PostgreSQL:** локально відсутній запущений PostgreSQL, тому `pg_try_advisory_lock`/`pg_advisory_xact_lock` перевіряються на кодовому рівні та SQLite-аналогах (живу міграцію `022_reconcile_missing_schema` на PostgreSQL VPS підтверджено успішно).
2. **Фізичне відновлення production-БД та реальне OTA-оновлення на пристрої Android:** свідомо не виконувалися згідно з обмеженнями `AUDIT ONLY`.
3. **POSIX symlink escape:** не відтворюється локально на Windows без підвищених прав (логіка перевірена кодово + тестами нормалізації шляхів).

---

## 6. Доказ свіжого тестового прогону

```
python -m pytest \
  backend/tests/test_generator_audit_fixes.py \
  backend/tests/test_fuel_audit_fixes.py \
  backend/tests/test_maintenance_faults_audit_fixes.py \
  backend/tests/test_offline_sync_audit_fixes.py \
  backend/tests/test_backup_audit_fixes.py \
  backend/tests/test_system_update_audit_fixes.py \
  backend/tests/test_file_storage_audit_fixes.py \
  backend/tests/test_background_workers_audit_fixes.py \
  backend/tests/test_tz19_audit_fixes.py \
  backend/tests/test_notifications_audit_fixes.py \
  backend/tests/test_db_lifecycle_audit_fixes.py \
  backend/tests/test_external_integrations_audit_fixes.py \
  ota-server/tests -q
```
- **Результат:** **`82 passed, 5 warnings in 59.80s`** (`exit code 0`).
- Повний набір проєкту (підтверджено Local Release Gate `id=10` на `4eed0e7`): **`401 passed, 0 failed, 0 skipped`**.

---

## 7. Підсумковий висновок

1. **Чи знайдено підтверджені CRITICAL міжмодульні дефекти?** — **Ні (`0`).**
2. **Чи є ризик пошкодження або втрати облікових даних?** — **Ні** (у перевірених контурах транзакції, `PRAGMA foreign_keys`, staging-відновлення файлів, cleanup orphan-файлів та `idempotency_key` узгоджені).
3. **Чи є ризик обходу RBAC або ізоляції об'єктів?** — **Ні** (усі виявлені прогалини у `/uploads/`, `users`, `reports`, `audit`, `telegram` і `setup` усунуто станом на `406cfa0`).
4. **Чи узгоджені offline sync, backup/restore та OTA?** — **Так** (усі 3 канали OTA підписані й верифіковані для `v6.13.0` / `build 76`, `overall_status: "OK"`, `mismatches: []`; backup/restore та offline sync проходять усі регресійні тести).
5. **Чи можна завершити критичний аудит системи?** — **Так. Критичний аудит SD-GEN016 (ТЗ №1–ТЗ №20) можна вважати завершеним.** (Залишковий операційний крок — за бажанням задеплоїти live hotfix коміту `406cfa0` з ТЗ №19 на VPS.)

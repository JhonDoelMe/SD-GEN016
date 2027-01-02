# ТЗ №19 — Критичний аудит Telegram, Email та Setup Wizard (SD-GEN016)

- **Режим:** AUDIT ONLY (без змін production-коду, API, БД, міграцій, VPS або наявних тестів)
- **Очікуваний SHA у постановці:** `6b42a4525ae70c37d1c9af693a6b726efffd7a95`
- **Фактичний перевірений commit SHA:** `4eed0e7a40bc5551f952a6f64249bd5bd1641b70` (`main`, після релізу `v6.13.0` і фіксу ID міграції `022`)
- **Дата аудиту:** 2027-01-02
- **Ізольовані діагностичні тести:** [`test_tz19_audit.py`](file:///C:/Users/Anubis/.gemini/antigravity/brain/5129e9cf-c373-44f7-a230-d8a1dae934a3/scratch/test_tz19_audit.py)

---

## 1. Фактично перевірені файли

### Telegram
- [`backend/app/services/telegram/auth.py`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/services/telegram/auth.py)
- [`backend/app/services/telegram/client.py`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/services/telegram/client.py)
- [`backend/app/services/telegram/handlers.py`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/services/telegram/handlers.py)
- [`backend/app/services/telegram/operations.py`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/services/telegram/operations.py)
- [`backend/app/services/telegram/reports.py`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/services/telegram/reports.py)
- [`backend/app/api/v1/telegram.py`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/api/v1/telegram.py)

### Email
- [`backend/app/services/email_service.py`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/services/email_service.py#L1-L250)
- [`backend/app/api/v1/email_public.py`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/api/v1/email_public.py)

### Initial Setup Wizard & Bootstrap
- [`backend/app/api/v1/setup.py`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/api/v1/setup.py)
- [`backend/app/core/bootstrap.py`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/core/bootstrap.py)

---

## 2. Підтверджені дефекти (КРИТИЧНО)

### К-1 [КРИТИЧНО] — Деактивований користувач (`is_active=False`) зберігає доступ до читання й адмін-дій у Telegram-боті
- **Файли та функції:**
  - [`backend/app/services/telegram/client.py:330-335`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/services/telegram/client.py#L330-L335) (`_is_admin_or_super`)
  - [`backend/app/services/telegram/client.py:356-365`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/services/telegram/client.py#L356-L365) (`_find_user_by_telegram_id`)
  - [`backend/app/services/telegram/handlers.py:83,110,496`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/services/telegram/handlers.py#L83-L113)
  - [`backend/app/services/telegram/reports.py:33-38`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/services/telegram/reports.py#L33-L38) (`_can_view_reports`, `_can_export_reports`)
  - [`backend/app/services/telegram/operations.py:314,337,368`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/services/telegram/operations.py#L314-L370)
- **Причина:** `_find_user_by_telegram_id()` не фільтрує `User.is_active == True`, `handlers.py` не блокує неактивного користувача після пошуку, а `_is_admin_or_super(user)` не перевіряє `user.is_active`.
- **Сценарій відтворення:** звільненого/заблокованого `Admin` або `SuperAdmin` (`is_active=False`) із прив'язаним `telegram_id` достатньо натиснути кнопку `gen_status`, `fuel_status`, `network_summary`, `rep_sum`, `rep_pdf` або `fault_do_res` у Telegram-боті.
- **Фактичний вплив:** несанкціонований доступ деактивованого адміністратора до даних усіх об'єктів, перегляду/експорту підписаних PDF-звітів, закриття несправностей і перемикання налаштувань сповіщень.
- **Доказ:** `test_01_deactivated_admin_retains_telegram_read_and_admin_checks` — **PASSED** (деактивований `admin` отримав повний статус `Gen 1` і `Gen 2` з обох об'єктів).

### К-2 [КРИТИЧНО] — Прив'язка Telegram (`purpose="link"`) не перевіряє `target_user.is_active`
- **Файл і функція:** [`backend/app/services/telegram/auth.py:192-198`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/services/telegram/auth.py#L192-L198) (`handle_auth_callback`)
- **Причина:** при підтвердженні `link`-сесії код отримує `target_user = await db.get(User, sess.initiator_user_id)` і одразу записує `target_user.telegram_id = int(tg_id)` без перевірки `if not target_user.is_active`. Також якщо `target_user` видалено (`None`), сесія залишається у статусі `"pending"`.
- **Фактичний вплив:** заблокований користувач, який ініціював deep-link до деактивації, може прив'язати новий Telegram-акаунт (і в поєднанні з К-1 отримати доступ через бот).
- **Доказ:** `test_02_link_callback_allows_deactivated_user` — **PASSED** (`blocked_u.is_active == False`, `blocked_u.telegram_id == 99912`).

### К-3 [КРИТИЧНО] — Неатомарне підтвердження `TelegramAuthSession` у `handle_auth_callback()` (race condition)
- **Файл і функція:** [`backend/app/services/telegram/auth.py:148-207,236-278`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/services/telegram/auth.py#L148-L207) (`handle_auth_callback`)
- **Причина:** читання `sess = await db.get(TelegramAuthSession, sess_id)` і подальша зміна `sess.status = "confirmed"` виконуються **без** `with_for_update()` і **без** атомарного умовного `UPDATE ... WHERE status = 'pending'`.
- **Сценарій відтворення:** два паралельні callback-запити `auth_ok:<sess_id>` з різними `tg_id` (`77701` та `77702`).
- **Фактичний вплив:** обидва запити бачать `status == "pending"`, обидва виконують гілку підтвердження та можуть перезаписати `sess.telegram_id` і `target_user.telegram_id`.
- **Доказ:** `test_03_concurrent_link_callbacks_overwrite_target_user_telegram_id` — **PASSED** (`session.telegram_id=77702, user.telegram_id=77702`).

### К-4 [КРИТИЧНО] — Відсутність валідації `pg_host` і `pg_db` у `SetupDatabaseConfig.build_database_url()` (DSN injection)
- **Файл і функція:** [`backend/app/api/v1/setup.py:76-87`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/api/v1/setup.py#L76-L87) (`SetupDatabaseConfig.build_database_url`)
- **Причина:** на відміну від `sqlite_filename` (який перевіряється `_SAFE_DB_NAME_RE`), поля `pg_host` і `pg_db` підставляються у `postgresql+asyncpg://...` без валідації або кодування спецсимволів (`@`, `/`, `?`, `#`, пробіли).
- **Доказ:** `test_06_setup_pg_dsn_injection_not_validated` — **PASSED**:
  `postgresql+asyncpg://admin:secret@evil.example.com:5432/otherdb?sslmode=disable#:5432/sd_gen016`
- **Фактичний вплив:** під час відкритого Setup Wizard можна підмінити порт, базу даних або параметри підключення (наприклад, `sslmode=disable`).

### К-5 [КРИТИЧНО] — Неатомарне перемикання DB engine під час `POST /api/v1/setup/complete` та in-process `_SETUP_LOCK`
- **Файл і функція:** [`backend/app/api/v1/setup.py:49,176-285`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/api/v1/setup.py#L176-L285) (`complete_initial_setup`)
- **Причина:**
  1. `await reinit_database_engine(target_dsn)` (рядок 198) глобально перемикає `engine`, `AsyncSessionLocal` і `settings.DATABASE_URL` **до** створення схеми, `SuperAdmin` і фінального `db.commit()`. При помилці на кроці ініціалізації процес лишається підключеним до напівініціалізованої БД.
  2. `_SETUP_LOCK = asyncio.Lock()` (рядок 49) діє лише в межах **одного** Python-процесу; у multi-worker середовищі два workers можуть паралельно виконати `complete_initial_setup()`.

---

## 3. Потенційні проблеми («МОЖЕ ПРАЦЮВАТИ»)

1. **Email unsubscribe / resubscribe token без строку дії (`exp`):** [`backend/app/services/email_service.py:79-118`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/services/email_service.py#L79-L118). Action binding (`unsub`/`resub`) та HMAC-SHA256 перевіряються коректно (`test_05`), але payload містить лише `{action, user_id, email}` без timestamp/TTL — скомпрометований токен діє безстроково (доки не змінено `APP_SECRET_KEY`).
2. **Setup token у query-параметрі (`?setup_token=...`):** [`backend/app/api/v1/setup.py:135`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/api/v1/setup.py#L135). Приймається поряд із `X-Setup-Token` (`test_07` — PASSED), що може залишати токен у access-логах проксі та історії браузера.
3. **In-memory `_PENDING_DRAFT`:** [`backend/app/services/telegram/client.py:40-43,386-404`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/services/telegram/client.py#L40-L43). Ізоляція за `tg_id` і TTL 600 с реалізовані, `handle_pending_draft_message()` повторно перевіряє права (`faults:create`, `faults:manage`, `fuel:transfer`), але стан зберігається лише в пам'яті одного процесу (при multi-worker draft губиться між запитами).
4. **Telegram Webhook завжди повертає `{"ok": True}` при внутрішній помилці:** [`backend/app/api/v1/telegram.py:33-51`](file:///c:/Users/Anubis/Documents/SD-GEN016/backend/app/api/v1/telegram.py#L33-L51). Запобігає нескінченним повторам з боку Telegram, але може мовчки втрачати update при тимчасових збоях БД (помилки логуються та йдуть у TraceBox).

---

## 4. Некритичні зауваження

1. **`GET /api/v1/email/unsubscribe`** змінює стан на GET (стандартно для посилань у листах, є й RFC 8058 POST), але email-сканери можуть випадково викликати відписку.
2. **`backend/app/api/v1/setup.py:209`** при `409 Conflict` (`user_count > 0`) записує `setup_completed=True` і `database_url`, але не фіксує `app_secret_key`, якщо той був згенерований раніше в пам'яті.
3. **`backend/app/services/telegram/handlers.py:308`** (`fault_res_note:`) створює draft без попередньої перевірки приналежності `fault_id` до об'єкта користувача (фактична авторизація виконується пізніше в `_execute_fault_resolve()`, тому це не дозволяє виконати несанкціоноване закриття).

---

## 5. Результати виконаних тестів

```
pytest C:\Users\Anubis\.gemini\antigravity\brain\5129e9cf-c373-44f7-a230-d8a1dae934a3\scratch\test_tz19_audit.py -v -s
```
- `test_01_deactivated_admin_retains_telegram_read_and_admin_checks` — **PASSED** (повторний прогін після виправлення шляху mock `tg_handlers.call_telegram_api`).
- `test_02_link_callback_allows_deactivated_user` — **PASSED**.
- `test_03_concurrent_link_callbacks_overwrite_target_user_telegram_id` — **PASSED**.
- `test_04_webhook_invalid_secret_rejected` — **PASSED**.
- `test_05_unsubscribe_token_has_no_expiration_and_binds_action` — **PASSED**.
- `test_06_setup_pg_dsn_injection_not_validated` — **PASSED**.
- `test_07_setup_token_accepted_via_query_param` — **PASSED**.
- **Підсумок:** `7 passed, 0 failed, 0 skipped` (усі 7 діагностичних тестів підтвердили фактичну поведінку коду).

---

## 6. Неперевірені сценарії та обмеження

- Реальна багатопроцесна конкурентність `POST /api/v1/setup/complete` і `handle_auth_callback()` на **живому PostgreSQL** локально не виконувалася (відсутній локальний PG; у продакшені `Dockerfile:74` запускає 1 worker).
- Жива відправка SMTP і реальні запити до `api.telegram.org` не виконувалися (заборона використання реальних токенів/секретів).

---

## 7. Підсумковий висновок

- **Critical:** **5** (`К-1` … `К-5`)
- **Може працювати:** **4**
- **Не критично:** **3**
- **Рекомендований пріоритет виправлень (окреме ТЗ):** спочатку **`К-1`** і **`К-2`** (блокування деактивованих користувачів у Telegram), далі **`К-3`** (атомарний claim `TelegramAuthSession`), **`К-4`** (regex-валідація `pg_host`/`pg_db`) та **`К-5`** (безпечний порядок перемикання DB engine / rollback / advisory lock у Setup Wizard).

# Реліз SD-GEN016 v7.0.0 (02.01.2027, `versionCode: 77`)

**Новий мажорний етап SD-GEN016:** завершення повного циклу з **20 критичних аудитів безпеки та надійності (ТЗ №1–ТЗ №20)** із підтвердженим результатом **`CRITICAL: 0`**, **`HIGH: 0`** у фінальному міжмодульному аудиті ([`FINAL_CROSS_MODULE_CRITICAL_AUDIT.md`](../../FINAL_CROSS_MODULE_CRITICAL_AUDIT.md)).

## Ключові досягнення етапу v7.0.0

### Безпека Telegram, Email та Setup Wizard (ТЗ №19 — `406cfa0`)
- **Telegram RBAC:** `_is_admin_or_super()` і `_find_user_by_telegram_id()` тепер гарантовано блокують деактивованих користувачів (`is_active=False`).
- **Атомарна автентифікація Telegram:** `handle_auth_callback()` виконує атомарний claim сесії (`UPDATE ... WHERE status='pending' AND expires_at >= now`) та забороняє прив'язку до заблокованого або видаленого користувача.
- **Email Unsubscribe TTL:** нові HMAC-токени відписки/повторної підписки мають вбудований timestamp і строк дії (`180 днів`) зі зворотною сумісністю для старих 3-частинних токенів.
- **Setup Wizard:** regex-валідація `pg_host`/`pg_db` (захист від DSN injection), токен приймається виключно через заголовок `X-Setup-Token`, міжпроцесний `data/.setup.lock` (`O_CREAT | O_EXCL`) та rollback DB engine при помилці ініціалізації.

### Фінальний міжмодульний аудит (ТЗ №20)
- Перевірено наскрізні сценарії: **Generator ↔ Fuel ↔ Maintenance ↔ Faults**, **Android/PWA Offline Sync ↔ Backend**, **Backup/Restore ↔ DB ↔ File Storage**, **OTA ↔ Signing ↔ Android**, **RBAC ↔ Facility Isolation ↔ Telegram** та **Background Workers ↔ PostgreSQL Advisory Locks**.
- Підтверджені `CRITICAL`: **0**, `HIGH`: **0**.
- Регресійні тести: **82/82 passed** у 12 аудит-наборах + `ota-server/tests`.

### Накопичена база етапу (ТЗ №1–ТЗ №18)
- Міжоб'єктна ізоляція користувачів, звітів, аудиту та паливних операцій; атомарні лічильники brute-force та одноразові claims; безпечна архівація об'єктів.
- Касова книга чеків пального (PDF A4 Landscape, PAdES, B/W, фільтр фото).
- Ed25519-підписи для Web-OTA та Server ZIP, незалежна серверна перевірка сертифіката APK, Local Release Gate та OTA Release Monitor (`/ota/`).
- Повна міграційна узгодженість (`022_reconcile_missing_schema`), PostgreSQL advisory locks, посилена безпека `uploads`, бекапів, офлайн-черги та Android Native.

## Артефакти релізу
- Підписаний **Android Release APK** (`sd-gen016-v7.0.0.apk`, `versionCode: 77`)
- Підписаний **Web-OTA ZIP** (`sd-gen016-web-v7.0.0.zip`, Ed25519 маніфест)
- Підписаний **Server Install ZIP** (`sd-gen016-v7.0.0-install.zip`, Ed25519 маніфест)

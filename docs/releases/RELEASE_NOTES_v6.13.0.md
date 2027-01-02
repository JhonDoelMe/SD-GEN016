# Реліз SD-GEN016 v6.13.0 (02.01.2027, `versionCode: 76`)

Велике планове та безпекове оновлення: **касова книга чеків пального (PDF A4 Landscape, PAdES)** і **10 послідовних критичних аудитів та виправлень (ТЗ №9–№18)**, включно з міграцією `022_reconcile_missing_tables_and_cols`.

## Головні зміни

### Звітність
- **Касова книга чеків пального (PDF A4 Landscape):** відновлено, адаптовано та посилено (`6e1bfb6`) — підтримка фільтрації за наявністю фото, режиму чорно-білого друку (B/W), очищення EXIF-метаданих та захисту від symlink / pixel bombs.

### Аудити та виправлення безпеки (ТЗ №9–№18)
- **ТЗ №9 — Сповіщення (`72e1299`):** ізоляція сповіщень і підписок, захист від IDOR, виправлення дедуплікації та відправки.
- **ТЗ №10 — Резервне копіювання та відновлення (`6103b1e`):** транзакційна цілісність відновлення (staging uploads перед commit, гарантований `PRAGMA foreign_keys = ON` після `rollback()` у SQLite), захист секретів та конкурентної публікації ZIP.
- **ТЗ №11 — Офлайн-режим і синхронізація Android/PWA (`830dd46`):** посилено ідемпотентність, атомарність SQLite-черги, відновлення `syncing`-операцій та захист офлайн-сховища.
- **ТЗ №12 — OTA, підписані оновлення та rollback (`b223031`):** посилено перевірки Ed25519/SHA-256, захист від підміни та безпечний rollback.
- **ТЗ №13 — База даних, Alembic та startup (`5c313b7`):** додано міграцію `022_reconcile_missing_tables_and_cols.py` (повна відповідність `Base.metadata`), прибрано legacy-сброс `maintenance_schedules`, додано advisory lock при старті.
- **ТЗ №14 — Android Native Security (`e3ca3dc`):** посилено `FileDownloadPlugin`, `file_paths.xml`, `OfflineAuthVault` та `MainActivity`.
- **ТЗ №15 — Зовнішні інтеграції (`6f63900`):** усунено використання застарілого кешу YASNO/Alerts за попередній день, покращено backoff та обробку помилок.
- **ТЗ №16 — Frontend / PWA Web Security (`9e1e2fd`):** посилено екранування в `checkDomainIntegrity()` та валідацію схеми в `getApiBaseUrl()`.
- **ТЗ №17 — Фонові процеси та multi-worker (`c29d0fc`):** session-level PostgreSQL advisory locks (`pg_try_advisory_lock` / `pg_advisory_unlock`) для `run_operational_guard_loop()` та `backup_service.create_backup()`, чесне відстеження `run_errors`.
- **ТЗ №18 — Завантаження та зберігання файлів (`6b42a45`):** очищення orphan-файлів при помилці `db.commit()`, UUID-суфікси та атомарний запис `.tmp` + `os.replace`, потокове обмеження 50 МБ на ZIP upload, allowlist піддиректорій/розширень на `/uploads/`, fallback `stock.facility_id`, `HTTP 413` для чеків та `HTTP 500` для помилок ФС.

## Артефакти релізу
- Підписаний **Android Release APK** (`sd-gen016-v6.13.0-release.apk`, `versionCode: 76`)
- Підписаний **Web-OTA ZIP** (`sd-gen016-web-v6.13.0.zip`, Ed25519 маніфест)
- Підписаний **Server Install ZIP** (`sd-gen016-v6.13.0-install.zip`, Ed25519 маніфест)

## Оновлення на VPS
Під час деплою автоматично виконується `alembic upgrade head` (застосовує міграцію `022_reconcile_missing_tables_and_cols`).

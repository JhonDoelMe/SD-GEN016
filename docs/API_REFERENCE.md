# Документація REST API (/api/v1 та /ota/)

**Версія API:** 6.6.6 (Industrial Graphite UI, Modular Telegram Bot, Optional TraceBox Error Tracking & Zero-`.env` Encrypted Admin Config, PDF Electronic Seal PAdES + QR Verify Portal `/verify`, Weekly Email PDF Digest Format Selector, Android 17 FCM `HIGH` & Edge-to-Edge, Smart Receipt Scanner, Modular Refactoring, Off-Hours Run Time Editing 48h, CORS `PATCH`, Google OAuth 2.0 PKCE S256 & Telegram Bot)  
**Дата набрання чинності:** 16 грудня 2026 року  

Усі маршрути API згруповані за доменними модулями та захищені за допомогою JWT Bearer токенів або HTTP-only Cookie.
Інтерактивна документація OpenAPI/Swagger доступна за адресою: `http://localhost:8000/docs` (або `http://localhost:8000/redoc`) у режимах розробки/тестування; у бойовому оточенні (`APP_ENV=production`) `/docs`, `/redoc` та `/openapi.json` вимкнені з міркувань безпеки (`v5.7.5`).

> [!NOTE]
> - **Час та стандарти**: Усі тимчасові позначки передаються та повертаються в форматі ISO 8601 (UTC або Europe/Kyiv). Форматування для користувача у звітах та інтерфейсі відповідає **ДСТУ 4163:2020**.
> - **Жорстка Multi-site ізоляція (Варіант Б)**: оператори та спостерігачі мають доступ **виключно** до свого закріпленого об'єкта (`user.facility_id`). Спроби доступу до ресурсів інших об'єктів повертають `403 Forbidden`. Адміністратори (`admin`) та `superadmin` мають глобальний доступ до всіх локацій.
> - **Ідемпотентність офлайн-операцій (`Idempotency-Key`, v5.5.0)**: критичні мутуючі запити (`/generator/start|stop|manual-run`, `/fuel/receipt|transfer|canisters/*`, `/maintenance/record`, `/faults`) приймають `idempotency_key` у тілі JSON або в заголовку `Idempotency-Key`. Повтор із тим самим ключем і тілом повертає збережену відповідь із заголовком `X-Idempotency-Replayed: true`, а зміна тіла під тим самим ключем відхиляється з `409 Conflict`.
> - **Валідація `generator_id`**: якщо передано явний `generator_id`, якого немає в базі даних, повертається `404 Not Found`. Якщо параметр відсутній (`None`) — обирається генератор за замовчуванням для дозволеного об'єкта.

---

## 1. Автентифікація (`/api/v1/auth`)

### `POST /api/v1/auth/login`
- **Опис**: Вхід у систему, валідація пароля (bcrypt) та видача JWT Bearer токена.
- **Публічний доступ**: Так (з подвійним обмеженням Rate Limiting: за парою `ip:{ip}:{login}` та глобально за обліковим записом `acct:{login}`, що унеможливлює підбір через ротацію IP).
- **Тіло запиту**:
```json
{
  "login": "operator1",
  "password": "OperatorPass123!",
  "remember_me": true
}
```
- **Відповідь (200 OK)**:
```json
{
  "access_token": "eyJhbGciOi...",
  "token_type": "bearer",
  "user": {
    "id": 2,
    "login": "operator1",
    "full_name": "Іван Оператор",
    "facility_id": 1,
    "is_superadmin": false,
    "roles": ["operator"],
    "permissions": ["generator:start", "generator:stop", "fuel:receipt", "..."]
  }
}
```
- **Безпекова примітка**: У корисне навантаження JWT додається клейм `pwd_sig` (HMAC-SHA256 підпис хешу пароля). Будь-яка зміна або скидання пароля робить старі токени недійсними на всіх пристроях.

### `GET /api/v1/auth/me` та `PUT /api/v1/auth/me`
- **Опис**: Перегляд інформації про поточного користувача (`facility_id`, ролі, дозволи, `avatar_url`, посада) та оновлення власного профілю (ПІБ, e-mail, посада).
- **Потрібен дозвіл**: Будь-який авторизований користувач (перевіряється актуальність `pwd_sig` та відсутність токена в персистентній таблиці `revoked_tokens`).

### `POST /api/v1/auth/me/avatar` та `DELETE /api/v1/auth/me/avatar`
- **Опис**: Завантаження власного фото профілю (конвертується сервером у `.webp` із вирізанням EXIF через `avatar_service.py`) або видалення аватара. Доступ до `/uploads/avatars/*` перевіряє дійсну авторизовану сесію.
- **Потрібен дозвіл**: Будь-який авторизований користувач.

### `POST /api/v1/auth/change-password`
- **Опис**: Безпечна самостійна зміна пароля поточним авторизованим користувачем.
- **Потрібен дозвіл**: Будь-який авторизований користувач.
- **Тіло запиту**:
```json
{
  "current_password": "OperatorPass123!",
  "new_password": "NewOperatorPass456!"
}
```
- **Поведінка**:
  - `200 OK`: Пароль успішно змінено.
  - `400 Bad Request`: Невірний поточний пароль або спроба встановити ідентичний пароль.
  - `422 Unprocessable Entity`: Новий пароль не відповідає політиці складності (мін. 8 символів, наявність літер та цифр).
  - **Інвалідація сесій**: Одразу після зміни пароля всі попередні токени сесій на всіх пристроях користувача перестають діяти (`401 Unauthorized`). Для продовження роботи необхідно виконати вхід із новим паролем.

### `POST /api/v1/auth/forgot-password`
- **Опис**: Запит на відновлення пароля через email. Захищено від витоку існування користувачів (завжди повертає нейтральну відповідь), атак перебором та timing-атак.
- **Публічний доступ**: Так (діє ліміт Rate Limiting: не більше 3 спроб за 15 хвилин).
- **Тіло запиту**:
```json
{
  "login_or_email": "operator1@company.com"
}
```
- **Відповідь (200 OK)**:
```json
{
  "status": "ok",
  "message": "Якщо вказаний логін або email зареєстровано в системі та має прив'язану адресу електронної пошти, інструкції для відновлення надіслано на вашу пошту."
}
```
- **Безпека**: Генерується криптографічний 32-байтовий одноразовий токен (`secrets.token_urlsafe(32)`). У базі зберігається виключно його SHA-256 хеш. Термін дії токена — **20 хвилин**.

### `POST /api/v1/auth/reset-password`

### Зовнішня авторизація (Telegram Bot та Google OAuth 2.0 / OIDC, v6.3–v6.4.5)
- `GET /api/v1/auth/providers` — публічний статус доступних провайдерів (`telegram_enabled`, `telegram_bot_username`, `google_enabled`, `allow_demo_mode_for_pending`).
- `POST /api/v1/auth/telegram/start` (`?client=apk`) та `GET /api/v1/auth/telegram/poll` — старт та опитування одноразової сесії Telegram Deep-Link (IP rate-limit: `15/хв` на `/start`, `120/хв` на `/poll`).
- `POST /api/v1/auth/google/start` (`?client=apk`), `GET /api/v1/auth/google/callback`, `GET /api/v1/auth/google/poll` — Google OAuth 2.0 / OIDC з **PKCE (`S256`)** та розумним поверненням (сайт → сайт, APK → Android Intent `ua.pp.sdgen.app`).
- `GET /api/v1/auth/return-app` — проміжна HTTPS-сторінка повернення з Telegram/браузера назад у запущений Android APK.
- `GET /api/v1/auth/open-app` — розумний перехід із Telegram-бота: на Android запускає встановлений APK (`ua.pp.sdgen.app`) через Android `intent://` із fallback на сайт, а на Desktop/iOS виконує миттєвий HTTP `302` редирект на веб-версію.
- `POST /api/v1/auth/me/telegram/link-start`, `GET /api/v1/auth/me/telegram/link-poll`, `DELETE /api/v1/auth/me/telegram` — самостійна прив'язка/відв'язка Telegram у профілі.
- `POST /api/v1/auth/me/google/link-start`, `GET /api/v1/auth/me/google/link-poll`, `DELETE /api/v1/auth/me/google` — самостійна прив'язка/відв'язка Google у профілі.
- `POST /api/v1/telegram/webhook` — приймає оновлення від Telegram Bot API з перевіркою `X-Telegram-Bot-Api-Secret-Token` (`hmac.compare_digest`).
- `GET /api/v1/users/{id}/analytics` — персональна аналітика активності користувача (входи/виходи, IP, пристрої, KPI дій, таймлайн; `SuperAdmin` — усі, `Admin` — лише свій об'єкт, без експорту).
- `POST /api/v1/users/{source_id}/link-to/{target_id}` та `POST /api/v1/users/{id}/assign-external` — об'єднання зовнішнього `viewer` з існуючим співробітником або призначення об'єкта та ролі.
- `GET /privacy` та `GET /terms` — публічні сторінки Політики конфіденційності та Умов використання (для Google OAuth Branding і Telegram BotFather).
- **Опис**: Встановлення нового пароля за дійсним одноразовим токеном відновлення.
- **Публічний доступ**: Так.
- **Тіло запиту**:
```json
{
  "token": "dGhpcy1pcy1hLXNhbXBsZS1zZWN1cmUtdG9rZW4...",
  "new_password": "NewSecurePassword2026!"
}
```
- **Відповідь (200 OK)**:
```json
{
  "message": "Пароль успішно змінено. Тепер ви можете увійти з новим паролем."
}
```
- **Безпека**:
  - Токен маркується як використаний (`used = True`) і не може бути застосований повторно;
  - Оновлення пароля змінює `pwd_sig`, що миттєво робить недійсними всі раніше видані JWT токени на всіх пристроях користувача;
  - Якщо в налаштуваннях увімкнено сповіщення, користувач отримує лист-підтвердження про зміну пароля з фіксацією часу та IP.

### `POST /api/v1/auth/logout`
- **Опис**: Завершення сесії. Додає поточний токен до персистентної таблиці відкликаних токенів у БД (`revoked_tokens`), очищує сесійні Cookies та фіксує подію в українізованому аудиті.
- **Потрібен дозвіл**: Будь-який авторизований користувач.

---

## 2. Локації та Об'єкти (`/api/v1/facilities`)

### `GET /api/v1/facilities`
- **Опис**: Отримання переліку об'єктів. Для `operator`/`viewer` автоматично фільтрується виключно до їхнього `user.facility_id`. Для `admin`/`superadmin` повертає повний список.
- **Потрібен дозвіл**: Будь-який авторизований користувач (`get_current_user` + `verify_facility_access`).

### `POST /api/v1/facilities`
- **Опис**: Створення нового виробничого майданчика або локації.
- **Потрібен дозвіл**: `facility:configure` (ролі `admin`, `superadmin`).
- **Тіло запиту**:
```json
{
  "name": "Основна Резиденція (Київ)",
  "address": "вул. Хрещатик, 1",
  "description": "Головна виробнича база",
  "timezone": "Europe/Kyiv",
  "default_fuel_provider": "wog",
  "is_active": true
}
```
- **Параметр `default_fuel_provider`**: основна мережа АЗС за замовчуванням для об'єкта (`"wog"` або `"okko"`, за замовчуванням `"wog"`).

### `GET /api/v1/facilities/{facility_id}`
- **Опис**: Детальна інформація про локацію разом із генераторами та складами ПММ.
- **Потрібен дозвіл**: Будь-який авторизований користувач. Для `operator`/`viewer` дозволено лише якщо `facility_id == user.facility_id` (інакше `403 Forbidden`).

### `GET /api/v1/facilities/overview` *(v5.9.0)*
- **Опис**: Мульти-об'єктне зведення мережі для керівника / оператора: загальні лічильники (кількість об'єктів, генераторів, активних станцій, несправностей, активних попереджень УкрГМЦ / тривог) та картка кожного доступного об'єкта з генераторами, залишками палива в баку/складі/каністрах, лічильником до наступного ТО, несправностями, індикатором заміру, поточною погодою та небезпечними погодними явищами.
- **Потрібен дозвіл**: Будь-який авторизований користувач (для `operator`/`viewer` автоматично повертаються лише закріплені об'єкти).

### `PUT /api/v1/facilities/{facility_id}`
- **Опис**: Оновлення реквізитів або статусу локації, включаючи основну мережу АЗС (`default_fuel_provider`: `"wog"` або `"okko"`), місто (`city`) та налаштування моніторингу графіків відключень YASNO (`yasno_enabled`, `yasno_region_id`, `yasno_dso_id`, `yasno_group`).
- **Потрібен дозвіл**: `facility:configure`.

### `GET /api/v1/facilities/yasno/options` *(v6.0.0)*
- **Опис**: Повертає актуальний довідник регіонів, ОСР та живий список черг безпосередньо з API YASNO для вибраного `(region_id, dso_id)` (із коректним мапінгом регіонів, напр. `902` Київ → `25`, підтримкою розширеної нумерації черг `1.1..60.1`).
- **Потрібен дозвіл**: Будь-який авторизований користувач.

### `GET /api/v1/facilities/{facility_id}/outage-schedule` та `GET /api/v1/facilities/{facility_id}/yasno`
- **Опис**: Отримання актуального прогнозу та погодинного графіка планових/ймовірних відключень електроенергії (YASNO / ДТЕК / ЦЕК) для обраного об'єкта за його чергою/підгрупою (наприклад, група `3.2` у м. Самар). Кешується на 15 хвилин; містить поля `is_outage_now`, `current_outage`, `yasno_updated_on`, `checked_at`, а також `work_schedule_start`, `work_schedule_end`, `enforce_work_schedule` (`v6.5.0`) — клієнт обрізає розрахунок готовності палива строго по робочому інтервалу об'єкта, ігноруючи нічні години.
- **Потрібен дозвіл**: Будь-який авторизований користувач (для `operator`/`viewer` — лише свій закріплений об'єкт).
- **Відповідь (200 OK)**:
```json
{
  "facility_id": 1,
  "facility_name": "Основний об'єкт (м. Самар)",
  "enabled": true,
  "region_id": 3,
  "dso_id": 301,
  "group": "3.2",
  "today": {
    "date": "2026-10-26",
    "status": "SCHEDULE_APPLIED",
    "slots": [
      {
        "start": "06:00",
        "end": "10:00",
        "type": "DEFINITE"
      },
      {
        "start": "14:00",
        "end": "18:00",
        "type": "PROBABLE"
      }
    ],
    "timeline": [
      { "hour": 0, "type": "DEFINITE", "is_current": false },
      { "hour": 10, "type": "NOT_PLANNED", "is_current": true }
    ]
  },
  "tomorrow": {
    "date": "2026-10-27",
    "status": "NO_OUTAGES",
    "slots": [],
    "timeline": []
  },
  "next_outage": {
    "type": "DEFINITE",
    "start": "14:00",
    "minutes_left": 185,
    "time_left_formatted": "3 год 5 хв"
  },
  "last_updated_at": "2026-10-26T10:15:00"
}
```

### `DELETE /api/v1/facilities/{facility_id}`
- **Опис**: Видалення або каскадне очищення об'єкта.
- **Query-параметр `cascade`** (опціонально, `bool`, за замовчуванням `false`):
  - Якщо `cascade=false`: видалення дозволено лише за умови відсутності активних генераторів та складів (інакше `400 Bad Request`).
  - Якщо `cascade=true`: повне каскадне видалення об'єкта разом із пов'язаними генераторами, складами ПММ, сеансами напрацювання, записами ТО, дефектами та записами інвентаризаційних коригувань (`system_adjustments`) без порушення foreign key constraints.
- **Потрібен дозвіл**: **Виключно SuperAdmin** (`get_current_superadmin`), дія записується в незмінний журнал системного аудиту (`FACILITY_DELETE`).

---

### `GET /api/v1/facilities/{facility_id}/weather`
- **Опис**: Отримання актуальних метеорологічних умов, **5-денного прогнозу OpenWeatherMap (`forecast`)** та інженерних рекомендацій для генератора на обраному об'єкті (`updated_at` у `Europe/Kyiv`).
- **Кешування**: 20 хвилин (`WEATHER_CACHE_MINUTES`) у пам'яті бекенду. Підтримує `?force=true`.
- **Потрібен дозвіл**: Авторизований користувач із доступом до об'єкта.

### `GET /api/v1/facilities/{facility_id}/alert`
- **Опис**: Отримання поточного статусу повітряної безпеки об'єкта (`green` / `yellow` / `red`, без штучного підвищення рівнів), розширеного типу загрози (`drones`, `tactic_aircraft`, `air_defense`, `missile_danger`, `cruise`, `strategic_aircraft`, `ballistic`, `mig31k`, `bombs`, `artillery`, `urban_fights`, `chemical`, `nuclear`), результату прозорої звірки провайдерів (`verification_status`: `verified` / `discrepancy` / `insurance_hold` / `single_source` / `mock`, `verification_note`, `discrepancy_note`, `has_higher_alt_level`, масив `sources` по кожному провайдеру) та інструкції цивільного захисту.
- **Кешування**: 15 с (`ALERTS_CACHE_SECONDS`) / 60 с (`UKRAINE_ALARM_CACHE_SECONDS`) при паралельній звірці `alerts.in.ua` + `api.ukrainealarm.com` (або `MockAlertProvider`). Підтримує `?force=true`.
- **Потрібен дозвіл**: Авторизований користувач із доступом до об'єкта.

### `GET /api/v1/facilities/{facility_id}/status-indicators`
- **Опис**: Об'єднаний легкий ендпоінт швидкого паралельного отримання погоди (`weather` з 5-денним прогнозом) та тривог (`alert` з двоканальною звіркою) в одному запиті для шапки PWA.
- **Потрібен дозвіл**: Авторизований користувач із доступом до об'єкта.

### `POST /api/v1/facilities/demo-alert`
- **Опис**: Тестова зміна статусу тривоги для навчання чергового персоналу та перевірки стробоскопічної анімації і push-сповіщень.
- **Потрібен дозвіл**: **Виключно SuperAdmin** (`get_current_superadmin`).

---

## 3. Генератори та Сесії Роботи (`/api/v1/generator`)

### `GET /api/v1/generator`
- **Опис**: Отримання стану генератора за `?generator_id=X` або дефолтного для дозволеного об'єкта.
- **Потрібен дозвіл**: `generator:view` (перевіряється належність генератора до об'єкта користувача).
- **Помилки**: `404 Not Found` (якщо явний `generator_id` не існує), `403 Forbidden` (якщо генератор належить іншому об'єкту).

### `GET /api/v1/generator/list`
- **Опис**: Отримання списку генераторів (з можливістю фільтрації `?facility_id=X`).
- **Потрібен дозвіл**: `generator:view`.

### `POST /api/v1/generator`
- **Опис**: Додавання нового генератора в парк обладнання.
- **Потрібен дозвіл**: `generator:configure`.
- **Тіло запиту**:
```json
{
  "facility_id": 1,
  "name": "Honda EU30i",
  "model": "EU30i",
  "manufacturer": "Honda",
  "serial_number": "SN-HONDA-2026-001",
  "rated_power_kw": 3.0,
  "tank_capacity_l": 13.0,
  "fuel_type": "А-95",
  "nominal_consumption_l_per_h": 1.5,
  "initial_operating_hours": 0.0,
  "maintenance_interval_hours": 100.0,
  "timezone": "Europe/Kyiv"
}
```

### `PUT /api/v1/generator/{generator_id}`
- **Опис**: Редагування паспортних параметрів та налаштувань генератора.
- **Потрібен дозвіл**: `generator:configure`.

### `DELETE /api/v1/generator/{generator_id}`
- **Опис**: Видалення генератора або м'яке архівування (`ARCHIVED`) за наявності історичних записів.
- **Потрібен дозвіл**: `generator:configure`.

### `POST /api/v1/generator/{generator_id}/restore`, `POST .../transfer-facility`, `POST .../reconcile`
- **Опис**: Відновлення архівованого генератора (`restore`), контрольоване перенесення генератора на інший об'єкт (`transfer-facility`) та діагностика/відновлення узгодженого статусу (`reconcile`).
- **Потрібен дозвіл**: `generator:configure`.

### `POST /api/v1/generator/start`
- **Опис**: Запуск генератора в режимі реального часу. Перевіряє права доступу до об'єкта, графік роботи, 60-секундний таймер охолодження (`BR-GEN-14`), відсутність критичних несправностей та наявність палива. Підтримує прапорець `force_start_with_maintenance: bool` для запуску генератора з простроченим регламентом ТО під відповідальність оператора.
- **Потрібен дозвіл**: `generator:start`.

### `POST /api/v1/generator/stop`
- **Опис**: Зупинка генератора (дозволена у будь-який час доби). Розраховує тривалість сесії, списання палива, приріст мотогодин.
- **Запобіжник помилки вводу (Typo Guard)**: Якщо приріст напрацювання перевищує 14 год або суттєво відхиляється від таймера (> 2.0 год), сервер повертає `400 Bad Request` із вимогою підтвердження (`force_confirm: true`).
- **Потрібен дозвіл**: `generator:stop`.

### `POST /api/v1/generator/manual-run`, `GET /api/v1/generator/active-run`, `GET /api/v1/generator/runs`
- **Опис**: Ретроспективне внесення сесії (`manual-run`, підтримує `force_confirm: bool`), отримання поточного активного запуску (`active-run`) та перегляд журналу запусків (`runs`, із параметром `?include_test=true` для показу тестових пусків).
- **Потрібен дозвіл**: `generator:start` (для `manual-run`), авторизований користувач (для читання в межах об'єкта).

### Керування тестовими пусками (`/api/v1/generator/runs/*`, v5.9.6)
- **`POST /api/v1/generator/runs/{run_id}/toggle-test`**: Перемикає статус пуску між бойовим і тестовим (`is_test` / `status="TEST"`), перераховуючи облік (`admin`/`superadmin`).
- **`DELETE /api/v1/generator/runs/{run_id}`**: Видалення позначеного тестового пуску (`admin`/`superadmin`).
- **`POST /api/v1/generator/runs/cleanup-short`**: Масове позначення або очищення коротких пусків молодших за `test_run_threshold_seconds` (`admin`/`superadmin`).

### `PATCH /api/v1/generator/runs/{run_id}/times` *(v6.5.1–v6.5.2)*
- **Опис**: Коригування часу початку (`start_time`) та зупинки (`end_time`) завершеної бойової зміни у **48-годинному вікні** (на випадок, якщо оператор забув вчасно зупинити генератор).
- **Доступ та обмеження**:
  - Ролі: лише **Admin** (у межах свого об'єкта) та **SuperAdmin**.
  - **Суворе обмеження неробочого часу (для обох ролей):** дозволено виключно поза робочим графіком об'єкта (`work_schedule_start–work_schedule_end`), при зупиненому генераторі та без активного режиму вимірювання (`HTTP 423`).
  - Зміна має бути завершена (`COMPLETED`), не тестова (`is_test = false`), не старша 48 годин і не перетинатися з іншими змінами (`HTTP 409`).
- **Атомарний перерахунок**: перераховує тривалість, `current_operating_hours`, статус та `MaintenanceSchedule.next_due_hours`, залишок палива в баку (`fuel_tank_level_l`); надлишок понад `tank_capacity_l` автоматично повертається на відповідний склад `FuelStock` та в `CanisterPool.reserve_liters` (із автопереведенням порожніх каністр у повні при досягненні `canister_volume_l` та записом `CanisterTransaction` `RUN_EDIT_REFUND`). У журнал аудиту записується подія `GENERATOR_RUN_TIME_EDITED` із обов'язковим полем `reason`.
- **Тіло запиту**: `{"start_time": "2026-12-06T15:09:00", "end_time": "2026-12-06T17:20:00", "reason": "Оператор забув натиснути Стоп"}` (наївний час трактується як локальний `Europe/Kyiv`).
- **CORS (`v6.5.2`)**: метод `PATCH` дозволено в `DynamicCORSMiddleware` (`GET, POST, PUT, PATCH, DELETE, OPTIONS`) для безперебійної роботи крос-доменних запитів з Android Capacitor APK (`https://localhost`).

---

## 4. Паливний Баланс та Рух ПММ (`/api/v1/fuel`)

### `GET /api/v1/fuel/summary`
- **Опис**: Зведений паливний баланс у межах дозволеного об'єкта (запаси складів, пальне в баках, розрахунок витрат).
- **Потрібен дозвіл**: `fuel:view`.

### `GET /api/v1/fuel/stock`, `GET /api/v1/fuel/stocks` та CRUD складів
- **`GET /api/v1/fuel/stock` / `GET /api/v1/fuel/stocks`**: Перелік складів пального (з урахуванням ізоляції об'єктів `facility_id`). Потрібен дозвіл: `fuel:view`.
- **`POST /api/v1/fuel/stocks`** *(або `/stock/new`)*, **`PUT /api/v1/fuel/stocks/{stock_id}`**, **`DELETE /api/v1/fuel/stocks/{stock_id}`**: Створення, редагування та архівування/видалення складу. Потрібен дозвіл: `fuel:configure`.

### `POST /api/v1/fuel/receipt` та `GET /api/v1/fuel/receipts`
- **Опис**: Оприбуткування палива на склад ПММ за чеком або накладною із фіксацією постачальника/мережі АЗС (та перегляд історії `GET /receipts`).
- **Запобіжник партії та ціни (Scale & Price Sanity Check)**: Об'єм понад 1000 л або розрахункова ціна поза межами 15–250 грн/л блокуються з кодом `400 Bad Request`, якщо не встановлено `force_confirm: true`.
- **Потрібен дозвіл**: `fuel:receipt` (тільки для складів власного об'єкта).
- **Тіло запиту**:
```json
{
  "stock_id": 1,
  "liters": 100.0,
  "cost_total": 9290.0,
  "supplier": "АЗК WOG №12",
  "invoice_number": "ЧЕК-7812",
  "driver_name": "Іваненко І.І.",
  "fuel_provider": "wog",
  "comment": "Планове оприбуткування",
  "force_confirm": false
}
```
- **Параметр `fuel_provider`**: `"wog"`, `"okko"` або `"other"` (якщо не вказано, автоматично успадковується `default_fuel_provider` закріпленого об'єкта). Якщо `cost_total` не передано (або 0), вартість розраховується автоматично за актуальною ціною обраної мережі АЗС.

### `PUT /api/v1/fuel/receipt/{receipt_id}`
- **Опис**: Редагування раніше створеного надходження ПММ у межах **72 годин** від моменту створення (`created_at`). При зміні літрів транзакційно перераховує залишок складу ПММ (із забороною від'ємного залишку) та автоматично синхронізує пов'язаний пул каністр (`RECEIPT_EDIT`, із перевіркою максимальної місткості пулу). Усі зміни фіксуються в журналі аудиту (`FUEL_RECEIPT_UPDATED`) з обов'язковою причиною (`edit_reason`).
- **Потрібен дозвіл**: **Admin** або **SuperAdmin** (`get_current_admin`).
- **Обмеження**: `403 Forbidden` після завершення 72 годин; `423 Locked` під час активної інвентаризації; `400 Bad Request` при від'ємному залишку, перевищенні місткості пулу каністр або спрацюванні запобіжників об'єму/ціни без `force_confirm=true`.
- **Тіло запиту** (усі редаговані поля опціональні, `edit_reason` — обов'язкове, від 3 символів):
```json
{
  "fuel_provider": "okko",
  "liters": 65.0,
  "cost_total": 3900.0,
  "driver_name": "Іваненко О.",
  "receipt_number": "Чек №1045",
  "comment": "Уточнення за оригіналом чека",
  "edit_reason": "Помилково вказано мережу АЗС та об'єм",
  "force_confirm": false
}
```

### `POST /api/v1/fuel/transfer` та `GET /api/v1/fuel/transfers`
- **Опис**: Внутрішнє переміщення (заправка бака генератора зі складу ПММ того ж об'єкта) з автоматичним списанням резерву й відкриттям повних каністр (якщо до складу прив'язано пул каністр), та журнал переміщень (`GET /transfers`). Під час інвентаризації `PENDING_INVENTORY`/`PENDING_APPROVAL` повертає `HTTP 423 Locked`.
- **Потрібен дозвіл**: `fuel:transfer` / `fuel:view`.

### Пули каністр та резервна ємність (`/api/v1/fuel/canisters`, v5.4.2–v5.4.4)
- **`GET /api/v1/fuel/canisters`**: Перелік пулів каністр об'єкта (`full_count`, `empty_count`, `away_refill_count`, `reserve_liters`) (`fuel:view`).
- **`POST /api/v1/fuel/canisters`**, **`PUT /api/v1/fuel/canisters/{pool_id}`**, **`DELETE /api/v1/fuel/canisters/{pool_id}`**: Створення, налаштування та видалення порожнього пулу (`fuel:configure`).
- **`POST /api/v1/fuel/canisters/{pool_id}/dispatch`** *(На АЗС)* та **`.../return-empty`** *(Повернули порожніми)* (`fuel:transfer`, підтримують `idempotency_key`).
- **`POST /api/v1/fuel/canisters/{pool_id}/receive`**: Уніфікований прийом заправлених каністр (`source="auto"` списує тару спочатку з «На АЗС», далі з «Порожніх») із розрахунком літрів, авто-чеком WOG/OKKO, виконавцем та номером чека (`fuel:receipt`).
- **`GET /api/v1/fuel/canisters/transactions`**: Журнал транзакцій каністр зі знімками станів `before → after` (`fuel:view`).

---

## 5. Технічне Обслуговування (`/api/v1/maintenance`)

### `GET /api/v1/maintenance/schedule` та `GET /api/v1/maintenance/schedules`
- **Опис**: Графік регламентних робіт для одного генератора (`schedule`, `404` при неіснуючому `generator_id`) або перелік графіків активних генераторів з фільтром `?facility_id=X` (`schedules`).
- **Потрібен дозвіл**: `maintenance:view`.

### `POST /api/v1/maintenance/schedule/recalculate`
- **Опис**: Примусовий перерахунок залишкового ресурсу та дедлайнів ТО.
- **Потрібен дозвіл**: `maintenance:perform_scheduled`.

### `POST /api/v1/maintenance/record`
- **Опис**: Фіксація факту проведення регламентного (`SCHEDULED`) або проміжного (`INTERMEDIATE`) ТО, а також скидання лічильника ТО після обслуговування сервісною службою.
- **Потрібен дозвіл**: `maintenance:perform_scheduled` або `maintenance:create_intermediate`.
- **Тіло запиту**:
```json
{
  "generator_id": 1,
  "maintenance_type": "SCHEDULED",
  "operating_hours": 600.0,
  "work_description": "Планове регламентне ТО (сервісна служба)",
  "consumables_used": "Моторна олива 10W-40 1.1л, фільтри",
  "cost": 1500.0,
  "comment": "Виїзне ТО, акт №12"
}
```
- **Параметр `operating_hours`** (`Optional[float]`): дозволяє адміністратору вказати точні мотогодини проведення робіт (актуально, коли сервісна служба провела ТО та повідомила про це пізніше). Оновлює `last_performed_hours` на вказане значення та зміщує планку `next_due_hours` на `+interval_hours` вперед (+300 год).

---

## 6. Журнал Несправностей (`/api/v1/faults`)

### `GET /api/v1/faults`
- **Опис**: Перелік несправностей у межах дозволеного об'єкта.
- **Потрібен дозвіл**: `faults:view`.

### `POST /api/v1/faults`
- **Опис**: Реєстрація дефекту (пріоритет `CRITICAL` блокує програмний пуск генератора до його закриття).
- **Потрібен дозвіл**: `faults:create`.

### `PUT /api/v1/faults/{fault_id}/status`
- **Опис**: Зміна статусу дефекту (`NEW` -> `ACCEPTED` -> `IN_PROGRESS` -> `RESOLVED` -> `CLOSED`).
- **Потрібен дозвіл**: `faults:manage`.

---

## 7. Web Push Сповіщення (`/api/v1/notifications`)

### `GET /api/v1/notifications/vapid-public-key`
- **Опис**: Отримання відкритого VAPID ключа сервера для підписки в браузері.
- **Публічний доступ**: Так.

### `POST /api/v1/notifications/subscribe`
- **Опис**: Реєстрація `PushSubscription` пристрою.
- **SSRF Захист**: Валідація ендпоінта дозволяє виключно протокол HTTPS та перевірені домени офіційних сервісів (`fcm.googleapis.com`, `push.services.mozilla.com`, `push.apple.com`, `notify.windows.com`). Локальні хости, приватні IP-адреси (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.169.254`) відхиляються з помилкою `422 Unprocessable Entity`.
- **Потрібен дозвіл**: Будь-який авторизований користувач.

### `POST /api/v1/notifications/unsubscribe`
- **Опис**: Відкликання push-підписки пристрою.
- **IDOR Захист**: Дозволено відписувати виключно підписки, що належать поточному авторизованому користувачу (`403 Forbidden` при спробі маніпуляції чужими записами).
- **Потрібен дозвіл**: Будь-який авторизований користувач.

### `GET /api/v1/notifications/settings` та `PUT /api/v1/notifications/settings`
- **Опис**: Отримання та оновлення глобальних перемикачів Web Push сповіщень (`notifications_enabled`, `notify_generator_start`, `notify_generator_stop`, `notify_low_fuel`, `low_fuel_threshold_l`, `notify_maintenance`, `max_maintenance_notifications_per_day`, `notify_critical_faults`, `notify_yasno_outages`, `notify_air_alerts`, `notify_air_alert_end`, `notify_weather_warnings`, `weather_warning_min_level`: `"yellow" | "orange" | "red"`).
- **Потрібен дозвіл**: `notifications:view` (`GET`) / `notifications:configure` (`PUT`).

### `POST /api/v1/notifications/check-maintenance/{generator_id}`
- **Опис**: Ручна перевірка регламенту ТО та надсилання нагадування з урахуванням добового ліміту.
- **Потрібен дозвіл**: Авторизований користувач із доступом до об'єкта генератора.

### `POST /api/v1/notifications/test`
- **Опис**: Надсилання безпечного тестового сповіщення.
- **Ізоляція отримувачів**: Доставляється **виключно на власні зареєстровані пристрої поточного користувача**, унеможливлюючи спам чи фішинг інших співробітників.
- **Потрібен дозвіл**: `notifications:configure`.

### `GET /api/v1/notifications/logs`
- **Опис**: Отримання журналу історії надісланих сповіщень.
- **Потрібен дозвіл**: `notifications:view`.
- **Ізоляція**: Для ролей `operator` та `viewer` автоматично фільтрується виключно за закріпленим `user.facility_id`. Для `admin` та `superadmin` доступна вся історія або фільтрація через `?facility_id=X`.

### `DELETE /api/v1/notifications/logs`
- **Опис**: Безповоротне очищення журналу надісланих сповіщень.
- **Потрібен дозвіл**: `admin` або `superadmin` (з перевіркою `notifications:configure`).
- **Query-параметр `facility_id`** (опціонально): очищення логів конкретної філії або всієї системи (для superadmin).
- **Аудит**: Фіксується в журналі системного аудиту (`NOTIFICATION_LOGS_CLEARED`) із фіксацією кількості видалених рядків та IP-адреси адміністратора.

### Нативні мобільні push-сповіщення Android FCM HTTP v1 (`/api/v1/notifications/fcm/*`, v5.6.5)
- **`GET /api/v1/notifications/fcm/status`**: Перевірка стану серверного Firebase Cloud Messaging та активних підписок поточного користувача.
- **`POST /api/v1/notifications/fcm/subscribe`**: Реєстрація або оновлення FCM registration token для пристрою Android APK.
- **`POST /api/v1/notifications/fcm/unsubscribe`**: Відкликання FCM-токена пристрою (захищено перевіркою власника).

### Центр сповіщень у шапці (`/api/v1/notifications/feed`, `/read`, v5.7.0–v5.7.2)
- **`GET /api/v1/notifications/feed`**: Повертає останні сповіщення для об'єкта поточного користувача з обчисленим прапорцем `is_read` та загальним лічильником непрочитаних `unread_count` на основі `notification_reads` (у режимі `notifications:view` / авторизований користувач).
- **`POST /api/v1/notifications/read`**: Позначає одне або всі сповіщення як прочитані (`notification_id` або масове прочитання) для поточного користувача.

---

## 8. Звітність та Експорт (`/api/v1/reports`)

### `GET /api/v1/reports/summary` та `GET /api/v1/reports/export`
- **Опис**: Отримання зведених аналітичних KPI за обраний період із дотриманням ізоляції об'єктів, включно з економікою експлуатації (`effective_fuel_price_per_liter`, `fuel_consumed_cost_uah`, `operating_total_cost_uah`, `cost_per_operating_hour_uah`, `fuel_cost_per_hour_uah`, `maintenance_cost_per_hour_uah`).
- **Потрібен дозвіл**: `reports:view` / `reports:export`.

### `GET /api/v1/reports/export-excel`
- **Опис**: Генерація та вивантаження офіційної книги Excel (`.xlsx`) на **6 аркушів** за стандартами ДСТУ 4163:2020:
  1. **Загальний звіт** (зведений дашборд KPI, характеристики об'єкта та генератора);
  2. **Звіт по днях** (безперервна календарна сітка, хронометраж сесій роботи, споживання палива);
  3. **Рух палива та Склад ПММ** (надходження палива, заправки в бак, залишки складів);
  4. **Технічне обслуговування** (журнал регламентних та проміжних робіт, вартість);
  5. **Журнал несправностей та інцидентів** (дефекти, вплив на роботу, дії з усунення);
  6. **Заміри та інвентаризація** (історія вимірів витрат «від повного до повного» та актів інвентаризації, v5.6.0).
  *(Журнал операційного аудиту вилучено з загального бізнес-звіту та перенесено до окремого аудиторського експорту Суперадміністратора).*
- **Потрібен дозвіл**: `reports:export`.

### `GET /api/v1/reports/export-pdf` *(v6.0.0–v6.6.0)*
- **Опис**: Генерація та вивантаження багатосторінкового офіційного операційного звіту у форматі **PDF (A4 Landscape)** за стандартом ДСТУ 4163:2020 (кирилиця, повторення шапок таблиць, нумерація сторінок, паспорт об'єкта/генератора, KPI + вартість мотогодини, журнал пусків без тестових, рух палива, ТО, несправності, акти замірів та блок підпису).
- **Електронна печатка PAdES (`v6.6.0`)**: кожен PDF-звіт автоматично підписується сертифікаційним підписом **PAdES-B-B (`DocMDP NO_CHANGES`)**, отримує візуальну печатку з QR-кодом, реєструється в таблиці `issued_reports` та повертає заголовки `X-Report-UID` і `X-Report-SHA256`.
- **Потрібен дозвіл**: `reports:export`.

### `GET /api/v1/reports/verify/{report_uid}`, `POST /api/v1/reports/verify-file` та `GET /verify/{report_uid}` *(v6.6.0)*
- **Опис**: Публічна (без авторизації) перевірка автентичності виданих PDF-звітів SD-GEN016.
  - `GET /api/v1/reports/verify/{report_uid}` — повертає еталонні реквізити документа з реєстру `issued_reports` (об'єкт, генератор, період, дата формування, ініціатор, підсумки, `sha256_hash`).
  - `POST /api/v1/reports/verify-file` (`multipart/form-data`: `file` PDF до 20 МБ + опційний `report_uid`) — перевіряє побайтовий `SHA-256` проти реєстру БД та криптографічну цілісність PAdES (`status`: `VALID` | `TAMPERED` | `MISMATCH_UID` | `NOT_FOUND`).
  - `GET /verify` та `GET /verify/{report_uid}` — веб-портал перевірки з drag-and-drop завантаженням PDF.
- **Щотижневий Email-звіт (`email_weekly_report_format`, `v6.6.0`)**: системне налаштування приймає `pdf` (за замовчуванням), `xlsx` або `both` і використовується як у планувальнику, так і в `POST /api/v1/system/email/weekly-digest/send`.

---

## 9. Резервне Копіювання (`/api/v1/backups`)

> [!IMPORTANT]
> Усі операції модуля резервного копіювання доступні **виключно SuperAdmin** (`is_superadmin = True`).

### `GET /api/v1/backups`
- **Опис**: Список наявних резервних копій, їхній розмір, SHA-256 хеші та кількість записів у таблицях.

### `POST /api/v1/backups`
- **Опис**: Створення повної (`full`) або часткової (`partial`/`db_only`) резервної копії.
- **Безпека**: Автоматично маскує значення паролів, ключів шифрування та рядків підключення до БД у конфігураційних файлах (`***REDACTED***`).

### `GET /api/v1/backups/{filename}/download`
- **Опис**: Завантаження ZIP-архіву резервної копії.
- **Безпека**: Захист від Path Traversal у назві файлу.

### `GET /api/v1/backups/{filename}/inspect`
- **Опис**: Перевірка цілісності архіву та читання `manifest.json` перед відновленням.

### `POST /api/v1/backups/{filename}/restore`
- **Опис**: Відновлення системи з наявного архіву на сервері. Потребує підтвердження `confirmation: "ВІДНОВИТИ"`.
- **Безпека**: Автоматично створює запобіжний зліпок перед початком очищення таблиць.

### `POST /api/v1/backups/upload-restore`
- **Опис**: Завантаження зовнішнього ZIP-архіву з комп'ютера адміністратора та відновлення системи.
- **Обмеження та захист**:
  - **Ліміт розміру**: Максимум **100 МБ** (`413 Payload Too Large`), обробляється потоковим читанням блоками по 64 КБ;
  - **Захист від Zip Slip**: перевірка шляхів файлів усередині архіву (заборона `..` та виходу за межі цільового каталогу);
  - **Захист від Zip Bomb**: ліміт розпакованого обсягу до 500 МБ або 10 000 файлів.

### `GET /api/v1/backups/settings` та `PUT /api/v1/backups/settings`
- **Опис**: Перегляд та оновлення розкладу автоматичного резервного копіювання (`backup_auto_enabled`, `backup_schedule_time`, `backup_frequency`, `backup_retention_count`, `backup_default_type`).

### `DELETE /api/v1/backups/{filename}`
- **Опис**: Видалення архіву резервної копії з диска сервера.

---

## 10. Системний Моніторинг та Налаштування (`/api/v1/system`)

### `GET /api/v1/system/status`
- **Опис**: Моніторинг стану сервера (CPU, RAM, диск, uptime, статус БД, часовий пояс).
- **Anti-Fingerprinting**: Публічна відповідь надає мінімальну інформацію про платформу без розкриття чутливих патч-версій ядра чи Python.

### `GET /api/v1/system/fuel-prices`
- **Опис**: Актуальні роздрібні ціни на пальне з інтегрованих парсерів мереж АЗК WOG та OKKO.
- **Потрібен дозвіл**: `fuel:view`.
- **Відповідь (200 OK)**:
```json
{
  "wog": {
    "A95": 92.90,
    "DP": 103.50,
    "last_updated": "2026-11-02T16:27:11+02:00"
  },
  "okko": {
    "PULLS95": 94.99,
    "A95": 91.99,
    "PULLSDIESEL": 105.99,
    "DIESEL": 102.99,
    "last_updated": "2026-11-02T16:27:11+02:00"
  }
}
```

### `POST /api/v1/system/fuel-prices/refresh`
- **Опис**: Примусова актуалізація роздрібних цін мереж АЗК WOG та OKKO.
- **Потрібен дозвіл**: `admin` або `superadmin`.
- **Query-параметр `provider`** *(опціонально)*: `"wog"` або `"okko"`. Якщо не вказано, оновлюються обидві мережі.

### `POST /api/v1/system/email/test`
- **Опис**: Тестова відправка листа для верифікації працездатності поштового шлюзу (Primary, Fallback або Failover).
- **Потрібен дозвіл**: `admin` або `superadmin`.
- **Тіло запиту**:
```json
{
  "recipient": "admin@maxi-ua.com",
  "provider": "failover"
}
```
- **Параметр `provider`**: `primary` (перевірка основного SMTP), `fallback` (перевірка резервного SMTP), `failover` (автоматичне перемикання при відмові основного).

### `GET /api/v1/system/settings` та `PUT /api/v1/system/settings`
- **Опис**: Отримання та оновлення динамічних системних параметрів організації: робочий регламент, часовий пояс, тарифи, пороги контролю палива, параметри WOG, параметри поштового шлюзу (SMTP Primary/Fallback/Weekly) та **стартовий зв'язаний ланцюжок за замовчуванням** (`default_facility_id`, `default_generator_id`, `default_fuel_stock_id`).
- **Потрібен дозвіл**: `settings:manage` (`admin`, `superadmin`).
- **Безпека**: Паролі SMTP шлюзів маскуються (`********`) у відповідях API.

### `POST /api/v1/system/email/weekly-digest/send`
- **Опис**: Ручний запуск формування та відправки щотижневого фірмового HTML-звіту (вкладений файл Excel на **6 аркушів**) на вказану адресу або отримувачам із системних налаштувань.
- **Потрібен дозвіл**: `admin` або `superadmin`.
- **Query-параметр `recipient`** (опціонально): email або список через кому. Якщо не вказано — береться з параметра `email_weekly_recipients`.
- **Query-параметр `facility_id`** (опціонально): ідентифікатор цільового об'єкта для генерації книги Excel. Якщо не вказано — автоматично обирається `default_facility_id` або перший активний об'єкт.

### `POST /api/v1/system/reset`
- **Опис**: Безпечне очищення бази даних або скидання до заводського стану.
- **Потрібен дозвіл**: **Виключно SuperAdmin** з підтвердженням пароля адміністратора та кодовим словом `ОЧИСТИТИ` або `RESET`.

---

## 11. Аудит та Системні Коригування (`/api/v1/audit`, `/api/v1/adjustments`)

### `GET /api/v1/audit`
- **Опис**: Отримання незмінного списку останніх подій системного та операційного аудиту.
- **Потрібен дозвіл**: `audit:view`.

### `GET /api/v1/audit/export-excel`
- **Опис**: Генерація та вивантаження окремої офіційної книги Excel (`.xlsx`) аудиту за стандартами ДСТУ 4163:2020 на 2 аркуші:
  1. **Журнал дій аудиту** (хронологія дій персоналу, IP-адреси, параметри та зліпки операцій);
  2. **Системні коригування** (реєстр змін мотогодин і залишків палива з причинами та номерами актів інвентаризації).
- **Параметри запиту (Query)**:
  - `start_date` *(рядок, необов'язково)*: Початкова дата періоду (`YYYY-MM-DD`).
  - `end_date` *(рядок, необов'язково)*: Кінцева дата періоду (`YYYY-MM-DD`).
  - `facility_id` *(ціле число, необов'язково)*: Фільтрація за об'єктом.
  - `action` *(рядок, необов'язково)*: Фільтрація за дією.
  - `entity_type` *(рядок, необов'язково)*: Фільтрація за сутністю.
- **Потрібен дозвіл**: **Виключно SuperAdmin** (`is_superadmin = True`). Інші ролі отримують `403 Forbidden`.

### `GET /api/v1/adjustments`
- **Опис**: Перегляд історії системних коригувань лічильників та залишків.
- **Потрібен дозвіл**: `audit:view`.

### `POST /api/v1/adjustments`
- **Опис**: Внесення коригувань лічильників мотогодин чи паливних залишків на підставі актів інвентаризації.
- **Потрібен дозвіл**: **Виключно SuperAdmin** (`is_superadmin = True`). Валідація обов'язкової причини (≥ 5 символів).

---

## 12. Моніторинг працездатності та інфраструктури (/api/health)

### `GET /api/health/liveness`
- **Опис**: Легковагова перевірка працездатності процесу веб-сервера (Liveness probe). Не виконує запитів до бази даних, відповідає миттєво.
- **Потрібен дозвіл**: Публічний (без авторизації).
- **Відповідь (200 OK)**:
```json
{
  "status": "alive"
}
```

### `GET /api/health/readiness` (та аліас `GET /api/health`)
- **Опис**: Глибока перевірка готовності бекенду та пулу з'єднань з PostgreSQL (Readiness probe). Виконує тестовий запит `SELECT 1` до бази даних.
- **Потрібен дозвіл**: Публічний (без авторизації).
- **Відповідь (200 OK — система здорова)**:
```json
{
  "status": "healthy",
  "facility_timezone": "Europe/Kyiv",
  "primary_domain": "https://sdgen.pp.ua",
  "database": "connected"
}
```
- **Відповідь (503 Service Unavailable — помилка з'єднання з БД)**:
```json
{
  "status": "unhealthy",
  "facility_timezone": "Europe/Kyiv",
  "primary_domain": "https://sdgen.pp.ua",
  "database": "disconnected"
}
```

---

## 13. Користувачі та Ролі (`/api/v1/users`)

- **`GET /api/v1/users`** та **`GET /api/v1/users/roles`**: Отримання переліку користувачів і ролей з правами (`users:manage`).
- **`POST /api/v1/users`**, **`PUT /api/v1/users/{user_id}`**, **`POST /api/v1/users/{user_id}/reset-password`**, **`DELETE /api/v1/users/{user_id}`**: Створення, редагування, скидання пароля та видалення/деактивація облікових записів — доступні **виключно SuperAdmin** (`get_current_superadmin`).
- **`POST /api/v1/users/{user_id}/avatar`** та **`DELETE /api/v1/users/{user_id}/avatar`** *(SuperAdmin Only, v5.6.7)*: Завантаження (з оптимізацією у `.webp`) або видалення аватара іншого користувача.

---

## 14. Режим вимірювання витрат палива та інвентаризація (`/api/v1/measurement`, v5.6.1)

- **`GET /api/v1/measurement/status?facility_id={id}`**: Поточний статус вимірювання/опечатування складу, проміжний лічильник заправок у бак (`measured_liters_total`), список заправок, розрахункові `л/год` (доступно користувачам об'єкта).
- **`GET /api/v1/measurement/history?facility_id={id}`** *(SuperAdmin Only)*: Історія завершених, погоджених та скасованих контрольних замірів.
- **`POST /api/v1/measurement/start`** *(SuperAdmin Only)*: Запуск режиму вимірювання («від повного до повного») за умови зупиненого генератора і повного баку.
- **`POST /api/v1/measurement/{id}/finish-full`** *(SuperAdmin Only)*: Підтвердження «Бак повний» (мінімум 100 л залито в бак, генератор зупинено); виставляє бак 100%, опечатує склад ПММ/коригування (`HTTP 423`), залишаючи `start`/`stop` генератора повністю розблокованими.
- **`POST /api/v1/measurement/{id}/inventory`** *(SuperAdmin Only)*: Фіксація повного баку, фактичного залишку складу (л) із автоматичним розрахунком каністр і резерву, та складу комісії (мінімум 3 члени), присвоєння номера відомості `ІНВ-YYYYMMDD-NNN`.
- **`GET /api/v1/measurement/{id}/statement-pdf`** *(SuperAdmin Only)*: Генерація та завантаження офіційної відомості інвентаризації у форматі **PDF (А4, альбомна орієнтація)** із фіксацією факту завантаження.
- **`POST /api/v1/measurement/{id}/approve`** *(SuperAdmin Only)*: Остаточне погодження після завантаження PDF — оновлення `nominal_consumption_l_per_h`, залишків складу та каністр, запис до аудиту й звітів, розблокування складу ПММ.
- **`POST /api/v1/measurement/{id}/cancel`** *(SuperAdmin Only)*: Аварійне скасування вимірювання із обов'язковою причиною без зміни норми витрати та залишків.

---

## 15. Публічне керування E-mail підпискою (`/api/v1/email`, RFC 8058, v5.7.0)

- **`GET /api/v1/email/unsubscribe?token=...`** *(Публічний)*: HTML-сторінка підтвердження відписки від E-mail сповіщень за підписаним HMAC-токеном листа (без авторизації, з валідацією підпису та міткою в аудиті).
- **`POST /api/v1/email/unsubscribe`** *(Публічний)*: Обробка 1-click відписки поштових клієнтів стандарту RFC 8058 (`List-Unsubscribe-Post: List-Unsubscribe=One-Click`) або кнопки зі сторінки.
- **`POST /api/v1/email/resubscribe`** *(Публічний за підписаним токеном або авторизований)*: Повернення E-mail розсилки за підписаним токеном.

---

## 16. Автономний OTA-сервіс оновлень Android APK та Web-OTA (`/ota/`, `ota-server/`, v5.6.3–v5.8.0)

Працює як окремий сервіс (порт `8090`, проксі Nginx `/ota/`):
- **`GET /ota/health`**: Статус працездатності OTA-сервера.
- **`GET /ota/api/latest`**, **`GET /ota/download/latest.apk`**, **`GET /ota/download/{version_code}.apk`**: Метадані та завантаження підписаного APK-файлу.
- **`GET /ota/api/releases`**, **`POST /ota/api/releases`**, **`DELETE /ota/api/releases/{version_code}`**, **`PATCH /ota/api/policy`** *(Захищено `OTA_ADMIN_TOKEN`)*: Керування APK-релізами та політикою примусового оновлення; вебконсоль доступна на `GET /ota/` та `GET /ota/admin`.
- **`GET /ota/api/web/latest`**, **`GET /ota/download/web/latest.zip`**, **`GET /ota/download/web/{web_build}.zip`**: Метадані та завантаження легковагових Web-OTA бандлів інтерфейсу з SHA-256 верифікацією (`WebOtaManager.java`, без `REQUEST_INSTALL_PACKAGES`).
- **`GET /ota/api/web/releases`**, **`POST /ota/api/web/releases`**, **`PATCH /ota/api/web/policy`**, **`DELETE /ota/api/web/releases/{web_build}`** *(Захищено `OTA_ADMIN_TOKEN`)*: Керування Web-OTA релізами.
- **`GET /ota/api/server/latest`**, **`GET /ota/download/server/latest.zip`**, **`GET /ota/download/server/{version_code}.zip`**: Метадані та завантаження чистих серверних інсталяційних ZIP-пакетів (`Zero-.env`) із перевіркою SHA-256 напряму з OTA-порталу без необхідності створювати релізи в Git-репозиторіях.
- **`GET /ota/api/server/releases`**, **`POST /ota/api/server/releases`**, **`PATCH /ota/api/server/policy`**, **`DELETE /ota/api/server/releases/{version_code}`** *(Захищено `OTA_ADMIN_TOKEN`)*: Керування серверними інсталяційними пакетами.

---

## 17. Налаштування сервера та інтеграцій (`/api/v1/system/server-config`, SuperAdmin Only, v5.7.22–v6.6.5)

Усі маршрути доступні **виключно Головному адміністратору (`get_current_superadmin`)**; секрети шифруються `Fernet enc:v1:` у БД і маскуються як `"********"` на виході:
- **`GET /api/v1/system/server-config`**: Отримання активних параметрів домену (`primary_domain`, `allowed_hosts`, `cors_origins`), безпеки (`access_token_expire_minutes`, `login_max_attempts`, `login_lockout_seconds`), замаскованих API-ключів (`openweather_api_key`, `alerts_in_ua_token`, `ukraine_alarm_api_key`, `telegram_bot_token`, `google_client_secret`, `tracebox_api_key`, `tracebox_browser_api_key`), URL TraceBox (`tracebox_url`, прапорець `tracebox_configured`), статусу Firebase Service Account, джерел (`db` / `env` / `file` / `default`) і read-only стану інфраструктури (`bootstrap_mode`, `database_dialect`, `env_file_present`).
- **`PUT /api/v1/system/server-config`**: Оновлення параметрів на льоту (`DynamicTrustedHostMiddleware`, `DynamicCORSMiddleware`, погода, тривоги, FCM, Telegram, Google OAuth, **TraceBox** із миттєвим викликом `sync_tracebox_runtime()`), завантаження/валідація Firebase Service Account JSON і явне очищення ключів (`clear_keys`).
- **`POST /api/v1/system/server-config/test-integration`**: Перевірка з'єднання для `openweather`, `open_meteo`, `met_no`, `weather_auto`, `alerts_in_ua`, `ukraine_alarm`, `firebase`, `telegram`, `google` або **`tracebox`** (`/health/live` + вимірювання затримки).
- **`POST /api/v1/system/server-config/migrate-zero-env`**: Перенесення bootstrap-параметрів і залишкових `.env` ключів у `data/instance.config.json` та зашифровану БД.
- **`GET /api/tracebox-config`** *(публічний, `v6.6.5`)*: Повертає безпечну клієнтську конфігурацію для браузерного SDK (`enabled`, `url`, `api_key` — **виключно** `browser`-ключ, `environment`, `release`) або `{ "enabled": false }`. Серверний `tracebox_api_key` ніколи не розкривається.

---

## 18. Початкове налаштування Web Setup Wizard (`/api/v1/setup/*`, v5.7.24)

Активно лише при чистій інсталяції (`setup_required: true`), після завершення повертає `403 Forbidden`:
- **`GET /api/v1/setup/status`**: Чи відкритий майстер (`/setup`) і поточний діалект БД.
- **`POST /api/v1/setup/test-db`**: Пробна перевірка підключення до `SQLite` або `PostgreSQL` (`probe_database_connection`).
- **`POST /api/v1/setup/complete`**: Ініціалізація схеми обраної БД, створення першого об'єкта/ресурсів, облікового запису `SuperAdmin`, шифрування API-ключів, запис `data/instance.config.json` (`setup_completed: true`) і незворотне блокування майстра.

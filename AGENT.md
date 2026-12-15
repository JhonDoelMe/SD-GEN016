# AGENT.md - Інструкція та Архітектура для ШІ-Агентів (SD-GEN016 v6.6.5)

## 1. Загальний опис проєкту
**SD-GEN016** — це спеціалізований експлуатаційний веб-додаток (Service Desk / Fleet Management) для оперативного обліку роботи бензинових та дизельних генераторів на об'єктах інфраструктури (АЗС, склади, офіси, медичні пункти, резиденції тощо).

### Основні функції:
1. **Облік робочих циклів (мотогодини):**
   - Точний запуск і зупинка генератора оператором з фіксацією дати й часу у київському часовому поясі (`Europe/Kyiv`).
   - Підрахунок тривалості з точністю до секунд і накопичувальний підрахунок мотогодин.
   - Підтримка ретроспективного внесення сесій (офлайн-журнал): `POST /api/v1/generator/manual-run`.
2. **Багатооб'єктність та жорстка ізоляція (Multi-site & Strict Isolation):**
   - Підтримка кількох об'єктів (філій/локацій) та прив'язка генераторів і складів палива до конкретного об'єкта.
   - Жорстка ізоляція операторів (Варіант Б): `operator` та `viewer` обмежені виключно своїм закріпленим `user.facility_id` (`403 Forbidden` при спробах доступу до інших).
   - Незатверджені оператори без закріпленого об'єкта (`facility_id is None`) суворо блокуються сервером із кодом `403 Forbidden` («Ваш обліковий запис очікує закріплення за об'єктом адміністратором»), а список об'єктів повертається порожнім.
   - Видалення об'єктів (звичайне та каскадне) дозволено **виключно головному адміністратору (SuperAdmin)**.
   - Міжоб'єктна заправка суворо заблокована (`generator.facility_id == stock.facility_id`).
   - Система запам'ятовує останній вибір об'єкта та генератора для кожного користувача через `localStorage`.
3. **Паливний баланс:**
   - Рух палива: надходження на склад ПММ (бензовоз) ➔ заправка бака генератора зі складу ПММ ➔ списання за номінальною або фактичною витратою.
   - Перевірка залишків, захист від від'ємного балансу.
   - Двоканальна синхронізація з цінами роздрібних мереж АЗК WOG та OKKO (автоматичний парсинг, кешування цін, вибір мережі за замовчуванням для об'єкта та індивідуально в кожному чеку).
4. **Регламентне ТО:**
   - Автоматичний розрахунок залишку мотогодин до наступного регламентного ТО (наприклад, кожні 100/250/300 годин).
   - Фіксація фактів проведеного ТО (регламентне та проміжне), попередження про необхідність обслуговування.
   - Адміністративне скидання лічильника ТО для фіксації робіт виїзних сервісних служб.
5. **Журнал несправностей:**
   - Реєстрація дефектів, зміна статусу генератора на `FAULTY` та блокування пуску при критичних несправностях (`CRITICAL`) до їх закриття.
6. **Звітність та експорт:**
   - Інтерактивні зведені звіти з картками показників та миттєвим повідомленням про формування.
   - Експорт детальних аналітичних таблиць у формат 6-аркушевої книги Excel (`.xlsx`): Загальний звіт, Звіт по днях, Рух палива та Склад ПММ, Технічне обслуговування, Несправності та інциденти, Заміри та інвентаризація. Журнал аудиту винесено в окремий експорт SuperAdmin (`GET /api/v1/audit/export-excel`).
   - Окремий спеціалізований звіт операційного аудиту дій та системних коригувань лічильників у форматі Excel (`.xlsx`) для Головного Суперадміністратора з можливістю вибору періоду.
   - Повна відповідність форматування ДСТУ 4163:2020.
7. **Авторизація та безпека (Security Hardened v5.4.0):**
   - Docker Hardening: робота від непривілейованого `appuser` (UID:GID 10001:10001), коректне завершення процесів через `exec uvicorn`, розділені HTTP-хелсчеки `/health/live` та `/health/ready`, закритий контекст `.dockerignore`.
   - Надійність бекапів: 15-хвилинне вікно планувальника та `backup_last_auto_run_date` виключають хибні запуски при рестартах; автоматична генерація контрольних сум `.sha256` поруч із `.zip` архівами; захист повних копій при ротації.
   - Стійкість міграцій: розширення довжини `alembic_version.version_num` до VARCHAR(64).
   - Fail-Closed SMTP TLS: обов'язкове STARTTLS-шифрування, заборона передачі облікових даних у відкритому вигляді.
   - Рекурсивне маскування паролів та секретів у журналі аудиту (`sanitize_audit_details`) та фонова санітизація історичних записів БД на старті.
   - Блокування запуску з дефолтними секретами у бойовому оточенні (`RuntimeError` при `APP_ENV=production`).
   - JWT токени (Bearer header та захищені HTTP-Only кукі `access_token`) із криптографічним підписом хешу пароля (`pwd_sig`) для миттєвої інвалідації сесій.
   - Самостійна зміна пароля (`POST /api/v1/auth/change-password`) та серверний реєстр відкликаних токенів при `logout`.
   - Захист від брутфорсу з Dual-Key Lockout (`ip:{ip}:{login}` + `acct:{login}`) та надійний резолвер IP проти спуфінгу `X-Forwarded-For`.
   - Захист бекапів: автоматичне маскування паролів у `.env` (`***REDACTED***`), захист від Zip Slip та Zip Bomb (ліміт 10 000 файлів / 500 МБ), ліміт завантаження 100 МБ.
   - Захист Web Push (VAPID) від SSRF (білий список доменів Google, Apple, Mozilla, Windows) та IDOR.
   - Опція **«Запам'ятати мене»**: подовжена дія сесії (60 діб) у браузерах комп'ютерів, смартфонів та PWA додатку.
8. **Мобільний та десктопний інтерфейс (PWA v5.4.0):**
   - Адаптивна мобільна модель UI з великими тач-елементами (min 44–48px), великими шрифтами, захистом від небажаного авто-зуму на iOS (`font-size: 16px`).
   - Нативні Web Push сповіщення (VAPID, `ttl=14400`, `Urgency: high`) для пусків, зупинок, низького рівня палива, ТО, графіків YASNO та повітряних тривог/відбоїв (`AIR_ALERT_START`, `AIR_ALERT_END`).
   - Автосинхронізація підписок (`pushsubscriptionchange`), живий браузерний моніторинг (`Live Browser Watcher`) і клієнтська пагінація таблиць по 10 записів на сторінку.
9. **Експлуатаційні запобіжники (Operational Safeguards v5.4.0):**
   - Запобіжник запуску з дефіцитом палива: дозвіл пуску при розрахунковому нулі із пульсуючим червоним ареолом кнопки (`⚠️ ▶ ЗАПУСТИТИ`) та бурштиновим бейджем швидкої дії `ПОТРІБНА ЗАПРАВКА`.
   - Запобіжник помилки вводу мотогодин (`force_confirm`) при розходженні лічильника з секундоміром або при сесії > 14 год.
   - Аварійний автостоп при перевищенні 12 годин безперервної роботи (захист від порожнього бака та перегріву).
   - Автоматичний автостоп після завершення робочого дня (суворий денний графік експлуатації).
   - Пульс-нагадування кожні 4 години тривалого сеансу (*«Генератор досі працює?»*).
   - Контроль об'єму (> 1000 л) та ціни (15–250 грн/л) палива за чеком.
   - Клієнтський дебаунс кнопок та модальне попередження при старті із простроченим ТО.

10. **Інтеграція графіків відключень YASNO (YASNO Planned Outages Integration v4.6.0):**
    - Моніторинг фактичних та прогнозованих графіків відключень електроенергії (YASNO, ДТЕК Дніпровські електромережі, ЦЕК, ДТЕК КЕМ) через прямий API мікросервіс (`app.yasno.ua/api/blackout-service`).
    - Індивідуальне закріплення черги/підгрупи відключення за кожним об'єктом (`Facility.yasno_group`). Для початкового об'єкта моніторинг вимкнено за замовчуванням (`yasno_enabled = False`, `yasno_group = None`), доки адміністратор не підтвердить регіон, оператора розподілу та чергу.
    - Інтерактивна 24-годинна плитка на головній панелі керування (зелений / червоний / жовтий колір слотів, підсвічування поточної години, зворотний відлік, `is_outage_now`, `current_outage`) та постійний блок готовності палива **«Паливо в баку ↔ YASNO»** у всіх станах (`DEFINITE`, `PROBABLE`, `NOT_PLANNED`).
    - Проактивні Web Push сповіщення операторам за 30 хвилин (вікно 20–35 хв) до прогнозованого відключення з персистентною фіксацією доставки в БД (`NotificationLog`) та повторними спробами (до 3 разів) при тимчасовому збої (`sent == 0`).
    - Автоматичне кешування відповідей зовнішнього сервісу (TTL 15 хв).

11. **Повітряна безпека, Dual-Provider Fusion та раннє сповіщення (Air Raid Alerts v6.0.0):**
    - Паралельна взаємна звірка провайдерів `alerts.in.ua` (кеш `ALERTS_CACHE_SECONDS=15`, HTTP 304 `If-Modified-Since`) та `api.ukrainealarm.com` (`UKRAINE_ALARM_CACHE_SECONDS=60`) із автономним `MockAlertProvider`.
    - **Чесні рівні без штучного підвищення + прозора звірка розходжень (`v6.0.0`):** система передає офіційні рівні (`green` / `yellow` / `red`) і повний спектр типів загроз (`drones`, `tactic_aircraft`, `air_defense`, `ballistic`, `cruise`, `mig31k`, `strategic_aircraft`, `bombs`, `artillery`, `urban_fights`, `chemical`, `nuclear`). Якщо обидва сервіси активні, але передають різні рівні — основний статус береться з `Alerts.in.ua` без примусового підвищення, а в модалці (`sources` + `verification_status: "discrepancy"`) і сповіщеннях чесно вказується рівень іншого сервісу. Страхування відбою (`insurance_hold`) діє, коли один сервіс уже дав відбій, а другий ще тримає тривогу.
    - Візуальний стробоскопічний маяк (Beacon Strobe), вібрація сирени, інтерактивна модальна шторка цивільної безпеки, неблокуючі банери безпеки при роботі генератора під час червоної тривоги (`redAlertRunSafetyBanner`) та фоновий воркер `run_air_alert_checker_loop` (кожні 45 с) для миттєвих push-сповіщень тривог і відбоїв.
12. **Метеорологічна телеметрія та 5-денний прогноз (Weather Intelligence v5.4.0):**
    - Інтеграція OpenWeatherMap API (поточна погода + 5-денний прогноз) з кешуванням на 20 хв (`WEATHER_CACHE_MINUTES`), часовим поясом `Europe/Kyiv` та авторезолвом міста/області без дублювання.
    - Автоматичні рекомендації (включно з проактивним попередженням про майбутні заморозки на прогнозі) та попереджувальний банер зимового ДП (`genDieselFrostBanner`) для дизельних генераторів при `< 0°C`.
13. **Польове зміцнення, продуктивність та надійність БД (v5.0.0–v5.4.0):**
    - 60-секундний таймер охолодження двигуна після зупинки (`BR-GEN-14`), пакетний розрахунок cooldown (`get_generators_cooldown_map`).
    - Уніфікований облік палива без прив'язки до АЗС (`BR-FUEL-09`: «Склад ПММ», «Власні запаси», «Каністри»).
    - Безперервний календарний експорт звітів Excel із фіксацією днів простою (`BR-REPORT-05`).
    - Людинозрозумілий україномовний структурований аудит із фіксацією клієнтського IP.
    - Повностекова оптимізація: паралелізація API-запитів, винесення `bcrypt` у `asyncio.to_thread`, Gzip та кешування `/frontend/` у Nginx, оптимізація PNG-іконок, транзакційний `await connection.commit()` у `backend/alembic/env.py`.
14. **Режим вимірювання витрат палива та комісійна інвентаризація (Measurement Mode v5.6.0–v5.6.1):**
    - Виключний розділ для `SuperAdmin` («📏 Режим вимірювання» у меню, аварійне скасування, інвентаризація, PDF-відомість і погодження) з публічною для об'єкта індикаторною пігулкою `#headerMeasurementBadge` та модалкою проміжних лічильників `#modalMeasurementStatus`.
    - Метод **«від повного до повного»**: старт при зупиненому генераторі і повному баку; під час заміру (`MEASURING`) ігноруються попередження низького рівня (`LOW_FUEL`, `FUEL_DISCREPANCY`), дозволяється долив до `tank_capacity_l`, заборонені ручні корекції палива (`HTTP 423`), а вихід кнопкою «✅ Бак повний» (`finish-full`) можливий після заливки в бак щонайменше 100 л.
    - Після «Бак повний» (`PENDING_INVENTORY` / `PENDING_APPROVAL`) запуск і зупинка генератора працюють вільно (захист при блекауті), а блокуються лише склад ПММ, дозаправки, каністри й корекції (`HTTP 423`); комісія (мін. 3 особи) вносить лише залишок складу (л), система сама розкладає його на каністри й резерв, формує незмінний **PDF А4 альбомного формату** (`fpdf2`) та після завантаження і «Погоджено» оновлює `nominal_consumption_l_per_h`, залишки, аудит і 6-й аркуш Excel.
15. **Облік пулів каністр та Offline Queue PWA (`IndexedDB` + Ідемпотентність, v5.4.2–v5.5.1):**
    - Пули каністр (`CanisterPool` / `canister_transactions`, міграція `011`) із першочерговим списанням наземного резерву (`reserve_liters < canister_volume_l`), уніфікованим прийомом (`receive`) і автосинхронізацією `FuelStock`.
    - Клієнтський рушій `IndexedDB` (`sd_gen016_offline`: `read_cache` + `mutation_queue` у `frontend/js/offline-queue.js`) та серверна ідемпотентність `idempotency_records` (міграція `012`, `Idempotency-Key` + SHA-256, `X-Idempotency-Replayed: true`, `HTTP 409` із UI вирішення конфліктів у `#modalOfflineQueue`).
16. **Модульний Service Desk UI, Профілі/Аватари, Android APK, OTA та FCM Push (v5.6.2–v5.6.9):**
    - Фронтенд розділено на 14 HTML-фрагментів (`frontend/views/`), 4 стилі (`frontend/css/`) та 16 модулів (`frontend/js/`) з динамічним `view-loader.js`, sticky-шапкою, кнопкою примусового оновлення та бічним меню `Drawer`.
    - Особистий профіль користувача та `.webp` аватари (`avatar_service.py`, міграція `014`, захищений роут `/uploads/avatars/`).
    - Нативний Android Capacitor APK (`android/`), Edge-to-Edge `WindowInsets`, автономний **OTA-сервіс** (`ota-server/`, шлях `/ota/`, дистрибуція APK + Web-OTA + серверних інсталяційних `install.zip`) та нативний мобільний **FCM HTTP v1 Push** (`fcm_service.py`).
17. **Центр сповіщень (🔔), Фірмові Email + 1-Click відписка та Повна українізація аудиту (v5.7.0–v5.7.3):**
    - Іконка дзвоника `#headerBellBtn` у шапці з лічильником непрочитаного та таблицею `notification_reads`.
    - Фірмові адаптивні HTML-листи з логотипом та заголовками RFC 8058 (`List-Unsubscribe` + `/api/v1/email/unsubscribe`, `/resubscribe`).
    - Повністю українізовані назви дій, сутностей та деталей в журналі аудиту і 2-аркушевому Excel-експорті.
18. **Посилення Production-безпеки, Допуск заправки 60 л та Нативна довершеність Android (v5.7.5–v5.7.8):**
    - У `APP_ENV=production` вимкнено `/docs`, `/redoc`, `/openapi.json`; у Nginx увімкнено `server_tokens off` та усунено дублювання CSP/безпекових заголовків; посилено SSRF, SHA-256 OTA-перевірки та санітизацію.
    - Додано допуск округлення `0.050 л` при дозаправці бака до повної ємності (`fuel_service.py`, `fuel.js`, `step="any" min="0.01"` у `#transLiters`), щоб залишок на кшталт `59.944 л` не блокував повне заповнення 60 л.
    - В Android APK: фірмові іконки й splash-екрани `SD-GEN016`, коректний IME відступ через `SystemBars` (`insetsHandling: "css"`), надійна ініціалізація `ota-updater.js` (`initOtaUpdater()`) і кнопка «🔄 Оновити застосунок» у меню/сервері, а також навігація системною кнопкою «Назад» (`OnBackPressedCallback` + `window.__handleNativeBack()` із закриттям меню/модалок, історією вкладок/підвкладок та подвійним натисканням для виходу).
19. **Web-OTA, Індивідуальні інтервали ТО, УкрГМЦ Метеопопередження та Аналітика мережі (`v5.8.0`–`v5.9.1`):**
    - Capacitor **Web-OTA** (`WebOtaManager.java`, `OtaUpdaterPlugin.java`) із видаленням `REQUEST_INSTALL_PACKAGES` для повної відповідності Google Play Protect; індивідуальний `maintenance_interval_hours` на кожен генератор; офіційний CAP фід УкрГМЦ/MeteoAlarm (`feeds.meteoalarm.org`, без ключів, 15 хв кеш) + фоновий воркер `run_weather_warning_checker_loop` (`WEATHER_WARNING` push із порогом `yellow|orange|red` і 48-годинною дедуплікацією); мульти-об'єктне зведення «🏢 Об'єкти мережі» (`GET /api/v1/facilities/overview`, `network.html`, `network.js`); собівартість 1 мотогодини (`cost_per_operating_hour_uah`) у звітах/Excel; вбудована модалка інструкції `#modalUserManual` та повний посібник [`docs/USER_AND_ADMIN_MANUAL.md`](docs/USER_AND_ADMIN_MANUAL.md).
20. **Операційна довершеність, PDF-звітність, Живий облік дефіциту/витрат та Динамічні інтеграції (`v5.9.2`–`v6.0.0`):**
    - **Оптимізація та стабільність (`v5.9.2`–`v5.9.4`):** прискорено полінг (30 с), оптимізовано SQL-запити (`noload`), виправлено очищення полів модалок зупинки/палива, додано `.btn-danger` та уніфіковано `.modal-actions` на всіх екранах.
    - **Парсери WOG/OKKO + Minfin fallback (`v5.9.6`–`v6.0.0`):** повний JSON-парсинг `__NEXT_DATA__` (WOG) / `window.__NUXT__` (OKKO), 3-годинний фоновий цикл оновлення та автоматичний живий резерв `index.minfin.com.ua` при блокуванні `HTTP 204/403` із VPS.
    - **Тестові пуски генератора (`v5.9.6`):** `is_test` (`status="TEST"`), авто-позначка для пусків `< 120 с`, повне виключення з мотогодин/палива/звітів, адмін-перемикач і масове очищення.
    - **Динамічні черги YASNO (`v6.0.0`):** ендпоінт `GET /api/v1/facilities/yasno/options`, коректний мапінг регіонів (`902 → 25`), автозавантаження живих черг і ручний ввід у модалках об'єкта.
    - **Спрощена зупинка при дефіциті пального та місячна фактична витрата (`v6.0.0`):** автообнулення бака при мінусі без блокування, фіксація дефіциту лише в аудит (`GENERATOR_FUEL_DEFICIT`) та місячний лічильник (не у звіти), подвійний прогноз автономності на головній (норма системи + факт за місяць) і адмін-плитка у «Звітах».
    - **Операційний PDF-звіт A4 Landscape (`v6.0.0`):** `pdf_report_service.py` + `GET /api/v1/reports/export-pdf` + чисте тире `"—"` у `sanitize_spreadsheet_cell()` для Excel.
21. **Тихий режим, Безключова погода, Фото чеків, Telegram-бот (`@sdgen_bot`), Google OAuth 2.0 PKCE та Демо-режим (`v6.1.0`–`v6.4.5`):**
    - **Тихий режим (`v6.2.0`, міграція `015`):** індивідуальний тумблер `users.quiet_mode_enabled` глушить Android FCM і Web Push у неробочий час (залишаючи події у 🔔 та email).
    - **Мультипровайдерна погода без ключів (`v6.2.0`):** **Open-Meteo** + **Yr.no / Met.no** + **OpenWeatherMap** + попередження **УкрГМЦ (MeteoAlarm)** із тихою перехресною звіркою.
    - **Фото чеків (`v6.2.0`–`v6.2.2`, міграція `016`):** прямі кнопки `📸 Камера` (`capture="environment"`, `CAMERA` permission + `FileProvider` `Pictures` у `file_paths.xml`) і `🖼️ Галерея`, миттєве відкриття модалки прийому палива.
    - **Telegram-бот (`@sdgen_bot`) та Google OAuth 2.0 PKCE `S256` (`v6.3.0`–`v6.4.5`, міграції `017`–`018`):** кнопковий бот (старт/стоп, поломки, статус, профіль, opt-in сповіщення, `📲 Скачати APK` → `/ota/download/latest.apk`, `⚡ Відкрити SD-GEN016` → `GET /api/v1/auth/open-app` з Android `intent://` + fallback); вхід/прив'язка Google OAuth PKCE `S256`, IP rate-limit, SuperAdmin email-match guard, тумблер `allow_external_self_registration`, публічні `/privacy` та `/terms`, персональна аналітика активності `GET /api/v1/users/{id}/analytics`.
    - **Ізольований Демо-режим та 2-плитковий Dashboard (`v6.4.1`–`v6.4.4`):** Zero-Trust пісочниця (`frontend/js/demo-mode.js`, `allow_demo_mode_for_pending`, 60-с нагадування) для pending-користувачів; чистий 2-плитковий дашборд (*Бак* + *Склад ПММ*) із розумними `+` бейджами (`< 2 год` / `< 10 год` червоний пульс) та чіпом мотогодин `⏱`.
22. **Новий векторний бренд `SD`, Нативна автотема й аватари Android APK та YASNO в межах робочого часу (`v6.5.0`):**
    - Плоский векторний логотип [`frontend/icons/logo.svg`](frontend/icons/logo.svg) (`#0F172A`, `#29B6F6`, `#F59E0B`, `SD`) та генератори [`scripts/generate-brand-icons.py`](scripts/generate-brand-icons.py) і [`scripts/generate-android-icons.py`](scripts/generate-android-icons.py) (повна регенерація Web/PWA/Email/Android `mipmap-*` + `splash.png`).
    - Надійна автотема у WebApp, PWA та Android APK (`Theme.AppCompat.DayNight.*`, `MODE_NIGHT_FOLLOW_SYSTEM`, `window.__nativeSystemDark` у `MainActivity.java`, `<meta name="color-scheme" content="dark light">`, `visibilitychange`/`focus`/`pageshow`/60с у `theme-format.js`).
    - Крос-доменні авторизовані зображення в Android APK: `window.loadAuthenticatedImage()` (`Authorization: Bearer` + in-memory `Blob URL` кеш у `frontend/js/core.js`) для аватарів у шапці, меню, профілі та таблиці користувачів.
    - Нативний пункт **«ℹ️ Про додаток»** (`html.native-apk`, `#modalAboutApp` у `modals-legal.html`) виключно в Android APK; обрізка розрахунку палива YASNO строго по `work_schedule_start–work_schedule_end`; 100% українізація аналітики користувача (`_UA_ACTION_LABELS` + `_UA_REASON_LABELS`).
23. **Коригування часу завершених змін у неробочий час (48 год) та фікс CORS `PATCH` (`v6.5.1`–`v6.5.2`):**
    - Ендпоінт **`PATCH /api/v1/generator/runs/{run_id}/times`** (`edit_run_times` у `generator_service.py`, `#modalEditRunTimes` у `modals-ops.html`, `operations.js`): доступний **Admin** (свій об'єкт) та **SuperAdmin** виключно в **неробочий час** (для обох ролей!), при зупиненому генераторі, без блокування заміру (`423`), у 48-годинному вікні, без перетину змін (`409`). Атомарно перераховує мотогодини, `MaintenanceSchedule.next_due_hours`, залишок у баку, а надлишок понад `tank_capacity_l` повертає на `FuelStock` та у `CanisterPool.reserve_liters` (з автопереведенням порожніх каністр у повні та `CanisterTransaction` `RUN_EDIT_REFUND`), фіксуючи `GENERATOR_RUN_TIME_EDITED` в аудиті.
    - У журналі циклів скориговані зміни підсвічуються стриманою приглушеною червоною обводкою (`tr.run-row-edited`) та бейджем **`✏️ скориг.`**.
    - У `DynamicCORSMiddleware` (`backend/app/main.py`) додано метод **`"PATCH"`** до `allow_methods` (`GET, POST, PUT, PATCH, DELETE, OPTIONS`) для безпомилкових крос-доменних запитів із Android Capacitor APK (`https://localhost`).
24. **Електронна печатка PAdES на всіх PDF-звітах, QR-верифікація та щотижневий Email-звіт у PDF (`v6.6.0`):**
    - **Криптографічний підпис PAdES (DocMDP `NO_CHANGES`) + Реєстр звітів (`019_issued_reports.py`):** сервіс [`pdf_signing_service.py`](backend/app/services/pdf_signing_service.py) автоматично генерує та зберігає зашифрований (`Fernet enc:v1:`) X.509 RSA-2048 сертифікат електронної печатки в `system_settings`, підписує всі експлуатаційні PDF-звіти (`pdf_report_service.py`) та комісійні PDF-відомості (`measurement_service.py`) через `pyHanko`, вбудовує візуальну печатку з QR-кодом (`segno`) та реєструє точний побайтовий `SHA-256` у таблиці `issued_reports`.
    - **Публічний портал перевірки автентичності:** `GET /verify`, `GET /verify/{report_uid}`, `GET /api/v1/reports/verify/{report_uid}` та `POST /api/v1/reports/verify-file` (перевіряє як побайтовий `SHA-256` проти реєстру БД, так і цілісність криптопідпису PAdES; зміна навіть 1 байта виявляється як `TAMPERED`).
    - **Щотижневий Email-звіт у PDF за замовчуванням:** налаштування `email_weekly_report_format` (`pdf` | `xlsx` | `both`, дефолт `pdf`) у `settings_service.py`, `system.py`, `operational_guard_service.py`, `email_service.py` та в адмін-панелі (`#sysEmailWeeklyFormat`); у листі з PDF додаються код документа, короткий SHA-256 та пряме посилання на онлайн-перевірку.
25. **Адаптація під Android 17 (Edge-to-Edge + FCM Doze Hardening) та косметичні покращення UI (`v6.6.1`):**
    - **Android 15/16/17 Edge-to-Edge (`MainActivity.java`, `capacitor.config.json`, `AndroidManifest.xml`):** перенесено обробку `WindowInsetsCompat` (`systemBars() | displayCutout() | ime()`) у `MainActivity.java` з `insetsHandling: "disable"` та непрозорим фоном системних панелей (`#0f172a` / `#f8fafc` + `setAppearanceLightNavigationBars/StatusBars` + `setNavigationBarContrastEnforced(false)`), щоб 3-кнопкова та жестова навігація Android 17 ніколи не перекривала текст і кнопки; додано `android:enableOnBackInvokedCallback="true"` для Predictive Back.
    - **Надійність FCM Push на Android 17 (`fcm_service.py`, `SdgenFirebaseMessagingService.java`, `FcmPushPlugin.java`):** усі Android FCM повідомлення надсилаються з `priority: "HIGH"`, `ttl: "14400s"`, `direct_boot_ok: True`, `visibility: "PUBLIC"`; фонова ротація токена (`onNewToken`) персистентно зберігається у `SharedPreferences` і синхронізується при відкритті/поверненні в додаток; канали сповіщень створюються вже в `MainActivity.onCreate()` із `IMPORTANCE_HIGH` та унікальним `PendingIntent` `requestCode`.
    - **Косметика UI (`notifications.js`, `views.css`, `admin.html`, `modals-admin.html`, `admin.js`):** автозгортання шторки сповіщень після натискання «Прочитано», вирівнювання карток `.metric-card` по верхньому краю (`justify-content: flex-start; gap: 0.35rem`) у розділі «Паливо» та оновлені тексти модалки/картки щотижневого звіту (PDF/Excel).
26. **Вбудований «Скан чека» з автокадруванням та оптимізацією у прев'ю (`v6.6.2`):**
    - Клієнтський Canvas-модуль [`frontend/js/receipt-scanner.js`](frontend/js/receipt-scanner.js) (100% офлайн, працює на Web, PWA, iOS та Android APK через Web-OTA): автоматично знаходить межі чека на фоні столу (яскравість + низька насиченість + Otsu + найбільша зв'язна компонента), обрізає зайвий фон із безпечним запасом, вирівнює тіні/освітлення, підсилює контраст тексту й фіскального QR-коду (Unsharp Mask 3×3) та стискає у компактний WebP/JPEG.
    - У модалці прийому палива (`modals-ops.html`, `fuel.js`) автоскан спрацьовує одразу в прев'ю з кнопками **`✨ Скан чека` / `🖼️ Оригінал`**, **`✂️ Підрізати`** (4 повзунки меж + `↺ Автокадрування`) та **`↻ 90°`**; автоскан також автоматично застосовується при швидкому прикріпленні/заміні фото наявного чека.
27. **Модульний рефакторинг монолітів (`v6.6.4`):**
    - `admin.js` (3 095 рядків) розділено на `admin-users.js`, `admin-facilities.js`, `admin-settings.js`, `admin-server.js` (з адресним лінивим підвантаженням у `view-loader.js` та кешуванням у `sw.js`).
    - `report_service.py` (2 521 рядок) розділено на `report_service.py`, `audit_format_service.py` та `excel_report_service.py` зі 100% зворотно сумісними ре-експортами.
    - `generator_service.py` (2 564 рядки) розділено на `generator_service.py`, `generator_crud_service.py` та `generator_runs_service.py` зі 100% зворотно сумісними ре-експортами.
28. **Опціональна інтеграція TraceBox та Zero-`.env` налаштування (`v6.6.5`, `versionCode: 63`):**
    - Вбудовано автономні мікро-SDK без залежностей: [`backend/app/core/tracebox.py`](backend/app/core/tracebox.py) (фоновий ASGI-перехоплювач винятків, `sync_tracebox_runtime()`) та [`frontend/js/tracebox.js`](frontend/js/tracebox.js) (перехоплення `error` / `unhandledrejection`, ініціалізація через публічний `GET /api/tracebox-config` лише з `browser`-ключем).
    - Параметри `tracebox_url`, `tracebox_api_key` та `tracebox_browser_api_key` зберігаються в `system_settings` із шифруванням ключів `Fernet enc:v1:` (`settings_service.py`, `system.py`), керуються в **Адміністрування → 🖥️ Сервер та Інтеграції** (`admin.html`, `admin-server.js`) із живою перевіркою з'єднання (`provider: "tracebox"`), а домен TraceBox динамічно додається до `Content-Security-Policy: connect-src` (`main.py`).
    - У `docker/nginx.conf` додано окремий HTTPS vhost для автономного сервісу TraceBox (`fix.sdgen.pp.ua` → `tracebox_server`); інтеграцію покрито тестами у [`backend/tests/test_tracebox_integration.py`](backend/tests/test_tracebox_integration.py).
29. **Модульний розширений Telegram-бот (`backend/app/services/telegram/*`):**
    - `telegram_service.py` (1 139 рядків) декомпозовано на пакет `backend/app/services/telegram/` (`client.py`, `auth.py`, `menus.py`, `status.py`, `operations.py`, `reports.py`, `handlers.py`) зі 100% зворотно сумісним фасадом `telegram_service.py`.
    - Реалізовано: живий стан генераторів (тривалість зміни, оператор, автономність бака, ТО, поломки), паливо з каністрами й автономністю, **🌤️ Обстановка** (YASNO + Тривоги + Погода/УкрГМЦ), **⛽ Заправка бака зі складу** (`fuel:transfer`, без прийому палива), **🔧 Поломки / ТО** із закриттям (`faults:manage`), **📈 Звіти та підписані PDF PAdES** (`sendDocument`, `reports:view`/`reports:export`), **🏢 Зведення мережі** для адмінів (без підтвердження користувачів у боті) та RBAC-aware інтерактивні кнопки на Telegram-сповіщеннях (`notification_service.py` + `build_notification_keyboard`). Покрито тестами в [`backend/tests/test_telegram_bot_enhanced.py`](backend/tests/test_telegram_bot_enhanced.py).

---

## 2. Технологічний стек
- **Бекенд:** Python 3.11+ / 3.14+, FastAPI, SQLAlchemy 2.0 (asyncio), SQLite (`aiosqlite`) / PostgreSQL (`asyncpg`), Alembic, OpenPyXL, fpdf2, pyHanko (PAdES X.509), segno (QR), Pillow (аватари `.webp` + фото чеків), cryptography (`Fernet`), Pydantic v2, PyJWT, bcrypt, pywebpush, firebase-admin (FCM HTTP v1), httpx, BeautifulSoup4 (WOG та OKKO парсери).
- **Фронтенд:** Vanilla JavaScript (ES6+ модульна архітектура), HTML5 (`frontend/views/` парціали), CSS3 (`frontend/css/`, Flexbox/Grid, Safe Area Insets), Canvas (`receipt-scanner.js`), IndexedDB (`offline-queue.js`), Service Worker PWA (`sw.js`).
- **Мобільний клієнт та OTA:** Capacitor Android APK (`android/`, Android 15–17 Edge-to-Edge + Predictive Back) + окремий FastAPI сервіс оновлень (`ota-server/`).
- **Тестування:** `pytest`, `pytest-asyncio`, `httpx` (набір із **281** тесту у `backend/tests/` та `ota-server/tests/`).

---

## 3. Структура проєкту та документації
```
SD-GEN016/
├── backend/
│   ├── alembic/              # 19 міграцій бази даних (001–019, остання 019_issued_reports.py)
│   ├── app/
│   │   ├── api/v1/           # 17 REST контролерів (auth, users, facilities, generator, fuel, maintenance, faults, audit, adjustments, reports, system, notifications, backups, measurement, email_public, setup, telegram)
│   │   ├── core/             # Безпека (JWT, bcrypt, Fernet secrets, Zero-.env bootstrap), часовий пояс Києва (timezone.py)
│   │   ├── models/           # SQLAlchemy ORM моделі (вкл. canister, idempotency, measurement, user.avatar, quiet_mode, telegram/google auth)
│   │   ├── schemas/          # Pydantic схеми валідації
│   │   ├── services/         # 32 модулі бізнес-логіки (generator, generator_crud, generator_runs, fuel, canister, measurement, idempotency, avatar, fcm, email, notification, report, excel_report, audit_format, pdf_report, pdf_signing, alert, weather, yasno, telegram, google_auth, backup, audit, operational_guard тощо)
│   │   ├── config.py         # Налаштування pydantic-settings + CMS RUNTIME_SETTINGS
│   │   ├── database.py       # Асинхронний рушій БД та сесії
│   │   └── main.py           # Точка входу FastAPI + DynamicCORSMiddleware (GET/POST/PUT/PATCH/DELETE/OPTIONS) + /api/health/* + /privacy + /terms + /uploads/*
│   └── tests/                # Асинхронні інтеграційні та модульні тести (269 backend + 7 OTA = 276)
├── frontend/
│   ├── index.html            # Головна оболонка PWA (header, drawer, bottom nav, placeholder-и представлень)
│   ├── views/                # 15 HTML-фрагментів (dashboard, network, runs, fuel, maintenance, faults, measurement, reports, audit, admin, modals-*)
│   ├── css/                  # 4 модульні таблиці стилів (base.css, components.css, layout.css, views.css)
│   ├── js/                   # 22 клієнтські модулі (view-loader, core, auth-nav, demo-mode, network, offline-queue, measurement, ota-updater, notifications, receipt-scanner, fuel, operations, admin-users, admin-facilities, admin-settings, admin-server, theme-format тощо)
│   ├── styles.css            # Агрегований/додатковий файл стилів
│   ├── manifest.json         # PWA Web App Manifest
│   ├── sw.js                 # Service Worker (офлайн кеш, WebPush, pushsubscriptionchange)
│   └── icons/                # Плоский векторний логотип logo.svg та згенеровані іконки PWA/Email
├── ota-server/               # Автономний FastAPI сервіс OTA-оновлень Android APK, Web-OTA та Server ZIP (/ota/, тести у ota-server/tests/)
├── android/                  # Capacitor проєкт нативного Android APK + Gradle конфігурація
├── docker/                   # Nginx конфіг та docker/firebase/ для FCM ключів
├── scripts/                  # 9 скриптів релізів, версіонування, іконок і відновлення (bump-version.js, sync-android-assets.js, release_android.ps1, release_web_ota.ps1, release_server_zip.ps1, build_install_zip.py, generate-brand-icons.py, generate-android-icons.py, restore.py)
├── docs/                     # Повна документація проєкту (14 документів)
│   ├── USER_AND_ADMIN_MANUAL.md # Повний посібник із налаштування та щоденної експлуатації (для новачків та адмінів)
│   ├── API_REFERENCE.md      # Повний опис ендпоінтів REST API
│   ├── ARCHITECTURE.md       # Архітектура бекенду, фронтенду, APK/OTA та БД
│   ├── BACKUP_AND_RESTORE.md # Політика резервного копіювання та DR
│   ├── BUSINESS_RULES.md     # Бізнес-правила та інваріанти
│   ├── CANISTER_FUEL_ARCHITECTURE.md # Архітектурна специфікація обліку каністр (FUEL-10)
│   ├── DATA_GOVERNANCE_AND_AUDIT.md # Політика аудиту, звірки та бекапів
│   ├── DEPLOYMENT_VPS.md     # Інструкція з розгортання на VPS, Nginx, PWA та OTA
│   ├── ENV_VARS.md           # Опис статичних та динамічних змінних
│   ├── OPERATIONAL_SAFETY_POLICY.md # Політика безпеки експлуатації генераторів
│   ├── PRIVACY_POLICY.md     # Політика конфіденційності (GDPR / Закон № 2297-VI)
│   ├── RBAC_PERMISSIONS.md   # Матриця 25 дозволів та ролей
│   ├── SLA_AND_SUPPORT.md    # Рівні обслуговування, SLA та інцидентний регламент
│   └── TERMS_OF_SERVICE.md   # Умови надання сервісу та дисклеймер
├── .geminiignore             # Ігнор-паттерни для ШІ-агентів (синхронізовано з .gitignore + захист секретів і кешів)
├── docker-compose.yml        # Конфігурація Docker (app, db, nginx)
├── Dockerfile                # Складання Docker контейнера
├── AGENTS.md                 # Стисле правило для ШІ-агентів (multi-remote push & GitLab pacing)
└── AGENT.md                  # Цей документ
```

---

## 4. Правила та інструкції для розробників та ШІ-агентів

### 4.1. Робота з часовим поясом (Timezone)
- Усі операції генератора, журнали та звіти прив'язані до часового поясу України: `Europe/Kyiv`.
- Використовуйте функції з `backend/app/core/timezone.py` для коректного переводу часу між UTC та локальним часом з урахуванням переходу на літній/зимовий час.
- На клієнті дати парсяться через `parseUTCDate()` та форматуються відповідно до національних стандартів.

### 4.2. Єдині стандарти відображення даних (ДСТУ 4163:2020)
Усі модулі інтерфейсу та звітів зобов'язані дотримуватися єдиного форматування:
1. **Час та тривалість:**
   - Для журналів та офіційних документів: точний хронометраж `ГГ:ХХ:СС` (наприклад, `02:59:15` або `00:00:24` для коротких пусків).
   - Для підсумкових карток та інтерфейсу: людиночитаний вигляд `X год YY хв` (наприклад, `7 год 02 хв`).
2. **Дати:**
   - Числовий формат: `ДД.ММ.РРРР` (наприклад, `24.10.2026`).
   - Словесно-числовий: `ДД місяця РРРР р.` (наприклад, `24 жовтня 2026 р.` або `24 жовт. 2026 р.`).
3. **Грошові суми:**
   - `грн.коп` з двома знаками після коми та розділювачем розрядів: `1 250,50 грн`.
4. **Об'єм палива:**
   - Літри з десятковою частиною: `15,0 л` або `200,50 л`.
5. **Зворотний зв'язок оператору:**
   - При формуванні звіту користувач повинен бачити миттєве сповіщення («Звіт успішно сформовано») та підсумкову картку метрик під формою фільтрів.

### 4.3. Стан користувача та запам'ятовування (State Persistence)
- Останній вибраний об'єкт (`sd_last_facility_id`) та генератор (`sd_last_generator_id`, `sd_last_gen_facility_{id}`) зберігаються в `localStorage`.
- При завантаженні сторінки або зміні об'єкта вибір відновлюється автоматично.

### 4.4. Авторизація та «Запам'ятати мене»
- Ендпоінт `/api/v1/auth/login` приймає `remember_me: bool`.
- При `remember_me=True` токен діє 60 днів, кукі `access_token` встановлюється з `max_age=5184000` (60 діб) та `samesite="lax"`, токен зберігається у `localStorage`.
- При `remember_me=False` токен діє стандартний час (24 години), токен зберігається у `sessionStorage`.

### 4.5. Тестування (273 тести Backend + OTA)
- Завжди запускайте обидва набори тестів перед пушем:
  ```bash
  python -m pytest backend/tests ota-server/tests -q
  ```
  Це гарантує проходження всього комплексу модульних та інтеграційних перевірок (100% success rate).

### 4.6. Стандарти безпеки та цілісності даних (Security Hardening v6.0.0)
- **CMS-конфігурація без `.env` & Zero-`.env` Bootstrap:** Секретні ключі інтеграцій (`OpenWeatherMap`, `alerts.in.ua`, `UkraineAlarm`, `Firebase JSON`) шифруються у БД `system_settings` через `Fernet enc:v1:` ([`backend/app/core/secrets.py`](backend/app/core/secrets.py)) та керуються у вкладці `🖥️ Сервер та Інтеграції` виключно роллю `SuperAdmin`. Автономний `data/instance.config.json` (`0o600`, [`backend/app/core/bootstrap.py`](backend/app/core/bootstrap.py)) забезпечує запуск без `.env`, а одноразовий Web Setup Wizard (`/setup`, [`backend/app/api/v1/setup.py`](backend/app/api/v1/setup.py)) незворотно блокується (`403`) після створення першого `SuperAdmin`.
- **Офлайн-стійкість & чесний час подій:** Мутуючі операції генератора фіксують фактичний `event_timestamp` на момент кліку; у нативному Android APK черга синхронізується через `OfflineQueueStore` (SQLite) + `OfflineSyncWorker` (`WorkManager`) із токенами в `AndroidKeyStore` (`OfflineAuthVault`), а завантаження файлів йдуть через `FileDownloadPlugin` (`MediaStore`/SAF).
- **Docker Infrastructure Hardening:** Контейнер запускається виключно від непривілейованого користувача `appuser` (UID:GID 10001:10001). Заборонено надавати право запису у системні каталоги коду бекенду (`/app`). Запуск сервера викорінюється через `exec uvicorn` для гарантованої обробки сигналів SIGTERM/SIGINT. Двоетапні хелсчеки: `/api/health/live` (`/health/live`, `/api/health/liveness`) та `/api/health/ready` (`/health/ready`, `/api/health/readiness`).
- **Персистентний захист сесій та brute-force (`010_security_persistence.py`):** Відкликані JWT-токени (`revoked_tokens`) та лічильники невдалих спроб (`auth_attempts`) зберігаються у БД та перевіряються навіть на захищеному роуті завантаження медіа `/uploads/{file_path:path}` (чеки, дефекти, аватари `.webp`).
- **Ідемпотентність офлайн-операцій (`012_offline_idempotency.py`):** Усі критичні мутації підтримують `idempotency_key` (`idempotency_records` + SHA-256 перевірка корисного навантаження); повтор повертає кешовану відповідь із `X-Idempotency-Replayed: true`, зміна payload відхиляється з `HTTP 409 Conflict`.
- **Стійкість бекапів (Anti-Spurious Reboots Guard):** Планувальник щоденних бекапів перевіряє 15-хвилинне вікно запуску та зберігає дату останнього запуску (`backup_last_auto_run_date`) у таблиці налаштувань. Заборонено видаляти або ігнорувати цю перевірку, оскільки це спричиняє паразитичні бекапи при кожному перезавантаженні сервісу. Для кожного архіву обов'язково генерується файл цілісності `.sha256`.
- **Двоканальний паливний провайдер (WOG/OKKO):** Всі моделі об'єктів (`Facility.default_fuel_provider`) та чеків (`FuelReceipt.fuel_provider`) підтримують значення `'wog'` та `'okko'`. Експорт Excel зобов'язаний містити інформацію про мережу АЗС. Ціни кешуються локально з можливістю примусового оновлення через `POST /api/v1/system/fuel-prices/refresh`.
- **Fail-Closed SMTP TLS & 1-Click Unsubscribe:** Обов'язкова перевірка STARTTLS перед автентифікацією; заборона передачі облікових даних при відсутності шифрування. Маркетингово-ділові/оперативні листи підтримують заголовки RFC 8058 (`List-Unsubscribe`, `List-Unsubscribe-Post`) та HMAC-підписані токени відписки (`/api/v1/email/unsubscribe`).
- **Маскування секретів в аудиті (Audit Sanitization & Fail-Closed Boot):** Рекурсивне очищення паролів та ключів (`password`, `secret`, `token`, `credential`, `api_key`, `private_key`, `encryption_key`, `access_key`, `auth_key`, `signing_key`, `master_key`, `database_url`, `key`) до запису в БД (`sanitize_audit_details`), маскування на вихідних ендпоінтах та обов'язкова санітизація історичних рядків при запуску (`sanitize_historical_audit_logs`), при помилці якої запуск сервера блокується (`RuntimeError`).
- **Персистентна однократність розсилки звітів:** Автоматичний щотижневий Excel-звіт (6 аркушів) фіксує дату відправки (`last_weekly_digest_date`) у БД (`system_settings` та `NotificationLog`), що унеможливлює повторні розсилки при перезавантаженні Docker-контейнера.
- **Жорстка Multi-site ізоляція:** Оператори без закріпленого об'єкта (`facility_id is None`) блокуються з кодом `403 Forbidden` та зрозумілим повідомленням; заборонено міжоб'єктні паливні переміщення (`generator.facility_id == stock.facility_id`).
- **Виключні права SuperAdmin:** Видалення об'єктів (звичайне та каскадне), режим вимірювання витрат палива («від повного до повного»), системні коригування, експорт журналу аудиту та скидання БД дозволені виключно суперадміністратору.
- **Production Boot-Lock:** Фатальна зупинка сервера (`RuntimeError`) при старті в режимі `APP_ENV=production`, якщо виявлено дефолтні або слабкі секрети (`APP_SECRET_KEY`, `INITIAL_ADMIN_PASSWORD`).
- **Транзакційна атомарність конфігурації:** Перевірка доменної відповідності перед збереженням та оновлення in-memory кешу `RUNTIME_SETTINGS` лише після успішного підтвердження транзакції (`await db.commit()`).
- **Захист від Brute-Force & Timing Enumeration:** Dual-Key Lockout у БД (`auth_attempts`, 5 невдалих спроб → `429 Too Many Requests` на 300 с за ключами `ip:{ip}:{login}` та `acct:{login}`) + `verify_dummy_password()`.
- **Серверна валідація та захист від ін'єкцій:** Регулярні вирази для логінів, перевірка складності паролів (`validate_password_complexity`), параметризовані ORM-запити, санітизація комірок Excel (`sanitize_spreadsheet_cell`), `escapeHtml()` на фронтенді, вимкнення `/docs`, `/redoc` і `/openapi.json` при `APP_ENV=production`, `server_tokens off` у Nginx та єдині захисні заголовки (`CSP`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`).

### 4.7. Git-процес, Деплой та Релізи
- Перед релізом перевірити проходження всіх тестів (`python -m pytest backend/tests ota-server/tests -q`) та синтаксису JS (`node --check`).
- Документація повинна бути синхронізована в каталозі `docs/`, кореневих файлах (`README.md`, `CHANGELOG.md`, `AGENT.md`) та в модальних вікнах політик на сайті (`frontend/views/modals-legal.html`).
- **Версіонування та дистрибуція (поточний стан: `v6.5.2`, `build 57`; підписаний APK: `v6.5.0`, `build 55`):**
  - Синхронізація версій: `node scripts/bump-version.js --set X.Y.Z` (оновлює `version.json`, `package.json`, `android/app/build.gradle`, `frontend/index.html`, `frontend/sw.js`, `backend/app/main.py`).
  - **Швидкий Web-OTA реліз (HTML/JS/CSS без перезбірки APK):** `.\scripts\release_web_ota.ps1 -Bump patch -Changelog "..."` (публікує ZIP на `/ota/api/web/releases`).
  - **Повний реліз Android APK:** `.\scripts\release_android.ps1 -SetVersion X.Y.Z -Changelog "..."` (збирає, підписує, перевіряє `apksigner` і публікує на `/ota/download/latest.apk`).
  - **Серверний інсталяційний ZIP (Zero-`.env`):** `.\scripts\release_server_zip.ps1 -Changelog "..."` (публікує на `/ota/download/server/latest.zip`).
  - **Production VPS (`https://sdgen.pp.ua`, Docker Compose у `/root/sd-gen016`):** після пушу в `main` — `git pull --ff-only && docker compose up -d --build app` та перевірка `GET /api/health/ready`.
- **Важливі технічні інваріанти для Android Capacitor APK (`https://localhost` → `https://sdgen.pp.ua`):**
  - Усі HTTP-методи, які викликає фронтенд (`GET, POST, PUT, PATCH, DELETE, OPTIONS`), обов'язково мають бути дозволені в `DynamicCORSMiddleware` (`backend/app/main.py`).
  - Захищені зображення (аватари, фото чеків) завантажуються через `window.loadAuthenticatedImage()` (`Authorization: Bearer` + `Blob URL`), а не прямими `<img>` тегами без заголовка.
  - Для перегенерації бренд-іконок із `frontend/icons/logo.svg`: `python scripts/generate-brand-icons.py` і `python scripts/generate-android-icons.py`.
- **Обов'язковий пуш у всі 3 репозиторії (`main`):** По завершенню кожної задачі завжди виконувати коміт та пушити зміни у гілку `main` усіх трьох віддалених репозиторіїв: `origin` (GitHub), `gitlab` (GitLab) та `codeberg` (Codeberg):
  ```bash
  git push origin HEAD:main
  git push gitlab HEAD:main
  git push codeberg HEAD:main
  ```
- **Адаптація під ліміти запитів GitLab ([GitLab.com Rate Limits](https://docs.gitlab.com/user/gitlab_com/rate_limits/)):**
  - **Консолідація пушів:** Пушити код лише один раз по завершенню повної реалізації та локального тестування задачі. Уникати частих мікро-пушів.
  - **Локальна валідація:** Усі тести (`pytest`) та перевірки безпеки виконувати до пушу, щоб уникати серій виправлень.
  - **Заборона одноразових віддалених гілок:** Не створювати та не видаляти тимчасові тестові гілки на `gitlab`.
  - **Пауза охолодження:** При отриманні HTTP 429 витримувати паузу щонайменше 60 секунд.

# Розгортання на VPS / Shared Hosting, Zero-`.env` Setup Wizard, PWA, Android APK (OTA) та FCM Push

**Версія документа:** 6.10.0 (Zero-`.env` Install Archive, CLI Updater `update.py`, Web Setup Wizard `/setup`, Encrypted DB Config, Centralized TraceBox Proxy & Observability, Telegram Bot Webhook, Google OAuth 2.0 PKCE, Android `WorkManager` + Web-OTA + CORS `PATCH`)  
**Дата набрання чинності:** 31 грудня 2026 року  

Цей документ описує розгортання **SD-GEN016** як із готового інсталяційного ZIP-архіву без `.env` (через одноразовий Web Setup Wizard `/setup`), так і на виділеному VPS під керуванням Docker Compose, Nginx SSL, Firebase FCM HTTP v1 та OTA-сервісу Android APK (`/ota/`).

---

## 0. Спосіб швидкого старту з інсталяційного ZIP (Zero-`.env`, без Docker)

Підходить для будь-якого Linux/Windows сервера або shared/VPS хостингу:
1. Завантажте `sd-gen016-v*-install.zip` із розділу **Releases** та розпакуйте.
2. Створіть віртуальне середовище Python 3.12+ / 3.14 і встановіть залежності:
   ```bash
   python -m venv .venv
   source .venv/bin/activate
   pip install -r backend/requirements.txt
   ```
3. Запустіть сервер (без створення `.env`!):
   ```bash
   uvicorn backend.app.main:app --host 0.0.0.0 --port 8000
   ```
4. Відкрийте адресу сайту в браузері — відкриється захищений **Web Setup Wizard (`/setup`)**, де ви покроково оберете `SQLite` (готово з коробки у `data/service_desk.db`) або `PostgreSQL` (з live-перевіркою з'єднання), задасте домен/організацію та створите обліковий запис `SuperAdmin`. Після завершення `/setup` незворотно блокується (`403 Forbidden`), а секрети запуску зберігаються у `data/instance.config.json` (`chmod 600`).

### Оновлення на Shared Hosting (Install / Update ZIP)
- **Через адмін-панель:** у `🖥️ Сервер та Інтеграції → 🔄 Оновлення системи` натисніть *«Перевірити оновлення на OTA»* → *«Завантажити та встановити»* або завантажте `sd-gen016-v*-install.zip` вручну.
- **Через CLI (1 команда по SSH):**
  ```bash
  python update.py sd-gen016-v6.6.7-install.zip   # або: python update.py --from-ota
  ```
  Обидва способи автоматично створюють бекап `data/` у `backups/`, оновлюють лише код і міграції (`alembic upgrade head`), не чіпаючи `data/`, `uploads/`, `.env` і `.venv/`.

---

## 1. Підготовка сервера VPS (Docker Compose)

### Встановлення Docker та Docker Compose
```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y curl git ufw

# Встановлення офіційного Docker
curl -fsSL https://get.docker.com -o get-docker.sh
sudo sh get-docker.sh
sudo usermod -aG docker $USER

# Налаштування файрволу UFW
sudo ufw allow 22/tcp
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw enable
```

---

## 2. Клонування репозиторію та налаштування ENV

```bash
git clone https://github.com/JhonDoelMe/SD-GEN016.git /opt/sd-gen016
cd /opt/sd-gen016

# Створіть мінімальний .env (або заповніть тільки POSTGRES_* і PRIMARY_DOMAIN для Docker Compose та Nginx)
cp .env.example .env
nano .env
```

Обов'язково заповніть у Docker `.env` (інфраструктурний мінімум):
- `PRIMARY_DOMAIN`: ваш робочий домен для Nginx та SSL (наприклад `sdgen.pp.ua`).
- `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`: облікові дані контейнера PostgreSQL.
- *Опційно для першого запуску без майстра `/setup`*: `APP_SECRET_KEY`, `INITIAL_ADMIN_PASSWORD` (далі всі параметри домену, CORS, JWT, OpenWeatherMap, alerts.in.ua, UkraineAlarm і Firebase JSON налаштовуються з адмін-панелі **«🖥️ Сервер та Інтеграції»**, а кнопкою **«📦 Зафіксувати в instance.config.json та БД»** можна перенести bootstrap у том `data_storage:/app/data`).

---

## 3. Налаштування SSL-сертифікатів (Let's Encrypt або Автоматичний Fallback)

### Варіант А: Отримання офіційного безкоштовного сертифіката (Certbot / Let's Encrypt)
Для вашого зареєстрованого домену:
```bash
sudo apt install -y certbot
sudo certbot certonly --standalone -d sdgen.pp.ua
```
Сертифікати будуть збережені в `/etc/letsencrypt/live/sdgen.pp.ua/`.

Скопіюйте сертифікати до `docker/ssl/`:
```bash
mkdir -p docker/ssl
sudo cp /etc/letsencrypt/live/sdgen.pp.ua/fullchain.pem docker/ssl/fullchain.pem
sudo cp /etc/letsencrypt/live/sdgen.pp.ua/privkey.pem docker/ssl/privkey.pem
chmod 600 docker/ssl/privkey.pem
```

### Варіант Б: Автоматичний Fallback (Self-Signed на льоту)
Якщо ви запускаєте систему на внутрішньому IP або сертифікати Let's Encrypt ще не готові, скрипт контейнера Nginx автоматично згенерує локальний тимчасовий SSL-сертифікат на льоту під час запуску. Система запрацює за протоколом HTTPS без помилок конфігурації Nginx.

---


> [!IMPORTANT]
> **Права на томи даних (Docker Hardening INF-14 v4.6.0):**
> Бекенд виконується від імені непривілейованого користувача `appuser` (UID: 10001, GID: 10001). Якщо ви монтуєте хостові каталоги для збереження даних (`./data`, `./uploads`, `./backups`), переконайтеся, що вони доступні для запису користувачу з UID 10001:
> ```bash
> sudo chown -R 10001:10001 data uploads backups
> ```

## 4. Запуск через Docker Compose

```bash
docker compose up -d --build
```

Перевірка статусу:
```bash
docker compose ps
docker compose logs -f app
```

При першому старті:
1. Автоматично підніметься PostgreSQL 16 із перевіркою працездатності (healthcheck).
2. Alembic автоматично застосує міграції схеми БД.
3. Сервіс ініціалізації створить суперкористувача `superadmin`, стандартні ролі та матрицю прав.
4. Nginx приховує версію сервера (`server_tokens off`), налаштовує єдині безпечні HTTP-заголовки без дублювання (`HSTS`, `CSP`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, ліміт тіла `client_max_body_size 100M`), Gzip-стиснення (`gzip_comp_level 5`) та кешування версіонованої статики `/frontend/` (з негайним оновленням `/sw.js`), тоді як при `APP_ENV=production` маршрути `/docs`, `/redoc` та `/openapi.json` автоматично вимикаються.
5. Застосунок стане доступним за захищеним протоколом `https://your-domain`.

---

## 5. Встановлення PWA на Android та iOS

1. Відкрийте сайт через мобільний браузер: `https://your-domain`
2. Авторизуйтесь у системі.
3. **Android (Chrome)**: У правому верхньому меню (три крапки) оберіть: **«Встановити додаток»** (або «Додати на головний екран»).
4. **iOS (Safari)**: Натисніть кнопку «Поділитися» (іконка зі стрілкою) та оберіть: **«На екран „Додому“»**.
5. Додаток з'явиться на робочому столі смартфона з власною іконкою. При запуску він відкривається в автономному повноекранному режимі (`standalone`) без адресного рядка браузера та з автоматичним офлайн-кешуванням в `IndexedDB`.

---

## 6. Автономний OTA-сервіс оновлень Android APK (`ota-server/`)

1. Конфігурація `docker/nginx.conf` автоматично проксіює маршрут `/ota/` на `upstream ota_server` (`host.docker.internal:8090`).
2. Для запуску сервісу оновлень APK на хості або в окремому контейнері:
   ```bash
   cd ota-server
   cp .env.example .env
   # Задайте безпечний OTA_ADMIN_TOKEN та за потреби підключіть том releases/
   docker compose up -d --build
   ```
3. **Скрипти автоматичної дистрибуції (PowerShell, `scripts/`, використовують `.ota.env` із `OTA_ADMIN_TOKEN`):**
   - **Повний реліз Android APK:** [`scripts/release_android.ps1`](../scripts/release_android.ps1) — піднімає версію (`bump-version.js`), синхронізує Web-асети (`npm run sync:android` + `sync-android-assets.js`), збирає підписаний release APK, перевіряє підпис `apksigner` і публікує на `/ota/api/releases` (постійне посилання: `https://sdgen.pp.ua/ota/download/latest.apk`).
   - **Швидкий Web-OTA реліз (HTML/JS/CSS без перезбірки APK):** [`scripts/release_web_ota.ps1`](../scripts/release_web_ota.ps1) — пакує оновлені фронтенд-асети у ZIP та публікує на `/ota/api/web/releases` для миттєвого оновлення Android-клієнтів із SHA-256 перевіркою та авто-відкатом.
   - **Серверний інсталяційний ZIP (Zero-`.env`):** [`scripts/release_server_zip.ps1`](../scripts/release_server_zip.ps1) — збирає чистий архів (`build_install_zip.py`) і публікує на `/ota/api/server/releases` (постійне посилання: `https://sdgen.pp.ua/ota/download/server/latest.zip`).
   - Ручне керування релізами також доступне через `/ota/admin` (захищено `OTA_ADMIN_TOKEN`). Клієнти Android APK перевіряють `/ota/api/latest` та `/ota/api/web/latest` автоматично або через меню **«🔄 Оновити застосунок»** (`frontend/js/ota-updater.js`).

---

## 7. Повсякденне оновлення Production VPS (Docker Compose)

Після злиття змін у гілку `main` оновлення робочого сервера займає 15–30 секунд без простою БД:

```bash
cd /root/sd-gen016
git pull --ff-only
docker compose up -d --build app
docker compose ps
curl -sS https://sdgen.pp.ua/api/health/ready
```

> [!NOTE]
> - Усі міграції Alembic (`001–019`) застосовуються автоматично при старті контейнера `app` до запуску `uvicorn`.
> - `DynamicCORSMiddleware` у [`backend/app/main.py`](../backend/app/main.py) автоматично дозволяє методи `GET, POST, PUT, PATCH, DELETE, OPTIONS` для крос-доменних запитів із Android Capacitor APK (`https://localhost` → `https://sdgen.pp.ua`).
> - Якщо оновлювався лише фронтенд/JS/CSS, додатково опублікуйте Web-OTA (`.\scripts\release_web_ota.ps1`), щоб користувачі Android APK отримали зміни без перевстановлення APK.

---

## 8. Опціональне підключення автономного багтрекера TraceBox (`v6.6.5`)

1. **Reverse Proxy у `docker/nginx.conf`:** додано ізольований HTTPS-блок для піддомену `fix.sdgen.pp.ua`, який проксіює трафік на автономний сервіс **TraceBox** (`upstream tracebox_server`, порт хоста `8095`). Обидва сервіси залишаються повністю незалежними (окремі репозиторії, БД та контейнери).
2. **Підключення без `.env`:** увійдіть під `SuperAdmin` у **«Адміністрування → 🖥️ Сервер та Інтеграції → 🐞 TraceBox»**, вкажіть URL сервера TraceBox, вставте окремі `server` і `browser` API-ключі (`tbx_...`), натисніть **«🧪 Тест»** і збережіть. Ключі шифруються в БД (`Fernet enc:v1:`), а домен TraceBox автоматично додається до `Content-Security-Policy: connect-src`.

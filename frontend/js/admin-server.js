// Admin: Server & Integrations Settings + System OTA/ZIP Updates (SuperAdmin ONLY)
// ==========================================
// 🖥️ Server & Integrations Settings (SuperAdmin ONLY)
// ==========================================

const _SERVER_SOURCE_LABELS = {
  db: { text: '🔒 БД (зашифровано)', cls: 'badge-ok' },
  env: { text: '📄 .env (резерв)', cls: 'badge-warn' },
  file: { text: '📁 Файл JSON', cls: 'badge-ok' },
  default: { text: 'За замовчуванням', cls: 'badge-muted' }
};

function _applySourceBadge(elId, sourceKey, fallbackText = null) {
  const el = document.getElementById(elId);
  if (!el) return;
  const spec = _SERVER_SOURCE_LABELS[sourceKey] || _SERVER_SOURCE_LABELS.default;
  el.textContent = fallbackText || spec.text;
  el.className = `admin-spoiler-badge ${spec.cls}`;
}

function _renderServerConfigUI(res) {
  const cfg = res?.config || {};
  const src = res?.sources || {};
  const rt = res?.runtime || {};

  const setVal = (id, val) => {
    const el = document.getElementById(id);
    if (el) el.value = val ?? '';
  };

  setVal('srvPrimaryDomain', cfg.primary_domain || '');
  setVal('srvAllowedHosts', cfg.allowed_hosts || '');
  setVal('srvCorsOrigins', cfg.cors_origins || '');
  setVal('srvJwtExpireMinutes', cfg.access_token_expire_minutes ?? 1440);
  setVal('srvLoginMaxAttempts', cfg.login_max_attempts ?? 5);
  setVal('srvLoginLockoutSeconds', cfg.login_lockout_seconds ?? 300);
  setVal('srvWeatherProvider', cfg.weather_provider || 'auto');
  setVal('srvWeatherCacheMin', cfg.weather_cache_minutes ?? 20);
  setVal('srvAlertsCacheSec', cfg.alerts_cache_seconds ?? 15);
  setVal('srvUkraineAlarmCacheSec', cfg.ukraine_alarm_cache_seconds ?? 60);
  setVal('srvGoogleClientId', cfg.google_client_id || '');
  setVal('srvGoogleRedirectUri', cfg.google_redirect_uri || 'https://sdgen.pp.ua/api/v1/auth/google/callback');
  setVal('srvTraceBoxUrl', cfg.tracebox_url || '');

  // Secret password fields: never reveal existing secrets, show hint placeholder when active
  const secretFields = [
    ['srvOpenWeatherKey', cfg.openweather_api_key, 'API ключ OpenWeatherMap'],
    ['srvAlertsInUaToken', cfg.alerts_in_ua_token, 'Токен Bearer alerts.in.ua'],
    ['srvUkraineAlarmKey', cfg.ukraine_alarm_api_key, 'API ключ api.ukrainealarm.com'],
    ['srvTelegramBotToken', cfg.telegram_bot_token, 'Токен Telegram-бота з @BotFather'],
    ['srvGoogleClientSecret', cfg.google_client_secret, 'GOCSPX-... (Google OAuth Client Secret)'],
    ['srvTraceBoxApiKey', cfg.tracebox_api_key, 'tbx_... (ключ типу server для Python-бекенду)'],
    ['srvTraceBoxBrowserApiKey', cfg.tracebox_browser_api_key, 'tbx_... (ключ типу browser для Web/PWA/APK)']
  ];
  secretFields.forEach(([id, maskedVal, defaultPh]) => {
    const inp = document.getElementById(id);
    if (!inp) return;
    inp.value = '';
    inp.placeholder = maskedVal === '********'
      ? '•••••••• (Збережено; залиште порожнім щоб не змінювати)'
      : defaultPh;
  });

  const fbText = document.getElementById('srvFirebaseJsonText');
  if (fbText) {
    fbText.value = '';
    fbText.placeholder = cfg.firebase_configured
      ? `Сервісний обліковий запис активний (${cfg.firebase_project_id || 'Firebase'}). Вставте новий JSON щоб оновити.`
      : '{"type": "service_account", "project_id": "...", "private_key": "...", "client_email": "..."}';
  }

  _applySourceBadge('srvDomainSourceBadge', src.primary_domain === 'db' ? 'db' : src.primary_domain, `Джерело: ${src.primary_domain || 'default'}`);
  const wpMode = cfg.weather_provider || 'auto';
  const wpBadgeMap = {
    auto: cfg.openweather_api_key ? 'Авто · OWM + резерв' : 'Авто · Open-Meteo',
    open_meteo: 'Open-Meteo (без ключа)',
    met_no: 'Yr.no (без ключа)',
    openweather: cfg.openweather_api_key ? 'OpenWeatherMap' : 'OWM (немає ключа)',
  };
  _applySourceBadge('srvSourceOpenWeather', (wpMode === 'openweather' && !cfg.openweather_api_key) ? 'default' : 'db', wpBadgeMap[wpMode] || 'Авто');

  const alertsSrc = cfg.alerts_in_ua_token ? src.alerts_in_ua_token : (cfg.ukraine_alarm_api_key ? src.ukraine_alarm_api_key : 'default');
  const alertsActive = Boolean(cfg.alerts_in_ua_token || cfg.ukraine_alarm_api_key);
  _applySourceBadge('srvSourceAlerts', alertsSrc, alertsActive ? (_SERVER_SOURCE_LABELS[alertsSrc]?.text || 'Налаштовано') : 'Не задано');

  const fbBadge = document.getElementById('badgeFirebaseStatus');
  if (fbBadge) {
    if (cfg.firebase_configured) {
      fbBadge.textContent = `Підключено (${cfg.firebase_project_id || src.firebase_service_account_json})`;
      fbBadge.className = 'admin-spoiler-badge badge-ok';
    } else {
      fbBadge.textContent = 'Не налаштовано';
      fbBadge.className = 'admin-spoiler-badge badge-muted';
    }
  }

  const tgEnabledEl = document.getElementById('srvTelegramAuthEnabled');
  if (tgEnabledEl) tgEnabledEl.checked = cfg.telegram_auth_enabled !== false;
  const tgBadge = document.getElementById('badgeTelegramStatus');
  if (tgBadge) {
    if (cfg.telegram_configured) {
      tgBadge.textContent = cfg.telegram_bot_username ? `@${cfg.telegram_bot_username}` : 'Підключено';
      tgBadge.className = 'admin-spoiler-badge badge-ok';
    } else {
      tgBadge.textContent = 'Не налаштовано';
      tgBadge.className = 'admin-spoiler-badge badge-muted';
    }
  }

  const gEnabledEl = document.getElementById('srvGoogleAuthEnabled');
  if (gEnabledEl) gEnabledEl.checked = cfg.google_auth_enabled !== false;
  const selfRegEl = document.getElementById('srvAllowExternalSelfReg');
  if (selfRegEl) selfRegEl.checked = cfg.allow_external_self_registration !== false;
  const demoModeEl = document.getElementById('srvAllowDemoModeForPending');
  if (demoModeEl) demoModeEl.checked = cfg.allow_demo_mode_for_pending !== false;
  const gBadge = document.getElementById('badgeGoogleStatus');
  if (gBadge) {
    if (cfg.google_configured) {
      gBadge.textContent = cfg.google_auth_enabled !== false ? 'Підключено' : 'Вимкнено';
      gBadge.className = `admin-spoiler-badge ${cfg.google_auth_enabled !== false ? 'badge-ok' : 'badge-warn'}`;
    } else {
      gBadge.textContent = 'Не налаштовано';
      gBadge.className = 'admin-spoiler-badge badge-muted';
    }
  }

  const tbBadge = document.getElementById('badgeTraceBoxStatus');
  if (tbBadge) {
    if (cfg.tracebox_configured) {
      const tbParts = [];
      if (cfg.tracebox_api_key) tbParts.push('бекенд');
      if (cfg.tracebox_browser_api_key) tbParts.push('браузер');
      tbBadge.textContent = `Підключено (${tbParts.join(' + ')})`;
      tbBadge.className = 'admin-spoiler-badge badge-ok';
    } else {
      tbBadge.textContent = 'Не налаштовано';
      tbBadge.className = 'admin-spoiler-badge badge-muted';
    }
  }

  const fbMeta = document.getElementById('srvFirebaseMetaInfo');
  if (fbMeta) {
    if (cfg.firebase_configured) {
      fbMeta.innerHTML = `✅ Активний проєкт: <b>${escapeHtml(cfg.firebase_project_id || '—')}</b> · Service Account: <code>${escapeHtml(cfg.firebase_client_email || '—')}</code> · Джерело: <b>${escapeHtml(src.firebase_service_account_json || '—')}</b>`;
    } else {
      fbMeta.textContent = '⚠️ Firebase Service Account ще не налаштований. Завантажте JSON-файл з Firebase Console або вставте його нижче.';
    }
  }

  const rtBadge = document.getElementById('badgeRuntimeDialect');
  if (rtBadge) {
    rtBadge.textContent = `${rt.database_dialect || 'DB'} · ${rt.app_env || 'runtime'}`;
    rtBadge.className = 'admin-spoiler-badge badge-ok';
  }

  const rtGrid = document.getElementById('srvRuntimeInfoGrid');
  if (rtGrid) {
    let modeLabel = '.env + БД';
    if (rt.bootstrap_mode === 'instance_config') {
      modeLabel = rt.env_file_present
        ? 'instance.config.json + БД (виявлено .env на диску)'
        : 'Zero-.env (instance.config.json + БД)';
    }
    const items = [
      ['Середовище (APP_ENV)', rt.app_env || '—'],
      ['Режим конфігурації', modeLabel],
      ['Рушій бази даних', rt.database_dialect || '—'],
      ['Часовий пояс', rt.facility_timezone || 'Europe/Kyiv'],
      ['Каталог завантажень', rt.upload_dir || '—'],
      ['Каталог бекапів', rt.backup_dir || '—']
    ];
    rtGrid.innerHTML = items.map(([k, v]) => `
      <div style="background: var(--bg-subtle); border: 1px solid var(--border-color); border-radius: 0.5rem; padding: 0.65rem 0.8rem;">
        <div style="font-size: 0.72rem; color: var(--text-muted); margin-bottom: 0.2rem;">${escapeHtml(k)}</div>
        <div style="font-weight: 600; word-break: break-all;">${escapeHtml(String(v))}</div>
      </div>
    `).join('');
  }
}

window.loadAdminServerConfig = async function () {
  if (!isSuperAdmin()) return;
  try {
    const res = await api('/system/server-config');
    _renderServerConfigUI(res);
  } catch (err) {
    showToast(`Помилка завантаження параметрів сервера: ${err.message}`, 'error');
  }
  if (typeof window.loadSystemUpdateStatus === 'function') {
    window.loadSystemUpdateStatus(false);
  }
};

window.saveAdminServerConfig = async function (btnEl = null) {
  if (!isSuperAdmin()) {
    showToast('Доступ дозволено лише Головному адміністратору (SuperAdmin)', 'warning');
    return;
  }

  const origText = btnEl?.textContent || '';
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = '⏳ Збереження...';
  }

  const intOrUndef = (id) => {
    const raw = document.getElementById(id)?.value?.trim();
    if (!raw) return undefined;
    const n = parseInt(raw, 10);
    return Number.isFinite(n) ? n : undefined;
  };

  const payload = {
    primary_domain: document.getElementById('srvPrimaryDomain')?.value.trim() || '',
    allowed_hosts: document.getElementById('srvAllowedHosts')?.value.trim() || '',
    cors_origins: document.getElementById('srvCorsOrigins')?.value.trim() || '',
    access_token_expire_minutes: intOrUndef('srvJwtExpireMinutes'),
    login_max_attempts: intOrUndef('srvLoginMaxAttempts'),
    login_lockout_seconds: intOrUndef('srvLoginLockoutSeconds'),
    weather_provider: document.getElementById('srvWeatherProvider')?.value || 'auto',
    weather_cache_minutes: intOrUndef('srvWeatherCacheMin'),
    alerts_cache_seconds: intOrUndef('srvAlertsCacheSec'),
    ukraine_alarm_cache_seconds: intOrUndef('srvUkraineAlarmCacheSec')
  };

  const owm = document.getElementById('srvOpenWeatherKey')?.value.trim();
  if (owm) payload.openweather_api_key = owm;
  const aiu = document.getElementById('srvAlertsInUaToken')?.value.trim();
  if (aiu) payload.alerts_in_ua_token = aiu;
  const ual = document.getElementById('srvUkraineAlarmKey')?.value.trim();
  if (ual) payload.ukraine_alarm_api_key = ual;
  const fbJson = document.getElementById('srvFirebaseJsonText')?.value.trim();
  if (fbJson) payload.firebase_service_account_json = fbJson;
  const tgTok = document.getElementById('srvTelegramBotToken')?.value.trim();
  if (tgTok) payload.telegram_bot_token = tgTok;
  const tgEnEl = document.getElementById('srvTelegramAuthEnabled');
  if (tgEnEl) payload.telegram_auth_enabled = Boolean(tgEnEl.checked);
  const gCidEl = document.getElementById('srvGoogleClientId');
  if (gCidEl) payload.google_client_id = gCidEl.value.trim();
  const gSec = document.getElementById('srvGoogleClientSecret')?.value.trim();
  if (gSec) payload.google_client_secret = gSec;
  const gEnEl = document.getElementById('srvGoogleAuthEnabled');
  if (gEnEl) payload.google_auth_enabled = Boolean(gEnEl.checked);
  const selfRegEl = document.getElementById('srvAllowExternalSelfReg');
  if (selfRegEl) payload.allow_external_self_registration = Boolean(selfRegEl.checked);
  const demoModeEl = document.getElementById('srvAllowDemoModeForPending');
  if (demoModeEl) payload.allow_demo_mode_for_pending = Boolean(demoModeEl.checked);
  const tbUrlEl = document.getElementById('srvTraceBoxUrl');
  if (tbUrlEl) payload.tracebox_url = tbUrlEl.value.trim();
  const tbSrvKey = document.getElementById('srvTraceBoxApiKey')?.value.trim();
  if (tbSrvKey) payload.tracebox_api_key = tbSrvKey;
  const tbBrwKey = document.getElementById('srvTraceBoxBrowserApiKey')?.value.trim();
  if (tbBrwKey) payload.tracebox_browser_api_key = tbBrwKey;

  try {
    const res = await api('/system/server-config', {
      method: 'PUT',
      body: JSON.stringify(payload)
    });
    _renderServerConfigUI(res);
    if (res?.config?.primary_domain) {
      window.__APP_PRIMARY_DOMAIN__ = res.config.primary_domain;
      const meta = document.querySelector('meta[name="app-primary-domain"]');
      if (meta) meta.setAttribute('content', res.config.primary_domain);
    }
    showToast(res.message || 'Налаштування сервера збережено', 'success');
  } catch (err) {
    showToast(`Помилка збереження: ${err.message}`, 'error');
  } finally {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = origText;
    }
  }
};

window.clearServerSecretKey = async function (keyName, label) {
  if (!isSuperAdmin()) return;
  if (!confirm(`Очистити збережений у БД ключ "${label}"?\nЯкщо це резервне значення .env на диску, воно продовжить діяти до переходу на Zero-.env.`)) {
    return;
  }
  try {
    const res = await api('/system/server-config', {
      method: 'PUT',
      body: JSON.stringify({ clear_keys: [keyName] })
    });
    _renderServerConfigUI(res);
    showToast(`Ключ "${label}" очищено в БД`, 'success');
  } catch (err) {
    showToast(`Помилка очищення: ${err.message}`, 'error');
  }
};

window.testSelectedWeatherProvider = function (btnEl = null) {
  const mode = document.getElementById('srvWeatherProvider')?.value || 'auto';
  const map = {
    auto: 'weather_auto',
    open_meteo: 'open_meteo',
    met_no: 'met_no',
    openweather: 'openweather',
  };
  return window.testServerIntegration(map[mode] || 'weather_auto', btnEl, 'srvTestRes-openweather');
};

window.testServerIntegration = async function (provider, btnEl = null, resBoxIdOverride = null) {
  if (!isSuperAdmin()) return;
  const inputMap = {
    openweather: 'srvOpenWeatherKey',
    alerts_in_ua: 'srvAlertsInUaToken',
    ukraine_alarm: 'srvUkraineAlarmKey',
    firebase: 'srvFirebaseJsonText',
    telegram: 'srvTelegramBotToken',
    google: 'srvGoogleClientSecret',
    tracebox: 'srvTraceBoxUrl'
  };
  const inputId = inputMap[provider];
  const candidateVal = inputId ? (document.getElementById(inputId)?.value.trim() || '') : '';
  const resBox = document.getElementById(resBoxIdOverride || `srvTestRes-${provider}`);
  const origText = btnEl?.textContent || '';

  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = '⏳...';
  }
  if (resBox) {
    resBox.style.display = 'block';
    resBox.style.color = 'var(--text-muted)';
    resBox.textContent = 'Виконується перевірка з\'єднання...';
  }

  try {
    const res = await api('/system/server-config/test-integration', {
      method: 'POST',
      body: JSON.stringify({ provider, value: candidateVal || null })
    });
    const ok = res.status === 'ok';
    const msTxt = res.duration_ms ? ` (${res.duration_ms} мс)` : '';
    if (resBox) {
      resBox.style.color = ok ? '#4ade80' : '#f87171';
      resBox.textContent = `${ok ? '✅' : '❌'} ${res.message || ''}${msTxt}`;
    }
    showToast(res.message || (ok ? 'Тест успішний' : 'Помилка тесту'), ok ? 'success' : 'error');
  } catch (err) {
    if (resBox) {
      resBox.style.color = '#f87171';
      resBox.textContent = `❌ ${err.message}`;
    }
    showToast(`Помилка тестування: ${err.message}`, 'error');
  } finally {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = origText;
    }
  }
};

window.migrateServerToZeroEnv = async function (btnEl = null) {
  if (!isSuperAdmin()) return;
  if (!confirm('Перенести активні секрети та параметри запуску з .env у зашифровану БД і data/instance.config.json?\nСервер продовжить роботу без переривання.')) {
    return;
  }
  const orig = btnEl?.textContent || '';
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = '⏳ Перенесення...';
  }
  try {
    const res = await api('/system/server-config/migrate-zero-env', { method: 'POST' });
    _renderServerConfigUI(res);
    showToast(res.message || 'Конфігурацію перенесено в Zero-.env формат!', 'success');
  } catch (err) {
    showToast(`Помилка перенесення: ${err.message}`, 'error');
  } finally {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = orig;
    }
  }
};

window.handleFirebaseJsonFileUpload = function (inputEl) {
  const file = inputEl?.files?.[0];
  if (!file) return;
  if (file.size > 65536) {
    showToast('Файл занадто великий для Firebase Service Account JSON (макс. 64 КБ)', 'error');
    inputEl.value = '';
    return;
  }
  const reader = new FileReader();
  reader.onload = () => {
    const txt = String(reader.result || '').trim();
    const ta = document.getElementById('srvFirebaseJsonText');
    if (ta) ta.value = txt;
    showToast(`Файл "${file.name}" завантажено у форму — натисніть "Зберегти Firebase JSON"`, 'info');
    inputEl.value = '';
  };
  reader.onerror = () => {
    showToast('Не вдалося прочитати файл JSON', 'error');
    inputEl.value = '';
  };
  reader.readAsText(file, 'utf-8');
};

window.loadSystemUpdateStatus = async function (checkOta = false, btnEl = null) {
  if (!isSuperAdmin()) return;
  const origText = btnEl?.textContent || '';
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = '⏳ Перевірка...';
  }
  try {
    const res = await api(`/system/update/status${checkOta ? '?check_ota=true' : ''}`);
    const badge = document.getElementById('badgeSystemUpdateMode');
    const infoEl = document.getElementById('srvUpdateCurrentInfo');
    const uploadBox = document.getElementById('srvUpdateSharedUploadBox');
    const dockerHint = document.getElementById('srvUpdateDockerHint');
    const otaBox = document.getElementById('srvUpdateOtaResult');
    const applyOtaBtn = document.getElementById('btnApplyOtaUpdate');

    const modeMap = {
      shared_hosting: 'Shared Hosting · Автооновлення',
      docker: 'Docker (VPS) · Read-only',
      readonly: 'Тільки читання',
    };
    if (badge) {
      badge.textContent = modeMap[res.mode] || res.mode;
      badge.className = `admin-spoiler-badge ${res.can_self_update ? 'badge-ok' : 'badge-muted'}`;
    }
    if (infoEl) {
      infoEl.innerHTML = `Поточна версія сервера: <b>v${escapeHtml(String(res.current_version || '—'))}</b> (build <b>${escapeHtml(String(res.current_build ?? '—'))}</b>) · Середовище: <b>${escapeHtml(modeMap[res.mode] || res.mode)}</b>`;
    }
    if (uploadBox) uploadBox.style.display = res.can_self_update ? 'block' : 'none';
    if (dockerHint) dockerHint.style.display = res.mode === 'docker' ? 'block' : 'none';

    if (otaBox && res.ota) {
      const ota = res.ota;
      otaBox.style.display = 'block';
      if (!ota.has_server_package) {
        otaBox.innerHTML = 'ℹ️ На OTA-сервері ще не опубліковано серверний пакет.';
        if (applyOtaBtn) applyOtaBtn.style.display = 'none';
      } else if (ota.update_available) {
        const sizeKb = ota.file_size ? `${Math.round(ota.file_size / 1024)} КБ` : '';
        otaBox.innerHTML = `
          <div>🆕 Доступне оновлення: <b>v${escapeHtml(String(ota.latest_version))}</b> (build ${escapeHtml(String(ota.latest_build))}) ${sizeKb ? `· ${escapeHtml(sizeKb)}` : ''}</div>
          ${ota.changelog ? `<pre style="white-space: pre-wrap; margin: 0.45rem 0 0; font-family: inherit; font-size: 0.8rem; color: var(--text-muted);">${escapeHtml(String(ota.changelog))}</pre>` : ''}
        `;
        if (applyOtaBtn) applyOtaBtn.style.display = res.can_self_update ? 'inline-flex' : 'none';
      } else {
        const curVer = escapeHtml(String(res.current_version || ota.latest_version || '—'));
        const curBuild = escapeHtml(String(res.current_build ?? ota.latest_build ?? '—'));
        const isAhead = Number(res.current_build || 0) > Number(ota.latest_build || 0);
        otaBox.innerHTML = isAhead
          ? `✅ У вас встановлена актуальна версія: <b>v${curVer}</b> (build ${curBuild}).<br><span style="color: var(--text-muted); font-size: 0.82rem;">Останній серверний пакет на OTA: <b>v${escapeHtml(String(ota.latest_version))}</b> (build ${escapeHtml(String(ota.latest_build))}).</span>`
          : `✅ У вас встановлена найновіша версія: <b>v${curVer}</b> (build ${curBuild}).`;
        if (applyOtaBtn) applyOtaBtn.style.display = 'none';
      }
    } else if (otaBox && res.ota_error) {
      otaBox.style.display = 'block';
      otaBox.textContent = `⚠️ ${res.ota_error}`;
    }
  } catch (err) {
    if (checkOta) showToast(`Помилка перевірки оновлень: ${err.message}`, 'error');
  } finally {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = origText;
    }
  }
};

window.applySystemUpdateFromOta = async function (btnEl = null) {
  if (!isSuperAdmin()) return;
  if (!confirm('Завантажити та встановити оновлення з OTA-сервера?\nБуде автоматично створено бекап data/, оновлено код та міграції БД.')) return;
  const orig = btnEl?.textContent || '';
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = '⏳ Оновлення...';
  }
  try {
    const res = await api('/system/update/apply-ota', { method: 'POST' });
    const msg = `Оновлено до v${res.new_version} (build ${res.new_build}), файлів: ${res.files_updated}. ${res.restart_triggered ? 'Перезапуск запущено автоматично.' : 'Перезапустіть процес сервера для застосування змін.'}`;
    showToast(msg, 'success');
    loadSystemUpdateStatus(true);
  } catch (err) {
    showToast(`Помилка оновлення: ${err.message}`, 'error');
  } finally {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = orig;
    }
  }
};

window.handleSystemUpdateZipSelect = function (inputEl) {
  const nameEl = document.getElementById('srvUpdateZipFileName');
  if (!nameEl) return;
  const file = inputEl?.files?.[0];
  if (file) {
    const sizeKb = file.size ? ` (${Math.max(1, Math.round(file.size / 1024))} КБ)` : '';
    nameEl.textContent = `📄 ${file.name}${sizeKb}`;
    nameEl.title = file.name;
    nameEl.style.color = 'var(--text-primary)';
    nameEl.style.borderStyle = 'solid';
  } else {
    nameEl.textContent = 'Файл не обрано';
    nameEl.title = '';
    nameEl.style.color = 'var(--text-muted)';
    nameEl.style.borderStyle = 'dashed';
  }
};

window.applySystemUpdateFromZip = async function (btnEl = null) {
  if (!isSuperAdmin()) return;
  const input = document.getElementById('srvUpdateZipFile');
  const file = input?.files?.[0];
  if (!file) {
    showToast('Оберіть ZIP-архів оновлення (sd-gen016-v*-install.zip)', 'warning');
    return;
  }
  if (!confirm(`Встановити оновлення з файлу "${file.name}"?\nПапки data/, uploads/, backups/ та .env залишаться недоторканними.`)) return;

  const orig = btnEl?.textContent || '';
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = '⏳ Встановлення...';
  }
  try {
    const fd = new FormData();
    fd.append('file', file);
    const res = await api('/system/update/upload', { method: 'POST', body: fd });
    const msg = `Оновлено до v${res.new_version} (build ${res.new_build}), файлів: ${res.files_updated}. ${res.restart_triggered ? 'Перезапуск запущено автоматично.' : 'Перезапустіть процес сервера.'}`;
    showToast(msg, 'success');
    if (input) {
      input.value = '';
      window.handleSystemUpdateZipSelect(input);
    }
    loadSystemUpdateStatus(false);
  } catch (err) {
    showToast(`Помилка встановлення ZIP: ${err.message}`, 'error');
  } finally {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = orig;
    }
  }
};

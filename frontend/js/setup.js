(function () {
  'use strict';

  let currentStep = 1;
  let selectedDbType = 'sqlite';

  function showBanner(msg, type = 'info') {
    const el = document.getElementById('setupBanner');
    el.textContent = msg;
    el.className = `status-banner ${type}`;
  }

  function clearBanner() {
    const el = document.getElementById('setupBanner');
    el.className = 'status-banner';
    el.textContent = '';
  }

  function selectDbType(type) {
    selectedDbType = type;
    document.getElementById('optSqlite').classList.toggle('selected', type === 'sqlite');
    document.getElementById('optPg').classList.toggle('selected', type === 'postgresql');
    document.getElementById('sqliteFields').style.display = type === 'sqlite' ? 'block' : 'none';
    document.getElementById('pgFields').style.display = type === 'postgresql' ? 'block' : 'none';
  }

  function getSetupToken() {
    const el = document.getElementById('wizSetupToken');
    return el ? el.value.trim() : '';
  }

  function validateStep(step) {
    clearBanner();
    if (!getSetupToken()) {
      showBanner('Вкажіть одноразовий токен налаштування (X-Setup-Token з логів запуску сервера)', 'error');
      return false;
    }
    if (step === 1) {
      if (document.getElementById('wizOrgName').value.trim().length < 2) {
        showBanner('Вкажіть назву організації (мінімум 2 символи)', 'error');
        return false;
      }
    }
    if (step === 3) {
      const login = document.getElementById('wizAdminLogin').value.trim();
      const email = document.getElementById('wizAdminEmail').value.trim();
      const pass = document.getElementById('wizAdminPass').value;
      const pass2 = document.getElementById('wizAdminPassConfirm').value;
      if (login.length < 3 || !email.includes('@')) {
        showBanner('Вкажіть коректний логін та email адміністратора', 'error');
        return false;
      }
      if (pass.length < 8) {
        showBanner('Пароль повинен містити щонайменше 8 символів', 'error');
        return false;
      }
      if (pass !== pass2) {
        showBanner('Пароль та підтвердження не збігаються', 'error');
        return false;
      }
    }
    return true;
  }

  function moveStep(delta) {
    if (delta > 0 && !validateStep(currentStep)) return;
    currentStep = Math.max(1, Math.min(4, currentStep + delta));
    for (let i = 1; i <= 4; i++) {
      document.getElementById(`step-${i}`).classList.toggle('active', i === currentStep);
      const pill = document.getElementById(`pill-${i}`);
      pill.classList.toggle('active', i === currentStep);
      pill.classList.toggle('done', i < currentStep);
    }
    document.getElementById('btnPrev').style.visibility = currentStep === 1 ? 'hidden' : 'visible';
    document.getElementById('btnNext').style.display = currentStep < 4 ? 'inline-block' : 'none';
    document.getElementById('btnFinish').style.display = currentStep === 4 ? 'inline-block' : 'none';
  }

  function buildDbPayload() {
    return {
      db_type: selectedDbType,
      sqlite_filename: document.getElementById('wizSqliteFile').value.trim() || 'service_desk.db',
      pg_host: document.getElementById('wizPgHost').value.trim() || 'localhost',
      pg_port: parseInt(document.getElementById('wizPgPort').value || '5432', 10),
      pg_db: document.getElementById('wizPgDb').value.trim() || 'sd_gen016',
      pg_user: document.getElementById('wizPgUser').value.trim() || 'sd_user',
      pg_password: document.getElementById('wizPgPassword').value || '',
    };
  }

  async function testDbConnection(btn) {
    clearBanner();
    const setupToken = getSetupToken();
    if (!setupToken) {
      showBanner('Вкажіть одноразовий токен налаштування перед перевіркою БД', 'error');
      return;
    }
    const orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = '⏳ Перевірка...';
    try {
      const res = await fetch('/api/v1/setup/test-db', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Setup-Token': setupToken },
        body: JSON.stringify(buildDbPayload()),
      });
      const data = await res.json();
      showBanner(data.message || (data.ok ? 'Підключення успішне' : 'Помилка підключення'), data.ok ? 'success' : 'error');
    } catch (e) {
      showBanner('Помилка запиту перевірки БД', 'error');
    } finally {
      btn.disabled = false;
      btn.textContent = orig;
    }
  }

  async function submitSetup(btn) {
    if (!validateStep(3)) {
      moveStep(3 - currentStep);
      return;
    }
    const orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = '⏳ Ініціалізація...';
    const payload = {
      ...buildDbPayload(),
      organization_name: document.getElementById('wizOrgName').value.trim(),
      primary_domain: document.getElementById('wizPrimaryDomain').value.trim(),
      facility_timezone: document.getElementById('wizTimezone').value,
      facility_name: document.getElementById('wizFacilityName').value.trim(),
      facility_address: document.getElementById('wizFacilityAddress').value.trim(),
      admin_login: document.getElementById('wizAdminLogin').value.trim(),
      admin_email: document.getElementById('wizAdminEmail').value.trim(),
      admin_full_name: document.getElementById('wizAdminFullName').value.trim(),
      admin_password: document.getElementById('wizAdminPass').value,
      openweather_api_key: document.getElementById('wizOwmKey').value.trim(),
      alerts_in_ua_token: document.getElementById('wizAlertsToken').value.trim(),
      ukraine_alarm_api_key: document.getElementById('wizUaAlarmKey').value.trim(),
    };
    try {
      const res = await fetch('/api/v1/setup/complete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Setup-Token': getSetupToken() },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) {
        showBanner(data.detail || 'Помилка завершення налаштування', 'error');
        return;
      }
      showBanner(data.message || 'Готово! Перехід на екран входу...', 'success');
      setTimeout(() => window.location.replace(data.redirect || '/'), 900);
    } catch (e) {
      showBanner('Мережева помилка при ініціалізації', 'error');
    } finally {
      btn.disabled = false;
      btn.textContent = orig;
    }
  }

  function initWizard() {
    const domIn = document.getElementById('wizPrimaryDomain');
    if (domIn && !domIn.value && window.location.hostname) {
      domIn.value = window.location.hostname;
    }

    const logo = document.getElementById('setupLogo');
    if (logo) {
      logo.addEventListener('error', () => {
        logo.style.display = 'none';
      });
    }

    const optSqlite = document.getElementById('optSqlite');
    const optPg = document.getElementById('optPg');
    if (optSqlite) optSqlite.addEventListener('click', () => selectDbType('sqlite'));
    if (optPg) optPg.addEventListener('click', () => selectDbType('postgresql'));

    const btnTestDb = document.getElementById('btnTestDb');
    if (btnTestDb) btnTestDb.addEventListener('click', () => testDbConnection(btnTestDb));

    const btnPrev = document.getElementById('btnPrev');
    const btnNext = document.getElementById('btnNext');
    const btnFinish = document.getElementById('btnFinish');
    if (btnPrev) btnPrev.addEventListener('click', () => moveStep(-1));
    if (btnNext) btnNext.addEventListener('click', () => moveStep(1));
    if (btnFinish) btnFinish.addEventListener('click', () => submitSetup(btnFinish));

    fetch('/api/v1/setup/status')
      .then((r) => r.json())
      .then((d) => {
        if (!d.setup_required) window.location.replace('/');
      })
      .catch(() => {});
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initWizard);
  } else {
    initWizard();
  }
})();

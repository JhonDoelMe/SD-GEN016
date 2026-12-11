// Admin: System Settings, Fuel Price Hints, DB Reset, SMTP Test & Weekly Report Dispatch
// Admin System Settings, WOG & OKKO Fuel Prices & DB Reset
let activeSettingsFuelProvider = 'wog';

window.switchSettingsFuelProvider = function(prov) {
  try {
    activeSettingsFuelProvider = (prov || 'wog').toLowerCase();
    const isOkko = activeSettingsFuelProvider === 'okko';

    const tabWog = document.getElementById('tabFuelProviderWog');
    const tabOkko = document.getElementById('tabFuelProviderOkko');
    const boardWog = document.getElementById('wogPriceBoard');
    const boardOkko = document.getElementById('okkoPriceBoard');
    const metaEl = document.getElementById('sysInternetPricesMeta');
    const urlEl = document.getElementById('sysFuelProviderUrl');
    const btnRefresh = document.getElementById('btnRefreshFuelPrices');
    const fp = cachedFuelPrices;

    if (tabWog) {
      if (isOkko) {
        tabWog.classList.remove('active-wog');
        tabWog.style.borderColor = 'transparent';
        tabWog.style.color = 'var(--text-muted)';
        tabWog.style.background = 'transparent';
        tabWog.style.boxShadow = 'none';
      } else {
        tabWog.classList.add('active-wog');
        tabWog.style.borderColor = '#22c55e';
        tabWog.style.color = '#4ade80';
        tabWog.style.background = 'rgba(34, 197, 94, 0.22)';
        tabWog.style.boxShadow = '0 0 10px rgba(34, 197, 94, 0.25)';
      }
    }

    if (tabOkko) {
      if (isOkko) {
        tabOkko.classList.add('active-okko');
        tabOkko.style.borderColor = '#eab308';
        tabOkko.style.color = '#facc15';
        tabOkko.style.background = 'rgba(234, 179, 8, 0.22)';
        tabOkko.style.boxShadow = '0 0 10px rgba(234, 179, 8, 0.25)';
      } else {
        tabOkko.classList.remove('active-okko');
        tabOkko.style.borderColor = 'transparent';
        tabOkko.style.color = 'var(--text-muted)';
        tabOkko.style.background = 'transparent';
        tabOkko.style.boxShadow = 'none';
      }
    }

    if (boardWog) boardWog.style.display = isOkko ? 'none' : 'grid';
    if (boardOkko) {
      boardOkko.style.display = isOkko ? 'grid' : 'none';
      if (isOkko && (!boardOkko.innerHTML || boardOkko.innerHTML.trim() === '')) {
        renderAdminFuelPricesHints(cachedFuelPrices || {});
      }
    }

    if (urlEl) {
      if (isOkko) {
        urlEl.href = 'https://www.okko.ua/fuels';
        urlEl.textContent = 'okko.ua/fuels';
      } else {
        urlEl.href = 'https://wog.ua/ua/fuels/';
        urlEl.textContent = 'wog.ua/ua/fuels';
      }
    }

    if (metaEl) {
      if (isOkko) {
        const upd = fp?.okko_prices_updated_at ? ` (оновлено: ${fp.okko_prices_updated_at})` : '';
        metaEl.textContent = `Джерело: ${fp?.okko_prices_source || 'АЗК OKKO (okko.ua/fuels)'}${upd}`;
      } else {
        const upd = fp?.internet_prices_updated_at ? ` (оновлено: ${fp.internet_prices_updated_at})` : '';
        metaEl.textContent = `Джерело: ${fp?.internet_prices_source || 'АЗК WOG (wog.ua/ua/fuels/)'}${upd}`;
      }
    }

    if (btnRefresh) {
      if (isOkko) {
        btnRefresh.style.borderColor = '#eab308';
        btnRefresh.style.color = '#facc15';
        btnRefresh.textContent = '🟡 Оновити ціни OKKO';
      } else {
        btnRefresh.style.borderColor = '#22c55e';
        btnRefresh.style.color = '#4ade80';
        btnRefresh.textContent = '🟢 Оновити ціни WOG';
      }
    }

    // Update hints under price inputs
    updateAdminPriceHintsForActiveProvider(activeSettingsFuelProvider);
  } catch (err) {
    console.error('Error switching fuel provider:', err);
  }
};

function updateAdminPriceHintsForActiveProvider(prov) {
  const fp = cachedFuelPrices;
  if (!fp) return;
  const isOkko = prov === 'okko';
  const hintMap = [
    { key: 'А-95', elId: 'sysNetHintA95', defWog: '92.90', defOkko: '92.90' },
    { key: 'ДП', elId: 'sysNetHintDP', defWog: '103.50', defOkko: '106.90' },
    { key: 'А-92', elId: 'sysNetHintA92', defWog: '92.90', defOkko: '92.90' }
  ];
  for (const { key, elId, defWog, defOkko } of hintMap) {
    const el = document.getElementById(elId);
    if (!el) continue;
    const wogInfo = fp.fuels?.[key];
    const okkoInfo = fp.okko_fuels?.[key];
    const activeInfo = isOkko ? (okkoInfo || wogInfo) : wogInfo;
    const wogP = wogInfo ? Number(wogInfo.internet_price).toFixed(2) : defWog;
    const okkoP = okkoInfo ? Number(okkoInfo.internet_price).toFixed(2) : defOkko;
    const activeLabel = isOkko ? 'OKKO' : 'WOG';
    const activeColor = isOkko ? '#facc15' : '#4ade80';
    const effP = activeInfo ? Number(activeInfo.effective_price).toFixed(2) : (isOkko ? okkoP : wogP);
    el.innerHTML = `WOG: ${wogP} грн/л | OKKO: ${okkoP} грн/л | Діюча (${activeLabel}): <b style="color: ${activeColor};">${effP} грн/л</b>`;
  }
}

function renderAdminFuelPricesHints(fp) {
  if (!fp || (!fp.fuels && !fp.okko_fuels && !fp.wog_lineup && !fp.okko_lineup)) return;
  cachedFuelPrices = fp;

  // Render WOG Price Board
  const boardWog = document.getElementById('wogPriceBoard');
  if (boardWog) {
    const lineup = Array.isArray(fp.wog_lineup) && fp.wog_lineup.length > 0 ? fp.wog_lineup : [
      { type: 'ДП', brand: 'Євро5', price: fp.fuels?.['ДП']?.internet_price ?? 103.50 },
      { type: 'ДП', brand: 'Mustang+', price: fp.fuels?.['ДП Mustang+']?.internet_price ?? 106.50 },
      { type: '95', brand: 'Євро5-Е10', price: fp.fuels?.['А-95']?.internet_price ?? 92.90 },
      { type: '95', brand: 'Mustang Євро5-Е10', price: fp.fuels?.['А-95 Mustang']?.internet_price ?? 95.90 },
      { type: '100', brand: 'Mustang Євро5-Е0', price: 102.90 },
      { type: 'ГАЗ', brand: '', price: fp.fuels?.['ГАЗ']?.internet_price ?? 52.50 },
      { type: 'AdBlue', brand: '', price: 61.90 }
    ];
    boardWog.innerHTML = lineup.map((item) => {
      const isMustang = String(item.brand || '').toLowerCase().includes('mustang');
      const badgeColor = isMustang ? '#ef4444' : '#22c55e';
      return `<div style="background: var(--bg-subtle); border: 1px solid var(--border-color); border-left: 3px solid ${badgeColor}; border-radius: 0.5rem; padding: 0.55rem 0.7rem; display: flex; justify-content: space-between; align-items: center; gap: 0.4rem;">
        <div>
          <div style="font-weight: 800; font-size: 0.95rem; color: var(--text-primary); line-height: 1.1;">${escapeHtml(item.type)}</div>
          <div style="font-size: 0.72rem; color: ${isMustang ? 'var(--accent-red)' : 'var(--text-muted)'};">${escapeHtml(item.brand || 'Стандарт')}</div>
        </div>
        <div style="font-weight: 800; font-size: 1.05rem; color: var(--accent-green); white-space: nowrap;">${Number(item.price).toFixed(2)} <span style="font-size: 0.7rem; font-weight: 500; color: var(--text-muted);">₴</span></div>
      </div>`;
    }).join('');
  }

  // Render OKKO Price Board
  const boardOkko = document.getElementById('okkoPriceBoard');
  if (boardOkko) {
    const okkoLineup = Array.isArray(fp.okko_lineup) && fp.okko_lineup.length > 0 ? fp.okko_lineup : [
      { type: 'ДП', brand: 'Євро', price: fp.okko_fuels?.['ДП']?.internet_price ?? 106.90 },
      { type: 'ДП', brand: 'Pulls', price: fp.okko_fuels?.['ДП Pulls']?.internet_price ?? 109.90 },
      { type: '95', brand: 'Євро', price: fp.okko_fuels?.['А-95']?.internet_price ?? 92.90 },
      { type: '95', brand: 'Pulls', price: fp.okko_fuels?.['А-95 Pulls']?.internet_price ?? 95.90 },
      { type: '100', brand: 'Pulls', price: 102.90 },
      { type: 'ГАЗ', brand: 'СПБТ', price: fp.okko_fuels?.['ГАЗ']?.internet_price ?? 59.90 },
      { type: 'AdBlue', brand: '', price: 61.90 }
    ];
    boardOkko.innerHTML = okkoLineup.map((item) => {
      const isPulls = String(item.brand || '').toLowerCase().includes('pulls');
      const badgeColor = isPulls ? '#ef4444' : '#eab308';
      return `<div style="background: var(--bg-subtle); border: 1px solid var(--border-color); border-left: 3px solid ${badgeColor}; border-radius: 0.5rem; padding: 0.55rem 0.7rem; display: flex; justify-content: space-between; align-items: center; gap: 0.4rem;">
        <div>
          <div style="font-weight: 800; font-size: 0.95rem; color: var(--text-primary); line-height: 1.1;">${escapeHtml(item.type)}</div>
          <div style="font-size: 0.72rem; color: ${isPulls ? 'var(--accent-red)' : 'var(--text-muted)'};">${escapeHtml(item.brand || 'Стандарт')}</div>
        </div>
        <div style="font-weight: 800; font-size: 1.05rem; color: #facc15; white-space: nowrap;">${Number(item.price).toFixed(2)} <span style="font-size: 0.7rem; font-weight: 500; color: var(--text-muted);">₴</span></div>
      </div>`;
    }).join('');
  }

  // Sync active view
  switchSettingsFuelProvider(activeSettingsFuelProvider);
}

async function loadAdminSystemSettings() {
  try {
    const res = await api('/system/settings');
    const s = res.settings || {};
    const fp = res.fuel_prices || null;
    window.systemSettingsCache = s;

    if (document.getElementById('sysOrgName')) document.getElementById('sysOrgName').value = s.organization_name || 'MAXI-UA LLC';
    if (document.getElementById('sysTimezone')) document.getElementById('sysTimezone').value = s.facility_timezone || 'Europe/Kyiv';
    if (document.getElementById('sysWorkStart')) document.getElementById('sysWorkStart').value = s.work_schedule_start || '08:00';
    if (document.getElementById('sysWorkEnd')) document.getElementById('sysWorkEnd').value = s.work_schedule_end || '20:00';
    if (document.getElementById('sysMaintInterval')) document.getElementById('sysMaintInterval').value = s.default_maintenance_interval_hours ?? 300;
    if (document.getElementById('sysPriceA95')) document.getElementById('sysPriceA95').value = s.fuel_price_a95 ?? 0;
    if (document.getElementById('sysPriceA92')) document.getElementById('sysPriceA92').value = s.fuel_price_a92 ?? 0;
    if (document.getElementById('sysPriceDP')) document.getElementById('sysPriceDP').value = s.fuel_price_dp ?? 0;
    if (document.getElementById('sysEnforceSchedule')) document.getElementById('sysEnforceSchedule').checked = s.enforce_work_schedule !== false;
    if (document.getElementById('sysAutoFetchPrices')) document.getElementById('sysAutoFetchPrices').checked = s.auto_fetch_fuel_prices !== false;
    if (document.getElementById('sysApplyAllGens')) document.getElementById('sysApplyAllGens').checked = s.apply_to_all_generators !== false;
    if (document.getElementById('sysWarmupReminderEnabled')) document.getElementById('sysWarmupReminderEnabled').checked = s.warmup_reminder_enabled !== false;
    if (document.getElementById('sysWarmupIdleDays')) document.getElementById('sysWarmupIdleDays').value = s.warmup_idle_days ?? 14;
    if (document.getElementById('sysTestRunThresholdSec')) document.getElementById('sysTestRunThresholdSec').value = s.test_run_threshold_seconds ?? 120;
    if (document.getElementById('sysWarmupDurationMinutes')) document.getElementById('sysWarmupDurationMinutes').value = s.warmup_duration_minutes ?? 15;
    if (document.getElementById('sysWarmupColdTempC')) document.getElementById('sysWarmupColdTempC').value = s.warmup_cold_temp_c ?? -10;
    if (document.getElementById('sysWarmupTriggerMode')) document.getElementById('sysWarmupTriggerMode').value = s.warmup_trigger_mode || 'any';

    // Default Chain & Weekly Options (parallelized & deduplicated facilities request)
    const sharedFacilities = await api('/facilities').catch(() => []);
    await Promise.all([
      populateAdminDefaultChain(s.default_facility_id, s.default_generator_id, s.default_fuel_stock_id, sharedFacilities),
      populateAdminEmailWeeklyOptions(s.email_weekly_facility_id, s.email_weekly_generator_id, sharedFacilities)
    ]);

    // SMTP & Failover Settings
    if (document.getElementById('sysSmtpEnabled')) document.getElementById('sysSmtpEnabled').checked = s.smtp_enabled === true;
    if (document.getElementById('sysEmailNotifyPwdChange')) document.getElementById('sysEmailNotifyPwdChange').checked = s.email_notify_password_change !== false;
    if (document.getElementById('sysEmailNotifySafetyStop')) document.getElementById('sysEmailNotifySafetyStop').checked = s.email_notify_safety_stop !== false;
    if (document.getElementById('sysEmailNotifyEmptyTank')) document.getElementById('sysEmailNotifyEmptyTank').checked = s.email_notify_empty_tank !== false;
    if (document.getElementById('sysEmailNotifyLowFuel')) document.getElementById('sysEmailNotifyLowFuel').checked = s.email_notify_low_fuel !== false;
    if (document.getElementById('sysEmailNotifyOutsideSchedule')) document.getElementById('sysEmailNotifyOutsideSchedule').checked = s.email_notify_outside_schedule !== false;
    if (document.getElementById('sysEmailNotifyCriticalFault')) document.getElementById('sysEmailNotifyCriticalFault').checked = s.email_notify_critical_fault !== false;
    if (document.getElementById('sysEmailNotifyMaintenance')) document.getElementById('sysEmailNotifyMaintenance').checked = s.email_notify_maintenance_due !== false;
    if (document.getElementById('sysEmailWeeklyEnabled')) document.getElementById('sysEmailWeeklyEnabled').checked = s.email_weekly_report_enabled === true;
    if (document.getElementById('sysEmailWeeklyFormat')) document.getElementById('sysEmailWeeklyFormat').value = s.email_weekly_report_format || 'pdf';
    if (document.getElementById('sysSmtpPrimaryHost')) document.getElementById('sysSmtpPrimaryHost').value = s.smtp_primary_host || 'smtp.gmail.com';
    if (document.getElementById('sysSmtpPrimaryPort')) document.getElementById('sysSmtpPrimaryPort').value = s.smtp_primary_port || 587;
    if (document.getElementById('sysSmtpPrimaryUser')) document.getElementById('sysSmtpPrimaryUser').value = s.smtp_primary_user || '';
    if (document.getElementById('sysSmtpPrimaryPassword')) {
      const pIn = document.getElementById('sysSmtpPrimaryPassword');
      if (s.smtp_primary_password === '********') {
        pIn.value = '';
        pIn.placeholder = '•••••••• (Пароль збережено, залиште порожнім щоб не змінювати)';
      } else {
        pIn.value = s.smtp_primary_password || '';
        pIn.placeholder = '16-значний пароль додатку Google';
      }
    }
    if (document.getElementById('sysSmtpPrimarySsl')) document.getElementById('sysSmtpPrimarySsl').checked = s.smtp_primary_ssl === true;
    if (document.getElementById('sysSmtpPrimaryFrom')) document.getElementById('sysSmtpPrimaryFrom').value = s.smtp_primary_from || '';

    if (document.getElementById('sysSmtpFallbackEnabled')) document.getElementById('sysSmtpFallbackEnabled').checked = s.smtp_fallback_enabled === true;
    if (document.getElementById('sysSmtpFallbackHost')) document.getElementById('sysSmtpFallbackHost').value = s.smtp_fallback_host || 'smtp.ukr.net';
    if (document.getElementById('sysSmtpFallbackPort')) document.getElementById('sysSmtpFallbackPort').value = s.smtp_fallback_port || 465;
    if (document.getElementById('sysSmtpFallbackUser')) document.getElementById('sysSmtpFallbackUser').value = s.smtp_fallback_user || '';
    if (document.getElementById('sysSmtpFallbackPassword')) {
      const fbIn = document.getElementById('sysSmtpFallbackPassword');
      if (s.smtp_fallback_password === '********') {
        fbIn.value = '';
        fbIn.placeholder = '•••••••• (Пароль збережено, залиште порожнім щоб не змінювати)';
      } else {
        fbIn.value = s.smtp_fallback_password || '';
        fbIn.placeholder = 'Пароль для зовнішніх програм Ukr.net';
      }
    }
    if (document.getElementById('sysSmtpFallbackSsl')) document.getElementById('sysSmtpFallbackSsl').checked = s.smtp_fallback_ssl !== false;
    if (document.getElementById('sysSmtpFallbackFrom')) document.getElementById('sysSmtpFallbackFrom').value = s.smtp_fallback_from || '';

    if (document.getElementById('sysEmailWeeklyRecipients')) document.getElementById('sysEmailWeeklyRecipients').value = s.email_weekly_recipients || '';
    if (document.getElementById('sysEmailWeeklyDay')) document.getElementById('sysEmailWeeklyDay').value = String(s.email_weekly_send_day ?? 0);
    if (document.getElementById('sysEmailWeeklyTime')) document.getElementById('sysEmailWeeklyTime').value = s.email_weekly_send_time || '08:00';

    renderAdminFuelPricesHints(fp);
    updateAdminSpoilerBadges(s);
  } catch (_) {}
}

async function populateAdminDefaultChain(defaultFacId, defaultGenId, defaultStockId, preloadedFacilities = null) {
  try {
    const facSel = document.getElementById('sysDefaultFacilityId');
    if (!facSel) return;

    const facilities = Array.isArray(preloadedFacilities) ? preloadedFacilities : await api('/facilities');
    facSel.innerHTML = '<option value="">(Авто / Перший об\'єкт)</option>' +
      (facilities || []).map(f => `<option value="${Number(f.id)}">${escapeHtml(f.name)}</option>`).join('');

    if (defaultFacId && (facilities || []).some(f => Number(f.id) === Number(defaultFacId))) {
      facSel.value = String(defaultFacId);
    } else if ((facilities || []).length === 1) {
      facSel.value = String(facilities[0].id);
    } else {
      facSel.value = '';
    }

    await onAdminDefaultFacilityChange(defaultGenId, defaultStockId);
  } catch (e) {
    console.warn('populateAdminDefaultChain error:', e);
  }
}

window.onAdminDefaultFacilityChange = async function(preselectGenId = null, preselectStockId = null) {
  const facSel = document.getElementById('sysDefaultFacilityId');
  const genSel = document.getElementById('sysDefaultGeneratorId');
  const stockSel = document.getElementById('sysDefaultFuelStockId');
  if (!facSel || !genSel || !stockSel) return;

  const facId = parseInt(facSel.value || '0', 10);
  if (!facId) {
    genSel.innerHTML = '<option value="">(Авто / Перший генератор)</option>';
    stockSel.innerHTML = '<option value="">(Авто / Перший склад)</option>';
    updateAdminSpoilerBadges();
    return;
  }

  try {
    const [generators, stocks] = await Promise.all([
      api(`/generator/list?facility_id=${facId}`),
      api(`/fuel/stocks?facility_id=${facId}`)
    ]);

    const genList = Array.isArray(generators) ? generators : (generators && generators.id ? [generators] : []);
    genSel.innerHTML = '<option value="">(Авто / Перший генератор)</option>' +
      genList.map(g => `<option value="${Number(g.id)}">${escapeHtml(g.name)} (${escapeHtml(g.model || '')})</option>`).join('');
    if (preselectGenId && genList.some(g => Number(g.id) === Number(preselectGenId))) {
      genSel.value = String(preselectGenId);
    } else if (genList.length === 1) {
      genSel.value = String(genList[0].id);
    } else {
      genSel.value = '';
    }

    const stockList = Array.isArray(stocks) ? stocks : (stocks && stocks.id ? [stocks] : []);
    stockSel.innerHTML = '<option value="">(Авто / Перший склад)</option>' +
      stockList.map(s => {
        const bal = typeof s.current_balance_l === 'number' ? s.current_balance_l.toFixed(2).replace('.', ',') : (s.current_balance_l || '0,00');
        return `<option value="${Number(s.id)}">${escapeHtml(s.name)} (${escapeHtml(s.fuel_type || 'А-95')}: ${bal} л)</option>`;
      }).join('');
    if (preselectStockId && stockList.some(s => Number(s.id) === Number(preselectStockId))) {
      stockSel.value = String(preselectStockId);
    } else if (stockList.length === 1) {
      stockSel.value = String(stockList[0].id);
    } else {
      stockSel.value = '';
    }
    updateAdminSpoilerBadges();
  } catch (err) {
    console.warn('onAdminDefaultFacilityChange error:', err);
  }
};

window.saveDefaultChainSettings = async function() {
  const btn = document.getElementById('btnSaveDefaultChain');
  const facSel = document.getElementById('sysDefaultFacilityId');
  const genSel = document.getElementById('sysDefaultGeneratorId');
  const stockSel = document.getElementById('sysDefaultFuelStockId');

  const facId = parseInt(facSel?.value || '0', 10) || null;
  const genId = parseInt(genSel?.value || '0', 10) || null;
  const stockId = parseInt(stockSel?.value || '0', 10) || null;

  if (btn) {
    btn.disabled = true;
    btn.innerText = 'Збереження...';
  }

  try {
    const res = await api('/system/settings', {
      method: 'PUT',
      body: JSON.stringify({
        default_facility_id: facId,
        default_generator_id: genId,
        default_fuel_stock_id: stockId
      })
    });
    showToast('Стартовий ланцюжок за замовчуванням успішно збережено!', 'success');
    await loadAdminSystemSettings();
  } catch (err) {
    showToast('Помилка збереження ланцюжка: ' + (err.message || 'Невідома помилка'), 'error');
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.innerText = '💾 Зберегти ланцюжок за замовчуванням';
    }
  }
};

async function populateAdminEmailWeeklyOptions(weeklyFacId, weeklyGenId, preloadedFacilities = null) {
  try {
    const facSel = document.getElementById('sysEmailWeeklyFacilityId');
    if (!facSel) return;

    const facilities = Array.isArray(preloadedFacilities) ? preloadedFacilities : await api('/facilities');
    facSel.innerHTML = '<option value="">(За замовчуванням)</option>' +
      (facilities || []).map(f => `<option value="${Number(f.id)}">${escapeHtml(f.name)}</option>`).join('');

    if (weeklyFacId && (facilities || []).some(f => Number(f.id) === Number(weeklyFacId))) {
      facSel.value = String(weeklyFacId);
    } else {
      facSel.value = '';
    }

    await onAdminEmailWeeklyFacilityChange(weeklyGenId);
  } catch (e) {
    console.warn('populateAdminEmailWeeklyOptions error:', e);
  }
}

window.onAdminEmailWeeklyFacilityChange = async function(preselectGenId = null) {
  const facSel = document.getElementById('sysEmailWeeklyFacilityId');
  const genSel = document.getElementById('sysEmailWeeklyGeneratorId');
  if (!facSel || !genSel) return;

  const facId = parseInt(facSel.value || '0', 10);
  if (!facId) {
    genSel.innerHTML = '<option value="">(Усі генератори за замовчуванням)</option>';
    return;
  }

  try {
    const generators = await api(`/generator/list?facility_id=${facId}`);
    genSel.innerHTML = '<option value="">(Усі генератори об\'єкта)</option>' +
      (generators || []).map(g => `<option value="${Number(g.id)}">${escapeHtml(g.name)} (${escapeHtml(g.model)})</option>`).join('');
    if (preselectGenId && (generators || []).some(g => Number(g.id) === Number(preselectGenId))) {
      genSel.value = String(preselectGenId);
    } else {
      genSel.value = '';
    }
  } catch (err) {
    console.warn('onAdminEmailWeeklyFacilityChange error:', err);
  }
};

window.refreshFuelPricesFromInternet = async function () {
  try {
    const prov = (activeSettingsFuelProvider || 'wog').toLowerCase();
    const provLabel = prov === 'okko' ? 'АЗК OKKO (okko.ua)' : 'АЗК WOG (wog.ua)';
    showToast(`Запит актуальних цін з офіційного сайту ${provLabel}...`, 'info');
    const fp = await api(`/system/fuel-prices/refresh?provider=${encodeURIComponent(prov)}`, { method: 'POST' });
    renderAdminFuelPricesHints(fp);
    const fuelsDict = prov === 'okko' ? (fp?.okko_fuels || fp?.fuels) : fp?.fuels;
    const dp = Number(fuelsDict?.['ДП']?.internet_price ?? 103.50).toFixed(2);
    const a95 = Number(fuelsDict?.['А-95']?.internet_price ?? 92.90).toFixed(2);
    const gas = Number(fuelsDict?.['ГАЗ']?.internet_price ?? 52.50).toFixed(2);
    showToast(`Ціни ${prov === 'okko' ? 'АЗК OKKO' : 'АЗК WOG'} оновлено! ДП: ${dp} грн | А-95: ${a95} грн | ГАЗ: ${gas} грн`, 'success');
  } catch (_) {}
};

function updateAdminSpoilerBadges(settings = null) {
  const s = settings || window.systemSettingsCache || {};

  // 1. Default Chain spoiler badge
  const badgeChain = document.getElementById('badgeDefaultChain');
  if (badgeChain) {
    const facSel = document.getElementById('sysDefaultFacilityId');
    const genSel = document.getElementById('sysDefaultGeneratorId');
    const facVal = facSel?.value || '';
    const genVal = genSel?.value || '';
    const facText = facVal && facSel.selectedOptions?.[0] ? facSel.selectedOptions[0].textContent.trim() : '';
    const genText = genVal && genSel.selectedOptions?.[0] ? genSel.selectedOptions[0].textContent.split('(')[0].trim() : '';

    badgeChain.classList.remove('badge-ok', 'badge-warn', 'badge-muted');
    if (facText && genText) {
      badgeChain.textContent = `${facText} ➔ ${genText}`;
      badgeChain.classList.add('badge-ok');
    } else if (facText) {
      badgeChain.textContent = `${facText} (Авто ген.)`;
      badgeChain.classList.add('badge-ok');
    } else {
      badgeChain.textContent = 'Автовибір';
      badgeChain.classList.add('badge-muted');
    }
  }

  // 2. SMTP Gateways spoiler badge
  const badgeSmtp = document.getElementById('badgeSmtpStatus');
  if (badgeSmtp) {
    const smtpOn = document.getElementById('sysSmtpEnabled')?.checked ?? (s.smtp_enabled === true);
    const primUser = (document.getElementById('sysSmtpPrimaryUser')?.value ?? s.smtp_primary_user ?? '').trim();
    const fbEnabled = document.getElementById('sysSmtpFallbackEnabled')?.checked ?? (s.smtp_fallback_enabled === true);

    badgeSmtp.classList.remove('badge-ok', 'badge-warn', 'badge-muted');
    if (!primUser) {
      badgeSmtp.textContent = 'Не налаштовано';
      badgeSmtp.classList.add('badge-muted');
    } else if (smtpOn) {
      badgeSmtp.textContent = fbEnabled ? `${primUser} + Failover` : `Primary: ${primUser}`;
      badgeSmtp.classList.add('badge-ok');
    } else {
      badgeSmtp.textContent = `${primUser} (Вимкнено)`;
      badgeSmtp.classList.add('badge-warn');
    }
  }

  // 3. Enterprise Passport spoiler badge
  const badgeOrg = document.getElementById('badgeOrgPassport');
  if (badgeOrg) {
    const orgName = (document.getElementById('sysOrgName')?.value ?? s.organization_name ?? 'MAXI-UA LLC').trim() || 'MAXI-UA LLC';
    const tz = document.getElementById('sysTimezone')?.value ?? s.facility_timezone ?? 'Europe/Kyiv';
    badgeOrg.textContent = `${orgName} • ${tz}`;
  }
}

window.saveSystemSection = async function (sectionKey, btnEl = null) {
  let body = {};
  let successMsg = 'Налаштування успішно збережено!';

  if (sectionKey === 'fuel_tariffs') {
    body = {
      fuel_price_a95: parseFloat(document.getElementById('sysPriceA95')?.value) || 0.0,
      fuel_price_a92: parseFloat(document.getElementById('sysPriceA92')?.value) || 0.0,
      fuel_price_dp: parseFloat(document.getElementById('sysPriceDP')?.value) || 0.0,
      auto_fetch_fuel_prices: document.getElementById('sysAutoFetchPrices')?.checked ?? true
    };
    successMsg = 'Тарифи пального збережено!';
  } else if (sectionKey === 'email_reports') {
    body = {
      smtp_enabled: document.getElementById('sysSmtpEnabled')?.checked ?? false,
      email_notify_password_change: document.getElementById('sysEmailNotifyPwdChange')?.checked ?? true,
      email_notify_safety_stop: document.getElementById('sysEmailNotifySafetyStop')?.checked ?? true,
      email_notify_empty_tank: document.getElementById('sysEmailNotifyEmptyTank')?.checked ?? true,
      email_notify_low_fuel: document.getElementById('sysEmailNotifyLowFuel')?.checked ?? true,
      email_notify_outside_schedule: document.getElementById('sysEmailNotifyOutsideSchedule')?.checked ?? true,
      email_notify_critical_fault: document.getElementById('sysEmailNotifyCriticalFault')?.checked ?? true,
      email_notify_maintenance_due: document.getElementById('sysEmailNotifyMaintenance')?.checked ?? true,
      email_weekly_report_enabled: document.getElementById('sysEmailWeeklyEnabled')?.checked ?? false,
      email_weekly_report_format: document.getElementById('sysEmailWeeklyFormat')?.value || 'pdf',
      email_weekly_recipients: document.getElementById('sysEmailWeeklyRecipients')?.value.trim() || '',
      email_weekly_send_day: parseInt(document.getElementById('sysEmailWeeklyDay')?.value || '0', 10),
      email_weekly_send_time: document.getElementById('sysEmailWeeklyTime')?.value || '08:00',
      email_weekly_facility_id: parseInt(document.getElementById('sysEmailWeeklyFacilityId')?.value || '0', 10) || null,
      email_weekly_generator_id: parseInt(document.getElementById('sysEmailWeeklyGeneratorId')?.value || '0', 10) || null
    };
    successMsg = 'Параметри Email та звітів збережено!';
  } else if (sectionKey === 'smtp') {
    body = {
      smtp_primary_host: document.getElementById('sysSmtpPrimaryHost')?.value.trim() || 'smtp.gmail.com',
      smtp_primary_port: parseInt(document.getElementById('sysSmtpPrimaryPort')?.value || '587', 10) || 587,
      smtp_primary_user: document.getElementById('sysSmtpPrimaryUser')?.value.trim() || '',
      smtp_primary_ssl: document.getElementById('sysSmtpPrimarySsl')?.checked ?? false,
      smtp_primary_from: document.getElementById('sysSmtpPrimaryFrom')?.value.trim() || '',
      smtp_fallback_enabled: document.getElementById('sysSmtpFallbackEnabled')?.checked ?? false,
      smtp_fallback_host: document.getElementById('sysSmtpFallbackHost')?.value.trim() || 'smtp.ukr.net',
      smtp_fallback_port: parseInt(document.getElementById('sysSmtpFallbackPort')?.value || '465', 10) || 465,
      smtp_fallback_user: document.getElementById('sysSmtpFallbackUser')?.value.trim() || '',
      smtp_fallback_ssl: document.getElementById('sysSmtpFallbackSsl')?.checked ?? true,
      smtp_fallback_from: document.getElementById('sysSmtpFallbackFrom')?.value.trim() || ''
    };
    const pPass = document.getElementById('sysSmtpPrimaryPassword')?.value;
    const fbPass = document.getElementById('sysSmtpFallbackPassword')?.value;
    if (pPass && pPass.trim() !== '') body.smtp_primary_password = pPass;
    if (fbPass && fbPass.trim() !== '') body.smtp_fallback_password = fbPass;
    successMsg = 'Налаштування SMTP-шлюзів збережено!';
  } else if (sectionKey === 'regulation') {
    const startEl = document.getElementById('sysWorkStart');
    const endEl = document.getElementById('sysWorkEnd');
    const maintEl = document.getElementById('sysMaintInterval');
    const workStart = startEl?.value || '';
    const workEnd = endEl?.value || '';
    const maintVal = parseFloat(maintEl?.value);
    if (!workStart) {
      showToast('Вкажіть час початку робочої зміни', 'error');
      startEl?.focus();
      return;
    }
    if (!workEnd) {
      showToast('Вкажіть час завершення робочої зміни', 'error');
      endEl?.focus();
      return;
    }
    if (!Number.isFinite(maintVal) || maintVal < 10) {
      showToast('Інтервал ТО має бути не менше 10 мотогодин', 'error');
      maintEl?.focus();
      return;
    }
    const coldRaw = parseFloat(document.getElementById('sysWarmupColdTempC')?.value);
    let applyAll = document.getElementById('sysApplyAllGens')?.checked ?? false;
    const prevCache = window.systemSettingsCache || {};
    const scheduleOrMaintChanged = (
      Number(prevCache.default_maintenance_interval_hours) !== maintVal ||
      String(prevCache.work_schedule_start || '08:00') !== workStart ||
      String(prevCache.work_schedule_end || '20:00') !== workEnd
    );
    if (!applyAll && scheduleOrMaintChanged) {
      if (confirm('Ви змінили регламентний інтервал ТО або робочі години, але синхронізація для існуючих генераторів вимкнена.\n\nЗастосувати нові параметри до всіх існуючих генераторів зараз?')) {
        applyAll = true;
        const cb = document.getElementById('sysApplyAllGens');
        if (cb) cb.checked = true;
      }
    }
    body = {
      work_schedule_start: workStart,
      work_schedule_end: workEnd,
      default_maintenance_interval_hours: maintVal,
      enforce_work_schedule: document.getElementById('sysEnforceSchedule')?.checked ?? true,
      apply_to_all_generators: applyAll,
      warmup_reminder_enabled: document.getElementById('sysWarmupReminderEnabled')?.checked ?? true,
      warmup_idle_days: Math.max(1, Math.min(90, parseInt(document.getElementById('sysWarmupIdleDays')?.value || '14', 10) || 14)),
      test_run_threshold_seconds: Math.max(0, Math.min(3600, parseInt(document.getElementById('sysTestRunThresholdSec')?.value ?? '120', 10) || 0)),
      warmup_duration_minutes: Math.max(5, Math.min(60, parseInt(document.getElementById('sysWarmupDurationMinutes')?.value || '15', 10) || 15)),
      warmup_cold_temp_c: Number.isFinite(coldRaw) ? Math.max(-40, Math.min(10, coldRaw)) : -10,
      warmup_trigger_mode: document.getElementById('sysWarmupTriggerMode')?.value || 'any'
    };
    successMsg = 'Робочий регламент та параметри прогріву збережено!';
  } else if (sectionKey === 'org_passport') {
    const orgEl = document.getElementById('sysOrgName');
    const orgName = orgEl?.value.trim() || '';
    if (!orgName) {
      showToast('Вкажіть назву організації', 'error');
      orgEl?.focus();
      return;
    }
    body = {
      organization_name: orgName,
      facility_timezone: document.getElementById('sysTimezone')?.value || 'Europe/Kyiv',
      apply_to_all_generators: document.getElementById('sysApplyAllGens')?.checked ?? false
    };
    successMsg = 'Паспорт підприємства збережено!';
  } else {
    return;
  }

  const origText = btnEl ? btnEl.innerText : '';
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.innerText = '💾 Збереження...';
  }

  try {
    const res = await api('/system/settings', { method: 'PUT', body: JSON.stringify(body) });
    if (res.fuel_prices) renderAdminFuelPricesHints(res.fuel_prices);
    if (document.getElementById('sysApplyAllGens') && res.settings) {
      document.getElementById('sysApplyAllGens').checked = res.settings.apply_to_all_generators !== false;
    }
    let finalToastMsg = successMsg;
    if (sectionKey === 'regulation') {
      const updatedCount = Number(res.settings?.updated_generators_count ?? 0);
      if (body.apply_to_all_generators && updatedCount > 0) {
        finalToastMsg += ` (Оновлено генераторів: ${updatedCount})`;
      } else if (!body.apply_to_all_generators) {
        finalToastMsg = 'Регламент збережено лише за замовчуванням (існуючі генератори залишились без змін).';
      }
    }
    showToast(finalToastMsg, 'success');
    await loadAdminSystemSettings();
    if (typeof loadAllData === 'function') loadAllData();
  } catch (err) {
    showToast('Помилка збереження налаштувань: ' + (err.message || 'Невідома помилка'), 'error');
  } finally {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.innerText = origText;
    }
  }
};

window.toggleResetFacilitySelect = function () {
  const mode = document.getElementById('resetModeSelect')?.value;
  const grp = document.getElementById('resetFacilityGroup');
  if (grp) {
    grp.style.display = mode === 'facility_clean' ? 'block' : 'none';
  }
};

window.openSystemResetModal = async function () {
  if (!isSuperAdmin()) {
    showToast('Очищення даних та скидання БД доступне виключно Головному Суперадміністратору', 'warning');
    return;
  }
  await window.ViewLoader?.ensureModal('modalSystemReset');
  try {
    const facilities = typeof window.getFacilitiesCached === 'function' ? await window.getFacilitiesCached() : await api('/facilities');
    const sel = document.getElementById('resetFacilitySelect');
    if (sel && facilities) {
      sel.innerHTML = facilities.map((f) => `<option value="${Number(f.id)}">${escapeHtml(f.name)}</option>`).join('');
      if (currentFacilityId && facilities.some((f) => f.id === currentFacilityId)) {
        sel.value = currentFacilityId;
      }
    }
  } catch (_) {}
  if (document.getElementById('resetAdminPassword')) document.getElementById('resetAdminPassword').value = '';
  if (document.getElementById('resetConfirmCode')) document.getElementById('resetConfirmCode').value = '';
  toggleResetFacilitySelect();
  await openModal('modalSystemReset');
};

document.addEventListener('submit', async (e) => {
  if (!e.target || e.target.id !== 'systemResetForm') return;
  e.preventDefault();
  const mode = document.getElementById('resetModeSelect').value;
  const facId = parseInt(document.getElementById('resetFacilitySelect')?.value || '0', 10) || currentFacilityId || 1;
  const adminPassword = document.getElementById('resetAdminPassword').value;
  const confirmCode = document.getElementById('resetConfirmCode').value.trim();

  try {
    const res = await api('/system/reset', {
      method: 'POST',
      body: JSON.stringify({
        mode: mode,
        facility_id: mode === 'facility_clean' ? facId : null,
        admin_password: adminPassword,
        confirm_code: confirmCode
      })
    });
    closeModal('modalSystemReset');
    showToast(res.message || 'Очищення успішно виконано!', 'success');
    if (mode === 'factory_reset') {
      localStorage.removeItem('sd_last_facility_id');
      localStorage.removeItem('sd_last_generator_id');
      currentFacilityId = null;
      currentGeneratorId = null;
    }
    await loadFacilitiesList();
    await loadGeneratorsList(currentFacilityId);
    await loadAllData();
    await loadAdminSystemSettings();
    if (typeof loadUsersData === 'function') await loadUsersData();
  } catch (_) {}
});

// ---------------------------------------------------------------------------
// Advanced Interactive SMTP Testing Modal & Weekly Report Dispatcher
// ---------------------------------------------------------------------------
let currentSmtpTestProvider = 'primary';

window.switchSmtpTestTab = function (provider) {
  currentSmtpTestProvider = provider;
  ['primary', 'fallback', 'failover'].forEach(p => {
    const btn = document.getElementById(`tabBtnSmtp${p.charAt(0).toUpperCase() + p.slice(1)}`);
    if (btn) {
      if (p === provider) btn.classList.add('active');
      else btn.classList.remove('active');
    }
  });

  const hostEl = document.getElementById('smtpTestHostDisplay');
  const userEl = document.getElementById('smtpTestUserDisplay');
  const sslEl = document.getElementById('smtpTestSslDisplay');
  const resCard = document.getElementById('smtpTestResultCard');
  if (resCard) resCard.style.display = 'none';

  if (provider === 'primary') {
    const host = document.getElementById('sysSmtpPrimaryHost')?.value.trim() || 'smtp.gmail.com';
    const port = document.getElementById('sysSmtpPrimaryPort')?.value || '587';
    const user = document.getElementById('sysSmtpPrimaryUser')?.value.trim() || '(не вказано)';
    const ssl = document.getElementById('sysSmtpPrimarySsl')?.checked;
    if (hostEl) hostEl.innerText = `${host}:${port}`;
    if (userEl) userEl.innerText = user;
    if (sslEl) sslEl.innerText = ssl ? 'Прямий SSL (порт 465)' : 'STARTTLS (порт 587)';
  } else if (provider === 'fallback') {
    const host = document.getElementById('sysSmtpFallbackHost')?.value.trim() || 'smtp.ukr.net';
    const port = document.getElementById('sysSmtpFallbackPort')?.value || '465';
    const user = document.getElementById('sysSmtpFallbackUser')?.value.trim() || '(не вказано)';
    const ssl = document.getElementById('sysSmtpFallbackSsl')?.checked;
    if (hostEl) hostEl.innerText = `${host}:${port}`;
    if (userEl) userEl.innerText = user;
    if (sslEl) sslEl.innerText = ssl ? 'Прямий SSL (порт 465 для Ukr.net)' : 'STARTTLS (порт 587)';
  } else {
    if (hostEl) hostEl.innerText = 'Primary -> Fallback (Автоматичний Failover)';
    if (userEl) userEl.innerText = 'Перевірка перемикання при недоступності основного';
    if (sslEl) sslEl.innerText = 'Динамічне резервування';
  }
};

window.openSmtpTestModal = async function (provider = 'primary') {
  if (!isAdmin()) {
    showToast('Тестування пошти доступне лише адміністратору системи', 'warning');
    return;
  }
  await window.ViewLoader?.ensureModal('modalSmtpTest');
  const defaultEmail = currentUser?.email || document.getElementById('sysSmtpPrimaryUser')?.value || '';
  const input = document.getElementById('smtpTestRecipientInput');
  if (input) input.value = defaultEmail;

  const spinner = document.getElementById('smtpTestSpinner');
  if (spinner) spinner.style.display = 'none';
  const resCard = document.getElementById('smtpTestResultCard');
  if (resCard) {
    resCard.style.display = 'none';
    resCard.innerHTML = '';
  }

  switchSmtpTestTab(provider);
  await openModal('modalSmtpTest');
};

window.executeSmtpModalTest = async function () {
  const recipient = document.getElementById('smtpTestRecipientInput')?.value.trim();
  const btn = document.getElementById('btnRunSmtpTest');
  const spinner = document.getElementById('smtpTestSpinner');
  const resCard = document.getElementById('smtpTestResultCard');

  if (!recipient || !recipient.includes('@')) {
    showToast('Будь ласка, введіть коректну адресу email отримувача', 'warning');
    return;
  }

  if (btn) {
    btn.disabled = true;
    btn.innerText = '⏳ Надсилання...';
  }
  if (spinner) spinner.style.display = 'block';
  if (resCard) resCard.style.display = 'none';

  // Read live form values for on-the-fly test
  const pPass = document.getElementById('sysSmtpPrimaryPassword')?.value;
  const fbPass = document.getElementById('sysSmtpFallbackPassword')?.value;

  const payload = {
    recipient: recipient,
    provider: currentSmtpTestProvider,
    smtp_primary_host: document.getElementById('sysSmtpPrimaryHost')?.value.trim() || 'smtp.gmail.com',
    smtp_primary_port: parseInt(document.getElementById('sysSmtpPrimaryPort')?.value || '587', 10),
    smtp_primary_user: document.getElementById('sysSmtpPrimaryUser')?.value.trim() || '',
    smtp_primary_password: pPass || undefined,
    smtp_primary_ssl: document.getElementById('sysSmtpPrimarySsl')?.checked ?? false,
    smtp_primary_from: document.getElementById('sysSmtpPrimaryFrom')?.value.trim() || '',
    smtp_fallback_enabled: document.getElementById('sysSmtpFallbackEnabled')?.checked ?? false,
    smtp_fallback_host: document.getElementById('sysSmtpFallbackHost')?.value.trim() || 'smtp.ukr.net',
    smtp_fallback_port: parseInt(document.getElementById('sysSmtpFallbackPort')?.value || '465', 10),
    smtp_fallback_user: document.getElementById('sysSmtpFallbackUser')?.value.trim() || '',
    smtp_fallback_password: fbPass || undefined,
    smtp_fallback_ssl: document.getElementById('sysSmtpFallbackSsl')?.checked ?? true,
    smtp_fallback_from: document.getElementById('sysSmtpFallbackFrom')?.value.trim() || ''
  };

  try {
    const res = await api('/system/email/test', {
      method: 'POST',
      body: JSON.stringify(payload)
    });

    if (spinner) spinner.style.display = 'none';
    if (resCard) {
      resCard.style.display = 'block';

      if (res.status === 'ok') {
        resCard.className = 'test-result-box success';
        resCard.innerHTML = `
          <div style="font-weight: 700; font-size: 1rem; margin-bottom: 0.4rem; display: flex; align-items: center; gap: 0.4rem;">
            <span>🟢</span> <span>Тестовий лист успішно надіслано!</span>
          </div>
          <div style="font-size: 0.85rem; line-height: 1.5;">
            <div><b>Шлюз:</b> ${escapeHtml(res.provider?.toUpperCase())} (${escapeHtml(res.host || '')}:${res.port || ''})</div>
            <div><b>Отримувач:</b> ${escapeHtml(res.recipient || recipient)}</div>
            <div><b>Час виконання:</b> ${escapeHtml(res.tested_at || '')} (${res.duration_ms || 0} мс)</div>
            <div style="margin-top: 0.5rem; color: #4ade80;">
              ✨ Повідомлення відправлено. Перевірте скриньку отримувача (також перевірте теку «Спам» або «Оповіщення»).
            </div>
          </div>
        `;
        showToast('Тестовий лист успішно надіслано!', 'success');
      } else if (res.status === 'warning') {
        resCard.className = 'test-result-box warning';
        resCard.innerHTML = `
          <div style="font-weight: 700; font-size: 1rem; margin-bottom: 0.4rem; display: flex; align-items: center; gap: 0.4rem;">
            <span>⚠️</span> <span>Спрацював резервний канал (Failover)!</span>
          </div>
          <div style="font-size: 0.85rem; line-height: 1.5;">
            <div>${escapeHtml(res.warning || res.message || '')}</div>
            <div style="margin-top: 0.4rem;"><b>Доставлено через:</b> ${escapeHtml(res.provider?.toUpperCase())} (${escapeHtml(res.host || '')})</div>
            <div><b>Отримувач:</b> ${escapeHtml(res.recipient || recipient)}</div>
          </div>
        `;
        showToast('Спрацював резервний SMTP (Failover)!', 'warning');
      } else {
        resCard.className = 'test-result-box error';
        resCard.innerHTML = `
          <div style="font-weight: 700; font-size: 1rem; margin-bottom: 0.4rem; display: flex; align-items: center; gap: 0.4rem;">
            <span>🔴</span> <span>Помилка доставки тестового листа</span>
          </div>
          <div style="font-size: 0.85rem; line-height: 1.5;">
            <div><b>Сервер:</b> ${escapeHtml(res.host || '')}</div>
            <div style="color: #fca5a5; margin-top: 0.35rem; font-family: monospace; background: rgba(0,0,0,0.25); padding: 0.4rem 0.6rem; border-radius: 4px;">
              ${escapeHtml(res.error || 'Невідома помилка SMTP')}
            </div>
            ${res.hint ? `<div class="test-hint-box"><b>💡 Інструкція з вирішення:</b>
${escapeHtml(res.hint)}</div>` : ''}
          </div>
        `;
        showToast('Помилка надсилання тестового листа', 'error');
      }
    }
  } catch (err) {
    if (spinner) spinner.style.display = 'none';
    if (resCard) {
      resCard.style.display = 'block';
      resCard.className = 'test-result-box error';
      resCard.innerHTML = `
        <div style="font-weight: 700; font-size: 1rem; margin-bottom: 0.4rem;">🔴 Помилка запиту до сервера</div>
        <div style="font-size: 0.85rem; color: #fca5a5;">${escapeHtml(err.message || 'Не вдалося виконати запит')}</div>
      `;
    }
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.innerText = '🚀 Запустити тест';
    }
  }
};

async function populateWeeklyReportModalSelectors() {
  const facSel = document.getElementById('weeklyReportFacilitySelect');
  const genSel = document.getElementById('weeklyReportGeneratorSelect');
  if (!facSel || !genSel) return;

  try {
    const facilities = await api('/facilities');
    facSel.innerHTML = (facilities || []).map(f => `<option value="${Number(f.id)}">${escapeHtml(f.name)}</option>`).join('');

    const targetFac = currentFacilityId || (facilities && facilities[0] ? facilities[0].id : null);
    if (targetFac && (facilities || []).some(f => f.id === targetFac)) {
      facSel.value = targetFac;
    }

    await onWeeklyReportModalFacilityChange(currentGeneratorId);
  } catch (e) {
    console.warn('populateWeeklyReportModalSelectors error:', e);
  }
}

window.onWeeklyReportModalFacilityChange = async function(preselectGenId = null) {
  const facSel = document.getElementById('weeklyReportFacilitySelect');
  const genSel = document.getElementById('weeklyReportGeneratorSelect');
  if (!facSel || !genSel) return;

  const facId = parseInt(facSel.value || '0', 10);
  if (!facId) return;

  try {
    const generators = await api(`/generator/list?facility_id=${facId}`);
    if (!generators || generators.length === 0) {
      genSel.innerHTML = '<option value="">(Немає генераторів на об\'єкті)</option>';
    } else {
      genSel.innerHTML = '<option value="">(Усі генератори об\'єкта)</option>' +
        generators.map(g => `<option value="${Number(g.id)}">${escapeHtml(g.name)} (${escapeHtml(g.model)})</option>`).join('');
      if (preselectGenId && generators.some(g => g.id === preselectGenId)) {
        genSel.value = preselectGenId;
      }
    }
  } catch (e) {
    console.warn('onWeeklyReportModalFacilityChange error:', e);
  }
};

window.openSendWeeklyReportModal = async function () {
  if (!isAdmin()) {
    showToast('Відправка звітів доступна лише адміністратору системи', 'warning');
    return;
  }
  await window.ViewLoader?.ensureModal('modalSendWeeklyReport');
  const configured = document.getElementById('sysEmailWeeklyRecipients')?.value.trim() || currentUser?.email || '';
  const input = document.getElementById('weeklyReportRecipientsInput');
  if (input) input.value = configured;

  const spinner = document.getElementById('weeklyReportSpinner');
  if (spinner) spinner.style.display = 'none';
  const resBox = document.getElementById('weeklyReportResultBox');
  if (resBox) {
    resBox.style.display = 'none';
    resBox.innerHTML = '';
  }

  await populateWeeklyReportModalSelectors();

  await openModal('modalSendWeeklyReport');
};

window.executeSendWeeklyReport = async function () {
  const recipients = document.getElementById('weeklyReportRecipientsInput')?.value.trim();
  const facId = parseInt(document.getElementById('weeklyReportFacilitySelect')?.value || '0', 10) || null;
  const genId = parseInt(document.getElementById('weeklyReportGeneratorSelect')?.value || '0', 10) || null;
  const btn = document.getElementById('btnSubmitWeeklyReport');
  const spinner = document.getElementById('weeklyReportSpinner');
  const resBox = document.getElementById('weeklyReportResultBox');

  if (!recipients) {
    showToast('Будь ласка, введіть щонайменше одну адресу email', 'warning');
    return;
  }

  if (btn) {
    btn.disabled = true;
    btn.innerText = '📊 Генерація...';
  }
  if (spinner) spinner.style.display = 'block';
  if (resBox) resBox.style.display = 'none';

  try {
    let url = `/system/email/weekly-digest/send?recipient=${encodeURIComponent(recipients)}`;
    if (facId) url += `&facility_id=${facId}`;
    if (genId) url += `&generator_id=${genId}`;
    const res = await api(url, {
      method: 'POST'
    });
    if (spinner) spinner.style.display = 'none';
    if (resBox) {
      resBox.style.display = 'block';
      resBox.className = 'test-result-box success';
      const fmtVal = document.getElementById('sysEmailWeeklyFormat')?.value || 'pdf';
      const fmtLabel = fmtVal === 'xlsx' ? 'Excel (.xlsx)' : (fmtVal === 'both' ? 'PDF + Excel' : 'PDF з електронною печаткою');
      resBox.innerHTML = `
        <div style="font-weight: 700;">✅ Щотижневий звіт (${fmtLabel}) успішно згенеровано та надіслано!</div>
        <div style="margin-top: 0.35rem; font-size: 0.83rem;">Отримувачі: ${escapeHtml(recipients)}</div>
      `;
    }
    showToast(res.message || 'Щотижневий звіт успішно відправлено на пошту!', 'success');
  } catch (err) {
    if (spinner) spinner.style.display = 'none';
    if (resBox) {
      resBox.style.display = 'block';
      resBox.className = 'test-result-box error';
      resBox.innerHTML = `
        <div style="font-weight: 700;">❌ Помилка відправки щотижневого звіту</div>
        <div style="margin-top: 0.35rem; font-size: 0.83rem;">${escapeHtml(err.message)}</div>
      `;
    }
    showToast(`Помилка відправки звіту: ${err.message}`, 'error');
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.innerText = '✉️ Надіслати звіт зараз';
    }
  }
};

// Aliases for compatibility
window.triggerSmtpTest = function (provider) {
  openSmtpTestModal(provider);
};

window.triggerManualWeeklyReportEmail = function () {
  openSendWeeklyReportModal();
};

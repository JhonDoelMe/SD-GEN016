// =============================================================================
// Header Indicators: Weather & Air Alert Management
// =============================================================================
window._currentWeatherData = null;
window._currentAlertData = null;

window.loadFacilityIndicators = async function(facilityId, force = false) {
  if (!facilityId) {
    const wb = document.getElementById('headerWeatherBadge');
    const ab = document.getElementById('headerAlertBadge');
    if (wb) wb.style.display = 'none';
    if (ab) ab.style.display = 'none';
    if (typeof window.syncHeaderTray === 'function') window.syncHeaderTray();
    return;
  }
  try {
    const hasGeoOverride = !!(typeof currentUser !== 'undefined' && currentUser && (currentUser.alert_city || currentUser.alert_region));
    let endpoint;
    if (hasGeoOverride) {
      const params = new URLSearchParams();
      if (currentUser.alert_city) params.set('city', currentUser.alert_city);
      if (currentUser.alert_region) params.set('region', currentUser.alert_region);
      if (currentUser.alert_district) params.set('district', currentUser.alert_district);
      if (force) {
        params.set('force', 'true');
        params.set('_t', String(Date.now()));
      }
      endpoint = `/location/status-indicators?${params.toString()}`;
    } else {
      endpoint = force
        ? `/facilities/${facilityId}/status-indicators?force=true&_t=${Date.now()}`
        : `/facilities/${facilityId}/status-indicators`;
    }
    const res = await api(endpoint);
    if (!res) return;

    // 1. Weather Badge
    const weather = res.weather;
    window._currentWeatherData = weather;
    const weatherBadge = document.getElementById('headerWeatherBadge');
    if (weather && weather.is_available && weatherBadge) {
      const wIcon = document.getElementById('weatherPillIcon');
      const wText = document.getElementById('weatherPillTemp');
      const wCity = document.getElementById('weatherPillCity');
      if (wIcon) wIcon.innerText = weather.icon_emoji || '⛅';
      if (wText) wText.innerText = weather.temp_formatted || `${weather.temp_c}°C`;
      const cleanWCity = (weather.city || '').replace(/^(?:м\.|місто|смт|с\.)\s*/i, '').replace(/[,;].*$/, '').trim();
      if (wCity) wCity.innerText = cleanWCity ? (weather.is_user_location ? `📍${cleanWCity}` : cleanWCity) : '';
      const hasWarn = Boolean(weather.has_warnings && Array.isArray(weather.warnings) && weather.warnings.length > 0);
      const maxWarnLvl = weather.max_warning_level || 'none';
      weatherBadge.className = hasWarn
        ? `header-pill pill-weather pill-weather-warn-${maxWarnLvl}`
        : 'header-pill pill-weather';
      if (hasWarn && wIcon) {
        const prefix = maxWarnLvl === 'red' ? '🔴' : (maxWarnLvl === 'orange' ? '🟠' : '⚠️');
        wIcon.innerText = `${prefix}${weather.icon_emoji || '⛅'}`;
      }
      weatherBadge.style.display = 'inline-flex';
      const warnSuffix = hasWarn ? ` · ⚠️ ${weather.warnings[0].event}` : '';
      weatherBadge.title = `Погода: ${weather.city}, ${weather.temp_formatted}, ${weather.description}${warnSuffix}. Натисніть для деталей.`;
    } else if (weatherBadge) {
      weatherBadge.style.display = 'none';
    }

    // 2. Alert Badge
    const alert = res.alert;
    window._currentAlertData = alert;
    const alertBadge = document.getElementById('headerAlertBadge');
    if (alert && alertBadge) {
      const level = alert.level || 'green';
      alertBadge.className = `header-pill pill-alert pill-alert-${level}`;
      const aIcon = document.getElementById('alertPillIcon');
      const aText = document.getElementById('alertPillText');
      const aReg = document.getElementById('alertPillRegion');

      if (aIcon) aIcon.innerText = alert.threat_icon || (level === 'green' ? '🟢' : (level === 'yellow' ? '🟡' : '🚨'));
      if (aText) {
        const tType = (alert.threat_type || '').toLowerCase();
        if (level === 'red') {
          if (tType.includes('nuclear')) aText.innerText = 'Рад. загроза!';
          else if (tType.includes('chemical')) aText.innerText = 'Хім. загроза!';
          else if (tType.includes('urban_fights')) aText.innerText = 'Вуличні бої!';
          else if (tType.includes('ballistic')) aText.innerText = 'Балістика!';
          else if (tType.includes('mig31k')) aText.innerText = 'МіГ-31К!';
          else if (tType.includes('strategic_aircraft')) aText.innerText = 'Страт. авіація!';
          else if (tType === 'cruise' || tType === 'cruise_missiles') aText.innerText = 'Крилаті ракети!';
          else if (tType.includes('missile_danger') || tType.includes('unspecified_missiles')) aText.innerText = 'Ракетна!';
          else if (tType.includes('bombs') || tType.includes('kab')) aText.innerText = 'КАБ!';
          else if (tType.includes('artillery') || tType.includes('shelling')) aText.innerText = 'Артобстріл!';
          else aText.innerText = 'Тривога!';
        } else if (level === 'yellow') {
          let yLabel = 'Жовтий рівень';
          if (tType.includes('tactic_aircraft')) yLabel = 'Такт. авіація';
          else if (tType.includes('air_defense')) yLabel = 'ППО';
          else if (tType.includes('drones') || tType.includes('uav')) yLabel = 'БПЛА';
          else if (tType.includes('missile')) yLabel = 'Жовтий · Ракети';
          aText.innerText = alert.has_higher_alt_level ? `${yLabel} ⚠️` : yLabel;
        } else {
          aText.innerText = 'Відбій';
        }
      }
      const cleanACity = (alert.city || '').replace(/^(?:м\.|місто|смт|с\.)\s*/i, '').replace(/[,;].*$/, '').trim();
      if (aReg) aReg.innerText = cleanACity ? (alert.is_user_location ? `📍${cleanACity}` : cleanACity) : '';
      alertBadge.style.display = 'inline-flex';
      const discSuffix = alert.discrepancy_note ? ` · ⚠️ ${alert.discrepancy_note}` : '';
      alertBadge.title = `Повітряна безпека: ${alert.threat_title} (${alert.region_name})${discSuffix}. Натисніть для деталей.`;
    }
    if (typeof window.updateOperationalSafetyBanners === 'function') {
      window.updateOperationalSafetyBanners();
    }
    if (typeof window.syncHeaderTray === 'function') {
      window.syncHeaderTray();
    }
  } catch (err) {
    console.warn("Не вдалося завантажити індикатори погоди та тривог:", err);
  }
};

window.isDieselGenerator = function(gen) {
  if (!gen) return false;
  const ft = String(gen.fuel_type || '').toLowerCase();
  const modelAndName = `${gen.name || ''} ${gen.model || ''}`.toLowerCase();
  return /дп|дизель|diesel/.test(ft) || /дизель|diesel/.test(modelAndName);
};

window.updateOperationalSafetyBanners = function() {
  // 1. Diesel Frost / Winter Fuel Notice (< 0°C, strictly for Diesel generators)
  const frostBanner = document.getElementById('genDieselFrostBanner');
  if (frostBanner) {
    const w = window._currentWeatherData;
    const isDiesel = window.isDieselGenerator(currentGenerator);
    const isSubZero = Boolean(w && w.is_available && typeof w.temp_c === 'number' && w.temp_c < 0);
    if (isDiesel && isSubZero) {
      const tempText = w.temp_formatted || `${Math.round(w.temp_c)}°C`;
      frostBanner.style.display = 'flex';
      frostBanner.innerHTML = `
        <span style="font-size: 1.15rem; line-height: 1.2; flex-shrink: 0;">❄️</span>
        <div><b>На об'єкті ${escapeHtml(tempText)}:</b> переконайтесь, що залито зимове ДП, та прогрійте двигун 3–5 хв без навантаження.</div>
      `;
    } else {
      frostBanner.style.display = 'none';
    }
  }

  // 1.5 Preventive Warmup button & banner depend on live temperature
  if (typeof window.updateWarmupAvailabilityUI === 'function') {
    window.updateWarmupAvailabilityUI();
  }

  // 2. Operator Safety Notice during Red Alert while Generator is RUNNING (strictly informational, zero blocking)
  const alertData = window._currentAlertData;
  const isRedAlert = Boolean(alertData && alertData.level === 'red');
  const isRunning = Boolean(currentGenerator && currentGenerator.status === 'RUNNING');
  const threatTitle = (alertData && alertData.threat_title) ? alertData.threat_title : 'Повітряна тривога';
  const infoHtml = `
    <span style="font-size: 1.15rem; line-height: 1.2; flex-shrink: 0;">🚨</span>
    <div><b>Безпека оператора (${escapeHtml(threatTitle)}):</b> на об'єкті триває 🔴 Червона тривога під час роботи генератора. Дотримуйтесь правил безпеки та утримайтесь від перебування на відкритому просторі біля обладнання (інформаційне нагадування).</div>
  `;

  const dashRedBanner = document.getElementById('redAlertRunSafetyBanner');
  if (dashRedBanner) {
    if (isRedAlert && isRunning) {
      dashRedBanner.style.display = 'flex';
      dashRedBanner.innerHTML = infoHtml;
    } else {
      dashRedBanner.style.display = 'none';
    }
  }

  const stopRedNotice = document.getElementById('stopModalRedAlertNotice');
  if (stopRedNotice) {
    if (isRedAlert && isRunning) {
      stopRedNotice.style.display = 'flex';
      stopRedNotice.innerHTML = infoHtml;
    } else {
      stopRedNotice.style.display = 'none';
    }
  }

  const transferRedNotice = document.getElementById('transferModalRedAlertNotice');
  if (transferRedNotice) {
    if (isRedAlert && isRunning) {
      transferRedNotice.style.display = 'flex';
      transferRedNotice.innerHTML = infoHtml;
    } else {
      transferRedNotice.style.display = 'none';
    }
  }
};

window.refreshFacilityIndicators = async function(manual = true) {
  if (!currentFacilityId) return;
  if (manual) showToast("Оновлення погоди та статусу тривоги...", "info");
  await window.loadFacilityIndicators(currentFacilityId, true);
  const wModal = document.getElementById('modalWeatherDetails');
  if (window._currentWeatherData && wModal && wModal.style.display === 'flex') {
    window.populateWeatherModal(window._currentWeatherData);
  }
  const aModal = document.getElementById('modalAlertDetails');
  if (window._currentAlertData && aModal && aModal.style.display === 'flex') {
    window.populateAlertModal(window._currentAlertData);
  }
  if (manual) showToast("Дані успішно оновлено!", "success");
};

window.openWeatherModal = async function() {
  await openModal('modalWeatherDetails');
  if (!window._currentWeatherData || !Array.isArray(window._currentWeatherData.forecast) || window._currentWeatherData.forecast.length === 0) {
    if (currentFacilityId) await window.loadFacilityIndicators(currentFacilityId, true);
  }
  window.populateWeatherModal(window._currentWeatherData);
};

window.formatLocationDisplay = function(region, city) {
  let cleanCity = (city || '').replace(/^(?:м\.|місто|смт|с\.)\s*/i, '').trim();
  let cleanRegion = (region || '').trim();

  // Очищення розділових знаків у кінці рядків
  cleanCity = cleanCity.replace(/[,;.]+$/, '').trim();
  cleanRegion = cleanRegion.replace(/[,;.]+$/, '').trim();

  // Видалення повторного артефакту (область) або (район)
  cleanRegion = cleanRegion.replace(/\s*\((?:область|район)\)\s*$/i, '');
  if (cleanRegion && !cleanRegion.toLowerCase().endsWith('область') && !cleanRegion.toLowerCase().startsWith('м.') && cleanRegion !== 'Україна') {
    cleanRegion = `${cleanRegion} область`;
  }

  if (!cleanCity && !cleanRegion) return '📍 Україна';
  if (!cleanCity) return `📍 ${cleanRegion}`;
  if (!cleanRegion || cleanRegion === 'Україна') return `📍 м. ${cleanCity}`;

  const cLower = cleanCity.toLowerCase();
  const rLower = cleanRegion.toLowerCase();

  // Спеціальний випадок: м. Київ
  if (cLower === 'київ' || rLower === 'м. київ') {
    return '📍 м. Київ';
  }

  // Якщо місто збігається з областю/регіоном
  if (cLower === rLower) {
    return cleanRegion.startsWith('м.') ? `📍 ${cleanRegion}` : `📍 м. ${cleanCity}`;
  }

  // Якщо місто вже включає назву області (напр. "Самар, Дніпропетровська область")
  if (cLower.includes(rLower)) {
    return `📍 ${cleanCity}`;
  }

  // Якщо область вже включає назву міста (напр. "Дніпропетровська область, м. Самар")
  if (rLower.includes(cLower)) {
    return `📍 ${cleanRegion}`;
  }

  return `📍 ${cleanRegion}, м. ${cleanCity}`;
};

window.populateWeatherModal = function(w) {
  if (!w || !w.is_available) {
    const loc = document.getElementById('weatherHeroLoc');
    if (loc) loc.innerText = "Погодні дані завантажуються...";
    const fcSec = document.getElementById('weatherForecastSection');
    if (fcSec) fcSec.style.display = 'none';
    return;
  }
  const icon = document.getElementById('weatherHeroIcon');
  const temp = document.getElementById('weatherHeroTemp');
  const desc = document.getElementById('weatherHeroDesc');
  const loc = document.getElementById('weatherHeroLoc');
  const feels = document.getElementById('weatherParamFeels');
  const hum = document.getElementById('weatherParamHumidity');
  const wind = document.getElementById('weatherParamWind');
  const press = document.getElementById('weatherParamPressure');
  const fcSection = document.getElementById('weatherForecastSection');
  const fcGrid = document.getElementById('weatherForecastGrid');
  const advText = document.getElementById('weatherGenAdviceText');
  const sync = document.getElementById('weatherSyncTime');

  if (icon) icon.innerText = w.icon_emoji || '⛅';
  if (temp) temp.innerText = w.temp_formatted || `${w.temp_c}°C`;
  if (desc) desc.innerText = w.description || 'Хмарно';
  if (loc) {
    loc.innerText = typeof window.formatLocationDisplay === 'function'
      ? window.formatLocationDisplay(w.region, w.city)
      : `📍 м. ${(w.city || '').replace(/^(?:м\.|місто|смт|с\.)\s*/i, '').replace(/[,;].*$/, '').trim() || 'Самар'}`;
  }
  const warnBox = document.getElementById('weatherWarningsSection');
  if (warnBox) {
    const warnings = Array.isArray(w.warnings) ? w.warnings : [];
    if (warnings.length > 0) {
      warnBox.innerHTML = warnings.map((item) => {
        const lvl = ['red', 'orange', 'yellow'].includes(item.level) ? item.level : 'yellow';
        const periodHtml = item.period_formatted
          ? `<span class="ww-period">🕒 ${escapeHtml(String(item.period_formatted))}</span>`
          : '';
        const descHtml = item.description
          ? `<div class="ww-desc">${escapeHtml(String(item.description))}</div>`
          : '';
        return `
          <div class="weather-warning-card ww-level-${lvl}">
            <div class="ww-top">
              <span class="ww-badge">${escapeHtml(String(item.icon || '⚠️'))} ${escapeHtml(String(item.level_ua || 'Попередження'))}</span>
              ${periodHtml}
            </div>
            <div class="ww-title">${escapeHtml(String(item.event || 'Небезпечне погодне явище'))}</div>
            ${descHtml}
            <div class="ww-source">${escapeHtml(String(item.source || 'УкрГМЦ · MeteoAlarm'))}</div>
          </div>
        `;
      }).join('');
      warnBox.style.display = 'grid';
    } else {
      warnBox.innerHTML = '';
      warnBox.style.display = 'none';
    }
  }
  const discBox = document.getElementById('weatherDiscrepancySection');
  if (discBox) {
    const notices = Array.isArray(w.discrepancy_notices) ? w.discrepancy_notices.filter(Boolean) : [];
    if (notices.length > 0) {
      discBox.innerHTML = notices
        .map((msg) => `<div style="display:flex;gap:0.4rem;align-items:flex-start;"><span>ℹ️</span><span>${escapeHtml(String(msg))}</span></div>`)
        .join('<div style="height:0.3rem;"></div>');
      discBox.style.display = 'block';
    } else {
      discBox.innerHTML = '';
      discBox.style.display = 'none';
    }
  }
  if (feels) feels.innerText = w.feels_like_formatted || `${w.feels_like_c}°C`;
  if (hum) hum.innerText = `${w.humidity_percent}%`;
  if (wind) wind.innerText = `${w.wind_speed_mps} м/с`;
  if (press) press.innerText = `${w.pressure_mmhg} мм рт. ст.`;

  if (fcSection && fcGrid) {
    const days = Array.isArray(w.forecast) ? w.forecast : [];
    if (days.length > 0) {
      fcGrid.innerHTML = days.map((d) => {
        const popHtml = (d.pop_percent && d.pop_percent >= 20)
          ? `<span class="fc-day-pop">💧 ${escapeHtml(String(d.pop_percent))}%</span>`
          : `<span class="fc-day-pop fc-day-pop-empty">&nbsp;</span>`;
        const safeDesc = escapeHtml(String(d.description || ''));
        return `
          <div class="weather-forecast-day" title="${safeDesc}">
            <span class="fc-day-label">${escapeHtml(String(d.day_label || d.date || ''))}</span>
            <span class="fc-day-icon">${escapeHtml(String(d.icon_emoji || '⛅'))}</span>
            <div class="fc-day-temps">
              <span class="fc-temp-max">${escapeHtml(String(d.temp_max_formatted || ''))}</span>
              <span class="fc-temp-min">${escapeHtml(String(d.temp_min_formatted || ''))}</span>
            </div>
            ${popHtml}
          </div>
        `;
      }).join('');
      fcSection.style.display = 'block';
    } else {
      fcGrid.innerHTML = '';
      fcSection.style.display = 'none';
    }
  }

  if (advText) {
    let tip = w.generator_tip || 'Штатні умови експлуатації генератора.';
    if (typeof w.temp_c === 'number' && w.temp_c < 0) {
      if (window.isDieselGenerator(currentGenerator)) {
        tip = `❄️ На об'єкті ${w.temp_formatted || `${Math.round(w.temp_c)}°C`}: переконайтесь, що залито зимове ДП, та прогрійте двигун 3–5 хв без навантаження.`;
      } else {
        tip = `❄️ На об'єкті ${w.temp_formatted || `${Math.round(w.temp_c)}°C`}: перед подачею навантаження прогрійте бензиновий двигун 2–3 хв на холостому ходу.`;
      }
    }
    advText.innerText = tip;
  }
  if (sync) {
    let dtStr = 'щойно';
    if (w.updated_at) {
      try {
        let rawIso = String(w.updated_at);
        if (!rawIso.endsWith('Z') && !/[+-]\d{2}:\d{2}$/.test(rawIso)) {
          rawIso += 'Z';
        }
        dtStr = new Date(rawIso).toLocaleTimeString('uk-UA', {
          timeZone: 'Europe/Kyiv',
          hour: '2-digit',
          minute: '2-digit',
          second: '2-digit'
        });
      } catch (_) {
        dtStr = 'щойно';
      }
    }
    const provLabel = w.provider_label ? ` · ${w.provider_label}${w.is_fallback ? ' (резерв)' : ''}` : '';
    const secLabels = Array.isArray(w.secondary_sources)
      ? w.secondary_sources.map((s) => s.provider_label).filter(Boolean)
      : [];
    const secStr = secLabels.length > 0 ? ` · звірка: ${secLabels.join(', ')}` : '';
    sync.innerText = `Оновлено: ${dtStr} (Київ)${provLabel}${secStr}`;
  }
};

window.openAlertModal = async function() {
  await openModal('modalAlertDetails');
  if (!window._currentAlertData) {
    if (currentFacilityId) await window.loadFacilityIndicators(currentFacilityId);
  }
  window.populateAlertModal(window._currentAlertData);
};

window.populateAlertModal = function(a) {
  if (!a) return;
  const heroCard = document.getElementById('alertHeroCard');
  const heroIcon = document.getElementById('alertHeroIcon');
  const heroStatus = document.getElementById('alertHeroStatus');
  const heroThreat = document.getElementById('alertHeroThreat');
  const heroLoc = document.getElementById('alertHeroLoc');
  const heroTime = document.getElementById('alertHeroTime');
  const verifBanner = document.getElementById('alertVerificationBanner');
  const verifIcon = document.getElementById('alertVerificationIcon');
  const verifText = document.getElementById('alertVerificationText');
  const advBody = document.getElementById('alertAdviceBody');
  const provEl = document.getElementById('alertSyncProvider');

  const level = a.level || 'green';
  const tType = (a.threat_type || '').toLowerCase();
  if (heroCard) {
    heroCard.className = `alert-hero-card hero-alert-${level}`;
  }
  if (heroIcon) heroIcon.innerText = a.threat_icon || (level === 'green' ? '🟢' : (level === 'yellow' ? '🟡' : '🚨'));
  if (heroStatus) {
    if (level === 'red') {
      if (tType.includes('nuclear')) {
        heroStatus.innerText = 'ЧЕРВОНИЙ РІВЕНЬ — РАДІАЦІЙНА ЗАГРОЗА';
      } else if (tType.includes('chemical')) {
        heroStatus.innerText = 'ЧЕРВОНИЙ РІВЕНЬ — ХІМІЧНА ЗАГРОЗА';
      } else if (tType.includes('urban_fights')) {
        heroStatus.innerText = 'ЧЕРВОНИЙ РІВЕНЬ — ВУЛИЧНІ БОЇ';
      } else if (tType.includes('artillery') || tType.includes('shelling')) {
        heroStatus.innerText = 'ЧЕРВОНИЙ РІВЕНЬ — АРТОБСТРІЛ';
      } else if (tType.includes('bombs') || tType.includes('kab')) {
        heroStatus.innerText = 'ЧЕРВОНИЙ РІВЕНЬ — АВІАБОМБИ (КАБ)';
      } else if (tType.includes('ballistic')) {
        heroStatus.innerText = 'ЧЕРВОНИЙ РІВЕНЬ — БАЛІСТИКА';
      } else if (tType.includes('mig31k')) {
        heroStatus.innerText = 'ЧЕРВОНИЙ РІВЕНЬ — МіГ-31К';
      } else if (tType.includes('strategic_aircraft')) {
        heroStatus.innerText = 'ЧЕРВОНИЙ РІВЕНЬ — СТРАТ. АВІАЦІЯ';
      } else if (tType === 'cruise' || tType === 'cruise_missiles') {
        heroStatus.innerText = 'ЧЕРВОНИЙ РІВЕНЬ — КРИЛАТІ РАКЕТИ';
      } else if (tType.includes('missile_danger') || tType.includes('unspecified_missiles')) {
        heroStatus.innerText = 'ЧЕРВОНИЙ РІВЕНЬ — РАКЕТНА НЕБЕЗПЕКА';
      } else {
        heroStatus.innerText = 'ЧЕРВОНИЙ РІВЕНЬ — ПОВІТРЯНА ТРИВОГА';
      }
    } else if (level === 'yellow') {
      if (tType.includes('tactic_aircraft')) {
        heroStatus.innerText = 'ЖОВТИЙ РІВЕНЬ — ТАКТИЧНА АВІАЦІЯ';
      } else if (tType.includes('air_defense')) {
        heroStatus.innerText = 'ЖОВТИЙ РІВЕНЬ — РОБОТА ППО';
      } else if (tType.includes('drones') || tType.includes('uav')) {
        heroStatus.innerText = 'ЖОВТИЙ РІВЕНЬ — ЗАГРОЗА БПЛА';
      } else if (tType.includes('missile')) {
        heroStatus.innerText = 'ЖОВТИЙ РІВЕНЬ — РАКЕТНА ЗАГРОЗА';
      } else {
        heroStatus.innerText = 'ЖОВТИЙ РІВЕНЬ — ПІДВИЩЕНА ЗАГРОЗА';
      }
    } else {
      heroStatus.innerText = 'ВІДБІЙ ТРИВОГИ (БЕЗПЕЧНО)';
    }
  }
  if (heroThreat) heroThreat.innerText = a.threat_title || 'Загроз не зафіксовано';
  if (heroLoc) heroLoc.innerText = window.formatLocationDisplay(a.region_name, a.city);

  if (heroTime) {
    if (a.is_active && a.started_at) {
      try {
        let rawStart = String(a.started_at);
        if (!rawStart.endsWith('Z') && !/[+-]\d{2}:\d{2}$/.test(rawStart)) {
          rawStart += 'Z';
        }
        const dt = new Date(rawStart);
        const timeStr = dt.toLocaleTimeString('uk-UA', {
          timeZone: 'Europe/Kyiv',
          hour: '2-digit',
          minute: '2-digit'
        });
        const durMin = a.duration_minutes || Math.max(1, Math.floor((Date.now() - dt.getTime()) / 60000));
        heroTime.innerText = `⏱ Триває з ${timeStr} (${durMin} хв)`;
        heroTime.style.display = 'inline-block';
      } catch (e) {
        heroTime.style.display = 'none';
      }
    } else {
      heroTime.style.display = 'none';
    }
  }

  const sourcesBox = document.getElementById('alertSourcesBreakdown');
  if (verifBanner && verifText && verifIcon) {
    const vStatus = a.verification_status || 'verified';
    let vClass = 'verif-verified';
    let vEmoji = '✅';
    let defaultNote = 'Підтверджено обома джерелами (Alerts.in.ua + UkraineAlarm)';

    if (vStatus === 'discrepancy') {
      vClass = a.has_higher_alt_level ? 'verif-discrepancy' : 'verif-insurance';
      vEmoji = '⚠️';
      defaultNote = 'Зверніть увагу: сервіси оповіщень передають різні рівні загрози';
    } else if (vStatus === 'insurance_hold') {
      vClass = 'verif-insurance';
      vEmoji = '🛡️';
      defaultNote = 'Страхування відбою: один із сервісів ще утримує тривогу';
    } else if (vStatus === 'single_source' || vStatus === 'mock') {
      vClass = 'verif-single';
      vEmoji = 'ℹ️';
      defaultNote = 'Моніторинг за одним джерелом';
    }

    verifBanner.className = `alert-verification-banner ${vClass}`;
    verifIcon.innerText = vEmoji;
    verifText.innerText = a.verification_note || defaultNote;

    if (sourcesBox) {
      const sources = Array.isArray(a.sources) ? a.sources : [];
      if (sources.length > 1 && (vStatus === 'discrepancy' || vStatus === 'insurance_hold')) {
        sourcesBox.innerHTML = sources.map((src) => {
          const prov = escapeHtml(String(src.provider || ''));
          const em = escapeHtml(String(src.level_emoji || '🟢'));
          const lvlLabel = escapeHtml(String(src.level_label_ua || src.level || ''));
          const thTitle = escapeHtml(String(src.threat_title || ''));
          return `<div class="alert-source-row"><span class="alert-source-name">${prov}:</span> <span>${em} ${lvlLabel}${thTitle ? ` — ${thTitle}` : ''}</span></div>`;
        }).join('');
        sourcesBox.style.display = 'flex';
      } else {
        sourcesBox.innerHTML = '';
        sourcesBox.style.display = 'none';
      }
    }
  }

  if (advBody) advBody.innerText = a.operator_advice || 'Дозволено штатну роботу.';
  if (provEl) provEl.innerText = `Джерела: ${a.provider || 'Alerts.in.ua + UkraineAlarm'}`;
};

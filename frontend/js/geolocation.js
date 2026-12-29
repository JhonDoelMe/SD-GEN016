// =============================================================================
// Opt-in Coarse Geolocation for Personal Weather & Air-Alert Routing
// =============================================================================
// Privacy & battery rules:
// - Disabled by default ('facility'). Never prompts on startup unless opted in.
// - Uses coarse location only (enableHighAccuracy: false, maximumAge: 10 min).
// - Coordinates are rounded to 2 decimals (~1.1 km) and NEVER stored in DB.
// - Prompts only when district or region changes (ignores intra-raion moves).
// - Generator, fuel, maintenance, YASNO, and Network Overview stay facility-bound.

(function () {
  const GEO_MODE_KEY = 'sd_geo_mode';           // 'facility' | 'ask' | 'auto'
  const GEO_LAST_CHECK_KEY = 'sd_geo_last_check';
  const GEO_DISMISSED_KEY = 'sd_geo_dismissed'; // { key, until }
  const CHECK_INTERVAL_MS = 20 * 60 * 1000;     // 20 min
  const DISMISS_TTL_MS = 12 * 60 * 60 * 1000;   // 12 h

  let _pendingLocation = null;

  function _norm(val) {
    return String(val || '')
      .toLowerCase()
      .replace(/^(?:м\.|місто|смт\.?|с\.|село|селище)\s*/i, '')
      .replace(/\s*(?:область|обл\.|район|р-н|region|district)\.?$/i, '')
      .trim();
  }

  function _isKyivCity(region, city) {
    const r = String(region || '').toLowerCase();
    const c = _norm(city);
    if (r.includes('область') || r === 'київська') return false;
    return c === 'київ' || c === 'kyiv' || r === 'м. київ';
  }

  function _isDifferentDistrictOrRegion(curLoc, newLoc) {
    if (!newLoc || (!newLoc.region && !newLoc.city)) return false;
    const curKyiv = _isKyivCity(curLoc.region, curLoc.city);
    const newKyiv = _isKyivCity(newLoc.region, newLoc.city);
    if (curKyiv !== newKyiv && (curKyiv || newKyiv)) return true;

    const curR = _norm(curLoc.region);
    const newR = _norm(newLoc.region);
    const curD = _norm(curLoc.district);
    const newD = _norm(newLoc.district);
    const curC = _norm(curLoc.city);
    const newC = _norm(newLoc.city);

    if (curR && newR && curR !== newR) return true;
    if (curD && newD) return curD !== newD;
    if (curC && newC) return curC !== newC;
    return curR !== newR;
  }

  window.getGeoMode = function () {
    const val = localStorage.getItem(GEO_MODE_KEY);
    return (val === 'ask' || val === 'auto') ? val : 'facility';
  };

  window.syncGeoProfileUI = function () {
    const modeEl = document.getElementById('geoLocationModeSelect');
    const badgeEl = document.getElementById('geoLocationStatusBadge');
    const infoEl = document.getElementById('geoLocationInfoText');
    const btnReset = document.getElementById('btnGeoResetFacility');

    const mode = window.getGeoMode();
    if (modeEl) modeEl.value = mode;

    const u = typeof currentUser !== 'undefined' ? currentUser : null;
    const hasOverride = !!(u && (u.alert_city || u.alert_region));
    if (hasOverride) {
      const label = [u.alert_city, u.alert_district && u.alert_district !== u.alert_city ? u.alert_district : '']
        .filter(Boolean)
        .join(', ') || u.alert_region;
      if (badgeEl) {
        badgeEl.className = 'badge badge-running';
        badgeEl.innerText = `📍 ${u.alert_city || u.alert_region}`;
      }
      if (infoEl) {
        infoEl.innerHTML = `Погода, тривоги та push-сповіщення про тривоги зараз надходять для <b>📍 ${escapeHtml(label)}</b>. Генератор, паливо, ТО, YASNO та «Об'єкти мережі» залишаються за об'єктом.`;
      }
      if (btnReset) btnReset.style.display = 'inline-flex';
    } else {
      if (badgeEl) {
        badgeEl.className = 'badge badge-stopped';
        badgeEl.innerText = 'За об’єктом';
      }
      if (infoEl) {
        infoEl.innerText = 'Погода, тривоги та сповіщення показуються за містом об’єкта. Увімкніть режим вище, щоб отримувати запит при переїзді в інший район або область.';
      }
      if (btnReset) btnReset.style.display = 'none';
    }
  };

  function _hidePromptBanner() {
    const el = document.getElementById('geoConfirmBanner');
    if (el) el.remove();
  }

  function _showPromptBanner(detected) {
    _hidePromptBanner();
    const label = [detected.city, detected.region && detected.region !== `м. ${detected.city}` ? detected.region : '']
      .filter(Boolean)
      .join(', ');
    const banner = document.createElement('div');
    banner.id = 'geoConfirmBanner';
    banner.setAttribute('role', 'status');
    banner.style.cssText = 'position:fixed;left:12px;right:12px;bottom:16px;z-index:9990;max-width:460px;margin:0 auto;background:var(--bg-card,#19191b);border:1px solid var(--accent-cyan,#38bdf8);border-radius:12px;padding:12px 14px;box-shadow:0 12px 28px rgba(0,0,0,0.45);display:flex;flex-direction:column;gap:8px;color:var(--text-primary,#f4f4f5);';
    banner.innerHTML = `
      <div style="font-size:0.86rem;line-height:1.4;">
        <b>📍 Ви зараз у: ${escapeHtml(label)}</b><br>
        <span style="color:var(--text-muted,#a1a1aa);">Показувати погоду, тривоги та push-сповіщення для цього місця?</span>
      </div>
      <div style="display:flex;gap:8px;justify-content:flex-end;">
        <button type="button" class="btn-action" style="min-height:auto;flex-direction:row;padding:0.35rem 0.75rem;font-size:0.82rem;" data-csp-click="dismissGeoLocationPrompt">Не зараз</button>
        <button type="button" class="btn-primary" style="width:auto;margin:0;padding:0.35rem 0.9rem;font-size:0.82rem;" data-csp-click="confirmGeoLocationChange">Так, змінити</button>
      </div>
    `;
    document.body.appendChild(banner);
  }

  window.confirmGeoLocationChange = async function () {
    const loc = _pendingLocation;
    _hidePromptBanner();
    if (!loc) return;
    await _applyAlertLocation(loc);
  };

  window.dismissGeoLocationPrompt = function () {
    if (_pendingLocation) {
      const key = `${_norm(_pendingLocation.region)}|${_norm(_pendingLocation.district)}|${_norm(_pendingLocation.city)}`;
      try {
        localStorage.setItem(GEO_DISMISSED_KEY, JSON.stringify({ key, until: Date.now() + DISMISS_TTL_MS }));
      } catch (_) {}
    }
    _pendingLocation = null;
    _hidePromptBanner();
  };

  async function _applyAlertLocation(loc) {
    try {
      const updated = await api('/auth/me/alert-location', {
        method: 'PUT',
        body: JSON.stringify({
          region: loc ? (loc.region || null) : null,
          district: loc ? (loc.district || null) : null,
          city: loc ? (loc.city || null) : null,
        }),
      });
      if (updated && typeof currentUser !== 'undefined') {
        currentUser = updated;
      }
      window.syncGeoProfileUI();
      if (typeof window.loadFacilityIndicators === 'function' && currentFacilityId) {
        await window.loadFacilityIndicators(currentFacilityId, true);
      }
      if (loc) {
        showToast(`Погода та тривоги перемкнено на: 📍 ${loc.city || loc.region}`, 'success');
      } else {
        showToast('Погода та тривоги повернуто на місто об’єкта', 'info');
      }
    } catch (err) {
      showToast(err?.message || 'Не вдалося оновити локацію', 'error');
    }
  }

  window.resetAlertLocationToFacility = async function () {
    _pendingLocation = null;
    _hidePromptBanner();
    try { localStorage.removeItem(GEO_DISMISSED_KEY); } catch (_) {}
    await _applyAlertLocation(null);
  };

  window.onGeoModeChange = function (newMode) {
    const mode = (newMode === 'ask' || newMode === 'auto') ? newMode : 'facility';
    localStorage.setItem(GEO_MODE_KEY, mode);
    window.syncGeoProfileUI();
    if (mode === 'facility') {
      if (currentUser && (currentUser.alert_city || currentUser.alert_region)) {
        window.resetAlertLocationToFacility();
      }
      return;
    }
    window.checkGeoLocationNow(true);
  };

  function _getNativeGeoPlugin() {
    const cap = window.Capacitor;
    const isNative = typeof cap?.isNativePlatform === 'function' ? cap.isNativePlatform() : false;
    return isNative && cap?.Plugins?.CoarseLocation ? cap.Plugins.CoarseLocation : null;
  }

  function _geoErrorMessage(code) {
    if (code === 'permission_denied' || code === 1) {
      return 'Доступ до приблизної геолокації не надано';
    }
    if (code === 'location_disabled') {
      return 'Увімкніть системне місцезнаходження (геолокацію) у налаштуваннях телефону';
    }
    if (code === 'timeout' || code === 3) {
      return 'Час очікування геолокації вийшов. Перевірте, чи увімкнена геолокація на телефоні';
    }
    return 'Не вдалося отримати приблизну локацію. Перевірте інтернет та системну геолокацію';
  }

  async function _handleResolvedCoords(rawLat, rawLon, mode, manual) {
    try {
      const lat = Math.round(rawLat * 100) / 100;
      const lon = Math.round(rawLon * 100) / 100;
      const detected = await api(`/location/resolve?lat=${lat}&lon=${lon}`, { suppressToast: true });
      if (!detected || (!detected.city && !detected.region)) {
        if (manual) showToast('Не вдалося визначити місто за координатами', 'warning');
        return;
      }
      if (!detected.is_ukraine) {
        if (manual) showToast(`Виявлено локацію поза Україною (${detected.country || detected.city}). Залишаємо об'єкт.`, 'info');
        return;
      }

      // Compare against currently active reference (user override if set, else current facility)
      const u = currentUser || {};
      const curLoc = (u.alert_city || u.alert_region)
        ? { region: u.alert_region || '', district: u.alert_district || '', city: u.alert_city || '' }
        : {
            region: window._currentWeatherData?.region || window._currentAlertData?.region_name || '',
            district: window._currentAlertData?.district || '',
            city: window._currentWeatherData?.city || window._currentAlertData?.city || '',
          };

      if (!_isDifferentDistrictOrRegion(curLoc, detected)) {
        if (manual) {
          showToast(`Ви вже у межах цього ж району (${detected.city || detected.district || detected.region})`, 'info');
        }
        return;
      }

      if (mode === 'auto') {
        await _applyAlertLocation(detected);
        return;
      }

      // Check dismissal cooldown for same detected location
      const dKey = `${_norm(detected.region)}|${_norm(detected.district)}|${_norm(detected.city)}`;
      if (!manual) {
        try {
          const saved = JSON.parse(localStorage.getItem(GEO_DISMISSED_KEY) || 'null');
          if (saved && saved.key === dKey && saved.until > Date.now()) {
            return;
          }
        } catch (_) {}
      }

      _pendingLocation = detected;
      _showPromptBanner(detected);
    } catch (_) {
      if (manual) showToast('Не вдалося перевірити локацію', 'warning');
    }
  }

  window.checkGeoLocationNow = async function (manual = false) {
    if (!window.hasActiveSession?.() || window.DemoSandbox?.isActive?.()) return;

    const nativeGeo = _getNativeGeoPlugin();
    if (!nativeGeo && !('geolocation' in navigator)) {
      if (manual) showToast('Геолокація не підтримується цим пристроєм/браузером', 'warning');
      return;
    }

    const mode = window.getGeoMode();
    if (!manual && mode === 'facility') return;

    const lastCheck = parseInt(localStorage.getItem(GEO_LAST_CHECK_KEY) || '0', 10);
    if (!manual && Date.now() - lastCheck < CHECK_INTERVAL_MS) return;

    localStorage.setItem(GEO_LAST_CHECK_KEY, String(Date.now()));
    if (manual) showToast('Визначення приблизної локації...', 'info');

    if (nativeGeo) {
      try {
        const res = await nativeGeo.getCurrentPosition({ maximumAge: 600000, timeout: 12000 });
        if (!res || !res.ok || typeof res.latitude !== 'number' || typeof res.longitude !== 'number') {
          if (manual) showToast(_geoErrorMessage(res && res.code), 'warning');
          return;
        }
        await _handleResolvedCoords(res.latitude, res.longitude, mode, manual);
      } catch (_) {
        if (manual) showToast(_geoErrorMessage('unavailable'), 'warning');
      }
      return;
    }

    navigator.geolocation.getCurrentPosition(
      async (pos) => {
        await _handleResolvedCoords(pos.coords.latitude, pos.coords.longitude, mode, manual);
      },
      (err) => {
        if (manual) {
          showToast(_geoErrorMessage(err && err.code), 'warning');
        }
      },
      { enableHighAccuracy: false, timeout: 10000, maximumAge: 600000 }
    );
  };

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && window.getGeoMode() !== 'facility') {
      window.checkGeoLocationNow(false);
    }
  });
})();

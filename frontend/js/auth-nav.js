function showAuthScreen() {
  document.body.classList.add('not-authenticated');
  const overlay = document.getElementById('authOverlay');
  if (overlay) overlay.style.display = 'flex';
  const pend = document.getElementById('pendingAccessOverlay');
  if (pend) pend.style.display = 'none';
  window._navHistory = [];
  window._lastNativeBackPressAt = 0;
  if (typeof window.loadAuthProviders === 'function') {
    window.loadAuthProviders();
  }
}

function hideAuthScreen() {
  document.body.classList.remove('not-authenticated');
  const overlay = document.getElementById('authOverlay');
  if (overlay) overlay.style.display = 'none';
}

function getRolesLabelUa(userObj) {
  const roles = userObj?.roles || [];
  const mapped = roles.map((r) => {
    const name = typeof r === 'string' ? r : r?.name;
    return ROLE_MAP_UA[name] || ROLE_MAP_UA[(name || '').toLowerCase()] || name;
  }).filter(Boolean);
  return mapped.join(', ') || 'користувач';
}

window.updateAccountHeaderUI = function () {
  if (!currentUser) return;
  const headerImg = document.getElementById('headerAvatarImg');
  const headerInit = document.getElementById('headerAvatarInitials');
  const dropImg = document.getElementById('dropdownAvatarImg');
  const dropInit = document.getElementById('dropdownAvatarInitials');
  const nameEl = document.getElementById('dropdownUserName');
  const loginEl = document.getElementById('dropdownUserLogin');
  const roleEl = document.getElementById('dropdownUserRole');
  const btnEl = document.getElementById('accountMenuBtn');

  if (typeof window.renderAvatarElement === 'function') {
    window.renderAvatarElement(headerImg, headerInit, currentUser);
    window.renderAvatarElement(dropImg, dropInit, currentUser);
  }
  const rolesUa = getRolesLabelUa(currentUser);
  if (nameEl) nameEl.innerText = currentUser.full_name || currentUser.login || 'Користувач';
  if (loginEl) loginEl.innerText = `@${currentUser.login || 'user'}${currentUser.email ? ' • ' + currentUser.email : ''}`;
  if (roleEl) roleEl.innerText = rolesUa;
  if (btnEl) btnEl.title = `${currentUser.full_name || currentUser.login} (${rolesUa})`;

  const quietLabel = document.getElementById('accountQuietModeLabel');
  const quietBtn = document.getElementById('accountQuietModeBtn');
  const isQuiet = Boolean(currentUser.quiet_mode_outside_work_hours);
  if (quietLabel) {
    quietLabel.innerText = isQuiet ? 'Увімк' : 'Вимк';
    quietLabel.style.color = isQuiet ? 'var(--accent-cyan, #38bdf8)' : '';
  }
  if (quietBtn) {
    quietBtn.setAttribute('aria-pressed', isQuiet ? 'true' : 'false');
    quietBtn.title = isQuiet
      ? 'Тихий режим увімкнено: push-сповіщення у неробочий час вимкнено'
      : 'Тихий режим вимкнено: push-сповіщення надходять цілодобово';
  }
  if (typeof window.checkAndRenderPendingAccessOverlay === 'function') {
    window.checkAndRenderPendingAccessOverlay(currentUser);
  }
};

window.toggleMyQuietMode = async function (event, explicitValue = null) {
  if (event && typeof event.stopPropagation === 'function') {
    event.stopPropagation();
  }
  if (!currentUser) return;
  const nextVal = typeof explicitValue === 'boolean'
    ? explicitValue
    : !Boolean(currentUser.quiet_mode_outside_work_hours);
  const btn = document.getElementById('accountQuietModeBtn');
  if (btn) btn.disabled = true;
  try {
    const updated = await api('/auth/me', {
      method: 'PUT',
      body: JSON.stringify({
        quiet_mode_outside_work_hours: nextVal,
      }),
    });
    currentUser = updated;
    if (typeof window.OfflineQueue === 'object') {
      window.OfflineQueue.cachePut('/auth/me', currentUser).catch(() => {});
    }
    window.updateAccountHeaderUI();
    window.syncProfileModalUI(currentUser);
    showToast(
      nextVal
        ? '🌙 Тихий режим увімкнено — push у неробочий час вимкнено'
        : '🔔 Тихий режим вимкнено — push надходять як зазвичай',
      'success'
    );
  } catch (_) {
  } finally {
    if (btn) btn.disabled = false;
  }
};

window.closeAccountMenu = function () {
  const dd = document.getElementById('accountDropdown');
  const btn = document.getElementById('accountMenuBtn');
  if (dd) dd.style.display = 'none';
  if (btn) btn.setAttribute('aria-expanded', 'false');
};

window.toggleAccountMenu = function (e) {
  if (e) e.stopPropagation();
  const dd = document.getElementById('accountDropdown');
  const btn = document.getElementById('accountMenuBtn');
  if (!dd) return;
  const isVisible = dd.style.display === 'block';
  if (isVisible) {
    window.closeAccountMenu();
  } else {
    window.toggleNavDrawer(false);
    if (typeof window.closeNotificationsBell === 'function') window.closeNotificationsBell();
    if (typeof window.closeHeaderTray === 'function') window.closeHeaderTray();
    dd.style.display = 'block';
    if (btn) btn.setAttribute('aria-expanded', 'true');
  }
};

window.closeHeaderTray = function () {
  const dd = document.getElementById('headerTrayDropdown');
  const btn = document.getElementById('headerTrayBtn');
  if (dd) dd.style.display = 'none';
  if (btn) btn.setAttribute('aria-expanded', 'false');
};

window.toggleHeaderTray = function (e) {
  if (e) e.stopPropagation();
  const dd = document.getElementById('headerTrayDropdown');
  const btn = document.getElementById('headerTrayBtn');
  if (!dd) return;
  const isVisible = dd.style.display === 'block';
  if (isVisible) {
    window.closeHeaderTray();
  } else {
    if (typeof window.syncHeaderTray === 'function') window.syncHeaderTray();
    window.toggleNavDrawer(false);
    window.closeAccountMenu();
    if (typeof window.closeNotificationsBell === 'function') window.closeNotificationsBell();
    dd.style.display = 'block';
    if (btn) btn.setAttribute('aria-expanded', 'true');
  }
};

window.syncHeaderTray = function () {
  const trayWrap = document.getElementById('headerTrayWrap');
  const trayItems = document.getElementById('headerTrayItems');
  const weatherPill = document.getElementById('headerWeatherBadge');
  const alertPill = document.getElementById('headerAlertBadge');
  const offlinePill = document.getElementById('headerOfflineSyncBadge');
  if (!trayWrap || !trayItems) return;

  const isMobileViewport = window.innerWidth <= 768;
  const entries = [];

  if (weatherPill) {
    const isVisible = weatherPill.style.display !== 'none';
    const toTray = isMobileViewport && isVisible;
    weatherPill.classList.toggle('pill-in-tray', toTray);
    if (toTray) {
      const iconText = document.getElementById('weatherPillIcon')?.innerText || '⛅';
      const tempText = document.getElementById('weatherPillTemp')?.innerText || '';
      const cityText = document.getElementById('weatherPillCity')?.innerText || '';
      entries.push({
        iconText,
        label: `Погода${tempText ? `: ${tempText}` : ''}`,
        sub: cityText || 'Деталі погоди на об\'єкті',
        onClick: () => { if (typeof window.openWeatherModal === 'function') window.openWeatherModal(); },
      });
    }
  }

  if (alertPill) {
    const isVisible = alertPill.style.display !== 'none';
    const isCalmGreen = alertPill.classList.contains('pill-alert-green');
    // Only tuck calm all-clear status into tray; red/yellow alerts stay outside immediately!
    const toTray = isMobileViewport && isVisible && isCalmGreen;
    alertPill.classList.toggle('pill-in-tray', toTray);
    if (toTray) {
      const iconText = document.getElementById('alertPillIcon')?.innerText || '🟢';
      const statusText = document.getElementById('alertPillText')?.innerText || 'Відбій';
      const regionText = document.getElementById('alertPillRegion')?.innerText || '';
      entries.push({
        iconText,
        label: `Тривога: ${statusText}`,
        sub: regionText || 'Повітряна обстановка в регіоні',
        onClick: () => { if (typeof window.openAlertModal === 'function') window.openAlertModal(); },
      });
    }
  }

  if (offlinePill) {
    const isOnlineCalm = offlinePill.classList.contains('pill-sync-online');
    // Offline, pending queue, or sync conflict always stay visible in the main header
    const toTray = isMobileViewport && isOnlineCalm;
    offlinePill.classList.toggle('pill-in-tray', toTray);
    if (toTray) {
      const iconNode = document.getElementById('offlinePillIcon');
      const statusText = document.getElementById('offlinePillText')?.innerText || 'Онлайн';
      entries.push({
        iconClone: iconNode ? iconNode.cloneNode(true) : null,
        label: `Зв'язок: ${statusText}`,
        sub: 'Офлайн-черга PWA порожня',
        onClick: () => { if (typeof window.openOfflineQueueModal === 'function') window.openOfflineQueueModal(); },
      });
    }
  }

  trayItems.replaceChildren();
  entries.forEach((entry) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'header-tray-item';
    btn.setAttribute('role', 'menuitem');

    const iconSpan = document.createElement('span');
    iconSpan.className = 'header-tray-item-icon';
    if (entry.iconClone) {
      iconSpan.replaceChildren(entry.iconClone.firstChild ? entry.iconClone.firstChild.cloneNode(true) : document.createTextNode('📶'));
    } else {
      iconSpan.textContent = entry.iconText || '•';
    }

    const metaDiv = document.createElement('div');
    metaDiv.className = 'header-tray-item-meta';
    const labelSpan = document.createElement('span');
    labelSpan.className = 'header-tray-item-label';
    labelSpan.textContent = entry.label;
    const subSpan = document.createElement('span');
    subSpan.className = 'header-tray-item-sub';
    subSpan.textContent = entry.sub;
    metaDiv.appendChild(labelSpan);
    metaDiv.appendChild(subSpan);

    btn.appendChild(iconSpan);
    btn.appendChild(metaDiv);
    btn.addEventListener('click', () => {
      window.closeHeaderTray();
      entry.onClick();
    });
    trayItems.appendChild(btn);
  });

  if (isMobileViewport && entries.length > 0) {
    trayWrap.style.display = 'inline-flex';
  } else {
    trayWrap.style.display = 'none';
    window.closeHeaderTray();
  }
};

document.addEventListener('DOMContentLoaded', () => {
  if (typeof window.syncHeaderTray === 'function') window.syncHeaderTray();
});
window.addEventListener('resize', () => {
  if (typeof window.syncHeaderTray === 'function') window.syncHeaderTray();
});

document.addEventListener('click', (e) => {
  const wrap = document.getElementById('accountMenuWrap');
  const dd = document.getElementById('accountDropdown');
  if (dd && dd.style.display === 'block' && wrap && !wrap.contains(e.target)) {
    window.closeAccountMenu();
  }
  const trayWrap = document.getElementById('headerTrayWrap');
  const trayDd = document.getElementById('headerTrayDropdown');
  if (trayDd && trayDd.style.display === 'block' && trayWrap && !trayWrap.contains(e.target)) {
    window.closeHeaderTray();
  }
});

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    const drawerOpen = document.getElementById('navDrawer')?.classList.contains('open');
    const accOpen = document.getElementById('accountDropdown')?.style.display === 'block';
    const bellOpen = document.getElementById('notificationsDropdown')?.style.display === 'block';
    const trayOpen = document.getElementById('headerTrayDropdown')?.style.display === 'block';
    if (drawerOpen || accOpen || bellOpen || trayOpen) {
      window.closeAccountMenu();
      window.toggleNavDrawer(false);
      if (typeof window.closeNotificationsBell === 'function') window.closeNotificationsBell();
      window.closeHeaderTray();
      return;
    }
    const topModalId = typeof window.getTopOpenModalId === 'function' ? window.getTopOpenModalId() : null;
    if (topModalId && typeof window.closeModal === 'function') {
      window.closeModal(topModalId);
    }
  }
});

// ---------------------------------------------------------------------------
// Account Profile, Avatar & Personal Push Modal
// ---------------------------------------------------------------------------

window.openAccountProfileModal = async function (focusSection = null) {
  window.closeAccountMenu();
  window.toggleNavDrawer(false);
  if (window.ViewLoader?.ensureModal) {
    await window.ViewLoader.ensureModal('modalAccountProfile');
  }
  if (currentUser) {
    window.syncProfileModalUI(currentUser);
  }
  const curPwd = document.getElementById('profileCurrentPassword');
  const newPwd = document.getElementById('profileNewPassword');
  const cfmPwd = document.getElementById('profileConfirmPassword');
  if (curPwd) curPwd.value = '';
  if (newPwd) newPwd.value = '';
  if (cfmPwd) cfmPwd.value = '';

  await window.openModal('modalAccountProfile');
  if (typeof checkPushSubscriptionStatus === 'function') {
    checkPushSubscriptionStatus();
  }
  if (typeof window.syncGeoProfileUI === 'function') {
    window.syncGeoProfileUI();
  }
  if (focusSection === 'push') {
    document.getElementById('profilePushSection')?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }
};

window.syncProfileModalUI = function (userObj) {
  if (!userObj) return;
  const img = document.getElementById('profileAvatarPreviewImg');
  const init = document.getElementById('profileAvatarInitials');
  const delBtn = document.getElementById('btnDeleteMyAvatar');
  const nameSummary = document.getElementById('profileSummaryName');
  const metaSummary = document.getElementById('profileSummaryMeta');
  const fullNameIn = document.getElementById('profileFullName');
  const emailIn = document.getElementById('profileEmail');
  const emailNotifyIn = document.getElementById('profileEmailNotify');
  const tgNotifyIn = document.getElementById('profileTelegramNotify');
  const tgNotifyDesc = document.getElementById('profileTelegramNotifyDesc');
  const quietModeIn = document.getElementById('profileQuietMode');

  if (typeof window.renderAvatarElement === 'function') {
    window.renderAvatarElement(img, init, userObj);
  }
  if (delBtn) {
    delBtn.style.display = userObj.avatar_url ? 'inline-flex' : 'none';
  }
  if (nameSummary) nameSummary.innerText = userObj.full_name || userObj.login;
  if (metaSummary) metaSummary.innerText = `@${userObj.login} • ${getRolesLabelUa(userObj)}`;
  if (fullNameIn) fullNameIn.value = userObj.full_name || '';
  if (emailIn) emailIn.value = userObj.email || userObj.pending_email || '';

  const emailVerifyWrap = document.getElementById('profileEmailVerifyWrap');
  const emailVerifyBadge = document.getElementById('profileEmailVerifyBadge');
  const emailVerifyText = document.getElementById('profileEmailVerifyText');
  const btnResendEmail = document.getElementById('btnResendEmailVerification');
  if (emailVerifyWrap && emailVerifyBadge && emailVerifyText) {
    const curEmail = (userObj.email || '').trim();
    const pendingEmail = (userObj.pending_email || '').trim();
    const isVerified = Boolean(userObj.email_verified);
    if (pendingEmail) {
      emailVerifyWrap.style.display = 'flex';
      emailVerifyBadge.textContent = 'Очікує підтвердження';
      emailVerifyBadge.className = 'badge badge-warning';
      emailVerifyText.textContent = `Перевірте лист на ${pendingEmail}`;
      if (btnResendEmail) btnResendEmail.style.display = 'inline-flex';
    } else if (curEmail && isVerified) {
      emailVerifyWrap.style.display = 'flex';
      emailVerifyBadge.textContent = 'Підтверджено';
      emailVerifyBadge.className = 'badge badge-running';
      emailVerifyText.textContent = '';
      if (btnResendEmail) btnResendEmail.style.display = 'none';
    } else if (curEmail && !isVerified) {
      emailVerifyWrap.style.display = 'flex';
      emailVerifyBadge.textContent = 'Не підтверджено';
      emailVerifyBadge.className = 'badge badge-stopped';
      emailVerifyText.textContent = 'Підтвердьте адресу для відновлення пароля та сповіщень.';
      if (btnResendEmail) btnResendEmail.style.display = 'inline-flex';
    } else if (userObj.telegram_id) {
      emailVerifyWrap.style.display = 'flex';
      emailVerifyBadge.textContent = 'Рекомендовано';
      emailVerifyBadge.className = 'badge badge-stopped';
      emailVerifyText.textContent = 'Додайте email для відновлення доступу та важливих сповіщень.';
      if (btnResendEmail) btnResendEmail.style.display = 'none';
    } else {
      emailVerifyWrap.style.display = 'none';
    }
    if (btnResendEmail && !btnResendEmail.dataset.boundVerify) {
      btnResendEmail.dataset.boundVerify = '1';
      btnResendEmail.addEventListener('click', async () => {
        btnResendEmail.disabled = true;
        try {
          const res = await api('/auth/me/resend-email-verification', { method: 'POST' });
          showToast(res?.message || 'Лист для підтвердження надіслано.', 'success');
        } catch (_) {
        } finally {
          btnResendEmail.disabled = false;
        }
      });
    }
  }
  if (emailNotifyIn) emailNotifyIn.checked = userObj.email_notifications_enabled !== false;
  if (tgNotifyIn) {
    const hasTgLinked = Boolean(userObj.telegram_id);
    tgNotifyIn.checked = hasTgLinked && Boolean(userObj.telegram_notifications_enabled);
    tgNotifyIn.disabled = !hasTgLinked;
    if (tgNotifyDesc) {
      tgNotifyDesc.textContent = hasTgLinked
        ? 'Запуски/зупинки, аварії, низький рівень палива, тривоги та погода у чаті бота (поважає Тихий режим).'
        : 'Спочатку прив\'яжіть Telegram нижче у цьому вікні, щоб увімкнути сповіщення в бот.';
    }
  }
  if (quietModeIn) quietModeIn.checked = Boolean(userObj.quiet_mode_outside_work_hours);

  const tgBadge = document.getElementById('profileTelegramBadge');
  const tgText = document.getElementById('profileTelegramText');
  const btnLinkTg = document.getElementById('btnLinkMyTelegram');
  const btnUnlinkTg = document.getElementById('btnUnlinkMyTelegram');
  const hasTg = Boolean(userObj.telegram_id);
  if (tgBadge) {
    tgBadge.textContent = hasTg
      ? (userObj.telegram_username ? `@${userObj.telegram_username}` : 'Прив\'язано')
      : 'Не прив\'язано';
    tgBadge.className = `badge ${hasTg ? 'badge-running' : 'badge-stopped'}`;
  }
  if (tgText) {
    tgText.textContent = hasTg
      ? 'Ваш Telegram прив\'язано. Ви можете входити в 1 клік без пароля та переглядати стан генераторів у боті.'
      : 'Прив\'яжіть свій Telegram для швидкого входу в 1 клік без пароля та перегляду статусу генераторів у боті.';
  }
  if (btnLinkTg) btnLinkTg.style.display = hasTg ? 'none' : 'inline-flex';
  if (btnUnlinkTg) btnUnlinkTg.style.display = hasTg ? 'inline-flex' : 'none';

  const gBadge = document.getElementById('profileGoogleBadge');
  const gText = document.getElementById('profileGoogleText');
  const btnLinkG = document.getElementById('btnLinkMyGoogle');
  const btnUnlinkG = document.getElementById('btnUnlinkMyGoogle');
  const hasGoogle = Boolean(userObj.google_linked);
  if (gBadge) {
    gBadge.textContent = hasGoogle ? 'Прив\'язано' : 'Не прив\'язано';
    gBadge.className = `badge ${hasGoogle ? 'badge-running' : 'badge-stopped'}`;
  }
  if (gText) {
    gText.textContent = hasGoogle
      ? 'Ваш Google-акаунт прив\'язано. Ви можете входити в 1 клік без пароля.'
      : 'Прив\'яжіть свій Google-акаунт для швидкого входу в 1 клік без пароля (Web, PWA та Android).';
  }
  if (btnLinkG) btnLinkG.style.display = hasGoogle ? 'none' : 'inline-flex';
  if (btnUnlinkG) btnUnlinkG.style.display = hasGoogle ? 'inline-flex' : 'none';
};

window.uploadMyAvatar = async function (input) {
  const file = input?.files?.[0];
  if (!file) return;
  if (file.size > 5 * 1024 * 1024) {
    showToast('Розмір файлу перевищує 5 МБ', 'warning');
    input.value = '';
    return;
  }
  const fd = new FormData();
  fd.append('file', file);
  try {
    const updated = await apiUpload('/auth/me/avatar', fd, 'POST');
    currentUser = updated;
    if (typeof window.OfflineQueue === 'object') {
      window.OfflineQueue.cachePut('/auth/me', currentUser).catch(() => {});
    }
    window.updateAccountHeaderUI();
    window.syncProfileModalUI(currentUser);
    if (typeof loadUsersData === 'function' && document.getElementById('usersTable')) {
      loadUsersData();
    }
    showToast('Аватар успішно оновлено!', 'success');
  } catch (_) {
  } finally {
    input.value = '';
  }
};

window.deleteMyAvatar = async function () {
  try {
    const updated = await api('/auth/me/avatar', { method: 'DELETE' });
    currentUser = updated;
    if (typeof window.OfflineQueue === 'object') {
      window.OfflineQueue.cachePut('/auth/me', currentUser).catch(() => {});
    }
    window.updateAccountHeaderUI();
    window.syncProfileModalUI(currentUser);
    if (typeof loadUsersData === 'function' && document.getElementById('usersTable')) {
      loadUsersData();
    }
    showToast('Аватар видалено', 'info');
  } catch (_) {}
};

// ---------------------------------------------------------------------------
// Auth Lifecycle (Optimized Non-Blocking Parallel Boot)
// ---------------------------------------------------------------------------

function _persistSessionToken(accessToken, rememberMe) {
  const isNative = typeof window.isNativeClientApp === 'function' && window.isNativeClientApp();
  if (!isNative) {
    // Web browser relies solely on the server-issued HttpOnly cookie.
    token = null;
    try {
      localStorage.removeItem('sd_token');
      sessionStorage.removeItem('sd_token');
    } catch (_) {}
    localStorage.setItem('sd_remember_me', rememberMe ? 'true' : 'false');
    return;
  }
  token = accessToken;
  if (rememberMe) {
    localStorage.setItem('sd_token', token);
    sessionStorage.removeItem('sd_token');
    localStorage.setItem('sd_remember_me', 'true');
  } else {
    sessionStorage.setItem('sd_token', token);
    localStorage.removeItem('sd_token');
    localStorage.setItem('sd_remember_me', 'false');
  }
}

async function checkAuth() {
  const isNative = typeof window.isNativeClientApp === 'function' && window.isNativeClientApp();
  if (isNative && !token) {
    token = localStorage.getItem('sd_token') || sessionStorage.getItem('sd_token');
  } else if (!isNative) {
    token = null;
  }

  // Mount dashboard view HTML in parallel with auth check to save an entire RTT
  const dashMountPromise = window.ViewLoader?.ensureTab
    ? window.ViewLoader.ensureTab('tab-dashboard').catch(() => {})
    : Promise.resolve();

  try {
    const [meRes] = await Promise.all([
      api('/auth/me', { suppressToast: true }),
      dashMountPromise
    ]);
    currentUser = meRes;
    if (typeof window.OfflineQueue === 'object') {
      await window.OfflineQueue.ensureUserScope?.(currentUser?.login || currentUser?.id);
    }
  } catch (err) {
    await dashMountPromise;
    if (err && err.isOffline && (token || !isNative) && typeof window.OfflineQueue === 'object') {
      const cachedMe = await window.OfflineQueue.cacheGet('/auth/me');
      if (cachedMe && cachedMe.data) {
        currentUser = cachedMe.data;
        window.OfflineQueue.setOfflineMode(true, cachedMe.updated_at);
      }
    }
    if (!currentUser) {
      token = null;
      localStorage.removeItem('sd_token');
      sessionStorage.removeItem('sd_token');
      showAuthScreen();
      return;
    }
  }

  hideAuthScreen();
  try {
    window.updateAccountHeaderUI();
    applyRolePermissionsUI();

    if (typeof window.loadAuthProviders === 'function') {
      await window.loadAuthProviders();
    }
    if (typeof window.checkAndRenderPendingAccessOverlay === 'function' && window.checkAndRenderPendingAccessOverlay(currentUser)) {
      return;
    }

    // Load server status, facilities list, and notification bell feed in parallel
    await Promise.allSettled([
      typeof refreshServerStatus === 'function' ? refreshServerStatus() : Promise.resolve(),
      loadFacilitiesList(),
      typeof window.loadBellFeed === 'function' ? window.loadBellFeed(false) : Promise.resolve()
    ]);

    await loadAllData();

    if (window.ViewLoader?.ensureScript) {
      window.ViewLoader.ensureScript('measurement.js')
        .then(() => window.loadMeasurementStatus?.())
        .catch(() => {});
    }
    if (window._initialDeepLinkTab && typeof window.switchTab === 'function') {
      const targetDeepTab = window._initialDeepLinkTab;
      window._initialDeepLinkTab = null;
      await window.switchTab(targetDeepTab);
    }

    if (typeof window.OfflineQueue === 'object') {
      window.OfflineQueue.updateOfflineUIStatus();
      if (navigator.onLine) {
        window.OfflineQueue.syncOfflineQueue({ silent: true }).catch(() => {});
      }
    }
    if (typeof window.syncPushSubscriptionWithServer === 'function') {
      window.syncPushSubscriptionWithServer(true);
    }
    if (typeof window.pollRecentNotifications === 'function') {
      window.pollRecentNotifications(true);
    }
    if (typeof window.checkGeoLocationNow === 'function') {
      window.checkGeoLocationNow(false);
    }
    if (typeof window._markBgRefreshed === 'function') {
      window._markBgRefreshed();
    }
    if (window.ViewLoader?.scheduleIdleWarmup) {
      window.ViewLoader.scheduleIdleWarmup();
    }
  } catch (dataErr) {
    console.error('Error loading initial dashboard data:', dataErr);
  }
}

document.getElementById('loginForm')?.addEventListener('submit', async (e) => {
  e.preventDefault();
  const loginInput = document.getElementById('loginUsername').value.trim();
  const passInput = document.getElementById('loginPassword').value;
  const rememberMe = document.getElementById('loginRememberMe')?.checked ?? true;
  const loginBtn = document.getElementById('loginSubmitBtn');
  const errorBox = document.getElementById('loginError');

  if (errorBox) {
    errorBox.style.display = 'none';
    errorBox.innerText = '';
  }

  if (!loginInput) {
    if (errorBox) {
      errorBox.style.display = 'block';
      errorBox.innerText = '❌ Будь ласка, введіть логін користувача';
    }
    return;
  }

  if (!passInput) {
    if (errorBox) {
      errorBox.style.display = 'block';
      errorBox.innerText = '❌ Будь ласка, введіть пароль';
    }
    return;
  }

  if (loginBtn) {
    loginBtn.disabled = true;
    loginBtn.innerText = 'Вхід...';
  }

  try {
    const dashMountPromise = window.ViewLoader?.ensureTab
      ? window.ViewLoader.ensureTab('tab-dashboard').catch(() => {})
      : Promise.resolve();

    const [res] = await Promise.all([
      api('/auth/login', {
        method: 'POST',
        body: JSON.stringify({ login: loginInput, password: passInput, remember_me: rememberMe })
      }),
      dashMountPromise
    ]);

    _persistSessionToken(res.access_token, rememberMe);
    currentUser = res.user;
    window.updateAccountHeaderUI();
    hideAuthScreen();
    applyRolePermissionsUI();
    showToast(`Вітаємо, ${currentUser.full_name}!`, 'success');
    if (typeof window.OfflineQueue === 'object') {
      await window.OfflineQueue.ensureUserScope?.(currentUser?.login || currentUser?.id);
      await window.OfflineQueue.cachePut('/auth/me', currentUser);
      await window.OfflineQueue.syncNativeSession?.(token, currentUser?.login || currentUser?.id);
      window.OfflineQueue.updateOfflineUIStatus();
    }
    await Promise.allSettled([
      typeof refreshServerStatus === 'function' ? refreshServerStatus() : Promise.resolve(),
      loadFacilitiesList(true),
      typeof window.loadBellFeed === 'function' ? window.loadBellFeed(false) : Promise.resolve()
    ]);
    await loadAllData();

    if (window.ViewLoader?.ensureScript) {
      window.ViewLoader.ensureScript('measurement.js')
        .then(() => window.loadMeasurementStatus?.())
        .catch(() => {});
    }
    if (window._initialDeepLinkTab && typeof window.switchTab === 'function') {
      const targetDeepTab = window._initialDeepLinkTab;
      window._initialDeepLinkTab = null;
      await window.switchTab(targetDeepTab);
    }
    if (typeof window.OfflineQueue === 'object' && navigator.onLine) {
      window.OfflineQueue.syncOfflineQueue({ silent: true }).catch(() => {});
    }
    if (typeof window.syncPushSubscriptionWithServer === 'function') {
      window.syncPushSubscriptionWithServer(true);
    }
    if (typeof window.pollRecentNotifications === 'function') {
      window.pollRecentNotifications(true);
    }
    if (typeof window.checkGeoLocationNow === 'function') {
      window.checkGeoLocationNow(false);
    }
    if (typeof window._markBgRefreshed === 'function') {
      window._markBgRefreshed();
    }
    if (window.ViewLoader?.scheduleIdleWarmup) {
      window.ViewLoader.scheduleIdleWarmup();
    }
  } catch (err) {
    if (errorBox) {
      errorBox.style.display = 'block';
      errorBox.innerText = `❌ ${err.message || 'Невірний логін або пароль'}`;
    }
  } finally {
    if (loginBtn) {
      loginBtn.disabled = false;
      loginBtn.innerText = 'Увійти в систему';
    }
  }
});

window.logout = async function () {
  if (typeof window.OfflineQueue === 'object' && typeof window.OfflineQueue.queueGetAll === 'function') {
    const qRows = await window.OfflineQueue.queueGetAll().catch(() => []);
    const unsynced = qRows.filter((r) => r.status === 'pending' || r.status === 'syncing' || r.status === 'conflict').length;
    if (unsynced > 0) {
      const ok = confirm(`У локальній офлайн-черзі є несинхронізованих операцій: ${unsynced}. Вийти з акаунта та видалити локальну чергу?`);
      if (!ok) {
        window.closeAccountMenu();
        return;
      }
    }
  }
  window.closeAccountMenu();
  window.DemoSandbox?.exit?.();
  const pendingOverlay = document.getElementById('pendingAccessOverlay');
  if (pendingOverlay) pendingOverlay.style.display = 'none';
  try {
    // Best-effort cleanup of browser Web Push subscription on logout so the next user on a shared browser
    // does not inherit the previous user's endpoint and trigger NOTIF-02 403 conflicts.
    if (currentUser && 'serviceWorker' in navigator && 'PushManager' in window) {
      await Promise.race([
        (async () => {
          const reg = await navigator.serviceWorker.getRegistration();
          const sub = reg && reg.pushManager ? await reg.pushManager.getSubscription() : null;
          if (sub && sub.endpoint) {
            await fetch('/api/v1/notifications/unsubscribe', {
              method: 'POST',
              headers: token ? { 'Content-Type': 'application/json', 'Authorization': `Bearer ${token}` } : { 'Content-Type': 'application/json' },
              body: JSON.stringify({ endpoint: sub.endpoint }),
            }).catch(() => {});
            await sub.unsubscribe().catch(() => {});
          }
        })(),
        new Promise((resolve) => setTimeout(resolve, 1500)),
      ]);
    }
  } catch (_) {}
  try {
    await api('/auth/logout', { method: 'POST', suppressToast: true });
  } catch (_) {}
  if (typeof window.OfflineQueue === 'object') {
    await window.OfflineQueue.clearAll?.();
  }
  token = null;
  localStorage.removeItem('sd_token');
  sessionStorage.removeItem('sd_token');
  currentUser = null;
  window.invalidateFacilitiesCache?.();
  showAuthScreen();
};

document.getElementById('logoutBtn')?.addEventListener('click', () => {
  window.logout();
});

// ---------------------------------------------------------------------------
// Slide-Over Navigation Drawer & Tab Routing
// ---------------------------------------------------------------------------

window.toggleNavDrawer = function (forceState) {
  const drawer = document.getElementById('navDrawer');
  const backdrop = document.getElementById('navDrawerBackdrop');
  if (!drawer || !backdrop) return;

  const isOpen = drawer.classList.contains('open');
  const next = forceState !== undefined ? forceState : !isOpen;

  if (next) {
    window.closeAccountMenu();
    if (typeof window.closeNotificationsBell === 'function') window.closeNotificationsBell();
    if (typeof window.closeHeaderTray === 'function') window.closeHeaderTray();
    drawer.classList.add('open');
    backdrop.classList.add('open');
    document.body.style.overflow = 'hidden';
  } else {
    drawer.classList.remove('open');
    backdrop.classList.remove('open');
    document.body.style.overflow = '';
  }
};
window.toggleMobileMoreSheet = window.toggleNavDrawer;

window.activeTabId = 'tab-dashboard';
window._tabSwitchSeq = 0;
window._navHistory = window._navHistory || [];
window._lastNativeBackPressAt = 0;

window._pushNavHistory = function (entry) {
  if (!entry || !entry.tab) return;
  if (!Array.isArray(window._navHistory)) window._navHistory = [];
  const last = window._navHistory[window._navHistory.length - 1];
  if (last && last.tab === entry.tab && (last.subtab || null) === (entry.subtab || null)) {
    return;
  }
  window._navHistory.push({ tab: entry.tab, subtab: entry.subtab || null });
  if (window._navHistory.length > 30) {
    window._navHistory.shift();
  }
};

function _getActiveSubtabForTab(tabId) {
  if (tabId === 'tab-admin') {
    const activeBtn = document.querySelector('#adminSubtabsBar .admin-subtab-btn.active');
    return activeBtn?.getAttribute('data-subtab') || sessionStorage.getItem('sd_admin_subtab') || 'facilities';
  }
  if (tabId === 'tab-reports') {
    return window.activeReportSubtab || 'runs';
  }
  return null;
}

window.switchTab = async function (paneId, options = {}) {
  if (paneId === 'tab-measurement' && !isSuperAdmin()) {
    showToast('Розділ "Режим вимірювання" доступний лише Суперадміністратору 🔒', 'warning');
    return false;
  }
  const targetNav = document.querySelector(`.nav-item[data-tab="${paneId}"]`);
  if (targetNav && (targetNav.classList.contains('nav-item-disabled') || targetNav.getAttribute('aria-disabled') === 'true')) {
    const lockTitle = targetNav.getAttribute('title') || 'Розділ заблоковано для вашого рівня доступу 🔒';
    showToast(lockTitle, 'warning');
    return false;
  }

  window.toggleNavDrawer(false);
  window.closeAccountMenu();

  const prevTab = window.activeTabId;
  const prevSubtab = _getActiveSubtabForTab(prevTab);
  const switchSeq = ++window._tabSwitchSeq;

  if (window.ViewLoader?.ensureTab) {
    try {
      await window.ViewLoader.ensureTab(paneId);
    } catch (err) {
      console.error(`Failed to load view for ${paneId}:`, err);
      if (typeof showToast === 'function') {
        showToast('Не вдалося завантажити розділ. Перевірте з\'єднання та спробуйте ще раз.', 'error');
      }
      return false;
    }
  }

  // Abort if user already initiated a newer tab switch while view was loading
  if (switchSeq !== window._tabSwitchSeq) return false;

  const pane = document.getElementById(paneId);
  if (!pane) {
    console.warn(`Tab pane #${paneId} was not found in DOM after loading.`);
    return false;
  }

  if (paneId === 'tab-dashboard') {
    window._navHistory = [];
  } else if (options?.pushHistory !== false && prevTab && prevTab !== paneId) {
    window._pushNavHistory({ tab: prevTab, subtab: prevSubtab });
  }
  window._lastNativeBackPressAt = 0;

  window.activeTabId = paneId;
  document.querySelectorAll('.nav-item').forEach((t) => t.classList.remove('active'));
  if (targetNav) targetNav.classList.add('active');

  const sectionLabel = document.getElementById('headerActiveSection');
  if (sectionLabel && targetNav) {
    const cleanText = (targetNav.getAttribute('data-orig-html') || targetNav.textContent || '')
      .replace(/<[^>]*>/g, '')
      .trim();
    sectionLabel.textContent = cleanText || 'Головна';
  }

  document.querySelectorAll('.tab-pane').forEach((p) => {
    const isTarget = p.id === paneId;
    p.style.display = isTarget ? 'block' : 'none';
    p.classList.toggle('active', isTarget);
  });

  if (typeof applyRolePermissionsUI === 'function') {
    applyRolePermissionsUI();
  }

  window.scrollTo({ top: 0, behavior: 'smooth' });

  if (paneId === 'tab-dashboard' && typeof loadAllData === 'function') await loadAllData();
  if (paneId === 'tab-network' && typeof window.loadNetworkOverview === 'function') await window.loadNetworkOverview();
  if (paneId === 'tab-fuel' && typeof loadFuelData === 'function') await loadFuelData();
  if (paneId === 'tab-maintenance' && typeof loadMaintenanceData === 'function') await loadMaintenanceData();
  if (paneId === 'tab-faults' && typeof loadFaultsData === 'function') await loadFaultsData();
  if (paneId === 'tab-runs' && typeof loadRunsData === 'function') await loadRunsData();
  if (paneId === 'tab-audit' && typeof loadAuditData === 'function') await loadAuditData();
  if (paneId === 'tab-reports' && typeof loadReport === 'function') await loadReport();
  if (paneId === 'tab-measurement' && typeof window.loadMeasurementTab === 'function') {
    await window.loadMeasurementTab();
  }
  if (paneId === 'tab-admin') {
    const savedSub = sessionStorage.getItem('sd_admin_subtab') || 'facilities';
    await window.switchAdminSubtab(savedSub, { pushHistory: false });
  }
  return true;
};

window.switchAdminSubtab = async function (subtab, options = {}) {
  const btns = Array.from(document.querySelectorAll('#adminSubtabsBar .admin-subtab-btn'));
  if (btns.length === 0) return;

  const currentActiveBtn = btns.find((b) => b.classList.contains('active'));
  const prevSub = currentActiveBtn?.getAttribute('data-subtab') || sessionStorage.getItem('sd_admin_subtab') || null;

  let targetBtn = btns.find((b) => b.getAttribute('data-subtab') === subtab && b.style.display !== 'none');
  if (!targetBtn) {
    targetBtn = btns.find((b) => b.style.display !== 'none') || btns[0];
    subtab = targetBtn?.getAttribute('data-subtab') || 'facilities';
  }

  if (options?.pushHistory !== false && window.activeTabId === 'tab-admin' && prevSub && prevSub !== subtab) {
    window._pushNavHistory({ tab: 'tab-admin', subtab: prevSub });
  }
  window._lastNativeBackPressAt = 0;

  sessionStorage.setItem('sd_admin_subtab', subtab);
  btns.forEach((b) => b.classList.toggle('active', b.getAttribute('data-subtab') === subtab));
  document.querySelectorAll('.admin-subpane').forEach((p) => {
    p.classList.toggle('active', p.id === `adminPane-${subtab}`);
  });

  const canManageSysSettings =
    (typeof isAdmin === 'function' && isAdmin()) ||
    (typeof hasPermission === 'function' && hasPermission('settings:manage'));

  if (subtab === 'facilities') {
    if (typeof window.renderAdminFacilitiesAndGenerators === 'function') {
      await window.renderAdminFacilitiesAndGenerators();
    }
    if (canManageSysSettings && typeof loadAdminSystemSettings === 'function') {
      await loadAdminSystemSettings();
    }
  } else if (subtab === 'fuel-admin') {
    if (typeof loadFuelData === 'function') {
      await loadFuelData();
    }
    if (canManageSysSettings && typeof loadAdminSystemSettings === 'function') {
      await loadAdminSystemSettings();
    }
  } else if (subtab === 'notifications') {
    if (typeof loadNotificationSettings === 'function') loadNotificationSettings();
    if (canManageSysSettings && typeof loadAdminSystemSettings === 'function') {
      await loadAdminSystemSettings();
    }
    if (typeof loadNotificationLogs === 'function') loadNotificationLogs();
  } else if (subtab === 'system' && typeof loadAdminSystemSettings === 'function') {
    if (canManageSysSettings) await loadAdminSystemSettings();
  } else if (subtab === 'users' && typeof loadUsersData === 'function') {
    await loadUsersData();
  } else if (subtab === 'backups' && isSuperAdmin() && typeof loadBackupsList === 'function') {
    await loadBackupsList();
  } else if (subtab === 'server' && isSuperAdmin() && typeof loadAdminServerConfig === 'function') {
    await loadAdminServerConfig();
  }
};

document.addEventListener('click', (e) => {
  const tab = e.target?.closest?.('.nav-item[data-tab]');
  if (!tab) return;
  e.preventDefault();
  const paneId = tab.getAttribute('data-tab');
  if (paneId) switchTab(paneId);
});

// ---------------------------------------------------------------------------
// Facilities & Generators Selectors (Moved from admin.js so Switcher works before lazy Admin loads)
// ---------------------------------------------------------------------------

window.populateCachedFacilitySelects = function () {
  const facilities = Array.isArray(window._cachedFacilitiesList) ? window._cachedFacilitiesList : [];
  if (facilities.length === 0) return;
  const optsHtml = facilities.map((f) => `<option value="${Number(f.id)}">${escapeHtml(f.name)}</option>`).join('');
  const allOptsHtml = '<option value="">(Усі об\'єкти / Не обмежено)</option>' + optsHtml;

  const modalSel = document.getElementById('newGenFacilityId');
  if (modalSel) modalSel.innerHTML = optsHtml;
  const userFacSel = document.getElementById('newUserFacility');
  if (userFacSel) userFacSel.innerHTML = allOptsHtml;
  const editUserFacSel = document.getElementById('editUserFacility');
  if (editUserFacSel) editUserFacSel.innerHTML = allOptsHtml;
};

async function loadFacilitiesList(forceRefresh = false) {
  try {
    const facilities = typeof getFacilitiesCached === 'function'
      ? await getFacilitiesCached(forceRefresh)
      : await api('/facilities');

    window._cachedFacilitiesList = Array.isArray(facilities) ? facilities : [];
    if (typeof cachedReceiptFacilities !== 'undefined') {
      cachedReceiptFacilities = window._cachedFacilitiesList;
    }

    const sel = document.getElementById('facilitySelect');
    if (sel) {
      sel.innerHTML = window._cachedFacilitiesList
        .map((f) => `<option value="${Number(f.id)}">${escapeHtml(f.name)}</option>`)
        .join('');
    }
    window.populateCachedFacilitySelects();

    if (window._cachedFacilitiesList.length > 0) {
      if (!isAdmin() && currentUser && currentUser.facility_id) {
        currentFacilityId = currentUser.facility_id;
      } else {
        const sysDefaultFac = window.systemSettingsCache?.default_facility_id;
        const savedFacilityId = parseInt(localStorage.getItem('sd_last_facility_id') || '0', 10);
        if (savedFacilityId && window._cachedFacilitiesList.some((f) => f.id === savedFacilityId)) {
          currentFacilityId = savedFacilityId;
        } else if (sysDefaultFac && window._cachedFacilitiesList.some((f) => f.id === sysDefaultFac)) {
          currentFacilityId = sysDefaultFac;
        } else if (!currentFacilityId || !window._cachedFacilitiesList.some((f) => f.id === currentFacilityId)) {
          currentFacilityId = window._cachedFacilitiesList[0].id;
        }
      }
      if (sel) sel.value = currentFacilityId;
      localStorage.setItem('sd_last_facility_id', currentFacilityId);
    }
    if (typeof window.applyRolePermissionsUI === 'function') {
      window.applyRolePermissionsUI();
    }
  } catch (err) {
    console.warn('loadFacilitiesList:', err);
  }
}

let _genListSeq = 0;

async function loadGeneratorsList(facilityId) {
  const reqSeq = ++_genListSeq;
  try {
    const url = `/generator/list${facilityId ? '?facility_id=' + encodeURIComponent(facilityId) : ''}`;
    const generators = await api(url);
    if (reqSeq !== _genListSeq) return;
    window._cachedGeneratorsList = Array.isArray(generators) ? generators : [];
    const sel = document.getElementById('generatorSelect');
    if (!sel) return;

    if (window._cachedGeneratorsList.length === 0) {
      sel.innerHTML = '<option value="">(Немає генераторів)</option>';
      currentGenerator = null;
      currentGeneratorId = null;
    } else {
      sel.innerHTML = window._cachedGeneratorsList
        .map((g) => `<option value="${Number(g.id)}">${escapeHtml(g.name)} (${escapeHtml(g.model)})</option>`)
        .join('');

      const sysDefaultGen = window.systemSettingsCache?.default_generator_id;
      const savedGenForFac = parseInt(localStorage.getItem(`sd_last_gen_facility_${facilityId}`) || '0', 10);
      const savedGlobalGen = parseInt(localStorage.getItem('sd_last_generator_id') || '0', 10);
      const targetGenId = (savedGenForFac && window._cachedGeneratorsList.some((g) => g.id === savedGenForFac))
        ? savedGenForFac
        : ((savedGlobalGen && window._cachedGeneratorsList.some((g) => g.id === savedGlobalGen))
          ? savedGlobalGen
          : ((sysDefaultGen && window._cachedGeneratorsList.some((g) => g.id === sysDefaultGen)) ? sysDefaultGen : null));

      if (targetGenId) {
        currentGeneratorId = targetGenId;
      } else if (!currentGeneratorId || !window._cachedGeneratorsList.some((g) => g.id === currentGeneratorId)) {
        currentGeneratorId = window._cachedGeneratorsList[0].id;
      }
      sel.value = currentGeneratorId;
      localStorage.setItem('sd_last_generator_id', currentGeneratorId);
      if (facilityId) {
        localStorage.setItem(`sd_last_gen_facility_${facilityId}`, currentGeneratorId);
      }
    }
  } catch (err) {
    console.warn('loadGeneratorsList:', err);
  }
}

document.getElementById('facilitySelect')?.addEventListener('change', async (e) => {
  const targetId = parseInt(e.target.value, 10);
  if (!isAdmin() && currentUser && currentUser.facility_id && targetId !== currentUser.facility_id) {
    showToast("Ви не можете вибрати інший об'єкт, ви закріплені за своїм об'єктом!", 'warning');
    e.target.value = currentUser.facility_id;
    return;
  }
  currentFacilityId = targetId;
  localStorage.setItem('sd_last_facility_id', currentFacilityId);
  currentGeneratorId = null;
  await loadGeneratorsList(currentFacilityId);
  await Promise.all([
    loadAllData(),
    (window.activeTabId === 'tab-admin' && typeof window.renderAdminFacilitiesAndGenerators === 'function')
      ? window.renderAdminFacilitiesAndGenerators(true)
      : Promise.resolve(),
    ((window.activeTabId === 'tab-fuel' || (window.activeTabId === 'tab-admin' && sessionStorage.getItem('sd_admin_subtab') === 'fuel-admin')) && typeof loadFuelData === 'function')
      ? loadFuelData()
      : Promise.resolve()
  ]);
});

document.getElementById('generatorSelect')?.addEventListener('change', async (e) => {
  currentGeneratorId = parseInt(e.target.value, 10);
  localStorage.setItem('sd_last_generator_id', currentGeneratorId);
  if (currentFacilityId) {
    localStorage.setItem(`sd_last_gen_facility_${currentFacilityId}`, currentGeneratorId);
  }
  await loadAllData();
});

// ---------------------------------------------------------------------------
// Delegated Forms: Account Profile, Change Password, Forgot/Reset Password
// ---------------------------------------------------------------------------

window.openForgotPasswordModal = async function () {
  await window.openModal('modalForgotPassword');
  const input = document.getElementById('forgotLoginOrEmail');
  if (input) input.value = '';
  const fb = document.getElementById('forgotPasswordFeedback');
  if (fb) {
    fb.className = 'feedback-box';
    fb.innerText = '';
  }
};

document.addEventListener('submit', async (e) => {
  const form = e.target;
  if (!form || !form.id) return;

  if (form.id === 'accountProfileForm') {
    e.preventDefault();
    const fullName = document.getElementById('profileFullName')?.value.trim();
    const emailRaw = document.getElementById('profileEmail')?.value.trim();
    const emailNotify = document.getElementById('profileEmailNotify')?.checked ?? true;
    const tgNotifyEl = document.getElementById('profileTelegramNotify');
    const tgNotify = tgNotifyEl && !tgNotifyEl.disabled ? Boolean(tgNotifyEl.checked) : Boolean(currentUser?.telegram_notifications_enabled);
    const quietMode = document.getElementById('profileQuietMode')?.checked ?? false;
    const btn = document.getElementById('btnSaveProfile');
    if (!fullName) {
      showToast('ПІБ не може бути порожнім', 'warning');
      return;
    }
    if (btn) btn.disabled = true;
    try {
      const updated = await api('/auth/me', {
        method: 'PUT',
        body: JSON.stringify({
          full_name: fullName,
          email: emailRaw || null,
          email_notifications_enabled: emailNotify,
          telegram_notifications_enabled: tgNotify,
          quiet_mode_outside_work_hours: quietMode
        })
      });
      currentUser = updated;
      if (typeof window.OfflineQueue === 'object') {
        window.OfflineQueue.cachePut('/auth/me', currentUser).catch(() => {});
      }
      window.updateAccountHeaderUI();
      window.syncProfileModalUI(currentUser);
      showToast(
        updated && updated.pending_email
          ? `Дані збережено. Лист для підтвердження надіслано на ${updated.pending_email}.`
          : 'Дані профілю збережено!',
        'success'
      );
    } catch (_) {
    } finally {
      if (btn) btn.disabled = false;
    }
    return;
  }

  if (form.id === 'accountChangePasswordForm') {
    e.preventDefault();
    const curPwd = document.getElementById('profileCurrentPassword')?.value || '';
    const newPwd = document.getElementById('profileNewPassword')?.value || '';
    const cfmPwd = document.getElementById('profileConfirmPassword')?.value || '';
    const btn = document.getElementById('btnChangeMyPassword');
    if (!curPwd) {
      showToast('Введіть поточний пароль', 'warning');
      return;
    }
    if (newPwd.length < 8 || !/[a-zA-Zа-яА-ЯіїєґІЇЄҐ]/.test(newPwd) || !/\d/.test(newPwd)) {
      showToast('Новий пароль має містити мінімум 8 символів, літери та цифри', 'warning');
      return;
    }
    if (newPwd !== cfmPwd) {
      showToast('Підтвердження нового пароля не збігається', 'warning');
      return;
    }
    if (btn) btn.disabled = true;
    try {
      const res = await api('/auth/change-password', {
        method: 'POST',
        body: JSON.stringify({ current_password: curPwd, new_password: newPwd })
      });
      if (res && res.access_token) {
        const rememberMe = localStorage.getItem('sd_remember_me') !== 'false' && (localStorage.getItem('sd_token') !== null || sessionStorage.getItem('sd_token') === null);
        _persistSessionToken(res.access_token, rememberMe);
        if (res.user) currentUser = res.user;
      }
      form.reset();
      showToast('Пароль успішно змінено!', 'success');
    } catch (_) {
    } finally {
      if (btn) btn.disabled = false;
    }
    return;
  }

  if (form.id === 'forgotPasswordForm') {
    e.preventDefault();
    const input = document.getElementById('forgotLoginOrEmail')?.value.trim();
    const btn = document.getElementById('btnSubmitForgotPassword');
    const fb = document.getElementById('forgotPasswordFeedback');

    if (!input) {
      showToast('Будь ласка, введіть логін або email', 'warning');
      return;
    }
    if (btn) {
      btn.disabled = true;
      btn.innerText = 'Надсилання...';
    }
    try {
      const res = await api('/auth/forgot-password', {
        method: 'POST',
        body: JSON.stringify({ login_or_email: input })
      });
      if (fb) {
        fb.className = 'feedback-box success';
        fb.innerText = res.message || 'Якщо користувача знайдено, посилання надіслано на вашу пошту.';
      }
      showToast('Запит прийнято! Перевірте поштову скриньку', 'success');
    } catch (err) {
      if (fb) {
        fb.className = 'feedback-box error';
        fb.innerText = err.message || 'Помилка надсилання запиту';
      }
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.innerText = '✉️ Надіслати посилання';
      }
    }
    return;
  }

  if (form.id === 'resetPasswordForm') {
    e.preventDefault();
    const tokenVal = document.getElementById('resetPasswordToken')?.value.trim();
    const newPwd = document.getElementById('resetPasswordNew')?.value;
    const confirmPwd = document.getElementById('resetPasswordConfirm')?.value;
    const btn = document.getElementById('btnSubmitResetPassword');
    const fb = document.getElementById('resetPasswordFeedback');

    if (!tokenVal) {
      showToast('Введіть токен відновлення', 'warning');
      return;
    }
    if (!newPwd || newPwd.length < 8) {
      showToast('Пароль повинен містити щонайменше 8 символів', 'warning');
      return;
    }
    if (newPwd !== confirmPwd) {
      if (fb) {
        fb.style.display = 'block';
        fb.style.background = 'rgba(239, 68, 68, 0.15)';
        fb.style.border = '1px solid rgba(239, 68, 68, 0.4)';
        fb.style.color = '#f87171';
        fb.innerText = 'Введені паролі не збігаються!';
      }
      return;
    }

    if (btn) {
      btn.disabled = true;
      btn.innerText = 'Збереження...';
    }
    try {
      const res = await api('/auth/reset-password', {
        method: 'POST',
        body: JSON.stringify({ token: tokenVal, new_password: newPwd })
      });
      closeModal('modalResetPassword');
      showToast(res.message || 'Пароль успішно змінено! Увійдіть з новим паролем.', 'success');
      showAuthScreen();
    } catch (err) {
      if (fb) {
        fb.className = 'feedback-box error';
        fb.innerText = err.message || 'Помилка скидання пароля';
      }
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.innerText = '💾 Зберегти новий пароль';
      }
    }
  }
});

// Hard Refresh Application Shell & SW Cache (preserves auth token & offline queue)
window.hardRefreshApp = async function () {
  if (typeof closeAccountMenu === 'function') closeAccountMenu();
  const isNative = !!(
    window.Capacitor &&
    typeof window.Capacitor.isNativePlatform === 'function' &&
    window.Capacitor.isNativePlatform()
  );
  if (isNative) {
    try {
      if (window.ViewLoader?.ensureScript && typeof window.checkForAppUpdates !== 'function') {
        await window.ViewLoader.ensureScript('ota-updater.js');
      }
      if (typeof window.checkForAppUpdates === 'function') {
        await window.checkForAppUpdates({ manual: true });
        return;
      }
    } catch (_) {}
  }
  try {
    if ('caches' in window) {
      const keys = await caches.keys();
      await Promise.all(keys.filter((k) => k.startsWith('sd-gen016-')).map((k) => caches.delete(k)));
    }
    if ('serviceWorker' in navigator) {
      const regs = await navigator.serviceWorker.getRegistrations();
      await Promise.all(regs.map((r) => r.update().catch(() => {})));
    }
  } catch (_) {}
  window.location.reload();
};

// Native Android Hardware/Gesture Back Button Handler
window.__handleNativeBack = function () {
  // 1. Close open slide-over navigation drawer first
  const navDrawer = document.getElementById('navDrawer');
  if (navDrawer && navDrawer.classList.contains('open')) {
    window.toggleNavDrawer(false);
    window._lastNativeBackPressAt = 0;
    return true;
  }

  // 2. Close open top-bar dropdown menus
  const accountDropdown = document.getElementById('accountDropdown');
  if (accountDropdown && accountDropdown.style.display === 'block') {
    window.closeAccountMenu();
    window._lastNativeBackPressAt = 0;
    return true;
  }
  const notificationsDropdown = document.getElementById('notificationsDropdown');
  if (notificationsDropdown && notificationsDropdown.style.display === 'block') {
    if (typeof window.closeNotificationsBell === 'function') {
      window.closeNotificationsBell();
    } else {
      notificationsDropdown.style.display = 'none';
    }
    window._lastNativeBackPressAt = 0;
    return true;
  }
  const trayDropdown = document.getElementById('headerTrayDropdown');
  if (trayDropdown && trayDropdown.style.display === 'block') {
    window.closeHeaderTray();
    window._lastNativeBackPressAt = 0;
    return true;
  }

  // 3. Close top-most open modal (excluding #authOverlay and mandatory OTA gate)
  const topModalId = typeof window.getTopOpenModalId === 'function' ? window.getTopOpenModalId() : null;
  if (topModalId) {
    if (typeof window.closeModal === 'function') {
      window.closeModal(topModalId);
    } else {
      const m = document.getElementById(topModalId);
      if (m) m.style.display = 'none';
    }
    window._lastNativeBackPressAt = 0;
    return true;
  }

  // 4. Navigate back through tab/subtab history when authenticated
  const authOverlay = document.getElementById('authOverlay');
  const isAuthScreen =
    document.body.classList.contains('not-authenticated')
    || (authOverlay && window.getComputedStyle(authOverlay).display !== 'none');
  const mandatoryOtaModal = document.getElementById('modalAppUpdate');
  const isMandatoryOtaOpen = !!(
    mandatoryOtaModal
    && window.getComputedStyle(mandatoryOtaModal).display !== 'none'
    && document.getElementById('otaUpdateCloseBtn')?.style.display === 'none'
  );

  if (!isAuthScreen && !isMandatoryOtaOpen) {
    if (Array.isArray(window._navHistory)) {
      while (window._navHistory.length > 0) {
        const prev = window._navHistory.pop();
        if (!prev || !prev.tab) continue;
        const navBtn = document.querySelector(`.nav-item[data-tab="${prev.tab}"]`);
        if (navBtn && (navBtn.classList.contains('nav-item-disabled') || navBtn.getAttribute('aria-disabled') === 'true')) {
          continue;
        }
        window._lastNativeBackPressAt = 0;
        if (prev.tab === window.activeTabId) {
          if (prev.tab === 'tab-admin' && prev.subtab && typeof window.switchAdminSubtab === 'function') {
            window.switchAdminSubtab(prev.subtab, { pushHistory: false });
            return true;
          }
          if (prev.tab === 'tab-reports' && prev.subtab && typeof window.switchReportSubtab === 'function') {
            window.switchReportSubtab(prev.subtab, { pushHistory: false });
            return true;
          }
          continue;
        }
        if (prev.tab === 'tab-admin' && prev.subtab) {
          sessionStorage.setItem('sd_admin_subtab', prev.subtab);
        }
        if (typeof window.switchTab === 'function') {
          window.switchTab(prev.tab, { pushHistory: false }).then((ok) => {
            if (ok && prev.tab === 'tab-reports' && prev.subtab && typeof window.switchReportSubtab === 'function') {
              window.switchReportSubtab(prev.subtab, { pushHistory: false });
            }
          }).catch(() => {});
          return true;
        }
      }
    }

    if (window.activeTabId && window.activeTabId !== 'tab-dashboard' && typeof window.switchTab === 'function') {
      window._lastNativeBackPressAt = 0;
      window.switchTab('tab-dashboard', { pushHistory: false }).catch(() => {});
      return true;
    }
  }

  // 5. Double-back-to-exit guard on root screen
  const now = Date.now();
  if (now - (window._lastNativeBackPressAt || 0) < 2200) {
    window._lastNativeBackPressAt = 0;
    return false;
  }
  window._lastNativeBackPressAt = now;
  if (typeof showToast === 'function') {
    showToast('Натисніть «Назад» ще раз, щоб вийти з додатка', 'info');
  }
  return true;
};

// ---------------------------------------------------------------------------
// ✈️ Telegram Deep-Link Auth, Variant B Waiting Gate & Profile Linking
// ---------------------------------------------------------------------------
let _tgLoginPollTimer = null;
let _tgLinkPollTimer = null;
let _googleLoginPollTimer = null;
let _googleLinkPollTimer = null;

window.loadAuthProviders = async function () {
  const wrap = document.getElementById('telegramAuthWrap');
  const btnTg = document.getElementById('btnTelegramLogin');
  const btnG = document.getElementById('btnGoogleLogin');
  try {
    const res = await fetch('/api/v1/auth/providers');
    if (!res.ok) return;
    const data = await res.json();
    window.__DEMO_MODE_ENABLED__ = data?.demo_mode_enabled !== false;
    const hasTg = Boolean(data?.telegram_enabled);
    const hasG = Boolean(data?.google_enabled);
    if (btnTg) btnTg.style.display = hasTg ? 'inline-flex' : 'none';
    if (btnG) btnG.style.display = hasG ? 'inline-flex' : 'none';
    if (wrap) wrap.style.display = (hasTg || hasG) ? 'block' : 'none';
  } catch (_) {}
};

window.cancelTelegramLoginFlow = function () {
  if (_tgLoginPollTimer) {
    clearInterval(_tgLoginPollTimer);
    _tgLoginPollTimer = null;
  }
  const waitBox = document.getElementById('telegramAuthWaiting');
  const btn = document.getElementById('btnTelegramLogin');
  if (waitBox) waitBox.style.display = 'none';
  if (btn) btn.disabled = false;
};

window.startTelegramLoginFlow = async function () {
  const btn = document.getElementById('btnTelegramLogin');
  const waitBox = document.getElementById('telegramAuthWaiting');
  const waitText = document.getElementById('telegramAuthWaitingText');
  const reopenLink = document.getElementById('telegramAuthReopenLink');
  const errorBox = document.getElementById('loginError');
  const rememberMe = document.getElementById('loginRememberMe')?.checked ?? true;

  window.cancelTelegramLoginFlow();
  if (errorBox) errorBox.style.display = 'none';
  if (btn) btn.disabled = true;

  try {
    const clientTag = window.Capacitor?.isNativePlatform?.() ? '?client=apk' : '';
    const startRes = await fetch(`/api/v1/auth/telegram/start${clientTag}`, { method: 'POST' });
    const startData = await startRes.json().catch(() => ({}));
    if (!startRes.ok || !startData.session_token || !startData.bot_url) {
      throw new Error(startData.detail || 'Не вдалося розпочати вхід через Telegram');
    }

    if (reopenLink) reopenLink.href = startData.bot_url;
    if (waitText) waitText.textContent = '⏳ Натисніть «✅ Підтвердити вхід» у Telegram-боті...';
    if (waitBox) waitBox.style.display = 'block';

    // Open Telegram bot (works on Web, PWA and Android APK)
    window.open(startData.bot_url, '_blank', 'noopener');

    const sessionToken = startData.session_token;
    const startedAt = Date.now();
    _tgLoginPollTimer = setInterval(async () => {
      if (Date.now() - startedAt > 310000) {
        window.cancelTelegramLoginFlow();
        showToast('Час очікування підтвердження в Telegram вичерпано', 'warning');
        return;
      }
      try {
        const pollResp = await fetch(
          `/api/v1/auth/telegram/poll?token=${encodeURIComponent(sessionToken)}&remember_me=${rememberMe ? 'true' : 'false'}`
        );
        if (!pollResp.ok) return;
        const pollData = await pollResp.json();
        if (pollData.status === 'pending') return;
        window.cancelTelegramLoginFlow();

        if (pollData.status === 'cancelled') {
          showToast('Вхід через Telegram скасовано', 'info');
          return;
        }
        if (pollData.status === 'expired') {
          showToast('Запит на вхід у Telegram застарів. Спробуйте ще раз.', 'warning');
          return;
        }
        if (pollData.status === 'confirmed' && pollData.access_token) {
          _persistSessionToken(pollData.access_token, rememberMe);
          currentUser = pollData.user;
          window.updateAccountHeaderUI();
          hideAuthScreen();
          applyRolePermissionsUI();
          showToast(`Вітаємо, ${currentUser.full_name}!`, 'success');

          if (typeof window.OfflineQueue === 'object') {
            await window.OfflineQueue.ensureUserScope?.(currentUser?.login || currentUser?.id);
            await window.OfflineQueue.cachePut('/auth/me', currentUser);
            await window.OfflineQueue.syncNativeSession?.(token, currentUser?.login || currentUser?.id);
            window.OfflineQueue.updateOfflineUIStatus();
          }
          const isPending = window.checkAndRenderPendingAccessOverlay(currentUser);
          if (!isPending) {
            if (window.ViewLoader?.ensureTab) {
              await window.ViewLoader.ensureTab('tab-dashboard').catch(() => {});
            }
            await Promise.allSettled([
              typeof refreshServerStatus === 'function' ? refreshServerStatus() : Promise.resolve(),
              loadFacilitiesList(true),
              typeof window.loadBellFeed === 'function' ? window.loadBellFeed(false) : Promise.resolve(),
            ]);
            await loadAllData();
          }
        }
      } catch (_) {}
    }, 2000);
  } catch (err) {
    window.cancelTelegramLoginFlow();
    if (errorBox) {
      errorBox.innerText = err.message || 'Помилка входу через Telegram';
      errorBox.style.display = 'block';
    }
  }
};

window.checkAndRenderPendingAccessOverlay = function (userObj) {
  const overlay = document.getElementById('pendingAccessOverlay');
  if (!overlay) return false;
  if (!userObj) {
    overlay.style.display = 'none';
    window.DemoSandbox?.exit?.();
    return false;
  }
  const roles = (userObj.roles || []).map((r) => String(typeof r === 'string' ? r : r?.name || '').toLowerCase());
  const isAdminOrSuper = Boolean(userObj.is_superadmin) || roles.includes('admin') || roles.includes('superadmin');
  const needsFacility = !isAdminOrSuper && (userObj.facility_id === null || userObj.facility_id === undefined);
  if (!needsFacility) {
    overlay.style.display = 'none';
    window.DemoSandbox?.exit?.();
    return false;
  }

  overlay.style.display = 'flex';
  const demoBtn = document.getElementById('btnEnterDemoMode');
  const demoAllowed = window.__DEMO_MODE_ENABLED__ !== false;
  if (demoBtn) {
    demoBtn.style.display = demoAllowed ? 'inline-flex' : 'none';
    demoBtn.textContent = window.DemoSandbox?.isActive?.() ? '🧪 Продовжити в Демо' : '🧪 Демо-режим';
  }
  const infoEl = document.getElementById('pendingAccessUserInfo');
  if (infoEl) {
    const tgPart = userObj.telegram_username ? ` (@${userObj.telegram_username})` : '';
    const demoHint = demoAllowed
      ? '<br><small style="color:var(--text-muted);">Поки чекаєте, можете ознайомитися з системою в ізольованому <b>Демо-режимі</b> (нагадування з\'являтиметься щохвилини).</small>'
      : '';
    infoEl.innerHTML =
      `Вітаємо, <b>${escapeHtml(userObj.full_name || userObj.login)}</b>${escapeHtml(tgPart)}!<br>` +
      `Ваш обліковий запис створено з роллю <b>Спостерігач</b>. Очікуйте, поки адміністратор прив'яже вас до об'єкта або до вашого робочого профілю.${demoHint}`;
  }
  return true;
};

window.checkPendingAccessStatus = async function (btnEl = null) {
  const orig = btnEl?.textContent || '';
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = '⏳ Перевірка...';
  }
  try {
    const freshUser = await api('/auth/me');
    currentUser = freshUser;
    window.updateAccountHeaderUI();
    const stillPending = window.checkAndRenderPendingAccessOverlay(currentUser);
    applyRolePermissionsUI();
    if (stillPending) {
      showToast('Доступ ще очікує підтвердження адміністратором', 'info');
    } else {
      window.DemoSandbox?.exit?.();
      window.invalidateFacilitiesCache?.();
      showToast('Доступ активовано! Завантажуємо реальні дані...', 'success');
      if (window.ViewLoader?.ensureTab) {
        await window.ViewLoader.ensureTab('tab-dashboard').catch(() => {});
      }
      await Promise.allSettled([loadFacilitiesList(true), loadAllData()]);
    }
  } catch (err) {
    showToast(`Не вдалося перевірити статус: ${err.message}`, 'error');
  } finally {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = orig;
    }
  }
};

window.startLinkMyTelegram = async function () {
  if (_tgLinkPollTimer) {
    clearInterval(_tgLinkPollTimer);
    _tgLinkPollTimer = null;
  }
  try {
    const clientTag = window.Capacitor?.isNativePlatform?.() ? '?client=apk' : '';
    const res = await api(`/auth/me/telegram/link-start${clientTag}`, { method: 'POST' });
    if (!res?.bot_url || !res?.session_token) {
      showToast('Telegram-бот не налаштований', 'warning');
      return;
    }
    window.open(res.bot_url, '_blank', 'noopener');
    showToast('Підтвердіть прив\'язку в Telegram-боті...', 'info');
    const startedAt = Date.now();
    _tgLinkPollTimer = setInterval(async () => {
      if (Date.now() - startedAt > 310000) {
        clearInterval(_tgLinkPollTimer);
        _tgLinkPollTimer = null;
        return;
      }
      try {
        const poll = await api(`/auth/me/telegram/link-poll?token=${encodeURIComponent(res.session_token)}`, { suppressToast: true });
        if (poll?.status === 'pending') return;
        clearInterval(_tgLinkPollTimer);
        _tgLinkPollTimer = null;
        if (poll?.status === 'confirmed' && poll.user) {
          currentUser = poll.user;
          window.updateAccountHeaderUI();
          window.syncProfileModalUI(currentUser);
          showToast('✈️ Telegram успішно прив\'язано до вашого профілю!', 'success');
        } else if (poll?.status === 'cancelled') {
          showToast('Прив\'язку Telegram скасовано', 'info');
        }
      } catch (_) {}
    }, 2000);
  } catch (err) {
    showToast(`Помилка прив'язки Telegram: ${err.message}`, 'error');
  }
};

window.unlinkMyTelegram = async function () {
  if (!confirm('Відв\'язати Telegram від вашого облікового запису?')) return;
  try {
    const updated = await api('/auth/me/telegram', { method: 'DELETE' });
    currentUser = updated;
    window.updateAccountHeaderUI();
    window.syncProfileModalUI(currentUser);
    showToast('Telegram відв\'язано', 'success');
  } catch (err) {
    showToast(`Помилка: ${err.message}`, 'error');
  }
};

// ---------------------------------------------------------------------------
// 🔵 Google OAuth 2.0 / OIDC Login & Profile Linking (Web / PWA / Android APK)
// ---------------------------------------------------------------------------
window.cancelGoogleLoginFlow = function () {
  if (_googleLoginPollTimer) {
    clearInterval(_googleLoginPollTimer);
    _googleLoginPollTimer = null;
  }
  const waitBox = document.getElementById('googleAuthWaiting');
  const btn = document.getElementById('btnGoogleLogin');
  if (waitBox) waitBox.style.display = 'none';
  if (btn) btn.disabled = false;
};

window.startGoogleLoginFlow = async function () {
  const btn = document.getElementById('btnGoogleLogin');
  const waitBox = document.getElementById('googleAuthWaiting');
  const waitText = document.getElementById('googleAuthWaitingText');
  const reopenLink = document.getElementById('googleAuthReopenLink');
  const errorBox = document.getElementById('loginError');
  const rememberMe = document.getElementById('loginRememberMe')?.checked ?? true;

  window.cancelGoogleLoginFlow();
  if (errorBox) errorBox.style.display = 'none';
  if (btn) btn.disabled = true;

  try {
    const clientTag = window.Capacitor?.isNativePlatform?.() ? '?client=apk' : '';
    const startRes = await fetch(`/api/v1/auth/google/start${clientTag}`, { method: 'POST' });
    const startData = await startRes.json().catch(() => ({}));
    if (!startRes.ok || !startData.session_token || !startData.auth_url) {
      throw new Error(startData.detail || 'Не вдалося розпочати вхід через Google');
    }

    if (reopenLink) reopenLink.href = startData.auth_url;
    if (waitText) waitText.textContent = '⏳ Оберіть Google-акаунт у відкритому вікні браузера...';
    if (waitBox) waitBox.style.display = 'block';

    // System browser / popup (works on Web, PWA, and Android APK without WebView OAuth block)
    window.open(startData.auth_url, '_blank', 'noopener');

    const sessionToken = startData.session_token;
    const startedAt = Date.now();
    _googleLoginPollTimer = setInterval(async () => {
      if (Date.now() - startedAt > 310000) {
        window.cancelGoogleLoginFlow();
        showToast('Час очікування підтвердження Google вичерпано', 'warning');
        return;
      }
      try {
        const pollResp = await fetch(
          `/api/v1/auth/google/poll?token=${encodeURIComponent(sessionToken)}&remember_me=${rememberMe ? 'true' : 'false'}`
        );
        if (!pollResp.ok) return;
        const pollData = await pollResp.json();
        if (pollData.status === 'pending') return;
        window.cancelGoogleLoginFlow();

        if (pollData.status === 'cancelled') {
          showToast('Вхід через Google скасовано', 'info');
          return;
        }
        if (pollData.status === 'expired') {
          showToast('Запит на вхід через Google застарів. Спробуйте ще раз.', 'warning');
          return;
        }
        if (pollData.status === 'confirmed' && pollData.access_token) {
          _persistSessionToken(pollData.access_token, rememberMe);
          currentUser = pollData.user;
          window.updateAccountHeaderUI();
          hideAuthScreen();
          applyRolePermissionsUI();
          showToast(`Вітаємо, ${currentUser.full_name}!`, 'success');

          if (typeof window.OfflineQueue === 'object') {
            await window.OfflineQueue.ensureUserScope?.(currentUser?.login || currentUser?.id);
            await window.OfflineQueue.cachePut('/auth/me', currentUser);
            await window.OfflineQueue.syncNativeSession?.(token, currentUser?.login || currentUser?.id);
            window.OfflineQueue.updateOfflineUIStatus();
          }
          const isPending = window.checkAndRenderPendingAccessOverlay(currentUser);
          if (!isPending) {
            if (window.ViewLoader?.ensureTab) {
              await window.ViewLoader.ensureTab('tab-dashboard').catch(() => {});
            }
            await Promise.allSettled([
              typeof refreshServerStatus === 'function' ? refreshServerStatus() : Promise.resolve(),
              loadFacilitiesList(true),
              typeof window.loadBellFeed === 'function' ? window.loadBellFeed(false) : Promise.resolve(),
            ]);
            await loadAllData();
          }
        }
      } catch (_) {}
    }, 2000);
  } catch (err) {
    window.cancelGoogleLoginFlow();
    if (errorBox) {
      errorBox.innerText = err.message || 'Помилка входу через Google';
      errorBox.style.display = 'block';
    }
  }
};

window.startLinkMyGoogle = async function () {
  if (_googleLinkPollTimer) {
    clearInterval(_googleLinkPollTimer);
    _googleLinkPollTimer = null;
  }
  try {
    const clientTag = window.Capacitor?.isNativePlatform?.() ? '?client=apk' : '';
    const res = await api(`/auth/me/google/link-start${clientTag}`, { method: 'POST' });
    if (!res?.auth_url || !res?.session_token) {
      showToast('Google OAuth не налаштований адміністратором', 'warning');
      return;
    }
    window.open(res.auth_url, '_blank', 'noopener');
    showToast('Підтвердіть прив\'язку Google у відкритому вікні...', 'info');
    const startedAt = Date.now();
    _googleLinkPollTimer = setInterval(async () => {
      if (Date.now() - startedAt > 310000) {
        clearInterval(_googleLinkPollTimer);
        _googleLinkPollTimer = null;
        return;
      }
      try {
        const poll = await api(`/auth/me/google/link-poll?token=${encodeURIComponent(res.session_token)}`, { suppressToast: true });
        if (poll?.status === 'pending') return;
        clearInterval(_googleLinkPollTimer);
        _googleLinkPollTimer = null;
        if (poll?.status === 'confirmed' && poll.user) {
          currentUser = poll.user;
          window.updateAccountHeaderUI();
          window.syncProfileModalUI(currentUser);
          showToast('🔵 Google-акаунт успішно прив\'язано до вашого профілю!', 'success');
        } else if (poll?.status === 'cancelled') {
          showToast('Прив\'язку Google скасовано', 'info');
        }
      } catch (_) {}
    }, 2000);
  } catch (err) {
    showToast(`Помилка прив'язки Google: ${err.message}`, 'error');
  }
};

window.unlinkMyGoogle = async function () {
  if (!confirm('Відв\'язати Google-акаунт від вашого облікового запису?')) return;
  try {
    const updated = await api('/auth/me/google', { method: 'DELETE' });
    currentUser = updated;
    window.updateAccountHeaderUI();
    window.syncProfileModalUI(currentUser);
    showToast('Google-акаунт відв\'язано', 'success');
  } catch (err) {
    showToast(`Помилка: ${err.message}`, 'error');
  }
};

// ---------------------------------------------------------------------------
// About App & Technical Diagnostics Modal
// ---------------------------------------------------------------------------
window._lastAboutDiagnosticsText = '';

function _detectWebAssetVersion() {
  try {
    const s = document.querySelector('script[src*="/frontend/js/core.js"]');
    const m = s && s.getAttribute('src')?.match(/[?&]v=([^&]+)/);
    if (m && m[1]) return decodeURIComponent(m[1]);
  } catch (_) {}
  return '';
}

function _parseUaFallback(ua) {
  const res = { os: '', device: '', browser: '' };
  if (!ua) return res;
  const androidMatch = ua.match(/Android\s+([0-9.]+)/i);
  if (androidMatch) {
    res.os = `Android ${androidMatch[1]}`;
  } else if (/Windows NT/i.test(ua)) {
    res.os = 'Windows';
  } else if (/iPhone|iPad|iOS/i.test(ua)) {
    res.os = 'iOS';
  } else if (/Mac OS X/i.test(ua)) {
    res.os = 'macOS';
  } else if (/Linux/i.test(ua)) {
    res.os = 'Linux';
  }
  const chromeMatch = ua.match(/Chrome\/([0-9.]+)/i);
  if (chromeMatch) res.browser = `Chromium ${chromeMatch[1]}`;
  const sdkMatch = ua.match(/SDK\s+(\d+)/i);
  if (sdkMatch && res.os) res.os += ` (SDK ${sdkMatch[1]})`;
  return res;
}

window.refreshAboutAppModal = async function () {
  const versionChip = document.getElementById('aboutAppVersionChip');
  const subtitleEl = document.getElementById('aboutAppSubtitle');
  const webOtaChip = document.getElementById('aboutAppWebOtaChip');
  const sourceChip = document.getElementById('aboutAppSourceChip');
  const techGrid = document.getElementById('aboutAppTechGrid');
  const updateBtn = document.getElementById('aboutAppCheckUpdateBtn');
  if (!techGrid) return;

  const isNative = Boolean(window.Capacitor && typeof window.Capacitor.isNativePlatform === 'function' && window.Capacitor.isNativePlatform());
  const isStandalonePwa = Boolean(window.matchMedia?.('(display-mode: standalone)')?.matches || window.navigator?.standalone);
  const webAssetVer = _detectWebAssetVersion();

  let nativeInfo = null;
  if (isNative && window.Capacitor?.Plugins?.OtaUpdater) {
    const plugin = window.Capacitor.Plugins.OtaUpdater;
    try {
      if (typeof plugin.getAppDiagnostics === 'function') {
        nativeInfo = await plugin.getAppDiagnostics();
      } else if (typeof plugin.getAppInfo === 'function') {
        nativeInfo = await plugin.getAppInfo();
      }
    } catch (_) {
      try {
        if (typeof plugin.getAppInfo === 'function') {
          nativeInfo = await plugin.getAppInfo();
        }
      } catch (__) {}
    }
  }

  let serverVersion = '';
  try {
    const r = await fetch('/api/version', { cache: 'no-store' });
    if (r.ok) {
      const data = await r.json();
      serverVersion = data?.version || '';
    }
  } catch (_) {}

  const effectiveVer = (nativeInfo && nativeInfo.versionName) || webAssetVer || serverVersion || '—';
  const buildCode = nativeInfo?.nativeVersionCode || nativeInfo?.versionCode || null;
  const webBuild = nativeInfo?.webBuild || null;

  if (versionChip) {
    versionChip.textContent = buildCode ? `v${effectiveVer} (${buildCode})` : `v${effectiveVer}`;
  }
  if (subtitleEl) {
    subtitleEl.textContent = isNative
      ? 'Service Desk Генератора · Android APK'
      : (isStandalonePwa ? 'Service Desk Генератора · PWA' : 'Service Desk Генератора · Web');
  }
  if (webOtaChip) {
    if (isNative && webBuild) {
      webOtaChip.style.display = 'inline-flex';
      webOtaChip.textContent = nativeInfo?.isWebOtaActive ? `Web-OTA #${webBuild}` : `Вбудований Web #${webBuild}`;
    } else {
      webOtaChip.style.display = 'none';
    }
  }

  let sourceLabel = isStandalonePwa ? 'Встановлений PWA' : 'Веб-браузер';
  if (isNative) {
    if (nativeInfo?.installSourceLabel) {
      sourceLabel = nativeInfo.installSourceLabel;
    } else {
      sourceLabel = 'Офіційна сторінка сервісу (sdgen.pp.ua)';
    }
  }
  if (sourceChip) {
    sourceChip.textContent = sourceLabel;
  }
  if (updateBtn) {
    updateBtn.style.display = isNative ? 'inline-flex' : 'none';
  }

  const uaFallback = _parseUaFallback(navigator.userAgent || '');
  const deviceStr = nativeInfo && (nativeInfo.deviceManufacturer || nativeInfo.deviceModel)
    ? `${nativeInfo.deviceManufacturer || ''} ${nativeInfo.deviceModel || ''}`.trim()
    : (uaFallback.device || (navigator.platform || '—'));
  const osStr = nativeInfo && nativeInfo.androidVersion
    ? `Android ${nativeInfo.androidVersion}${nativeInfo.sdkInt ? ` (API ${nativeInfo.sdkInt})` : ''}`
    : (uaFallback.os || '—');
  const wvStr = (nativeInfo && nativeInfo.webviewVersion)
    ? `WebView ${nativeInfo.webviewVersion}`
    : (uaFallback.browser || '—');
  const screenStr = `${window.innerWidth}×${window.innerHeight} @ ${(window.devicePixelRatio || 1).toFixed(2)}x`;
  const serverOrigin = typeof window.getApiBaseUrl === 'function'
    ? (window.getApiBaseUrl() || window.location.origin)
    : window.location.origin;
  const pushState = isNative
    ? 'Android FCM'
    : (('Notification' in window) ? `Web Push (${Notification.permission})` : 'Не підтримується');

  const rows = [
    ['Версія додатка', buildCode ? `v${effectiveVer} (build ${buildCode})` : `v${effectiveVer}`],
    ['Версія сервера', serverVersion ? `v${serverVersion}` : (webAssetVer ? `v${webAssetVer}` : '—')],
    ['Джерело', sourceLabel],
  ];
  if (isNative && nativeInfo?.packageName) {
    rows.push(['Пакет (ID)', `${nativeInfo.packageName}${nativeInfo.buildType ? ` (${nativeInfo.buildType})` : ''}`]);
  }
  if (isNative && webBuild) {
    rows.push(['Web-OTA бандл', `#${webBuild} (${nativeInfo.isWebOtaActive ? 'OTA активний' : 'базовий APK'})`]);
  }
  rows.push(['Пристрій', deviceStr]);
  rows.push(['ОС / SDK', osStr]);
  if (nativeInfo?.securityPatch) {
    rows.push(['Патч безпеки', nativeInfo.securityPatch]);
  }
  if (nativeInfo?.abi) {
    rows.push(['Архітектура CPU', nativeInfo.abi]);
  }
  rows.push(['Рушій / WebView', wvStr]);
  rows.push(['Екран', screenStr]);
  rows.push(['Сервер', serverOrigin]);
  rows.push(['Мережа / Push', `${navigator.onLine === false ? 'Офлайн' : 'Онлайн'} · ${pushState}`]);

  techGrid.innerHTML = '';
  const plainLines = ['=== SD-GEN016 Diagnostics ==='];
  rows.forEach(([k, v]) => {
    const row = document.createElement('div');
    row.className = 'about-tech-row';
    const keyEl = document.createElement('span');
    keyEl.className = 'about-tech-key';
    keyEl.textContent = k;
    const valEl = document.createElement('span');
    valEl.className = 'about-tech-val';
    valEl.textContent = String(v || '—');
    row.appendChild(keyEl);
    row.appendChild(valEl);
    techGrid.appendChild(row);
    plainLines.push(`${k}: ${v || '—'}`);
  });
  window._lastAboutDiagnosticsText = plainLines.join('\n');
};

window.copyAboutAppDiagnostics = async function () {
  const text = window._lastAboutDiagnosticsText || '';
  if (!text) return;
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      await navigator.clipboard.writeText(text);
    } else {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
    }
    showToast('Технічні дані скопійовано', 'success');
  } catch (_) {
    showToast('Не вдалося скопіювати дані', 'warning');
  }
};

window.triggerAboutAppUpdateCheck = async function () {
  try {
    if (window.ViewLoader?.ensureScript && typeof window.checkForAppUpdates !== 'function') {
      await window.ViewLoader.ensureScript('ota-updater.js');
    }
    if (typeof window.checkForAppUpdates === 'function') {
      closeModal('modalAboutApp');
      await window.checkForAppUpdates({ manual: true });
    } else {
      showToast('Перевірка оновлень доступна в Android APK', 'info');
    }
  } catch (err) {
    showToast(`Помилка перевірки оновлень: ${err.message}`, 'error');
  }
};

// Admin: Users Management, Avatars, Activity Analytics & External Account Linking
let allUsersCache = [];

function renderManagedUserAvatarPreview(user) {
  const imgEl = document.getElementById('editUserAvatarImg');
  const initEl = document.getElementById('editUserAvatarInitials');
  const circleEl = document.getElementById('editUserAvatarCircle');
  const delBtn = document.getElementById('btnDeleteManagedAvatar');
  const fileIn = document.getElementById('editUserAvatarInput');
  if (fileIn) fileIn.value = '';
  if (!circleEl || !imgEl || !initEl) return;

  const displayName = user?.full_name || user?.login || '--';
  const initials = typeof window.getUserInitials === 'function' ? window.getUserInitials(displayName) : displayName.slice(0, 2).toUpperCase();
  const grad = typeof window.getAvatarGradient === 'function' ? window.getAvatarGradient(user?.login || displayName) : '';
  if (grad) circleEl.style.background = grad;

  if (user?.avatar_url) {
    const bustUrl = `${user.avatar_url}${user.avatar_url.includes('?') ? '&' : '?'}t=${Date.now()}`;
    if (typeof window.loadAuthenticatedImage === 'function') {
      window.loadAuthenticatedImage(imgEl, bustUrl, {
        forceRefresh: true,
        onLoad: () => {
          imgEl.style.display = 'block';
          initEl.style.display = 'none';
        },
        onError: () => {
          imgEl.style.display = 'none';
          initEl.textContent = initials;
          initEl.style.display = 'flex';
        },
      });
    } else {
      imgEl.src = bustUrl;
      imgEl.style.display = 'block';
      initEl.style.display = 'none';
    }
    if (delBtn) delBtn.style.display = 'inline-flex';
  } else {
    imgEl.style.display = 'none';
    imgEl.removeAttribute('src');
    initEl.textContent = initials;
    initEl.style.display = 'flex';
    if (delBtn) delBtn.style.display = 'none';
  }
}

window.uploadManagedUserAvatar = async function (inputEl) {
  const file = inputEl?.files?.[0];
  if (!file) return;
  const uid = parseInt(document.getElementById('editUserId')?.value || '0', 10);
  if (!uid) return;
  if (file.size > 5 * 1024 * 1024) {
    showToast('Розмір зображення не повинен перевищувати 5 МБ', 'warning');
    inputEl.value = '';
    return;
  }
  try {
    const fd = new FormData();
    fd.append('file', file);
    const updated = await window.apiUpload(`/users/${uid}/avatar`, fd);
    const idx = allUsersCache.findIndex((u) => Number(u.id) === uid);
    if (idx >= 0) allUsersCache[idx] = { ...allUsersCache[idx], ...updated };
    renderManagedUserAvatarPreview(updated);
    if (currentUser && Number(currentUser.id) === uid) {
      currentUser.avatar_url = updated.avatar_url || null;
      window.updateAccountHeaderUI?.();
    }
    showToast('Аватар користувача оновлено', 'success');
    loadUsersData();
  } catch (err) {
    showToast(err.message || 'Помилка завантаження аватара', 'error');
  } finally {
    inputEl.value = '';
  }
};

window.deleteManagedUserAvatar = async function () {
  const uid = parseInt(document.getElementById('editUserId')?.value || '0', 10);
  if (!uid) return;
  try {
    const updated = await api(`/users/${uid}/avatar`, { method: 'DELETE' });
    const idx = allUsersCache.findIndex((u) => Number(u.id) === uid);
    if (idx >= 0) allUsersCache[idx] = { ...allUsersCache[idx], avatar_url: null };
    renderManagedUserAvatarPreview(updated || { ...allUsersCache[idx], avatar_url: null });
    if (currentUser && Number(currentUser.id) === uid) {
      currentUser.avatar_url = null;
      window.updateAccountHeaderUI?.();
    }
    showToast('Аватар користувача видалено', 'info');
    loadUsersData();
  } catch (err) {
    showToast(err.message || 'Помилка видалення аватара', 'error');
  }
};

async function loadUsersData() {
  try {
    const users = await api('/users');
    allUsersCache = users || [];
    const tbody = document.querySelector('#usersTable tbody');
    if (!tbody) return;
    const canManage = isSuperAdmin();

    tbody.innerHTML = allUsersCache.map((u) => {
      const rolesUa = (u.roles || []).map((r) => ROLE_MAP_UA[r.name] || r.name).join(', ') || '-';
      const isSuper = u.is_superadmin;
      const facName = u.facility ? u.facility.name : (u.facility_id ? `Об'єкт #${u.facility_id}` : 'Всі об\'єкти');
      const initials = typeof window.getUserInitials === 'function' ? window.getUserInitials(u.full_name || u.login) : String(u.login || '--').slice(0, 2).toUpperCase();
      const grad = typeof window.getAvatarGradient === 'function' ? window.getAvatarGradient(u.login || u.full_name) : 'linear-gradient(135deg,#3b82f6,#1d4ed8)';
      const avatarFallback = `<span style="width:28px;height:28px;border-radius:50%;background:${grad};color:#fff;font-size:0.72rem;font-weight:700;display:inline-flex;align-items:center;justify-content:center;flex-shrink:0;">${escapeHtml(initials)}</span>`;
      const isCrossOriginApk = !!(typeof window.getApiBaseUrl === 'function' && window.getApiBaseUrl());
      const avatarChip = u.avatar_url
        ? `<span style="position:relative;display:inline-flex;width:28px;height:28px;flex-shrink:0;"><img ${isCrossOriginApk ? `data-auth-img="${escapeHtml(u.avatar_url)}"` : `src="${escapeHtml(u.avatar_url)}"`} alt="" data-csp-img-error="hideShowNext" style="width:28px;height:28px;border-radius:50%;object-fit:cover;border:1px solid rgba(255,255,255,0.2);${isCrossOriginApk ? 'display:none;' : ''}"><span style="display:${isCrossOriginApk ? 'inline-flex' : 'none'};width:28px;height:28px;border-radius:50%;background:${grad};color:#fff;font-size:0.72rem;font-weight:700;align-items:center;justify-content:center;">${escapeHtml(initials)}</span></span>`
        : avatarFallback;

      const canViewAnalytics =
        canManage ||
        (!isSuper && currentUser?.facility_id != null && Number(u.facility_id) === Number(currentUser.facility_id));
      const analyticsBtn = canViewAnalytics
        ? `<button type="button" class="btn-action" style="padding: 0.25rem 0.5rem; min-height: auto; font-size: 0.8rem; border-color: rgba(56,189,248,0.45);" data-csp-click="openUserAnalyticsModal" data-csp-arg="${Number(u.id)}" title="Аналітика активності користувача (входи, IP, пристрої, дії)">📊</button>`
        : '';

      const isExternal = Boolean(u.telegram_id || u.google_sub || u.auth_provider);
      const isPendingExt = !isSuper && isExternal && (u.facility_id === null || u.facility_id === undefined);
      const canLinkExternal = !isSuper && isExternal && (
        canManage ||
        (hasPermission('users:manage') && (u.facility_id === null || u.facility_id === undefined || Number(u.facility_id) === Number(currentUser?.facility_id)))
      );
      const linkBtn = canLinkExternal
        ? `<button type="button" class="btn-action" style="padding: 0.25rem 0.5rem; min-height: auto; font-size: 0.8rem; border-color: rgba(34,197,94,0.5); color: #4ade80;" data-csp-click="openLinkExternalUserModal" data-csp-arg="${Number(u.id)}" title="Прив'язати до існуючого акаунта або призначити об'єкт і роль">🔗</button>`
        : '';
      const canUnlink = !isSuper && (canManage || (hasPermission('users:manage') && (u.facility_id === null || u.facility_id === undefined || Number(u.facility_id) === Number(currentUser?.facility_id))));
      const unlinkTgBtn = (canUnlink && u.telegram_id)
        ? `<button type="button" class="btn-action" style="padding: 0.25rem 0.5rem; min-height: auto; font-size: 0.8rem; border-color: rgba(239,68,68,0.45); color: #f87171;" data-csp-click="adminUnlinkTelegram" data-csp-arg="${Number(u.id)}" title="Відв'язати Telegram">✕TG</button>`
        : '';
      const unlinkGoogleBtn = (canUnlink && u.google_sub)
        ? `<button type="button" class="btn-action" style="padding: 0.25rem 0.5rem; min-height: auto; font-size: 0.8rem; border-color: rgba(239,68,68,0.45); color: #f87171;" data-csp-click="adminUnlinkGoogle" data-csp-arg="${Number(u.id)}" title="Відв'язати Google">✕G</button>`
        : '';

      let actionsHtml = '';
      if (isSuper) {
        actionsHtml = `
          <div style="display: flex; gap: 0.35rem; align-items: center; flex-wrap: wrap;">
            ${analyticsBtn}
            <span class="badge" style="background: rgba(168, 85, 247, 0.2); color: #c084fc; border: 1px solid rgba(168, 85, 247, 0.4); font-size: 0.75rem;">⭐ Головний адмін (захищено)</span>
          </div>
        `;
      } else if (canManage) {
        actionsHtml = `
          <div style="display: flex; gap: 0.35rem; align-items: center; flex-wrap: wrap;">
            ${analyticsBtn}
            ${linkBtn}
            ${unlinkTgBtn}
            ${unlinkGoogleBtn}
            <button type="button" class="btn-action" style="padding: 0.25rem 0.5rem; min-height: auto; font-size: 0.8rem;" data-csp-click="openEditUserModal" data-csp-arg="${Number(u.id)}" title="Редагувати користувача (ПІБ, логін, email, роль, статус)">✏️</button>
            <button type="button" class="btn-action" style="padding: 0.25rem 0.5rem; min-height: auto; font-size: 0.8rem;" data-csp-click="openResetPasswordModal" data-csp-arg="${Number(u.id)}" title="Встановити новий пароль">🔑</button>
            <button type="button" class="btn-action" style="padding: 0.25rem 0.5rem; min-height: auto; font-size: 0.8rem; color: #ef4444;" data-csp-click="openDeleteUserModal" data-csp-arg="${Number(u.id)}" title="Видалити користувача">🗑️</button>
          </div>
        `;
      } else if (analyticsBtn || linkBtn || unlinkTgBtn || unlinkGoogleBtn) {
        actionsHtml = `<div style="display: flex; gap: 0.35rem; align-items: center; flex-wrap: wrap;">${analyticsBtn}${linkBtn}${unlinkTgBtn}${unlinkGoogleBtn}</div>`;
      } else {
        actionsHtml = `<span style="color: var(--text-muted); font-size: 0.75rem;">Тільки Суперадмін 🔒</span>`;
      }

      const tgTitle = u.telegram_username ? `Telegram: @${u.telegram_username}` : 'Telegram прив\'язано';
      const tgChip = u.telegram_id
        ? `<span title="${escapeHtml(tgTitle)}" aria-label="${escapeHtml(tgTitle)}" style="display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;border-radius:50%;background:#229ED9;color:#fff;vertical-align:middle;flex-shrink:0;"><svg width="11" height="11" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M9.78 18.65l.28-4.23 7.68-6.92c.34-.31-.07-.46-.52-.19L7.74 13.3 3.64 12c-.88-.25-.89-.86.2-1.3l15.97-6.16c.73-.33 1.43.18 1.15 1.3l-2.72 12.81c-.19.91-.74 1.13-1.5.71L12.6 16.3l-1.99 1.93c-.23.23-.42.42-.83.42z"/></svg></span>`
        : '';
      const googleChip = u.google_sub
        ? `<span title="Google прив'язано" aria-label="Google прив'язано" style="display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;border-radius:50%;background:#fff;border:1px solid rgba(148,163,184,0.45);vertical-align:middle;flex-shrink:0;"><svg width="11" height="11" viewBox="0 0 48 48" aria-hidden="true"><path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z"/><path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z"/><path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z"/><path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z"/></svg></span>`
        : '';
      const pendingChip = isPendingExt
        ? `<span class="badge" style="background: rgba(245,158,11,0.18); color: #fbbf24; border: 1px solid rgba(245,158,11,0.45); font-size: 0.68rem; display: inline-block; margin-top: 0.15rem;">⏳ Очікує об'єкта</span>`
        : '';
      const lastLoginHint = u.last_login_at
        ? `<small style="display:block;color:var(--text-muted);font-size:0.71rem;font-weight:400;">Вхід: ${escapeHtml(formatDateTime(u.last_login_at))}</small>`
        : '';

      return `
        <tr>
          <td>#${Number(u.id)}</td>
          <td><div style="display:flex;align-items:center;gap:0.5rem;">${avatarChip}<div><div style="display:inline-flex;align-items:center;gap:0.32rem;flex-wrap:wrap;"><b>${escapeHtml(u.login)}</b>${tgChip}${googleChip}</div>${lastLoginHint}${pendingChip}</div></div></td>
          <td>${escapeHtml(u.full_name)}</td>
          <td>${escapeHtml(u.email || '-')}</td>
          <td><span class="badge ${u.is_active ? 'badge-running' : 'badge-faulty'}">${u.is_active ? 'Активний' : 'Заблокований'}</span></td>
          <td>${escapeHtml(rolesUa)} <small style="display:block;color:var(--text-muted);font-size:0.75rem;">🏢 ${escapeHtml(facName)}</small></td>
          <td>${actionsHtml}</td>
        </tr>
      `;
    }).join('');
    if (typeof window.loadAuthenticatedImage === 'function') {
      tbody.querySelectorAll('img[data-auth-img]').forEach((imgEl) => {
        const url = imgEl.getAttribute('data-auth-img');
        const fallback = imgEl.nextElementSibling;
        window.loadAuthenticatedImage(imgEl, url, {
          onLoad: () => {
            imgEl.style.display = 'block';
            if (fallback) fallback.style.display = 'none';
          },
          onError: () => {
            imgEl.style.display = 'none';
            if (fallback) fallback.style.display = 'inline-flex';
          },
        });
      });
    }
  } catch (_) {}
}

// User Create Form Submit (delegated for lazy modal DOM)
document.addEventListener('submit', async (e) => {
  if (!e.target || e.target.id !== 'userCreateForm') return;
  e.preventDefault();
  if (!isSuperAdmin()) {
    showToast('Створення користувачів доступне лише Головному Суперадміністратору 🔒', 'warning');
    return;
  }
  const loginVal = document.getElementById('newLogin').value.trim();
  const fullNameVal = document.getElementById('newName').value.trim();
  const emailVal = document.getElementById('newEmail').value.trim() || null;
  const passVal = document.getElementById('newPassword').value;

  if (!/^[a-zA-Z0-9_.\-]{3,50}$/.test(loginVal)) {
    showToast("Логін повинен містити 3–50 символів (латинські літери, цифри, '_', '.', '-')", 'error');
    return;
  }
  if (passVal.length < 8 || !/[a-zA-Zа-яА-ЯіїєґІЇЄҐ]/.test(passVal) || !/\d/.test(passVal)) {
    showToast('Пароль повинен містити щонайменше 8 символів, літери та цифри', 'error');
    return;
  }

  const facVal = parseInt(document.getElementById('newUserFacility')?.value || '0', 10) || null;
  const body = {
    login: loginVal,
    full_name: fullNameVal,
    email: emailVal,
    password: passVal,
    facility_id: facVal,
    role_ids: [parseInt(document.getElementById('newUserRole').value, 10)]
  };

  try {
    await api('/users', { method: 'POST', body: JSON.stringify(body) });
    closeModal('modalUserCreate');
    showToast('Користувача успішно створено!', 'success');
    loadUsersData();
  } catch (_) {}
});

// Edit User Modal & Form
window.openEditUserModal = async function(id) {
  if (!isSuperAdmin()) {
    showToast('Редагування користувачів доступне лише Головному Суперадміністратору 🔒', 'warning');
    return;
  }
  const u = allUsersCache.find((user) => Number(user.id) === Number(id));
  if (!u) {
    showToast('Користувача не знайдено', 'error');
    return;
  }
  if (u.is_superadmin) {
    showToast('Редагування облікового запису головного суперадміністратора заборонено', 'warning');
    return;
  }

  await window.ViewLoader?.ensureModal('modalUserEdit');
  if (typeof window.populateCachedFacilitySelects === 'function') {
    await window.populateCachedFacilitySelects();
  }

  document.getElementById('editUserId').value = u.id;
  document.getElementById('editUserLogin').value = u.login;
  document.getElementById('editUserName').value = u.full_name;
  document.getElementById('editUserEmail').value = u.email || '';
  document.getElementById('editUserActive').checked = Boolean(u.is_active);
  const userFacSelect = document.getElementById('editUserFacility');
  if (userFacSelect) {
    userFacSelect.value = u.facility_id ? String(u.facility_id) : '';
  }
  document.getElementById('editUserPassword').value = '';

  const roleSelect = document.getElementById('editUserRole');
  if (roleSelect) {
    const primaryRole = (u.roles && u.roles[0]) ? u.roles[0].name.toLowerCase() : '';
    if (primaryRole === 'admin') roleSelect.value = '2';
    else if (primaryRole === 'viewer') roleSelect.value = '4';
    else roleSelect.value = '3';
  }

  renderManagedUserAvatarPreview(u);
  await openModal('modalUserEdit');
};

document.addEventListener('submit', async (e) => {
  if (!e.target || e.target.id !== 'userEditForm') return;
  e.preventDefault();
  if (!isSuperAdmin()) {
    showToast('Дія доступна лише Головному Суперадміністратору 🔒', 'warning');
    return;
  }
  const userId = parseInt(document.getElementById('editUserId').value);
  const loginVal = document.getElementById('editUserLogin').value.trim();
  const nameVal = document.getElementById('editUserName').value.trim();
  const emailVal = document.getElementById('editUserEmail').value.trim() || null;
  const roleVal = parseInt(document.getElementById('editUserRole').value);
  const activeVal = document.getElementById('editUserActive').checked;
  const passVal = document.getElementById('editUserPassword').value;
  const facVal = parseInt(document.getElementById('editUserFacility')?.value || '0', 10) || null;

  if (!/^[a-zA-Z0-9_.\-]{3,50}$/.test(loginVal)) {
    showToast("Логін повинен містити 3–50 символів (латинські літери, цифри, '_', '.', '-')", 'error');
    return;
  }
  if (!nameVal) {
    showToast("ПІБ є обов'язковим", 'error');
    return;
  }
  if (passVal && (passVal.length < 8 || !/[a-zA-Zа-яА-ЯіїєґІЇЄҐ]/.test(passVal) || !/\d/.test(passVal))) {
    showToast('Новий пароль повинен містити щонайменше 8 символів, літери та цифри', 'error');
    return;
  }

  const payload = {
    login: loginVal,
    full_name: nameVal,
    email: emailVal,
    facility_id: facVal,
    role_ids: [roleVal],
    is_active: activeVal
  };
  if (passVal) {
    payload.password = passVal;
  }

  try {
    await api(`/users/${userId}`, {
      method: 'PUT',
      body: JSON.stringify(payload)
    });
    closeModal('modalUserEdit');
    showToast('Дані користувача успішно оновлено!', 'success');
    loadUsersData();
  } catch (_) {}
});

// Reset Password Modal & Form
window.openResetPasswordModal = async function(id) {
  if (!isSuperAdmin()) {
    showToast('Скидання паролів доступне лише Головному Суперадміністратору 🔒', 'warning');
    return;
  }
  const u = allUsersCache.find((user) => Number(user.id) === Number(id));
  if (!u) {
    showToast('Користувача не знайдено', 'error');
    return;
  }
  if (u.is_superadmin) {
    showToast('Скидання пароля головного суперадміністратора заборонено', 'warning');
    return;
  }

  await window.ViewLoader?.ensureModal('modalUserResetPassword');
  document.getElementById('resetUserId').value = u.id;
  document.getElementById('resetUserDisplayLogin').innerText = u.login;
  document.getElementById('resetUserDisplayName').innerText = u.full_name;
  document.getElementById('resetNewPassword').value = '';
  document.getElementById('resetConfirmPassword').value = '';

  await openModal('modalUserResetPassword');
};

document.addEventListener('submit', async (e) => {
  if (!e.target || e.target.id !== 'userResetPasswordForm') return;
  e.preventDefault();
  if (!isSuperAdmin()) {
    showToast('Дія доступна лише Головному Суперадміністратору 🔒', 'warning');
    return;
  }
  const userId = parseInt(document.getElementById('resetUserId').value);
  const p1 = document.getElementById('resetNewPassword').value;
  const p2 = document.getElementById('resetConfirmPassword').value;

  if (p1 !== p2) {
    showToast('Введені паролі не збігаються', 'error');
    return;
  }
  if (p1.length < 8 || !/[a-zA-Zа-яА-ЯіїєґІЇЄҐ]/.test(p1) || !/\d/.test(p1)) {
    showToast('Пароль повинен містити щонайменше 8 символів, літери та цифри', 'error');
    return;
  }

  try {
    const res = await api(`/users/${userId}/reset-password`, {
      method: 'POST',
      body: JSON.stringify({ new_password: p1 })
    });
    closeModal('modalUserResetPassword');
    showToast(res.message || 'Пароль успішно змінено!', 'success');
  } catch (_) {}
});

// Delete User Modal
window.openDeleteUserModal = async function(id) {
  if (!isSuperAdmin()) {
    showToast('Видалення користувачів доступне лише Головному Суперадміністратору 🔒', 'warning');
    return;
  }
  const u = allUsersCache.find((user) => Number(user.id) === Number(id));
  if (!u) {
    showToast('Користувача не знайдено', 'error');
    return;
  }
  if (u.is_superadmin) {
    showToast('Видалення головного суперадміністратора заборонено', 'warning');
    return;
  }

  await window.ViewLoader?.ensureModal('modalUserDelete');
  document.getElementById('deleteUserId').value = u.id;
  document.getElementById('deleteUserDisplayLogin').innerText = u.login;
  document.getElementById('deleteUserDisplayName').innerText = u.full_name;

  await openModal('modalUserDelete');
};

document.addEventListener('click', async (e) => {
  if (!e.target || e.target.id !== 'confirmDeleteUserBtn') return;
  if (!isSuperAdmin()) {
    showToast('Дія доступна лише Головному Суперадміністратору 🔒', 'warning');
    return;
  }
  const userId = parseInt(document.getElementById('deleteUserId')?.value || '0', 10);
  if (!userId) return;

  try {
    const res = await api(`/users/${userId}`, { method: 'DELETE' });
    closeModal('modalUserDelete');
    showToast(res.message || 'Користувача успішно видалено!', 'success');
    loadUsersData();
  } catch (_) {}
});

// ---------------------------------------------------------------------------
// 📊 Per-User Activity Analytics Modal (SuperAdmin: all, Admin: own facility)
// ---------------------------------------------------------------------------
const _UA_ACTION_LABELS = {
  AUTH_LOGIN_SUCCESS: '🟢 Успішний вхід',
  AUTH_LOGIN_FAILED: '🔴 Невдала спроба входу',
  AUTH_LOGIN_LOCKED: '⛔ Тимчасове блокування входу',
  AUTH_LOGIN_BLOCKED: '⛔ Вхід у заблокований акаунт',
  AUTH_LOGOUT: '🚪 Вихід із системи',
  AUTH_SELF_REGISTRATION_BLOCKED: '🛡️ Блокування самореєстрації',
  PASSWORD_CHANGED: '🔑 Зміна власного пароля',
  PROFILE_UPDATED: '✏️ Оновлення профілю',
  AVATAR_UPDATED: '🖼️ Оновлення аватара',
  AVATAR_DELETED: '🗑️ Видалення аватара',
  TELEGRAM_LINKED: '✈️ Прив\'язка Telegram',
  TELEGRAM_UNLINKED: '🔓 Відв\'язка Telegram',
  GOOGLE_LINKED: '🔵 Прив\'язка Google',
  GOOGLE_UNLINKED: '🔓 Відв\'язка Google',
  USER_SELF_REGISTERED_TELEGRAM: '✈️ Самореєстрація через Telegram',
  USER_SELF_REGISTERED_GOOGLE: '🔵 Самореєстрація через Google',
  USER_CREATED: '👤 Створення користувача',
  USER_UPDATED: '✏️ Оновлення користувача',
  USER_DELETED: '🗑️ Видалення користувача',
  USER_LINKED_EXTERNAL: '🔗 Прив\'язка зовнішнього акаунта',
  FACILITY_CREATED: '🏢 Створення об\'єкта',
  FACILITY_UPDATED: '🏢 Оновлення об\'єкта',
  FACILITY_DELETED: '🗑️ Видалення об\'єкта',
  GENERATOR_START: '▶️ Запуск генератора',
  GENERATOR_STOP: '⏹️ Зупинка генератора',
  GENERATOR_MANUAL_RUN: '📝 Ручний запис роботи генератора',
  GENERATOR_MANUAL_RUN_ADDED: '📝 Ручний запис роботи генератора',
  GENERATOR_RUN_TIME_EDITED: '✏️ Коригування часу зміни',
  GENERATOR_CREATED: '⚡ Створення генератора',
  GENERATOR_UPDATED: '⚙️ Оновлення генератора',
  GENERATOR_DELETED: '🗑️ Видалення генератора',
  GENERATOR_ARCHIVED: '📦 Архівація генератора',
  GENERATOR_RESTORED: '♻️ Відновлення генератора',
  GENERATOR_FACILITY_TRANSFERRED: '🔀 Переміщення генератора між об\'єктами',
  GENERATOR_FORCE_START_MAINTENANCE: '⚠️ Примусовий запуск при простроченому ТО',
  GENERATOR_FUEL_DEFICIT: '⚠️ Дефіцит пального при зупинці',
  GENERATOR_FUEL_RECONCILED: '⚖️ Звірка залишку пального в баку',
  GENERATOR_TEST_RUN: '🧪 Тестовий пуск генератора',
  GENERATOR_RUN_TEST_TOGGLED: '🧪 Зміна статусу тестового пуску',
  GENERATOR_TEST_RUN_DELETED: '🗑️ Видалення тестового пуску',
  GENERATOR_SHORT_RUNS_CLEANUP: '🧹 Очищення коротких пусків',
  GENERATOR_SAFETY_STOP: '🛑 Аварійна зупинка генератора (захист)',
  GENERATOR_AUTO_STOP: '⏰ Автозупинка генератора (графік)',
  GENERATOR_WIZARD_CONFIGURED: '🪄 Налаштування майстром запуску',
  FUEL_RECEIPT: '📥 Прийом палива на склад',
  FUEL_RECEIPT_UPDATED: '✏️ Редагування чека палива',
  FUEL_RECEIPT_PHOTO_UPLOADED: '🧾 Завантаження фото чека',
  FUEL_RECEIPT_PHOTO_DELETED: '🗑️ Видалення фото чека',
  FUEL_TRANSFER: '⛽ Заправка бака генератора',
  FUEL_TRANSFER_TO_TANK: '⛽ Заправка бака генератора',
  FUEL_PRICES_REFRESHED: '⛽ Оновлення цін АЗК',
  FUEL_STOCK_CREATED: '📦 Створення складу ПММ',
  FUEL_STOCK_UPDATED: '✏️ Оновлення складу ПММ',
  FUEL_STOCK_DELETED: '🗑️ Видалення складу ПММ',
  CANISTER_RECEIVED: '📥 Прийом каністр із заправки',
  CANISTER_DISPATCHED: '🚚 Відправка каністр на заправку',
  CANISTER_RETURNED_EMPTY: '↩️ Повернення порожніх каністр',
  CANISTER_POOL_CREATED: '🛢️ Створення пулу каністр',
  CANISTER_POOL_UPDATED: '✏️ Оновлення пулу каністр',
  CANISTER_POOL_DELETED: '🗑️ Видалення пулу каністр',
  MAINTENANCE_PERFORMED: '🔧 Виконано ТО',
  MAINTENANCE_RECORDED: '🔧 Зафіксовано ТО',
  MAINTENANCE_SCHEDULE_RECALCULATED: '📅 Перерахунок графіка ТО',
  FAULT_CREATED: '⚠️ Зареєстровано несправність',
  FAULT_REPORTED: '⚠️ Зареєстровано несправність',
  FAULT_STATUS_UPDATED: '🔧 Оновлення статусу несправності',
  FAULT_RESOLVED: '✅ Усунено несправність',
  MEASUREMENT_STARTED: '📏 Старт контрольного заміру',
  MEASUREMENT_TANK_FULL: '⛽ Замір: бак заправлено до 100%',
  MEASUREMENT_INVENTORY_SUBMITTED: '📋 Замір: подано акт інвентаризації',
  MEASUREMENT_STATEMENT_DOWNLOADED: '📄 Замір: завантажено PDF-відомість',
  MEASUREMENT_APPROVED: '✅ Замір: погоджено нову норму',
  MEASUREMENT_CANCELLED: '❌ Замір: скасовано',
  BACKUP_CREATE: '💾 Створення резервної копії',
  BACKUP_RESTORE: '♻️ Відновлення з резервної копії',
  BACKUP_DELETE: '🗑️ Видалення резервної копії',
  BACKUP_DOWNLOAD: '⬇️ Завантаження резервної копії',
  SYSTEM_SETTINGS_UPDATED: '⚙️ Оновлення налаштувань системи',
  SYSTEM_SETTINGS_RESET: '↩️ Скидання налаштувань системи',
  SYSTEM_ADJUSTMENT: '⚖️ Системне коригування',
  SYSTEM_FACILITY_CLEAN: '🧹 Очищення даних об\'єкта',
  SYSTEM_REPORTS_CLEAN: '🧹 Очищення журналів/звітів',
  SYSTEM_FACTORY_RESET: '⚠️ Повне скидання системи',
  NOTIFICATIONS_CLEARED: '🧹 Очищення журналу сповіщень',
  WEEKLY_DIGEST_AUTO_SENT: '📧 Надсилання тижневого дайджесту',
};

const _UA_REASON_LABELS = {
  MANUAL: 'Вручну',
  EMERGENCY: 'Аварійна зупинка',
  AUTO_SCHEDULE: 'Автостоп (кінець зміни)',
  WORK_SCHEDULE_ENDED: 'Автостоп (кінець зміни)',
  SAFETY_STOP: 'Автостоп (ліміт часу)',
  MAX_RUNTIME: 'Автостоп (ліміт часу)',
  FUEL_EMPTY: 'Порожній бак',
  POWER_RESTORED: 'Відновлено живлення',
  WARMUP_DONE: 'Завершення прогріву',
  TEST_RUN: 'Тестовий пуск',
  REGULAR: 'Регламентне ТО',
  INTERMEDIATE: 'Проміжне ТО',
  CRITICAL: 'Критична',
  HIGH: 'Висока',
  MEDIUM: 'Середня',
  LOW: 'Низька',
};

function _uaTranslateAction(action) {
  if (!action) return 'Подія системи';
  if (_UA_ACTION_LABELS[action]) return _UA_ACTION_LABELS[action];
  if (typeof AUDIT_ACTION_MAP_UA !== 'undefined' && AUDIT_ACTION_MAP_UA[action]) {
    return `📌 ${AUDIT_ACTION_MAP_UA[action]}`;
  }
  return action;
}

const _uaState = {
  userId: null,
  days: 30,
  category: 'all',
  offset: 0,
  limit: 40,
  total: 0,
  events: [],
};

function _uaFormatDetails(details) {
  if (!details || typeof details !== 'object') return '';
  const parts = [];
  if (details.liters != null) parts.push(`${Number(details.liters).toFixed(1)} л`);
  if (details.receipt_number) parts.push(`Чек ${details.receipt_number}`);
  if (details.cost_total != null) parts.push(`${Number(details.cost_total).toFixed(2)} грн`);
  if (details.duration_seconds != null) parts.push(`${Math.round(Number(details.duration_seconds) / 60)} хв`);
  if (details.reason) {
    const rawReason = String(details.reason).trim();
    const mappedReason = _UA_REASON_LABELS[rawReason.toUpperCase()] || rawReason;
    parts.push(mappedReason);
  }
  if (details.title) parts.push(String(details.title));
  return parts.join(' · ');
}

function _uaHighlightButtons() {
  document.querySelectorAll('#userAnalyticsPeriodBar .ua-period-btn').forEach((btn) => {
    const active = Number(btn.getAttribute('data-days')) === Number(_uaState.days);
    btn.style.borderColor = active ? 'var(--accent-cyan, #38bdf8)' : '';
    btn.style.color = active ? 'var(--accent-cyan, #38bdf8)' : '';
    btn.style.fontWeight = active ? '700' : '';
  });
  document.querySelectorAll('#userAnalyticsCatBar .ua-cat-btn').forEach((btn) => {
    const active = btn.getAttribute('data-cat') === _uaState.category;
    btn.style.borderColor = active ? 'var(--accent-cyan, #38bdf8)' : '';
    btn.style.color = active ? 'var(--accent-cyan, #38bdf8)' : '';
    btn.style.fontWeight = active ? '700' : '';
  });
}

window.openUserAnalyticsModal = async function (userId) {
  _uaState.userId = Number(userId);
  _uaState.days = 30;
  _uaState.category = 'all';
  _uaState.offset = 0;
  _uaState.events = [];
  await openModal('modalUserAnalytics');
  _uaHighlightButtons();
  await window.loadUserAnalyticsData(true);
};

window.setUserAnalyticsPeriod = async function (days) {
  _uaState.days = Number(days);
  _uaState.offset = 0;
  _uaState.events = [];
  _uaHighlightButtons();
  await window.loadUserAnalyticsData(true);
};

window.setUserAnalyticsCategory = async function (cat) {
  _uaState.category = String(cat || 'all');
  _uaState.offset = 0;
  _uaState.events = [];
  _uaHighlightButtons();
  await window.loadUserAnalyticsData(true);
};

window.loadMoreUserAnalytics = async function () {
  _uaState.offset = _uaState.events.length;
  await window.loadUserAnalyticsData(false);
};

window.loadUserAnalyticsData = async function (reset = true) {
  if (!_uaState.userId) return;
  const timelineEl = document.getElementById('userAnalyticsTimeline');
  if (reset && timelineEl) {
    timelineEl.innerHTML = '<div style="text-align:center;color:var(--text-muted);padding:1rem;font-size:0.84rem;">Завантаження аналітики...</div>';
  }
  try {
    const qs = `?days=${encodeURIComponent(_uaState.days)}&category=${encodeURIComponent(_uaState.category)}&limit=${_uaState.limit}&offset=${_uaState.offset}`;
    const data = await api(`/users/${encodeURIComponent(_uaState.userId)}/analytics${qs}`);

    const u = data.user || {};
    const s = data.summary || {};
    const titleEl = document.getElementById('userAnalyticsTitle');
    const hdrEl = document.getElementById('userAnalyticsHeader');
    const lastSeenEl = document.getElementById('userAnalyticsLastSeen');
    const kpiEl = document.getElementById('userAnalyticsKpiGrid');
    const devEl = document.getElementById('userAnalyticsDevices');
    const ipsEl = document.getElementById('userAnalyticsIps');
    const moreBtn = document.getElementById('btnUserAnalyticsLoadMore');
    const countEl = document.getElementById('userAnalyticsCountInfo');

    if (titleEl) titleEl.textContent = `📊 Аналітика: ${u.full_name || u.login || '#' + _uaState.userId}`;
    if (hdrEl) {
      const rolesTxt = (u.roles || []).map((r) => ROLE_MAP_UA[r] || r).join(', ') || '—';
      const facTxt = u.facility_name || (u.facility_id ? `Об'єкт #${u.facility_id}` : "Усі об'єкти");
      hdrEl.innerHTML = `
        <div>
          <div style="font-weight:700;font-size:0.95rem;">${escapeHtml(u.full_name || u.login || '')} <span style="color:var(--text-muted);font-weight:500;">@${escapeHtml(u.login || '')}</span></div>
          <div style="font-size:0.78rem;color:var(--text-muted);margin-top:0.15rem;">${escapeHtml(rolesTxt)} · 🏢 ${escapeHtml(facTxt)}</div>
        </div>
        <span class="badge ${u.is_active ? 'badge-running' : 'badge-faulty'}">${u.is_active ? 'Активний' : 'Заблокований'}</span>
      `;
    }
    if (lastSeenEl) {
      const lastIn = data.last_login_at ? formatDateTime(data.last_login_at) : 'немає даних';
      const lastAct = data.last_activity_at ? formatDateTime(data.last_activity_at) : 'немає даних';
      lastSeenEl.textContent = `Останній вхід: ${lastIn} · Дія: ${lastAct}`;
    }
    if (kpiEl) {
      const tiles = [
        ['🔐 Входи / Виходи', `${Number(s.logins_success || 0)} / ${Number(s.logouts || 0)}`, s.logins_failed ? `невдалих: ${Number(s.logins_failed)}` : 'без помилок'],
        ['⚡ Генератор', String(Number(s.generator_actions || 0)), 'пуски, зупинки, заміри'],
        ['⛽ Паливо', String(Number(s.fuel_actions || 0)), 'чеки, заправки, каністри'],
        ['🔧 ТО / Аварії', String(Number(s.maintenance_fault_actions || 0)), `всього дій: ${Number(s.total_actions || 0)}`],
      ];
      kpiEl.innerHTML = tiles.map(([lbl, val, sub]) => `
        <div style="border:1px solid var(--border-color);border-radius:10px;padding:0.55rem 0.7rem;background:var(--bg-subtle);">
          <div style="font-size:0.72rem;color:var(--text-muted);">${escapeHtml(lbl)}</div>
          <div style="font-size:1.1rem;font-weight:700;margin:0.15rem 0;">${escapeHtml(val)}</div>
          <div style="font-size:0.7rem;color:var(--text-muted);">${escapeHtml(sub)}</div>
        </div>
      `).join('');
    }
    if (devEl) {
      const devs = Array.isArray(data.devices) ? data.devices : [];
      devEl.innerHTML = devs.length
        ? devs.map((d) => `
            <div style="display:flex;justify-content:space-between;gap:0.4rem;align-items:center;">
              <span>${d.is_active ? '🟢' : '⚪'} <b>${escapeHtml(d.device_label || 'Пристрій')}</b> <small style="color:var(--text-muted);">(${escapeHtml(d.channel || '')})</small></span>
              <small style="color:var(--text-muted);white-space:nowrap;">${d.last_seen_at ? escapeHtml(formatDateTime(d.last_seen_at)) : ''}</small>
            </div>
          `).join('')
        : '<div style="color:var(--text-muted);">Немає зареєстрованих push-пристроїв</div>';
    }
    if (ipsEl) {
      const ips = Array.isArray(data.recent_ips) ? data.recent_ips : [];
      ipsEl.innerHTML = ips.length
        ? ips.map((ip) => `
            <div style="display:flex;justify-content:space-between;gap:0.4rem;align-items:center;">
              <span><code>${escapeHtml(ip.ip_address)}</code> <small style="color:var(--text-muted);">(${Number(ip.events_count)} дій${ip.last_device ? ' · ' + escapeHtml(ip.last_device) : ''})</small></span>
              <small style="color:var(--text-muted);white-space:nowrap;">${ip.last_seen_at ? escapeHtml(formatDateTime(ip.last_seen_at)) : ''}</small>
            </div>
          `).join('')
        : '<div style="color:var(--text-muted);">За обраний період IP-адрес не зафіксовано</div>';
    }

    const incoming = Array.isArray(data.events) ? data.events : [];
    _uaState.total = Number(data.events_total || 0);
    _uaState.events = reset ? incoming : _uaState.events.concat(incoming);

    if (timelineEl) {
      if (_uaState.events.length === 0) {
        timelineEl.innerHTML = '<div style="text-align:center;color:var(--text-muted);padding:1rem;font-size:0.84rem;">За обраний період та категорію дій не знайдено</div>';
      } else {
        timelineEl.innerHTML = _uaState.events.map((ev) => {
          const label = _uaTranslateAction(ev.action);
          const det = _uaFormatDetails(ev.details);
          const metaParts = [];
          if (ev.ip_address) metaParts.push(`IP: ${ev.ip_address}`);
          if (ev.device) metaParts.push(ev.device);
          return `
            <div style="border:1px solid var(--border-color);border-radius:8px;padding:0.5rem 0.7rem;background:var(--bg-subtle);font-size:0.8rem;">
              <div style="display:flex;justify-content:space-between;gap:0.5rem;align-items:center;flex-wrap:wrap;">
                <b>${escapeHtml(label)}</b>
                <small style="color:var(--text-muted);">${ev.created_at ? escapeHtml(formatDateTime(ev.created_at)) : ''}</small>
              </div>
              ${det ? `<div style="margin-top:0.2rem;color:var(--text-primary);">${escapeHtml(det)}</div>` : ''}
              ${metaParts.length ? `<div style="margin-top:0.2rem;font-size:0.72rem;color:var(--text-muted);">${escapeHtml(metaParts.join(' · '))}</div>` : ''}
            </div>
          `;
        }).join('');
      }
    }

    if (countEl) countEl.textContent = `Показано ${_uaState.events.length} з ${_uaState.total}`;
    if (moreBtn) moreBtn.style.display = _uaState.events.length < _uaState.total ? 'inline-flex' : 'none';
  } catch (err) {
    if (timelineEl) {
      timelineEl.innerHTML = `<div style="color:#f87171;padding:0.75rem;font-size:0.84rem;">Помилка завантаження аналітики: ${escapeHtml(err.message)}</div>`;
    }
  }
};

// ---------------------------------------------------------------------------
// 🔗 Admin / SuperAdmin External Account Linking & Approval Modal
// ---------------------------------------------------------------------------
window.openLinkExternalUserModal = async function (sourceUserId) {
  const srcUser = allUsersCache.find((u) => Number(u.id) === Number(sourceUserId));
  if (!srcUser) {
    showToast('Користувача не знайдено', 'error');
    return;
  }
  await openModal('modalLinkExternalUser');

  const idInput = document.getElementById('extLinkSourceUserId');
  const infoEl = document.getElementById('extLinkSourceInfo');
  const targetSel = document.getElementById('extLinkTargetUserSelect');
  const nameIn = document.getElementById('extAssignFullName');
  const facSel = document.getElementById('extAssignFacility');
  const roleSel = document.getElementById('extAssignRole');
  const adminRoleOpt = document.getElementById('extAssignRoleAdminOpt');

  if (idInput) idInput.value = String(srcUser.id);
  if (infoEl) {
    const tgMeta = srcUser.telegram_username ? ` · Telegram: @${srcUser.telegram_username}` : '';
    const gMeta = srcUser.google_sub ? ` · Google${srcUser.email ? ': ' + srcUser.email : ''}` : '';
    infoEl.innerHTML = `<b>${escapeHtml(srcUser.full_name || srcUser.login)}</b> (@${escapeHtml(srcUser.login)}${escapeHtml(tgMeta)}${escapeHtml(gMeta)})`;
  }
  if (nameIn) nameIn.value = srcUser.full_name || '';

  const superMode = isSuperAdmin();
  if (adminRoleOpt) adminRoleOpt.style.display = superMode ? '' : 'none';
  if (roleSel) roleSel.value = 'viewer';

  if (targetSel) {
    const candidates = allUsersCache.filter((u) => {
      if (Number(u.id) === Number(srcUser.id)) return false;
      if (!superMode) {
        if (u.is_superadmin) return false;
        if (currentUser?.facility_id == null || Number(u.facility_id) !== Number(currentUser.facility_id)) return false;
      }
      return true;
    });
    targetSel.innerHTML = candidates.length
      ? candidates.map((u) => `<option value="${Number(u.id)}">${escapeHtml(u.full_name)} (@${escapeHtml(u.login)})</option>`).join('')
      : '<option value="">Немає доступних акаунтів для прив\'язки</option>';
  }

  if (facSel) {
    const facs = await (typeof window.getFacilitiesCached === 'function' ? window.getFacilitiesCached() : api('/facilities'));
    const allowedFacs = superMode
      ? (facs || [])
      : (facs || []).filter((f) => Number(f.id) === Number(currentUser?.facility_id));
    facSel.innerHTML = allowedFacs.map((f) => `<option value="${Number(f.id)}">${escapeHtml(f.name)}</option>`).join('');
    if (srcUser.facility_id) facSel.value = String(srcUser.facility_id);
  }
};

window.submitLinkExternalToExisting = async function (btnEl = null) {
  const srcId = parseInt(document.getElementById('extLinkSourceUserId')?.value || '0', 10);
  const tgtId = parseInt(document.getElementById('extLinkTargetUserSelect')?.value || '0', 10);
  if (!srcId || !tgtId) {
    showToast('Оберіть цільового співробітника для прив\'язки', 'warning');
    return;
  }
  if (!confirm('Прив\'язати зовнішній акаунт (Telegram / Google) до обраного співробітника? Тимчасовий акаунт спостерігача буде об\'єднано.')) return;
  const orig = btnEl?.textContent || '';
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = '⏳ Прив\'язка...';
  }
  try {
    await api(`/users/${encodeURIComponent(srcId)}/link-to/${encodeURIComponent(tgtId)}`, { method: 'POST' });
    showToast('Акаунт успішно прив\'язано до робочого профілю!', 'success');
    closeModal('modalLinkExternalUser');
    await loadUsersData();
  } catch (err) {
    showToast(`Помилка прив'язки: ${err.message}`, 'error');
  } finally {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = orig;
    }
  }
};

window.submitAssignExternalUser = async function (btnEl = null) {
  const srcId = parseInt(document.getElementById('extLinkSourceUserId')?.value || '0', 10);
  const facId = document.getElementById('extAssignFacility')?.value;
  const roleName = document.getElementById('extAssignRole')?.value || 'viewer';
  const fullName = document.getElementById('extAssignFullName')?.value?.trim() || '';
  if (!srcId || !facId) {
    showToast('Оберіть об\'єкт для користувача', 'warning');
    return;
  }
  const orig = btnEl?.textContent || '';
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = '⏳ Збереження...';
  }
  try {
    await api(`/users/${encodeURIComponent(srcId)}/assign-external`, {
      method: 'POST',
      body: JSON.stringify({
        facility_id: parseInt(facId, 10),
        role_name: roleName,
        full_name: fullName,
      }),
    });
    showToast('Користувачу надано доступ до об\'єкта!', 'success');
    closeModal('modalLinkExternalUser');
    await loadUsersData();
  } catch (err) {
    showToast(`Помилка надання доступу: ${err.message}`, 'error');
  } finally {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = orig;
    }
  }
};

window.adminUnlinkExternal = async function (userId, provider) {
  const users = Array.isArray(allUsersCache) ? allUsersCache : [];
  const u = users.find((x) => Number(x.id) === Number(userId));
  const label = provider === 'telegram' ? 'Telegram' : 'Google';
  const nameLabel = u ? `${u.full_name} (${u.login})` : `#${userId}`;
  const isOnlyMethod = u && u.auth_provider === provider && (
    (provider === 'telegram' && !u.google_sub) ||
    (provider === 'google' && !u.telegram_id)
  );
  const warnText = isOnlyMethod
    ? `\n\n⚠️ Це єдиний спосіб входу цього користувача! Після відв'язування обов'язково встановіть йому пароль.`
    : '';
  const ok = typeof window.appConfirm === 'function'
    ? await window.appConfirm(`Відв'язати ${label} від облікового запису ${nameLabel}?${warnText}`, {
        title: `Відв'язати ${label}`,
        confirmText: "Відв'язати",
        danger: true,
      })
    : window.confirm(`Відв'язати ${label} від облікового запису ${nameLabel}?${warnText}`);
  if (!ok) return;
  try {
    await api(`/users/${encodeURIComponent(userId)}/unlink/${encodeURIComponent(provider)}`, {
      method: 'DELETE',
    });
    showToast(`${label} успішно відв'язано від ${nameLabel}.`, 'success');
    await loadUsersData();
  } catch (err) {
    showToast(`Помилка відв'язування ${label}: ${err.message}`, 'error');
  }
};




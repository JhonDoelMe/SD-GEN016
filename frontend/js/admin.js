// 8. Admin (Facilities, Generators, Users Management, System Settings)
let allUsersCache = [];
let pendingDeleteGeneratorId = null;
let pendingDeleteFacilityId = null;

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
        ? `<span style="position:relative;display:inline-flex;width:28px;height:28px;flex-shrink:0;"><img ${isCrossOriginApk ? `data-auth-img="${escapeHtml(u.avatar_url)}"` : `src="${escapeHtml(u.avatar_url)}"`} alt="" onerror="this.style.display='none';if(this.nextElementSibling)this.nextElementSibling.style.display='inline-flex';" style="width:28px;height:28px;border-radius:50%;object-fit:cover;border:1px solid rgba(255,255,255,0.2);${isCrossOriginApk ? 'display:none;' : ''}"><span style="display:${isCrossOriginApk ? 'inline-flex' : 'none'};width:28px;height:28px;border-radius:50%;background:${grad};color:#fff;font-size:0.72rem;font-weight:700;align-items:center;justify-content:center;">${escapeHtml(initials)}</span></span>`
        : avatarFallback;

      const canViewAnalytics =
        canManage ||
        (!isSuper && currentUser?.facility_id != null && Number(u.facility_id) === Number(currentUser.facility_id));
      const analyticsBtn = canViewAnalytics
        ? `<button type="button" class="btn-action" style="padding: 0.25rem 0.5rem; min-height: auto; font-size: 0.8rem; border-color: rgba(56,189,248,0.45);" onclick="openUserAnalyticsModal(${Number(u.id)})" title="Аналітика активності користувача (входи, IP, пристрої, дії)">📊</button>`
        : '';

      const isExternal = Boolean(u.telegram_id || u.google_sub || u.auth_provider);
      const isPendingExt = !isSuper && isExternal && (u.facility_id === null || u.facility_id === undefined);
      const canLinkExternal = !isSuper && isExternal && (
        canManage ||
        (hasPermission('users:manage') && (u.facility_id === null || u.facility_id === undefined || Number(u.facility_id) === Number(currentUser?.facility_id)))
      );
      const linkBtn = canLinkExternal
        ? `<button type="button" class="btn-action" style="padding: 0.25rem 0.5rem; min-height: auto; font-size: 0.8rem; border-color: rgba(34,197,94,0.5); color: #4ade80;" onclick="openLinkExternalUserModal(${Number(u.id)})" title="Прив'язати до існуючого акаунта або призначити об'єкт і роль">🔗</button>`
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
            <button type="button" class="btn-action" style="padding: 0.25rem 0.5rem; min-height: auto; font-size: 0.8rem;" onclick="openEditUserModal(${Number(u.id)})" title="Редагувати користувача (ПІБ, логін, email, роль, статус)">✏️</button>
            <button type="button" class="btn-action" style="padding: 0.25rem 0.5rem; min-height: auto; font-size: 0.8rem;" onclick="openResetPasswordModal(${Number(u.id)})" title="Встановити новий пароль">🔑</button>
            <button type="button" class="btn-action" style="padding: 0.25rem 0.5rem; min-height: auto; font-size: 0.8rem; color: #ef4444;" onclick="openDeleteUserModal(${Number(u.id)})" title="Видалити користувача">🗑️</button>
          </div>
        `;
      } else if (analyticsBtn || linkBtn) {
        actionsHtml = `<div style="display: flex; gap: 0.35rem; align-items: center;">${analyticsBtn}${linkBtn}</div>`;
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

// Admin Facilities & Generators Tables
window.renderAdminFacilitiesAndGenerators = async function(forceRefresh = false) {
  const facTbody = document.querySelector('#adminFacilitiesTable tbody');
  const genTbody = document.querySelector('#adminGeneratorsTable tbody');
  if (!facTbody && !genTbody) return;

  try {
    const canFac = hasPermission('facility:configure');
    const canGen = hasPermission('generator:configure');
    const canDeleteFac = isSuperAdmin();
    if (forceRefresh) window.invalidateFacilitiesCache?.();
    const facilities = typeof window.getFacilitiesCached === 'function' ? await window.getFacilitiesCached(forceRefresh) : await api('/facilities');
    const activeFacId = currentFacilityId || (facilities && facilities[0] ? facilities[0].id : null);
    const generators = activeFacId ? await api(`/generator/list?facility_id=${encodeURIComponent(activeFacId)}`) : [];

    if (facTbody) {
      facTbody.innerHTML = (facilities || []).map((f) => {
        const prov = (f.default_fuel_provider || 'wog').toUpperCase();
        const yasnoBadge = f.yasno_enabled
          ? `<span class="badge badge-running">Увімк. (${escapeHtml(f.yasno_group || '-')})</span>`
          : `<span class="badge badge-stopped">Вимк.</span>`;
        const locTxt = [f.city, f.address].filter(Boolean).join(', ') || '-';
        const deleteFacBtn = canDeleteFac
          ? `<button type="button" class="btn-action" style="padding:0.25rem 0.5rem;min-height:auto;font-size:0.8rem;border-color:rgba(239,68,68,0.45);color:#f87171;" onclick="openDeleteFacilityModal(${Number(f.id)})" title="Видалити об'єкт">🗑️</button>`
          : `<button type="button" class="btn-action" disabled style="padding:0.25rem 0.5rem;min-height:auto;font-size:0.8rem;opacity:0.45;cursor:not-allowed;" title="Видалення об'єктів доступне лише Головному адміністратору">🔒</button>`;
        const actionsHtml = canFac ? `
          <div style="display:flex;gap:0.35rem;justify-content:center;">
            <button type="button" class="btn-action" style="padding:0.25rem 0.5rem;min-height:auto;font-size:0.8rem;" onclick="openQuickEditFacilityModal(${Number(f.id)})" title="Налаштування об'єкта">✏️</button>
            ${deleteFacBtn}
          </div>` : '<span style="color:var(--text-muted);font-size:0.75rem;">Тільки перегляд</span>';
        return `
          <tr>
            <td>#${Number(f.id)}</td>
            <td><b>${escapeHtml(f.name)}</b></td>
            <td>${escapeHtml(locTxt)}</td>
            <td><span class="badge badge-stopped">${escapeHtml(prov)}</span></td>
            <td>${yasnoBadge}</td>
            <td style="text-align:center;">${actionsHtml}</td>
          </tr>`;
      }).join('') || '<tr><td colspan="6" style="text-align:center;color:var(--text-muted)">Об\'єктів не знайдено</td></tr>';
    }

    if (genTbody) {
      genTbody.innerHTML = (generators || []).map((g) => {
        const actionsHtml = canGen ? `
          <div style="display:flex;gap:0.35rem;justify-content:center;">
            <button type="button" class="btn-action" style="padding:0.25rem 0.5rem;min-height:auto;font-size:0.8rem;" onclick="openQuickEditGeneratorModal(${Number(g.id)})" title="Редагувати генератор">✏️</button>
            <button type="button" class="btn-action" style="padding:0.25rem 0.5rem;min-height:auto;font-size:0.8rem;border-color:rgba(239,68,68,0.45);color:#f87171;" onclick="openDeleteGeneratorModal(${Number(g.id)})" title="Видалити генератор">🗑️</button>
          </div>` : '<span style="color:var(--text-muted);font-size:0.75rem;">Тільки перегляд</span>';
        const hoursVal = Number(g.current_operating_hours ?? g.total_operating_hours ?? 0).toFixed(1).replace('.', ',');
        const consVal = Number(g.nominal_consumption_l_per_h || 0).toFixed(1).replace('.', ',');
        const powerVal = Number(g.rated_power_kw || 0).toFixed(1).replace('.', ',');
        return `
          <tr>
            <td>#${Number(g.id)}</td>
            <td><b>${escapeHtml(g.name)}</b><small style="display:block;color:var(--text-muted);">${escapeHtml(g.model || '-')}</small></td>
            <td><code>${escapeHtml(g.serial_number || '-')}</code></td>
            <td>${escapeHtml(g.fuel_type || 'А-95')} • <b>${Number(g.tank_capacity_l || 0).toFixed(0)} л</b></td>
            <td>${consVal} л/год • ${powerVal} кВт</td>
            <td><b>${hoursVal} год</b></td>
            <td style="text-align:center;">${actionsHtml}</td>
          </tr>`;
      }).join('') || '<tr><td colspan="7" style="text-align:center;color:var(--text-muted)">Генераторів на обраному об\'єкті не знайдено</td></tr>';
    }
  } catch (err) {
    console.warn('renderAdminFacilitiesAndGenerators error:', err);
  }
};

// Generator Deletion Handlers
window.openDeleteGeneratorModal = async function(genId = null) {
  if (!hasPermission('generator:configure')) {
    showToast('Видалення генератора доступне лише Адміністратору', 'warning');
    return;
  }
  const targetId = genId ? Number(genId) : (currentGeneratorId ? Number(currentGeneratorId) : null);
  if (!targetId) {
    showToast('Генератор не вибрано', 'error');
    return;
  }
  try {
    const gen = (currentGenerator && Number(currentGenerator.id) === targetId)
      ? currentGenerator
      : await api(`/generator?generator_id=${encodeURIComponent(targetId)}`);
    if (!gen) {
      showToast('Генератор не знайдено', 'error');
      return;
    }
    if (gen.status === 'RUNNING') {
      showToast('Неможливо видалити генератор, який зараз працює! Спершу зупиніть його.', 'error');
      return;
    }
    pendingDeleteGeneratorId = Number(gen.id);
    await window.ViewLoader?.ensureModal('modalDeleteGenerator');
    const text = document.getElementById('deleteGenConfirmText');
    if (text) {
      text.innerHTML = `Ви дійсно бажаєте видалити генератор <b>"${escapeHtml(gen.name)}"</b> (Модель: ${escapeHtml(gen.model)}, S/N: ${escapeHtml(gen.serial_number)})?`;
    }
    await openModal('modalDeleteGenerator');
  } catch (err) {
    showToast(err.message || 'Помилка завантаження генератора', 'error');
  }
};

window.confirmDeleteCurrentGenerator = async function() {
  const targetId = pendingDeleteGeneratorId || currentGeneratorId;
  if (!targetId) return;
  try {
    const res = await api(`/generator/${encodeURIComponent(targetId)}`, { method: 'DELETE' });
    pendingDeleteGeneratorId = null;
    if (Number(targetId) === Number(currentGeneratorId)) {
      localStorage.removeItem('sd_last_generator_id');
      if (currentFacilityId) {
        localStorage.removeItem(`sd_last_gen_facility_${currentFacilityId}`);
      }
      currentGeneratorId = null;
    }
    await loadGeneratorsList(currentFacilityId);
    await Promise.all([
      loadAllData(),
      window.renderAdminFacilitiesAndGenerators(true)
    ]);
    closeModal('modalDeleteGenerator');
    showToast(res.message || 'Генератор успішно видалено!', 'success');
  } catch (err) {
    showToast(err.message, 'error');
  }
};

// Facility Deletion Handlers
window.openDeleteFacilityModal = async function(facId = null) {
  if (!isSuperAdmin()) {
    showToast("Видалення об'єктів доступне лише Головному адміністратору 🔒", 'warning');
    return;
  }
  const targetId = facId ? Number(facId) : (currentFacilityId ? Number(currentFacilityId) : null);
  if (!targetId) {
    showToast("Будь ласка, спочатку оберіть об'єкт для видалення", 'warning');
    return;
  }

  try {
    const facilities = typeof window.getFacilitiesCached === 'function' ? await window.getFacilitiesCached() : await api('/facilities');
    if (!facilities || facilities.length <= 1) {
      showToast("Неможливо видалити єдиний об'єкт у системі", 'warning');
      return;
    }
    const targetFac = facilities.find(f => Number(f.id) === targetId) || { id: targetId, name: `ID ${targetId}` };
    const generators = await api(`/generator/list?facility_id=${encodeURIComponent(targetId)}`);

    const runningGen = (generators || []).find(g => g.status === 'RUNNING');
    if (runningGen) {
      showToast(`Неможливо видалити об'єкт: генератор "${runningGen.name}" наразі працює! Спершу зупиніть його.`, 'error');
      return;
    }

    pendingDeleteFacilityId = targetId;
    await window.ViewLoader?.ensureModal('modalDeleteFacility');
    const text = document.getElementById('deleteFacilityConfirmText');
    if (text) {
      text.innerHTML = `Ви дійсно бажаєте видалити об'єкт <b>"${escapeHtml(targetFac.name)}"</b>?`;
    }

    const warnBox = document.getElementById('deleteFacilityGenWarning');
    const cascadeCheckbox = document.getElementById('deleteFacilityCascadeCheckbox');
    if (cascadeCheckbox) cascadeCheckbox.checked = false;

    if (warnBox) {
      if (generators && generators.length > 0) {
        warnBox.style.display = 'block';
        warnBox.innerHTML = `⚠️ <b>Увага:</b> На цьому об'єкті зареєстровано <b>${generators.length}</b> генератор(ів)!<br>Щоб видалити цей об'єкт разом з ними, обов'язково активуйте чекбокс <b>«Каскадне видалення»</b> нижче.`;
      } else {
        warnBox.style.display = 'none';
      }
    }

    await openModal('modalDeleteFacility');
  } catch (err) {
    showToast(err.message, 'error');
  }
};

window.confirmDeleteCurrentFacility = async function() {
  const targetId = pendingDeleteFacilityId || currentFacilityId;
  if (!targetId) return;
  const btn = document.getElementById('confirmDeleteFacilityBtn');
  const cascadeCheckbox = document.getElementById('deleteFacilityCascadeCheckbox');
  const cascade = cascadeCheckbox ? cascadeCheckbox.checked : false;

  if (btn) {
    btn.disabled = true;
    btn.innerText = 'Видалення...';
  }

  try {
    const res = await api(`/facilities/${encodeURIComponent(targetId)}?cascade=${cascade}`, { method: 'DELETE' });
    pendingDeleteFacilityId = null;
    window.invalidateFacilitiesCache?.();
    if (Number(targetId) === Number(currentFacilityId)) {
      localStorage.removeItem('sd_last_facility_id');
      localStorage.removeItem('sd_last_generator_id');
      localStorage.removeItem(`sd_last_gen_facility_${currentFacilityId}`);
      currentFacilityId = null;
      currentGeneratorId = null;
    }
    await loadFacilitiesList(true);
    await loadGeneratorsList(currentFacilityId);
    await Promise.all([
      loadAllData(),
      window.renderAdminFacilitiesAndGenerators(true),
      typeof loadFuelData === 'function' ? loadFuelData() : Promise.resolve()
    ]);
    closeModal('modalDeleteFacility');
    showToast(res.message || "Об'єкт успішно видалено!", 'success');
  } catch (err) {
    showToast(err.message || 'Помилка видалення об\'єкта', 'error');
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.innerText = 'Підтвердити видалення';
    }
  }
};

// Modal Helpers for Facility and Generator Creation
window.openCreateFacilityModal = async function() {
  if (!hasPermission('facility:configure')) {
    showToast("Створення об'єктів доступне лише Адміністратору 🔒", 'warning');
    return;
  }
  await window.ViewLoader?.ensureModal('modalCreateFacility');
  const nameEl = document.getElementById('newFacilityName');
  if (nameEl) nameEl.value = '';
  const addrEl = document.getElementById('newFacilityAddress');
  if (addrEl) addrEl.value = '';
  const descEl = document.getElementById('newFacilityDescription');
  if (descEl) descEl.value = '';
  await openModal('modalCreateFacility');
};

window.openCreateGeneratorModal = async function() {
  if (!hasPermission('generator:configure')) {
    showToast('Створення генераторів доступне лише Адміністратору 🔒', 'warning');
    return;
  }
  await window.ViewLoader?.ensureModal('modalCreateGenerator');
  if (typeof window.populateCachedFacilitySelects === 'function') {
    await window.populateCachedFacilitySelects();
  }
  const modalSel = document.getElementById('newGenFacilityId');
  if (modalSel && currentFacilityId) {
    modalSel.value = currentFacilityId;
  }
  const nameEl = document.getElementById('newGenName');
  if (nameEl) nameEl.value = '';
  const modelEl = document.getElementById('newGenModel');
  if (modelEl) modelEl.value = '';
  const mfgEl = document.getElementById('newGenManufacturer');
  if (mfgEl) mfgEl.value = '';
  const snEl = document.getElementById('newGenSerial');
  if (snEl) snEl.value = '';
  const powerEl = document.getElementById('newGenPower');
  if (powerEl) powerEl.value = '5.0';
  const tankEl = document.getElementById('newGenTank');
  if (tankEl) tankEl.value = '25.0';
  const consEl = document.getElementById('newGenConsumption');
  if (consEl) consEl.value = '2.2';
  const hoursEl = document.getElementById('newGenInitialHours');
  if (hoursEl) hoursEl.value = '0.0';
  const fuelEl = document.getElementById('newGenInitialFuel');
  if (fuelEl) fuelEl.value = '0.0';
  const maintEl = document.getElementById('newGenMaintInterval');
  if (maintEl) maintEl.value = window.systemSettingsCache?.default_maintenance_interval_hours ?? 300;

  await openModal('modalCreateGenerator');
};

// Dynamic YASNO regions/DSOs/queues loader (supports live API queues + manual input fallback)
const YASNO_FALLBACK_DSO_REGION = { 301: 3, 303: 3, 902: 25 };

window.onFacilityYasnoGroupChange = function(prefix) {
  const sel = document.getElementById(`${prefix}YasnoGroup`);
  const manualInput = document.getElementById(`${prefix}YasnoGroupManual`);
  if (!sel || !manualInput) return;
  const isManual = sel.value === '__manual__';
  manualInput.style.display = isManual ? 'block' : 'none';
  if (isManual) manualInput.focus();
};

window.onFacilityYasnoToggle = function(prefix, checked) {
  const fields = document.getElementById(`${prefix}YasnoFields`);
  if (fields) fields.style.display = checked ? 'grid' : 'none';
  if (checked) {
    const dsoSel = document.getElementById(`${prefix}YasnoDso`);
    const curGroup = getFacilityYasnoGroupValue(prefix);
    window.loadYasnoOptionsForModal(prefix, dsoSel?.value || 301, curGroup, false);
  }
};

function getFacilityYasnoGroupValue(prefix) {
  const sel = document.getElementById(`${prefix}YasnoGroup`);
  const manualInput = document.getElementById(`${prefix}YasnoGroupManual`);
  if (!sel) return null;
  if (sel.value === '__manual__') {
    const v = manualInput?.value?.trim() || '';
    return v || null;
  }
  return sel.value ? sel.value.trim() : null;
}

function getFacilityYasnoPayload(prefix) {
  const yasno_enabled = document.getElementById(`${prefix}YasnoEnabled`)?.checked ?? false;
  const dsoSel = document.getElementById(`${prefix}YasnoDso`);
  const yasno_dso_id = parseInt(dsoSel?.value || '301', 10) || 301;
  const selectedOpt = dsoSel?.options?.[dsoSel.selectedIndex];
  const optRegion = selectedOpt?.dataset?.region ? parseInt(selectedOpt.dataset.region, 10) : null;
  const yasno_region_id = optRegion || YASNO_FALLBACK_DSO_REGION[yasno_dso_id] || 3;
  const yasno_group = getFacilityYasnoGroupValue(prefix);
  return { yasno_enabled, yasno_dso_id, yasno_region_id, yasno_group };
}

window.loadYasnoOptionsForModal = async function(prefix, dsoId = 301, preferredGroup = null, forceRefresh = false) {
  const dsoSel = document.getElementById(`${prefix}YasnoDso`);
  const grpSel = document.getElementById(`${prefix}YasnoGroup`);
  const manualInput = document.getElementById(`${prefix}YasnoGroupManual`);
  const statusEl = document.getElementById(`${prefix}YasnoStatus`);
  if (!grpSel) return;

  const targetDso = parseInt(dsoId || dsoSel?.value || '301', 10) || 301;
  const curGroup = preferredGroup !== null && preferredGroup !== undefined
    ? String(preferredGroup).trim()
    : (getFacilityYasnoGroupValue(prefix) || '');

  if (statusEl) statusEl.textContent = '⏳ Завантаження актуальних черг з API YASNO...';

  try {
    const data = await api(
      `/facilities/yasno/options?dso_id=${encodeURIComponent(targetDso)}&force_refresh=${forceRefresh ? 'true' : 'false'}`
    );

    if (dsoSel && Array.isArray(data?.dsos) && data.dsos.length > 0) {
      dsoSel.innerHTML = data.dsos.map((d) => {
        const label = d.region_name ? `${d.name} (${d.region_name})` : d.name;
        return `<option value="${Number(d.id)}" data-region="${Number(d.region_id)}" ${Number(d.id) === targetDso ? 'selected' : ''}>${escapeHtml(label)}</option>`;
      }).join('');
      dsoSel.value = String(targetDso);
    }

    const groups = Array.isArray(data?.groups) ? data.groups : [];
    const optionsHtml = groups.map((g) => `<option value="${escapeHtml(g)}">Черга ${escapeHtml(g)}</option>`).join('');
    grpSel.innerHTML = optionsHtml + '<option value="__manual__">✏️ Ввести чергу вручну...</option>';

    if (curGroup && groups.includes(curGroup)) {
      grpSel.value = curGroup;
      if (manualInput) {
        manualInput.value = '';
        manualInput.style.display = 'none';
      }
    } else if (curGroup) {
      grpSel.value = '__manual__';
      if (manualInput) {
        manualInput.value = curGroup;
        manualInput.style.display = 'block';
      }
    } else if (groups.length > 0) {
      grpSel.value = groups[0];
      if (manualInput) {
        manualInput.value = '';
        manualInput.style.display = 'none';
      }
    } else {
      grpSel.value = '__manual__';
      if (manualInput) manualInput.style.display = 'block';
    }

    if (statusEl) {
      if (data?.is_live && groups.length > 0) {
        statusEl.textContent = `✅ Завантажено ${groups.length} актуальних черг із YASNO (можна обрати або ввести вручну)`;
      } else {
        statusEl.textContent = '⚠️ API YASNO тимчасово недоступний — введіть номер черги вручну';
      }
    }
  } catch (err) {
    grpSel.innerHTML = '<option value="__manual__">✏️ Ввести чергу вручну...</option>';
    grpSel.value = '__manual__';
    if (manualInput) {
      if (curGroup) manualInput.value = curGroup;
      manualInput.style.display = 'block';
    }
    if (statusEl) {
      statusEl.textContent = '⚠️ Не вдалося отримати черги з YASNO — введіть номер черги вручну';
    }
  }
};

// Facility Create Form Submit (delegated)
document.addEventListener('submit', async (e) => {
  if (!e.target || e.target.id !== 'facilityCreateForm') return;
  e.preventDefault();
  const name = document.getElementById('newFacilityName')?.value?.trim();
  const address = document.getElementById('newFacilityAddress')?.value?.trim();
  let city = document.getElementById('newFacilityCity')?.value?.trim() || null;
  if (city) {
    city = city.replace(/^(?:м\.|місто|смт|с\.)\s*/i, '');
    const cParts = city.split(/[,;]/);
    if (cParts.length > 1 && cParts[0].trim()) city = cParts[0].trim();
  }
  const description = document.getElementById('newFacilityDescription')?.value?.trim();

  if (!name) {
    showToast("Вкажіть назву об'єкта", 'warning');
    return;
  }

  const { yasno_enabled, yasno_dso_id, yasno_region_id, yasno_group } = getFacilityYasnoPayload('newFacility');
  const default_fuel_provider = (document.getElementById('newFacilityFuelProvider')?.value || 'wog').toLowerCase();

  try {
    const created = await api('/facilities', {
      method: 'POST',
      body: JSON.stringify({
        name, address, city, description, timezone: 'Europe/Kyiv',
        yasno_enabled, yasno_dso_id, yasno_group, yasno_region_id,
        default_fuel_provider
      })
    });
    currentFacilityId = created.id;
    currentGeneratorId = null;
    localStorage.setItem('sd_last_facility_id', currentFacilityId);
    localStorage.removeItem('sd_last_generator_id');
    localStorage.removeItem(`sd_last_gen_facility_${currentFacilityId}`);

    window.invalidateFacilitiesCache?.();
    await loadFacilitiesList(true);
    if (document.getElementById('facilitySelect')) {
      document.getElementById('facilitySelect').value = created.id;
    }
    await loadGeneratorsList(currentFacilityId);
    await Promise.all([
      loadAllData(),
      window.renderAdminFacilitiesAndGenerators(true),
      typeof loadFuelData === 'function' ? loadFuelData() : Promise.resolve()
    ]);
    closeModal('modalCreateFacility');
    showToast(`Об'єкт "${created.name}" успішно створено!`, 'success');
  } catch (err) {
    showToast(err.message, 'error');
  }
});

// Generator Create Form Submit (delegated)
document.addEventListener('submit', async (e) => {
  if (!e.target || e.target.id !== 'generatorCreateForm') return;
  e.preventDefault();
  const chosenFacilityId = parseInt(document.getElementById('newGenFacilityId')?.value) || currentFacilityId || 1;
  const name = document.getElementById('newGenName')?.value?.trim();
  const model = document.getElementById('newGenModel')?.value?.trim();
  const manufacturer = document.getElementById('newGenManufacturer')?.value?.trim();
  const serial_number = document.getElementById('newGenSerial')?.value?.trim();

  if (!name) {
    showToast("Вкажіть назву генератора", 'warning');
    return;
  }
  if (!model) {
    showToast("Вкажіть модель генератора", 'warning');
    return;
  }
  if (!manufacturer) {
    showToast("Вкажіть виробника генератора", 'warning');
    return;
  }
  if (!serial_number) {
    showToast("Вкажіть серійний номер", 'warning');
    return;
  }

  const body = {
    facility_id: chosenFacilityId,
    name: name,
    model: model,
    manufacturer: manufacturer,
    serial_number: serial_number,
    rated_power_kw: parseFloat(document.getElementById('newGenPower')?.value) || 5.0,
    tank_capacity_l: parseFloat(document.getElementById('newGenTank')?.value) || 25.0,
    fuel_type: document.getElementById('newGenFuelType')?.value || 'А-95',
    nominal_consumption_l_per_h: parseFloat(document.getElementById('newGenConsumption')?.value) || 2.2,
    initial_operating_hours: parseFloat(document.getElementById('newGenInitialHours')?.value) || 0.0,
    initial_fuel_tank_level_l: parseFloat(document.getElementById('newGenInitialFuel')?.value) || 0.0,
    maintenance_interval_hours: parseFloat(document.getElementById('newGenMaintInterval')?.value) || 300.0,
    work_schedule_start: "08:00",
    work_schedule_end: "20:00",
    timezone: "Europe/Kyiv"
  };

  try {
    const created = await api('/generator', {
      method: 'POST',
      body: JSON.stringify(body)
    });
    // Switch facility context if created on another facility
    currentFacilityId = chosenFacilityId;
    localStorage.setItem('sd_last_facility_id', currentFacilityId);
    if (document.getElementById('facilitySelect')) {
      document.getElementById('facilitySelect').value = currentFacilityId;
    }

    currentGeneratorId = created.id;
    localStorage.setItem('sd_last_generator_id', currentGeneratorId);
    localStorage.setItem(`sd_last_gen_facility_${currentFacilityId}`, currentGeneratorId);

    await loadGeneratorsList(currentFacilityId);
    if (document.getElementById('generatorSelect')) {
      document.getElementById('generatorSelect').value = created.id;
    }
    await Promise.all([
      loadAllData(),
      window.renderAdminFacilitiesAndGenerators(true)
    ]);
    closeModal('modalCreateGenerator');
    showToast(`Генератор "${created.name}" успішно створено!`, 'success');
  } catch (err) {
    showToast(err.message, 'error');
  }
});

// Quick Edit Facility Modal Handlers
window.openQuickEditFacilityModal = async function(facId = null) {
  if (!hasPermission('facility:configure')) {
    showToast("Редагування об'єкта доступне лише Адміністратору", 'warning');
    return;
  }
  const targetFacId = facId ? Number(facId) : (currentFacilityId ? Number(currentFacilityId) : null);
  if (!targetFacId) {
    showToast("Будь ласка, спочатку оберіть об'єкт", "warning");
    return;
  }
  try {
    await window.ViewLoader?.ensureModal('modalQuickEditFacility');
    const fac = await api(`/facilities/${encodeURIComponent(targetFacId)}`);
    document.getElementById('quickEditFacilityId').value = fac.id;
    document.getElementById('quickEditFacilityName').value = fac.name || '';
    document.getElementById('quickEditFacilityAddress').value = fac.address || '';
    if (document.getElementById('quickEditFacilityCity')) {
      document.getElementById('quickEditFacilityCity').value = fac.city || '';
    }
    document.getElementById('quickEditFacilityDescription').value = fac.description || '';

    const yasnoEn = document.getElementById('quickEditFacilityYasnoEnabled');
    if (yasnoEn) {
      yasnoEn.checked = !!fac.yasno_enabled;
      const fFields = document.getElementById('quickEditFacilityYasnoFields');
      if (fFields) fFields.style.display = yasnoEn.checked ? 'grid' : 'none';
    }
    const dsoSel = document.getElementById('quickEditFacilityYasnoDso');
    const facDsoId = fac.yasno_dso_id || 301;
    if (dsoSel) dsoSel.value = String(facDsoId);
    const provSel = document.getElementById('quickEditFacilityFuelProvider');
    if (provSel) provSel.value = (fac.default_fuel_provider || 'wog').toLowerCase();

    await openModal('modalQuickEditFacility');
    if (fac.yasno_enabled) {
      window.loadYasnoOptionsForModal('quickEditFacility', facDsoId, fac.yasno_group || '', false);
    } else {
      const manualEl = document.getElementById('quickEditFacilityYasnoGroupManual');
      if (manualEl) manualEl.value = fac.yasno_group || '';
    }
  } catch (err) {
    showToast(err.message || "Не вдалося завантажити дані об'єкта", 'error');
  }
};

document.addEventListener('submit', async (e) => {
  if (!e.target || e.target.id !== 'quickEditFacilityForm') return;
  e.preventDefault();
  const facId = parseInt(document.getElementById('quickEditFacilityId').value);
  const name = document.getElementById('quickEditFacilityName').value.trim();
  const address = document.getElementById('quickEditFacilityAddress').value.trim();
  let city = document.getElementById('quickEditFacilityCity')?.value?.trim() || null;
  if (city) {
    city = city.replace(/^(?:м\.|місто|смт|с\.)\s*/i, '');
    const cParts = city.split(/[,;]/);
    if (cParts.length > 1 && cParts[0].trim()) city = cParts[0].trim();
  }
  const description = document.getElementById('quickEditFacilityDescription').value.trim();

  const { yasno_enabled, yasno_dso_id, yasno_region_id, yasno_group } = getFacilityYasnoPayload('quickEditFacility');
  const default_fuel_provider = (document.getElementById('quickEditFacilityFuelProvider')?.value || 'wog').toLowerCase();

  try {
    const updated = await api(`/facilities/${facId}`, {
      method: 'PUT',
      body: JSON.stringify({
        name, address, city, description,
        yasno_enabled, yasno_dso_id, yasno_group, yasno_region_id,
        default_fuel_provider
      })
    });
    window.invalidateFacilitiesCache?.();
    await loadFacilitiesList(true);
    if (document.getElementById('facilitySelect')) {
      document.getElementById('facilitySelect').value = updated.id;
    }
    await Promise.all([
      loadAllData(),
      window.renderAdminFacilitiesAndGenerators(true),
      typeof loadFuelData === 'function' ? loadFuelData() : Promise.resolve()
    ]);
    closeModal('modalQuickEditFacility');
    showToast(`Об'єкт "${updated.name}" успішно оновлено!`, 'success');
  } catch (err) {
    showToast(err.message, 'error');
  }
});

// Quick Edit Generator Modal Handlers
window.openQuickEditGeneratorModal = async function(genId = null) {
  if (!hasPermission('generator:configure')) {
    showToast('Редагування генератора доступне лише Адміністратору', 'warning');
    return;
  }
  const targetGenId = genId ? Number(genId) : (currentGeneratorId ? Number(currentGeneratorId) : null);
  if (!targetGenId) {
    showToast("Будь ласка, спочатку оберіть генератор", "warning");
    return;
  }
  try {
    await window.ViewLoader?.ensureModal('modalQuickEditGenerator');
    const gen = (currentGenerator && Number(currentGenerator.id) === targetGenId)
      ? currentGenerator
      : await api(`/generator?generator_id=${encodeURIComponent(targetGenId)}`);
    document.getElementById('quickEditGenId').value = gen.id;
    document.getElementById('quickEditGenName').value = gen.name || '';
    document.getElementById('quickEditGenModel').value = gen.model || '';
    document.getElementById('quickEditGenSerial').value = gen.serial_number || '';
    const roundClean = (v, dec = 2) => (v === null || v === undefined || v === '') ? '' : Number(Number(v).toFixed(dec));
    document.getElementById('quickEditGenPower').value = roundClean(gen.rated_power_kw, 1);
    document.getElementById('quickEditGenTank').value = roundClean(gen.tank_capacity_l, 1);
    document.getElementById('quickEditGenConsumption').value = roundClean(gen.nominal_consumption_l_per_h, 2);
    if (document.getElementById('quickEditGenFuelType')) {
      document.getElementById('quickEditGenFuelType').value = gen.fuel_type || 'А-95';
    }
    const maintIntEl = document.getElementById('quickEditGenMaintInterval');
    if (maintIntEl) {
      maintIntEl.value = roundClean(
        gen.maintenance_interval_hours ?? window.systemSettingsCache?.default_maintenance_interval_hours ?? 300,
        1
      );
    }
    await openModal('modalQuickEditGenerator');
  } catch (err) {
    showToast(err.message || 'Не вдалося завантажити дані генератора', 'error');
  }
};

document.addEventListener('submit', async (e) => {
  if (!e.target || e.target.id !== 'quickEditGeneratorForm') return;
  e.preventDefault();
  const genId = parseInt(document.getElementById('quickEditGenId').value);
  const body = {
    name: document.getElementById('quickEditGenName').value.trim(),
    model: document.getElementById('quickEditGenModel').value.trim(),
    serial_number: document.getElementById('quickEditGenSerial').value.trim(),
    rated_power_kw: parseFloat(document.getElementById('quickEditGenPower').value),
    tank_capacity_l: parseFloat(document.getElementById('quickEditGenTank').value),
    fuel_type: document.getElementById('quickEditGenFuelType').value,
    nominal_consumption_l_per_h: parseFloat(document.getElementById('quickEditGenConsumption').value),
    maintenance_interval_hours: parseFloat(document.getElementById('quickEditGenMaintInterval')?.value) || undefined
  };

  try {
    const updated = await api(`/generator/${genId}`, {
      method: 'PUT',
      body: JSON.stringify(body)
    });
    await loadGeneratorsList(currentFacilityId);
    if (document.getElementById('generatorSelect') && Number(updated.id) === Number(currentGeneratorId)) {
      document.getElementById('generatorSelect').value = updated.id;
    }
    await Promise.all([
      loadAllData(),
      window.renderAdminFacilitiesAndGenerators(true)
    ]);
    closeModal('modalQuickEditGenerator');
    showToast(`Генератор "${updated.name}" успішно оновлено!`, 'success');
  } catch (err) {
    showToast(err.message, 'error');
  }
});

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
    await loadUsersData();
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

  // Secret password fields: never reveal existing secrets, show hint placeholder when active
  const secretFields = [
    ['srvOpenWeatherKey', cfg.openweather_api_key, 'API ключ OpenWeatherMap'],
    ['srvAlertsInUaToken', cfg.alerts_in_ua_token, 'Токен Bearer alerts.in.ua'],
    ['srvUkraineAlarmKey', cfg.ukraine_alarm_api_key, 'API ключ api.ukrainealarm.com'],
    ['srvTelegramBotToken', cfg.telegram_bot_token, 'Токен Telegram-бота з @BotFather'],
    ['srvGoogleClientSecret', cfg.google_client_secret, 'GOCSPX-... (Google OAuth Client Secret)']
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
    google: 'srvGoogleClientSecret'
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




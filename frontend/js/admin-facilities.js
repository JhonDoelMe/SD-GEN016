// Admin: Facilities, Generators & YASNO Configuration Modals
let pendingDeleteGeneratorId = null;
let pendingDeleteFacilityId = null;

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
          ? `<button type="button" class="btn-action" style="padding:0.25rem 0.5rem;min-height:auto;font-size:0.8rem;border-color:rgba(239,68,68,0.45);color:#f87171;" data-csp-click="openDeleteFacilityModal" data-csp-arg="${Number(f.id)}" title="Видалити об'єкт">🗑️</button>`
          : `<button type="button" class="btn-action" disabled style="padding:0.25rem 0.5rem;min-height:auto;font-size:0.8rem;opacity:0.45;cursor:not-allowed;" title="Видалення об'єктів доступне лише Головному адміністратору">🔒</button>`;
        const actionsHtml = canFac ? `
          <div style="display:flex;gap:0.35rem;justify-content:center;">
            <button type="button" class="btn-action" style="padding:0.25rem 0.5rem;min-height:auto;font-size:0.8rem;" data-csp-click="openQuickEditFacilityModal" data-csp-arg="${Number(f.id)}" title="Налаштування об'єкта">✏️</button>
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
            <button type="button" class="btn-action" style="padding:0.25rem 0.5rem;min-height:auto;font-size:0.8rem;" data-csp-click="openQuickEditGeneratorModal" data-csp-arg="${Number(g.id)}" title="Редагувати генератор">✏️</button>
            <button type="button" class="btn-action" style="padding:0.25rem 0.5rem;min-height:auto;font-size:0.8rem;border-color:rgba(239,68,68,0.45);color:#f87171;" data-csp-click="openDeleteGeneratorModal" data-csp-arg="${Number(g.id)}" title="Видалити генератор">🗑️</button>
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

// 2. Fuel Management
let cachedFuelPrices = null;

async function fetchFuelPricesCache() {
  try {
    cachedFuelPrices = await api('/system/fuel-prices');
  } catch (_) {}
  return cachedFuelPrices;
}

let cachedReceiptFacilities = [];
let _receiptModalPools = [];
window._pendingReceiptTarget = null;

window.openUnifiedCanisterReceiveModal = async function (poolId) {
  const pool = (window._cachedCanisterPools || []).find(p => Number(p.id) === Number(poolId));
  if (pool) {
    window._pendingReceiptTarget = {
      facilityId: Number(pool.facility_id),
      stockId: Number(pool.stock_id),
      poolId: Number(pool.id),
    };
  }
  await openModal('modalReceipt');
};

window.onReceiptFuelProviderChange = function () {
  const provider = (document.getElementById('recFuelProvider')?.value || 'wog').toLowerCase();
  const typeSel = document.getElementById('recFuelType');
  if (typeSel) {
    const curVal = typeSel.value;
    if (provider === 'okko') {
      typeSel.innerHTML = `
        <option value="А-95" selected>А-95 (OKKO А-95 Євро)</option>
        <option value="А-95 Pulls">А-95 Pulls (OKKO Pulls 95)</option>
        <option value="ДП">ДП (OKKO ДП Євро)</option>
        <option value="ДП Pulls">ДП Pulls (OKKO Pulls Дизель)</option>
        <option value="А-100 Pulls">А-100 Pulls (OKKO Pulls 100)</option>
        <option value="ГАЗ">ГАЗ (OKKO СПБТ)</option>
        <option value="А-92">А-92</option>
      `;
    } else if (provider === 'other') {
      typeSel.innerHTML = `
        <option value="А-95" selected>А-95</option>
        <option value="ДП">ДП</option>
        <option value="А-92">А-92</option>
        <option value="ГАЗ">ГАЗ</option>
      `;
    } else {
      typeSel.innerHTML = `
        <option value="А-95" selected>А-95 (WOG 95 Євро5-Е10)</option>
        <option value="А-95 Mustang">А-95 Mustang (WOG 95 Mustang)</option>
        <option value="ДП">ДП (WOG ДП Євро5)</option>
        <option value="ДП Mustang+">ДП Mustang+ (WOG ДП Mustang+)</option>
        <option value="ГАЗ">ГАЗ (WOG LPG)</option>
        <option value="А-92">А-92</option>
      `;
    }
    if ([...typeSel.options].some((o) => o.value === curVal)) {
      typeSel.value = curVal;
    }
  }
  updateReceiptPriceEstimate();
};

function _getSelectedReceiptPool() {
  const poolId = parseInt(document.getElementById('recCanisterPool')?.value || '0', 10);
  if (!poolId) return null;
  return _receiptModalPools.find(p => Number(p.id) === poolId && p.is_active) || null;
}

window.updateReceiptPriceEstimate = function () {
  const hintEl = document.getElementById('recAutoPriceHint');
  if (!hintEl) return;
  const provider = (document.getElementById('recFuelProvider')?.value || 'wog').toLowerCase();
  const selPool = _getSelectedReceiptPool();
  const inCanisterMode = document.getElementById('recCanisterModeBox')?.style.display !== 'none' && !!selPool;

  const fuelType = inCanisterMode ? (selPool.fuel_type || 'А-95') : (document.getElementById('recFuelType')?.value || 'А-95');
  const cnt = inCanisterMode ? Math.max(0, parseInt(document.getElementById('recCanisterCount')?.value || '0', 10) || 0) : 0;
  const vol = inCanisterMode ? Number(selPool.canister_volume_l || 20) : 0;
  const litersVal = inCanisterMode ? (cnt * vol) : (parseFloat(document.getElementById('recLiters')?.value || '0') || 0);

  const rawCost = document.getElementById('recCostTotal')?.value?.trim() || '';
  const costVal = rawCost ? parseFloat(rawCost) : 0;

  const isOkko = provider === 'okko';
  const fallbacks = isOkko ? {
    'А-95': 92.90, 'А-95 Pulls': 95.90, 'А-100 Pulls': 102.90,
    'ДП': 106.90, 'ДП Pulls': 109.90, 'ГАЗ': 59.90, 'А-92': 92.90
  } : {
    'А-95': 92.90, 'А-95 Mustang': 95.90, 'А-100 Mustang': 102.90,
    'ДП': 103.50, 'ДП Mustang+': 106.50, 'ГАЗ': 52.50, 'А-92': 89.90
  };

  const fuelsMap = isOkko ? cachedFuelPrices?.okko_fuels : cachedFuelPrices?.fuels;
  const fuelEntry = fuelsMap?.[fuelType] || cachedFuelPrices?.fuels?.[fuelType];
  const unitPrice = fuelEntry ? Number(fuelEntry.effective_price) : (fallbacks[fuelType] || 92.90);
  const provLabel = isOkko ? 'АЗК OKKO' : (provider === 'other' ? 'Власна ціна' : 'АЗК WOG');

  if (inCanisterMode) {
    const freeSlots = Number(selPool.away_refill_count || 0) + Number(selPool.empty_count || 0);
    if (cnt > freeSlots) {
      hintEl.innerHTML = `<span style="color:#ef4444; font-weight:600;">⚠️ Доступно лише ${freeSlots} незаповнених каністр (на АЗС: ${Number(selPool.away_refill_count)}, порожніх: ${Number(selPool.empty_count)}).</span>`;
      return;
    }
    const prefix = `🛢️ <b>${cnt} шт. × ${vol.toFixed(0)} л = ${litersVal.toFixed(1)} л</b> (${escapeHtml(fuelType)})`;
    if (costVal > 0 && litersVal > 0) {
      hintEl.innerHTML = `${prefix} • Сума за чеком: <b style="color:#4ade80;">${costVal.toFixed(2)} грн</b> (${(costVal / litersVal).toFixed(2)} грн/л)`;
    } else if (litersVal > 0) {
      hintEl.innerHTML = `${prefix} • ${provLabel}: ~<b style="color:#4ade80;">${(litersVal * unitPrice).toFixed(2)} грн</b> (${unitPrice.toFixed(2)} грн/л) • На АЗС: ${Number(selPool.away_refill_count)}, порожніх: ${Number(selPool.empty_count)}`;
    } else {
      hintEl.innerHTML = `💡 Введіть кількість привезених каністр (доступно: <b>${freeSlots} шт.</b>).`;
    }
    return;
  }

  if (costVal > 0 && litersVal > 0) {
    const manualPerL = (costVal / litersVal).toFixed(2);
    hintEl.innerHTML = `✅ Сума за чеком: <b style="color:#4ade80;">${costVal.toFixed(2)} грн</b> (<b>${manualPerL} грн/л</b>)`;
  } else if (litersVal > 0) {
    const autoSum = (litersVal * unitPrice).toFixed(2);
    hintEl.innerHTML = `💡 Авторозрахунок <b>${escapeHtml(fuelType)}</b> (${provLabel}): <b>${unitPrice.toFixed(2)} грн/л</b> → <b style="color:#4ade80;">${autoSum} грн</b>`;
  } else {
    hintEl.innerHTML = `💡 Діюча ціна <b>${escapeHtml(fuelType)}</b> (${provLabel}): <b>${unitPrice.toFixed(2)} грн/л</b>.`;
  }
};

window.onReceiptStockChange = function () {
  const stockId = parseInt(document.getElementById('recStock')?.value || '0', 10);
  const canBox = document.getElementById('recCanisterModeBox');
  const litBox = document.getElementById('recLitersModeBox');
  const noPoolHint = document.getElementById('recNoPoolHint');
  const poolSel = document.getElementById('recCanisterPool');
  const cntInput = document.getElementById('recCanisterCount');
  const litInput = document.getElementById('recLiters');
  const modalTitle = document.getElementById('recModalTitle');

  const poolsForStock = _receiptModalPools.filter(p => Number(p.stock_id) === stockId && p.is_active);
  if (poolsForStock.length > 0 && poolSel) {
    if (canBox) canBox.style.display = 'block';
    if (litBox) litBox.style.display = 'none';
    if (noPoolHint) noPoolHint.style.display = 'none';
    if (cntInput) cntInput.required = true;
    if (litInput) litInput.required = false;
    if (modalTitle) modalTitle.innerText = '📥 Прийом палива (у каністрах)';

    poolSel.innerHTML = poolsForStock.map(p => {
      const free = Number(p.away_refill_count || 0) + Number(p.empty_count || 0);
      return `<option value="${Number(p.id)}">${escapeHtml(p.name)} (${Number(p.canister_volume_l).toFixed(0)}л • вільно ${free}/${Number(p.total_count)} шт.)</option>`;
    }).join('');

    const pending = window._pendingReceiptTarget;
    if (pending && pending.poolId && poolsForStock.some(p => Number(p.id) === pending.poolId)) {
      poolSel.value = String(pending.poolId);
    }
    const selPool = _getSelectedReceiptPool() || poolsForStock[0];
    if (cntInput && selPool) {
      const away = Number(selPool.away_refill_count || 0);
      const free = away + Number(selPool.empty_count || 0);
      cntInput.max = String(Math.max(1, free));
      cntInput.value = String(away > 0 ? away : (free > 0 ? 1 : 0));
    }
  } else {
    if (canBox) canBox.style.display = 'none';
    if (litBox) litBox.style.display = 'block';
    if (noPoolHint) noPoolHint.style.display = 'block';
    if (cntInput) cntInput.required = false;
    if (litInput) litInput.required = true;
    if (modalTitle) modalTitle.innerText = '📥 Прийом палива на склад';
  }
  updateReceiptPriceEstimate();
};

async function setupReceiptModal() {
  try {
    ['recLiters', 'recCostTotal', 'recDriver', 'recNumber', 'recComment'].forEach((elId) => {
      const el = document.getElementById(elId);
      if (el) el.value = '';
    });
    if (typeof window.clearReceiptPhotoSelection === 'function') {
      window.clearReceiptPhotoSelection();
    }
    const canCountEl = document.getElementById('recCanisterCount');
    if (canCountEl) canCountEl.value = '1';

    // Refresh WOG/OKKO prices asynchronously without ever blocking modal appearance or stock list
    if (typeof fetchFuelPricesCache === 'function') {
      fetchFuelPricesCache()
        .then(() => {
          if (typeof updateReceiptPriceEstimate === 'function') updateReceiptPriceEstimate();
        })
        .catch(() => {});
    }

    const facilities = await (
      typeof window.getFacilitiesCached === 'function' ? window.getFacilitiesCached() : api('/facilities')
    );
    cachedReceiptFacilities = facilities || [];
    const facSel = document.getElementById('recFacility');
    const pending = window._pendingReceiptTarget;
    if (facSel && facilities && facilities.length > 0) {
      facSel.innerHTML = facilities.map(f => `<option value="${Number(f.id)}">${escapeHtml(f.name)}</option>`).join('');
      const targetFac = pending?.facilityId || currentFacilityId;
      if (targetFac && facilities.some(f => Number(f.id) === Number(targetFac))) {
        facSel.value = String(targetFac);
      }
    }
    await updateReceiptStocks();
    window._pendingReceiptTarget = null;
  } catch (err) {
    console.warn('setupReceiptModal error:', err);
  }
}

async function updateReceiptStocks() {
  const facSel = document.getElementById('recFacility');
  const stockSel = document.getElementById('recStock');
  const provSel = document.getElementById('recFuelProvider');
  if (!facSel || !stockSel) return;
  const facId = parseInt(facSel.value, 10);

  if (provSel && cachedReceiptFacilities && cachedReceiptFacilities.length > 0) {
    const fac = cachedReceiptFacilities.find(f => Number(f.id) === facId);
    if (fac && fac.default_fuel_provider) {
      provSel.value = fac.default_fuel_provider.toLowerCase();
      onReceiptFuelProviderChange();
    }
  }
  try {
    const [stocks, pools] = await Promise.all([
      api(`/fuel/stocks?facility_id=${encodeURIComponent(facId)}`),
      api(`/fuel/canisters?facility_id=${encodeURIComponent(facId)}`).catch(() => [])
    ]);
    _receiptModalPools = Array.isArray(pools) ? pools : [];
    if (!stocks || stocks.length === 0) {
      stockSel.innerHTML = '<option value="">(Немає складів — створіть новий склад)</option>';
    } else {
      stockSel.innerHTML = stocks.map(s => `<option value="${Number(s.id)}">${escapeHtml(s.name)} (${Number(s.current_balance_l).toFixed(1)} л)</option>`).join('');
      const pending = window._pendingReceiptTarget;
      if (pending && pending.stockId && stocks.some(s => Number(s.id) === pending.stockId)) {
        stockSel.value = String(pending.stockId);
      }
    }
    window.onReceiptStockChange();
  } catch (_) {
    stockSel.innerHTML = '<option value="">(Помилка завантаження)</option>';
  }
}

document.addEventListener('change', (e) => {
  if (e.target && e.target.id === 'recFacility') updateReceiptStocks();
});

async function setupNewStockModal() {
  try {
    const facilities = typeof window.getFacilitiesCached === 'function' ? await window.getFacilitiesCached() : await api('/facilities');
    const facSel = document.getElementById('newStockFacility');
    if (facSel && facilities && facilities.length > 0) {
      facSel.innerHTML = facilities.map(f => `<option value="${Number(f.id)}">${escapeHtml(f.name)}</option>`).join('');
      if (currentFacilityId && facilities.some(f => f.id === currentFacilityId)) {
        facSel.value = currentFacilityId;
      }
    }
  } catch (err) {
    console.warn('setupNewStockModal error:', err);
  }
}

async function setupTransferModal() {
  try {
    const litersEl = document.getElementById('transLiters');
    const commentEl = document.getElementById('transComment');
    if (litersEl) litersEl.value = '';
    if (commentEl) commentEl.value = '';
    const stockSel = document.getElementById('transStock');
    const genSel = document.getElementById('transGenerator');
    const qFac = currentFacilityId ? `?facility_id=${encodeURIComponent(currentFacilityId)}` : '';

    const [stocks, gens, pools] = await Promise.all([
      api(`/fuel/stocks${qFac}`),
      api(`/generator/list${qFac}`),
      api(`/fuel/canisters${qFac}`).catch(() => []),
    ]);
    window._cachedCanisterPools = Array.isArray(pools) ? pools : [];
    if (stockSel) {
      if (!stocks || stocks.length === 0) {
        stockSel.innerHTML = '<option value="">(Немає доступних складів)</option>';
      } else {
        stockSel.innerHTML = stocks.map(s => `<option value="${Number(s.id)}">${escapeHtml(s.name)} (${s.current_balance_l.toFixed(1)} л, ${escapeHtml(s.fuel_type || 'А-95')})</option>`).join('');
      }
    }

    window._transferModalStocks = stocks || [];
    window._transferModalGens = gens || [];
    if (genSel) {
      if (!gens || gens.length === 0) {
        genSel.innerHTML = '<option value="">(Немає генераторів)</option>';
      } else {
        genSel.innerHTML = gens.map(g => {
          const cap = Number(g.tank_capacity_l || 25.0);
          const cur = Number(g.live_fuel_tank_level_l ?? g.fuel_tank_level_l ?? 0);
          const free = Math.max(0, cap - cur);
          const isRun = String(g.status || '').toUpperCase() === 'RUNNING';
          const statusPart = isRun
            ? `⚡ ПРАЦЮЄ, в баку: ~${cur.toFixed(1)} / ${cap.toFixed(1)} л`
            : `в баку: ${cur.toFixed(1)} / ${cap.toFixed(1)} л • вільно: ${free.toFixed(1)} л`;
          return `<option value="${Number(g.id)}">${escapeHtml(g.name)} (${escapeHtml(g.model)}, ${statusPart})</option>`;
        }).join('');
        if (currentGeneratorId && gens.some(g => g.id === currentGeneratorId)) genSel.value = currentGeneratorId;
        if (typeof window.updateTransferCapacityHint === 'function') window.updateTransferCapacityHint();
      }
    }
  } catch (err) {
    console.warn('setupTransferModal error:', err);
  }
}

// loadFuelSummary lives in dashboard.js (loaded eagerly for KPI cards); reuse safely here.

window._cachedCanisterPools = [];

const CANISTER_OP_UA = {
  'POOL_CREATED': { label: 'Створено пул', color: '#38bdf8' },
  'POOL_CONFIGURED': { label: 'Коригування пулу', color: '#a78bfa' },
  'DISPATCH_REFILL': { label: 'Віддано на АЗС', color: '#fbbf24' },
  'RECEIVE_REFILL': { label: 'Привезено з АЗС', color: '#4ade80' },
  'RETURN_EMPTY': { label: 'Повернуто порожні', color: '#94a3b8' },
  'CONSUME_TRANSFER': { label: 'Заправка бака', color: '#60a5fa' },
  'DIRECT_RECEIPT': { label: 'Пряме оприбутк.', color: '#4ade80' },
  'POOL_ADJUSTMENT': { label: 'Коригування (Аудит)', color: '#c084fc' },
  'RECEIPT_EDIT': { label: 'Правка надходження', color: '#f59e0b' }
};

async function loadFuelData() {
  try {
    const qFac = currentFacilityId ? `?facility_id=${encodeURIComponent(currentFacilityId)}` : '';
    const [, stocks, receipts, transfers, pools, canisterTxs] = await Promise.all([
      typeof window.loadFuelSummary === 'function' ? window.loadFuelSummary() : Promise.resolve(),
      api(`/fuel/stocks${qFac}`),
      api(`/fuel/receipts${qFac}`),
      api(`/fuel/transfers${qFac}`),
      api(`/fuel/canisters${qFac}`).catch(() => []),
      api(`/fuel/canisters/transactions${qFac}`).catch(() => [])
    ]);

    window._cachedCanisterPools = Array.isArray(pools) ? pools : [];
    renderCanisterPoolsSection(window._cachedCanisterPools, Array.isArray(canisterTxs) ? canisterTxs : []);

    // Stocks Table
    window._cachedFuelStocks = Array.isArray(stocks) ? stocks : [];
    const sTbody = document.querySelector('#fuelStocksTable tbody');
    if (sTbody) {
      sTbody.innerHTML = stocks.map((s) => {
        const canisterSub = s.has_canister_pools
          ? `<div style="font-size: 0.74rem; color: var(--text-muted); margin-top: 2px;">🛢️ Повних: ${Number(s.canisters_full)}/${Number(s.canisters_total)} • Порожніх: ${Number(s.canisters_empty)} • АЗС: ${Number(s.canisters_away)} • Резерв: ${Number(s.canister_reserve_l || 0).toFixed(1).replace('.', ',')} л</div>`
          : '';
        return `
        <tr>
          <td>#${Number(s.id)}</td>
          <td><b>${escapeHtml(s.name)}</b>${canisterSub}</td>
          <td>${escapeHtml(s.facility_name || '-')}</td>
          <td><span class="badge badge-stopped">${escapeHtml(s.fuel_type)}</span></td>
          <td><b style="color:#38bdf8;">${formatLiters(s.current_balance_l)}</b></td>
          <td>${formatDateTime(s.updated_at)}</td>
          <td style="white-space:nowrap; text-align:center;">
            ${hasPermission('fuel:configure') ? `
              <button class="btn-action" style="padding: 0.25rem 0.5rem; min-height: auto; font-size: 0.8rem; display: inline-flex;" data-csp-click="openEditStockModalById" data-csp-arg="${Number(s.id)}" title="Редагувати склад">✏️</button>
              <button class="btn-action" style="padding: 0.25rem 0.5rem; min-height: auto; font-size: 0.8rem; display: inline-flex; border-color: #ef4444; color: #f87171;" data-csp-click="deleteFuelStockById" data-csp-arg="${Number(s.id)}" title="Видалити склад">🗑️</button>
            ` : `
              <button class="btn-action btn-disabled-role" disabled style="padding: 0.25rem 0.5rem; min-height: auto; font-size: 0.8rem; display: inline-flex; opacity: 0.35; cursor: not-allowed;" title="Редагування складу доступне лише Адміністратору">✏️</button>
              <button class="btn-action btn-disabled-role" disabled style="padding: 0.25rem 0.5rem; min-height: auto; font-size: 0.8rem; display: inline-flex; opacity: 0.35; cursor: not-allowed; border-color: rgba(255,255,255,0.15); color: var(--text-muted);" title="Видалення складу доступне лише Адміністратору">🗑️</button>
            `}
          </td>
        </tr>
      `;
      }).join('') || '<tr><td colspan="7" style="text-align:center; color:var(--text-muted)">Складів ПММ не знайдено</td></tr>';
    }

    // Receipts Table (Paginated: 10 per page)
    window._fuelReceiptsMap = {};
    (receipts || []).forEach((r) => { window._fuelReceiptsMap[r.id] = r; });
    const canEditReceipts = typeof isAdmin === 'function' && isAdmin();
    const canAttachReceiptPhoto = typeof hasPermission === 'function' && hasPermission('fuel:receipt');

    window.renderPaginatedTable('fuelReceiptsTable', receipts, (r) => {
      const provLow = (r.fuel_provider || 'wog').toLowerCase();
      let provBadge = '<span class="badge" style="background: rgba(34, 197, 94, 0.2); color: #4ade80; border: 1px solid rgba(34, 197, 94, 0.4);">WOG</span>';
      if (provLow === 'okko') {
        provBadge = '<span class="badge" style="background: rgba(234, 179, 8, 0.2); color: #facc15; border: 1px solid rgba(234, 179, 8, 0.4);">OKKO</span>';
      } else if (provLow === 'other') {
        provBadge = '<span class="badge" style="background: rgba(148, 163, 184, 0.2); color: #cbd5e1; border: 1px solid rgba(148, 163, 184, 0.4);">Інша АЗС</span>';
      }

      const iso = String(r.created_at || '');
      const utcIso = /([zZ]|[+-]\d{2}:\d{2})$/.test(iso) ? iso : `${iso}Z`;
      const ageHours = (Date.now() - Date.parse(utcIso)) / 3600000;
      const hoursLeft = Math.max(0, 72 - ageHours);
      const isEditable = canEditReceipts && Number.isFinite(ageHours) && ageHours >= 0 && ageHours <= 72;

      const actionBtns = [];
      if (r.has_photo) {
        actionBtns.push(
          `<button type="button" class="btn-action" style="padding: 0.25rem 0.5rem; min-height: auto; font-size: 0.82rem; border-color: rgba(56,189,248,0.45);" data-csp-click="openReceiptPhotoViewer" data-csp-arg="${Number(r.id)}" title="Переглянути фото чека">🧾</button>`
        );
      } else if (canAttachReceiptPhoto) {
        actionBtns.push(
          `<button type="button" class="btn-action" style="padding: 0.25rem 0.45rem; min-height: auto; font-size: 0.82rem; opacity: 0.82;" data-csp-click="triggerAttachReceiptPhoto" data-csp-arg="${Number(r.id)}" data-csp-arg2="true" title="Сфотографувати чек камерою">📸</button>`,
          `<button type="button" class="btn-action" style="padding: 0.25rem 0.45rem; min-height: auto; font-size: 0.82rem; opacity: 0.78;" data-csp-click="triggerAttachReceiptPhoto" data-csp-arg="${Number(r.id)}" data-csp-arg2="false" title="Обрати фото чека з галереї">🖼️</button>`
        );
      }
      if (isEditable) {
        actionBtns.push(
          `<button type="button" class="btn-action" style="padding: 0.25rem 0.5rem; min-height: auto; font-size: 0.82rem;" data-csp-click="openEditReceiptModal" data-csp-arg="${Number(r.id)}" title="Редагувати надходження (залишилось ~${Math.ceil(hoursLeft)} год)">✏️</button>`
        );
      }
      const actionCell = actionBtns.length
        ? `<div style="display: inline-flex; gap: 0.3rem; align-items: center; justify-content: center;">${actionBtns.join('')}</div>`
        : '<span style="color: var(--text-muted); font-size: 0.78rem;">—</span>';

      return `
        <tr>
          <td>${formatDateTime(r.created_at)}</td>
          <td>${escapeHtml(r.facility_name || '-')}</td>
          <td><b>${escapeHtml(r.stock_name || '-')}</b></td>
          <td>${provBadge}</td>
          <td><b>${formatLiters(r.liters)}</b></td>
          <td>${formatMoney(r.cost_total)}</td>
          <td>${formatPricePerLiter(r.price_per_liter)}</td>
          <td>${escapeHtml(r.driver_name)}</td>
          <td>${escapeHtml(r.receipt_number)}</td>
          <td>${escapeHtml(r.user_name || '-')}</td>
          <td style="text-align: center;">${actionCell}</td>
        </tr>
      `;
    }, 11, 'Надходжень не зареєстровано', 10);

    // Transfers Table (Paginated: 10 per page)
    window.renderPaginatedTable('fuelTransfersTable', transfers, (t) => {
      let canNote = '';
      if (t.used_from_reserve_l !== null && t.used_from_reserve_l !== undefined) {
        const resPart = Number(t.used_from_reserve_l) > 0 ? `резерв ${Number(t.used_from_reserve_l).toFixed(1)} л` : '';
        const canPart = Number(t.opened_canisters_count) > 0 ? `${Number(t.opened_canisters_count)} кан.` : '';
        const joined = [resPart, canPart].filter(Boolean).join(' + ');
        if (joined) {
          canNote = `<div style="font-size: 0.72rem; color: var(--text-muted); margin-top: 2px;">🛢️ ${joined} (зал. рез. ${Number(t.canister_reserve_after_l || 0).toFixed(1)} л)</div>`;
        }
      }
      return `
      <tr>
        <td>${formatDateTime(t.created_at)}</td>
        <td>${escapeHtml(t.stock_name || '-')}</td>
        <td><b>${escapeHtml(t.generator_name || '-')}</b></td>
        <td><b style="color:#38bdf8;">+${formatLiters(t.liters)}</b>${canNote}</td>
        <td>${formatLiters(t.source_balance_before)} → ${formatLiters(t.source_balance_after)}</td>
        <td>${formatLiters(t.tank_balance_before)} → ${formatLiters(t.tank_balance_after)}</td>
        <td>${escapeHtml(t.comment || '-')}</td>
        <td>${escapeHtml(t.user_name || '-')}</td>
      </tr>
    `;
    }, 8, 'Заправок не зареєстровано', 10);
  } catch (_) {}
}

// Unified Receipt Form Submit (Canister mode when pool exists, or fallback liters)
document.addEventListener('submit', async (e) => {
  if (!e.target || e.target.id !== 'receiptForm') return;
  e.preventDefault();
  const submitBtn = e.target.querySelector('button[type="submit"]');
  if (submitBtn && submitBtn.disabled) return;

  const stockVal = document.getElementById('recStock').value;
  if (!stockVal) {
    showToast('Будь ласка, оберіть склад ПММ або створіть його', 'error');
    return;
  }

  const selPool = _getSelectedReceiptPool();
  const inCanisterMode = document.getElementById('recCanisterModeBox')?.style.display !== 'none' && !!selPool;

  const rawCost = document.getElementById('recCostTotal').value.trim();
  const parsedCost = rawCost ? parseFloat(rawCost) : null;
  const driverName = document.getElementById('recDriver').value.trim();
  const receiptNumber = document.getElementById('recNumber').value.trim();
  const providerVal = document.getElementById('recFuelProvider')?.value || 'wog';
  const commentVal = document.getElementById('recComment').value.trim() || null;

  let canCount = 0;
  let liters = 0;
  if (inCanisterMode) {
    canCount = parseInt(document.getElementById('recCanisterCount').value, 10) || 0;
    const freeSlots = Number(selPool.away_refill_count || 0) + Number(selPool.empty_count || 0);
    if (canCount <= 0) {
      showToast('Вкажіть кількість привезених каністр (>= 1)', 'error');
      return;
    }
    if (canCount > freeSlots) {
      showToast(`У пулі «${selPool.name}» вільно лише ${freeSlots} каністр (на АЗС: ${Number(selPool.away_refill_count)}, порожніх: ${Number(selPool.empty_count)})`, 'error');
      return;
    }
    liters = canCount * Number(selPool.canister_volume_l || 20);
  } else {
    liters = parseFloat(document.getElementById('recLiters').value);
    if (!liters || liters <= 0) {
      showToast('Вкажіть коректну кількість літрів (> 0)', 'error');
      return;
    }
  }

  let forceConfirm = false;
  if (liters > 1000.0) {
    const confirmed = confirm(
      `⚠️ Запобіжник об'єму палива!\n\nВказано ${liters.toFixed(1)} л палива (більше 1000 л).\nПродовжити збереження?`
    );
    if (!confirmed) return;
    forceConfirm = true;
  }
  if (parsedCost && parsedCost > 0 && liters > 0) {
    const pricePerL = parsedCost / liters;
    if (pricePerL < 15.0 || pricePerL > 250.0) {
      const confirmed = confirm(
        `⚠️ Запобіжник вартості палива!\n\nРозрахункова ціна: ${pricePerL.toFixed(2)} грн/л.\nЗберегти чек з цією сумою (${parsedCost.toFixed(2)} грн)?`
      );
      if (!confirmed) return;
      forceConfirm = true;
    }
  }

  const photoFile = _selectedReceiptPhotoFile
    || document.getElementById('recPhotoCameraInput')?.files?.[0]
    || document.getElementById('recPhotoInput')?.files?.[0]
    || null;
  if (photoFile && photoFile.size > 10 * 1024 * 1024) {
    showToast('Розмір фото чека перевищує 10 МБ', 'warning');
    return;
  }

  if (submitBtn) {
    submitBtn.disabled = true;
    submitBtn.innerHTML = 'Збереження...';
  }

  try {
    const recFacilityId = parseInt(document.getElementById('recFacility').value, 10) || currentFacilityId;
    let createdReceiptId = null;
    let queuedOffline = false;
    if (inCanisterMode) {
      const updatedPool = await api(`/fuel/canisters/${encodeURIComponent(selPool.id)}/receive`, {
        method: 'POST',
        body: JSON.stringify({
          count: canCount,
          source: 'auto',
          create_receipt: true,
          fuel_provider: providerVal,
          cost_total: parsedCost && parsedCost > 0 ? parsedCost : null,
          driver_name: driverName,
          receipt_number: receiptNumber,
          comment: commentVal,
          force_confirm: forceConfirm
        }),
        offlineMeta: {
          action_type: 'canister_receive',
          title: 'Прийом заправлених каністр',
          summary: `${canCount} каністр (+${liters.toFixed(1)} л) на склад «${selPool.stock_name || selPool.name}» (чек ${receiptNumber})`,
          facility_id: recFacilityId,
        }
      });
      closeModal('modalReceipt');
      if (updatedPool && updatedPool._queuedOffline) {
        queuedOffline = true;
        showToast(`📥 Прийом ${canCount} каністр (+${liters.toFixed(1)} л) збережено в офлайн-чергу`, 'warning');
      } else {
        createdReceiptId = updatedPool?.last_receipt_id || null;
        showToast(
          `Прийнято ${canCount} каністр (+${liters.toFixed(1)} л) на склад «${updatedPool.stock_name || updatedPool.name}»!`,
          'success'
        );
      }
    } else {
      const saved = await api('/fuel/receipt', {
        method: 'POST',
        body: JSON.stringify({
          facility_id: recFacilityId,
          stock_id: parseInt(stockVal, 10),
          fuel_provider: providerVal,
          liters: liters,
          cost_total: parsedCost && parsedCost > 0 ? parsedCost : null,
          driver_name: driverName,
          receipt_number: receiptNumber,
          fuel_type: document.getElementById('recFuelType').value,
          comment: commentVal,
          force_confirm: forceConfirm
        }),
        offlineMeta: {
          action_type: 'fuel_receipt',
          title: 'Прийом палива на склад ПММ',
          summary: `+${liters.toFixed(1)} л (чек ${receiptNumber})`,
          facility_id: recFacilityId,
        }
      });
      closeModal('modalReceipt');
      if (saved && saved._queuedOffline) {
        queuedOffline = true;
        showToast(`📥 Прийом +${liters.toFixed(1)} л збережено в офлайн-чергу`, 'warning');
      } else {
        createdReceiptId = saved?.id || null;
        showToast(
          `Паливо оприбутковано: +${Number(saved.liters).toFixed(1)} л (${Number(saved.cost_total).toFixed(2)} грн)!`,
          'success'
        );
      }
    }

    if (photoFile) {
      if (queuedOffline) {
        showToast('Фото чека можна буде прикріпити в журналі надходжень після синхронізації.', 'info');
      } else if (createdReceiptId) {
        try {
          const fd = new FormData();
          fd.append('file', photoFile);
          await api(`/fuel/receipts/${encodeURIComponent(createdReceiptId)}/photo`, { method: 'POST', body: fd });
        } catch (photoErr) {
          showToast(`Чек збережено, але не вдалося завантажити фото: ${photoErr.message}`, 'warning');
        }
      }
    }

    document.getElementById('recCostTotal').value = '';
    document.getElementById('recNumber').value = '';
    document.getElementById('recComment').value = '';
    if (document.getElementById('recLiters')) document.getElementById('recLiters').value = '';
    if (typeof window.clearReceiptPhotoSelection === 'function') window.clearReceiptPhotoSelection();
    await Promise.allSettled([loadFuelData(), loadAllData()]);
  } catch (err) {
    showToast(err.message || 'Помилка прийому палива', 'error');
  } finally {
    if (submitBtn) {
      submitBtn.disabled = false;
      submitBtn.innerHTML = 'Зберегти надходження';
    }
  }
});

// Create New Fuel Stock Form Submit
document.addEventListener('submit', async (e) => {
  if (!e.target || e.target.id !== 'newStockForm') return;
  e.preventDefault();
  const facilityId = parseInt(document.getElementById('newStockFacility').value) || currentFacilityId || 1;
  const name = document.getElementById('newStockName').value.trim();
  const fuelType = document.getElementById('newStockFuelType').value;
  const initBal = parseFloat(document.getElementById('newStockInitialBalance').value) || 0.0;

  try {
    const created = await api('/fuel/stock/new', {
      method: 'POST',
      body: JSON.stringify({
        facility_id: facilityId,
        name: name,
        fuel_type: fuelType,
        initial_balance_l: initBal
      })
    });
    document.getElementById('newStockName').value = '';
    document.getElementById('newStockInitialBalance').value = '0.0';
    await loadFuelData();
    if (typeof window.loadFuelSummary === 'function') await window.loadFuelSummary();
    closeModal('modalNewStock');
    showToast(`Склад ПММ "${created.name}" успішно створено!`, 'success');
  } catch (err) {
    showToast(err.message || 'Не вдалося створити склад ПММ', 'error');
  }
});

// Edit Fuel Stock Modal and Form Submit
window.openEditStockModalById = function(id) {
  const s = (window._cachedFuelStocks || []).find(item => Number(item.id) === Number(id));
  if (!s) return;
  return window.openEditStockModal(s.id, s.name, s.fuel_type);
};

window.openEditStockModal = async function(id, name, fuelType) {
  await window.ViewLoader?.ensureModal('modalEditStock');
  document.getElementById('editStockId').value = id;
  document.getElementById('editStockName').value = name;
  const sel = document.getElementById('editStockFuelType');
  let val = fuelType || 'А-95';
  if (sel) {
    if (![...sel.options].some(o => o.value === val)) {
      const lower = String(val).toLowerCase();
      if (lower.includes('дизель') || lower.includes('дп') || lower.includes('diesel')) val = 'ДП';
      else if (lower.includes('92')) val = 'А-92';
      else if (lower.includes('газ') || lower.includes('lpg')) val = 'ГАЗ';
      else val = 'А-95';
    }
    sel.value = val;
  }
  await openModal('modalEditStock');
};

document.addEventListener('submit', async (e) => {
  if (!e.target || e.target.id !== 'editStockForm') return;
  e.preventDefault();
  const id = document.getElementById('editStockId').value;
  const name = document.getElementById('editStockName').value.trim();
  const fuelType = document.getElementById('editStockFuelType').value;
  try {
    await api(`/fuel/stocks/${encodeURIComponent(id)}`, {
      method: 'PUT',
      body: JSON.stringify({ name, fuel_type: fuelType })
    });
    await loadFuelData();
    if (typeof window.loadFuelSummary === 'function') await window.loadFuelSummary();
    closeModal('modalEditStock');
    showToast('Склад ПММ успішно оновлено!', 'success');
  } catch (err) {
    showToast(err.message || 'Не вдалося оновити склад ПММ', 'error');
  }
});

window.deleteFuelStockById = function(id) {
  const s = (window._cachedFuelStocks || []).find(item => Number(item.id) === Number(id));
  if (!s) return;
  return window.deleteFuelStock(s.id, s.name, Number(s.current_balance_l || 0));
};

window.deleteFuelStock = async function(id, name, balance) {
  const cached = window._cachedFuelStocks || [];
  const target = cached.find(item => Number(item.id) === Number(id));
  if (target) {
    const sameFacStocks = cached.filter(item => Number(item.facility_id) === Number(target.facility_id));
    if (sameFacStocks.length <= 1) {
      showToast('Неможливо видалити єдиний склад ПММ на цьому об\'єкті.', 'warning');
      return;
    }
  }
  let msg = `Ви впевнені, що хочете видалити склад "${name}"?`;
  if (balance > 0) {
    msg += `\r\n\r\nУвага: на складі є залишок ${balance.toFixed(1).replace('.', ',')} л. Його буде автоматично перенесено на основний склад об'єкта, щоб уникнути втрати даних обліку.`;
  }
  if (!confirm(msg)) return;
  try {
    const res = await api(`/fuel/stocks/${encodeURIComponent(id)}`, { method: 'DELETE' });
    await loadFuelData();
    if (typeof window.loadFuelSummary === 'function') await window.loadFuelSummary();
    showToast(res.detail || res.message || 'Склад ПММ успішно видалено!', 'success');
  } catch (err) {
    showToast(err.message || 'Не вдалося видалити склад ПММ', 'error');
  }
};

// Transfer Form Submit
document.addEventListener('submit', async (e) => {
  if (!e.target || e.target.id !== 'transferForm') return;
  e.preventDefault();
  const stockVal = document.getElementById('transStock').value;
  const genVal = document.getElementById('transGenerator').value;
  if (!stockVal) {
    showToast('Будь ласка, оберіть склад ПММ', 'error');
    return;
  }
  if (!genVal) {
    showToast('Будь ласка, оберіть генератор', 'error');
    return;
  }
  const body = {
    generator_id: parseInt(genVal),
    stock_id: parseInt(stockVal),
    facility_id: currentFacilityId || null,
    liters: parseFloat(document.getElementById('transLiters').value),
    comment: document.getElementById('transComment').value
  };

  try {
    if (typeof window.checkTransferClientBounds === 'function' && !window.checkTransferClientBounds()) return;
    const { stock: selSt, gen: selGen } = window._getSelectedTransferEntities();
    const savedTr = await api('/fuel/transfer', {
      method: 'POST',
      body: JSON.stringify(body),
      offlineMeta: {
        action_type: 'fuel_transfer',
        title: 'Заправка бака генератора',
        summary: `+${Number(body.liters).toFixed(1)} л зі складу «${selSt?.name || 'Склад'}» у «${selGen?.name || 'Генератор'}»`,
        facility_id: currentFacilityId,
        generator_id: body.generator_id,
      }
    });
    e.target.reset();
    closeModal('modalTransfer');
    if (savedTr && savedTr._queuedOffline) {
      showToast(`📥 Заправку бака (+${Number(body.liters).toFixed(1)} л) збережено в офлайн-чергу`, 'warning');
    } else {
      let toastMsg = `Бак генератора заправлено (+${Number(savedTr.liters || body.liters).toFixed(1)} л)!`;
      if (savedTr.used_from_reserve_l !== null && savedTr.used_from_reserve_l !== undefined) {
        const parts = [];
        if (Number(savedTr.used_from_reserve_l) > 0) parts.push(`${Number(savedTr.used_from_reserve_l).toFixed(1)} л з резерву`);
        if (Number(savedTr.opened_canisters_count) > 0) parts.push(`${Number(savedTr.opened_canisters_count)} каністр`);
        if (parts.length > 0) toastMsg += ` (${parts.join(' + ')}, у резерві: ${Number(savedTr.canister_reserve_after_l || 0).toFixed(1)} л)`;
      }
      showToast(toastMsg, 'success');
    }
    loadAllData();
    loadFuelData();
  } catch (_) {}
});


window._getSelectedTransferEntities = function() {
  const stockSel = document.getElementById('transStock');
  const genSel = document.getElementById('transGenerator');
  const stockId = stockSel ? parseInt(stockSel.value, 10) : NaN;
  const genId = genSel ? parseInt(genSel.value, 10) : NaN;
  const stocks = Array.isArray(window._transferModalStocks) ? window._transferModalStocks : [];
  const gens = Array.isArray(window._transferModalGens) ? window._transferModalGens : [];
  const stock = stocks.find(s => Number(s.id) === stockId) || null;
  const gen = gens.find(g => Number(g.id) === genId) || null;
  return { stock, gen };
};

window._computeTransferBounds = function(stock, gen) {
  const cap = Number(gen.tank_capacity_l || 25.0);
  const isRunning = String(gen.status || '').toUpperCase() === 'RUNNING';
  const inTank = Number(gen.live_fuel_tank_level_l ?? gen.fuel_tank_level_l ?? 0);
  const inMeas = !!(window._measurementState?.is_measuring && Number(window._measurementState.active?.generator_id) === Number(gen.id));
  const exactFree = Math.max(0, Number((cap - inTank).toFixed(3)));
  // Match backend 0.05 L display-rounding tolerance so fractional tank residue never traps at 59.9 L
  const roundedFree = Math.max(0, Number(exactFree.toFixed(1)));
  const freeInTank = inTank < cap
    ? (roundedFree <= exactFree + 0.05 ? roundedFree : exactFree)
    : 0;
  const fillTarget = inTank < cap
    ? (exactFree >= 0.1
        ? (Math.abs(exactFree - roundedFree) < 0.005 ? roundedFree : Math.min(cap - inTank + 0.049, Math.ceil(exactFree * 100) / 100))
        : Math.ceil(exactFree * 100) / 100)
    : 0;
  const effTankSpace = inMeas ? cap : Math.max(exactFree, freeInTank);
  const fillSpace = inMeas ? (exactFree > 0 ? fillTarget : cap) : fillTarget;
  const stockBal = stock ? Math.max(0, Number(Number(stock.current_balance_l || 0).toFixed(3))) : 0;
  const maxAllowed = stock ? Math.max(0, Number(Math.min(effTankSpace, stockBal).toFixed(3))) : effTankSpace;
  const fillMax = stock ? Math.max(0, Number(Math.min(fillSpace, stockBal).toFixed(2))) : Number(fillSpace.toFixed(2));
  return { cap, inTank, isRunning, inMeas, exactFree, freeInTank, effTankSpace, stockBal, maxAllowed, fillMax };
};

window.formatTransferLitersLabel = function(val) {
  const n = Number(val || 0);
  return Math.abs(n * 10 - Math.round(n * 10)) < 1e-6 ? n.toFixed(1) : n.toFixed(2);
};

window.updateTransferCapacityHint = function() {
  const { stock, gen } = window._getSelectedTransferEntities();
  const inputEl = document.getElementById('transLiters');
  const hintEl = document.getElementById('transCapacityHint');
  const fillBtn = document.getElementById('btnTransFillTank');
  const submitBtn = document.querySelector('#transferForm button[type="submit"]');
  if (!inputEl || !hintEl) return;

  if (!gen) {
    hintEl.innerHTML = '';
    if (fillBtn) fillBtn.style.display = 'none';
    if (submitBtn) submitBtn.disabled = false;
    return;
  }

  const { isRunning, exactFree, fillMax, maxAllowed, inMeas } = window._computeTransferBounds(stock, gen);
  const fillLabel = window.formatTransferLitersLabel(fillMax);

  if (isRunning) {
    inputEl.disabled = true;
    inputEl.value = '';
    inputEl.placeholder = 'Спочатку зупиніть генератор';
    if (fillBtn) fillBtn.style.display = 'none';
  } else {
    inputEl.disabled = false;
    inputEl.max = String(maxAllowed > 0 ? Math.max(maxAllowed, fillMax) : 0);
    inputEl.placeholder = maxAllowed > 0 ? `макс. ${fillLabel} л` : 'бак повний (0.0 л)';

    if (fillBtn) {
      if (fillMax > 0) {
        fillBtn.style.display = 'inline-block';
        fillBtn.innerText = inMeas && exactFree <= 0
          ? `⚡ До повної ємності (${fillLabel} л)`
          : `⚡ До повного (+${fillLabel} л)`;
      } else {
        fillBtn.style.display = 'none';
      }
    }
  }

  window.validateTransferLitersInput();
};

window.fillTransferTankMax = function() {
  const { stock, gen } = window._getSelectedTransferEntities();
  const inputEl = document.getElementById('transLiters');
  if (!gen || !inputEl) return;
  const { isRunning, fillMax } = window._computeTransferBounds(stock, gen);
  if (isRunning) return;
  if (fillMax > 0) {
    inputEl.value = window.formatTransferLitersLabel(fillMax);
    window.validateTransferLitersInput();
  }
};

window.validateTransferLitersInput = function() {
  const { stock, gen } = window._getSelectedTransferEntities();
  const inputEl = document.getElementById('transLiters');
  const hintEl = document.getElementById('transCapacityHint');
  const submitBtn = document.querySelector('#transferForm button[type="submit"]');
  if (!inputEl || !hintEl || !gen) return true;

  const { cap, inTank, isRunning, inMeas, exactFree, effTankSpace, stockBal, maxAllowed, fillMax } = window._computeTransferBounds(stock, gen);
  const canHintEl = document.getElementById('transCanisterBreakdownHint');
  if (isRunning) {
    hintEl.innerHTML = `<div style="padding: 0.6rem 0.75rem; border-radius: 0.5rem; background: rgba(239, 68, 68, 0.12); border: 1px solid rgba(239, 68, 68, 0.4); color: #f87171; font-weight: 600; line-height: 1.45;">⛔ Заправка під час роботи генератора заборонена з міркувань безпеки!<br><span style="font-weight: 400;">Зараз у баку орієнтовно <b>${inTank.toFixed(1)} л</b> з ${cap.toFixed(1)} л. Спочатку зупиніть генератор, щоб зафіксувати витрату пального.</span></div>`;
    if (submitBtn) submitBtn.disabled = true;
    if (canHintEl) {
      canHintEl.style.display = 'none';
      canHintEl.innerHTML = '';
    }
    return false;
  }

  const freeLabel = window.formatTransferLitersLabel(fillMax || exactFree);
  const rawVal = inputEl.value.trim();
  const val = rawVal !== '' ? parseFloat(rawVal) : null;

  if (!inMeas && exactFree <= 0) {
    hintEl.innerHTML = `<span style="color: #ef4444; font-weight: 600;">⛔ Бак генератора вже повний (${inTank.toFixed(1)} з ${cap.toFixed(1)} л). Заправка неможлива.</span>`;
    if (submitBtn) submitBtn.disabled = true;
    return false;
  }

  if (stock && stockBal <= 0) {
    hintEl.innerHTML = `<span style="color: #ef4444; font-weight: 600;">⛔ На обраному складі ПММ немає палива (0.0 л).</span>`;
    if (submitBtn) submitBtn.disabled = true;
    return false;
  }

  if (val !== null && !Number.isNaN(val)) {
    const allowedTankMax = inMeas ? cap : Math.max(effTankSpace, fillMax);
    if (val > allowedTankMax + 0.001) {
      hintEl.innerHTML = inMeas
        ? `<span style="color: #ef4444; font-weight: 600;">⚠️ Об'єм заправки не може перевищувати фізичну місткість баку (${cap.toFixed(1)} л).</span>`
        : `<span style="color: #ef4444; font-weight: 600;">⚠️ Перевищення ємності бака! Місткість: ${cap.toFixed(1)} л, в баку: ${inTank.toFixed(1)} л. Влізе максимум: <b>${freeLabel} л</b>.</span>`;
      if (submitBtn) submitBtn.disabled = true;
      return false;
    }
    if (stock && val > stockBal + 0.001) {
      hintEl.innerHTML = `<span style="color: #ef4444; font-weight: 600;">⚠️ На складі недостатньо палива! Доступно на складі: <b>${stockBal.toFixed(1)} л</b>.</span>`;
      if (submitBtn) submitBtn.disabled = true;
      return false;
    }
  }

  if (submitBtn) submitBtn.disabled = false;
  const afterTank = (val !== null && !Number.isNaN(val) && val > 0) ? Math.min(cap, inTank + val) : null;
  const afterText = afterTank !== null ? ` • Після заправки буде: <b style="color: #4ade80;">${afterTank.toFixed(1)} / ${cap.toFixed(1)} л</b>` : '';
  const measNote = inMeas
    ? `<div style="color:#38bdf8; margin-top:0.2rem;">📏 Режим вимірювання: дозволено долив до фізичної ємності баку (${cap.toFixed(1)} л) незалежно від розрахункового залишку.</div>`
    : '';
  hintEl.innerHTML = `Місткість бака: <b>${cap.toFixed(1)} л</b> • Зараз у баку: <b>${inTank.toFixed(1)} л</b> • Вільно за обліком: <b style="color: var(--accent-cyan);">${freeLabel} л</b> (макс. до заправки: <b>${window.formatTransferLitersLabel(Math.max(maxAllowed, fillMax))} л</b>)${afterText}${measNote}`;

  if (canHintEl) {
    const stockPool = stock && Array.isArray(window._cachedCanisterPools)
      ? window._cachedCanisterPools.find(p => Number(p.stock_id) === Number(stock.id) && p.is_active)
      : null;
    if (stockPool && val !== null && !Number.isNaN(val) && val > 0 && val <= Math.max(maxAllowed, fillMax) + 0.001) {
      const vol = Number(stockPool.canister_volume_l || 20);
      const res = Number(stockPool.reserve_liters || 0);
      const fromRes = Math.min(res, val);
      const rem = Math.max(0, val - fromRes);
      const opened = rem > 1e-6 ? Math.ceil((rem - 1e-6) / vol) : 0;
      const newRes = rem > 1e-6 ? Math.max(0, (opened * vol) - rem) : Math.max(0, res - val);
      const segs = [];
      if (fromRes > 0) segs.push(`<b>${fromRes.toFixed(1)} л</b> з резерву`);
      if (opened > 0) segs.push(`<b>${opened} кан. × ${vol.toFixed(0)} л</b>`);
      canHintEl.style.display = 'block';
      canHintEl.innerHTML = `🛢️ Пул «${escapeHtml(stockPool.name)}»: спочатку ${segs.join(' + ')} → у резерві залишиться <b>${newRes.toFixed(1)} л</b> (вільно каністр: ${Number(stockPool.full_count) - opened} повн.)`;
    } else if (stockPool) {
      canHintEl.style.display = 'block';
      canHintEl.innerHTML = `🛢️ Пул «${escapeHtml(stockPool.name)}»: повних <b>${Number(stockPool.full_count)} × ${Number(stockPool.canister_volume_l).toFixed(0)} л</b>, у резерві <b>${Number(stockPool.reserve_liters).toFixed(1)} л</b> (йде першим)`;
    } else {
      canHintEl.style.display = 'none';
      canHintEl.innerHTML = '';
    }
  }
  return true;
};

// ---------------------------------------------------------------------------
// Canister Pools Management UI (Stage 2)
// ---------------------------------------------------------------------------

function renderCanisterPoolsSection(pools, txs) {
  const pill = document.getElementById('canisterPoolsSummaryPill');
  const opPill = document.getElementById('operatorCanisterSummaryPill');
  const opStrip = document.getElementById('operatorCanisterStrip');
  const opCards = document.getElementById('operatorCanisterCards');
  const tbody = document.querySelector('#canisterPoolsTable tbody');
  const txSection = document.getElementById('canisterTxSection');

  let pillHtml = '';
  if (!pools || pools.length === 0) {
    pillHtml = 'Пули каністр ще не налаштовані (звичайний облік складу)';
  } else {
    const totFull = pools.reduce((a, p) => a + Number(p.full_count || 0), 0);
    const totEmpty = pools.reduce((a, p) => a + Number(p.empty_count || 0), 0);
    const totAway = pools.reduce((a, p) => a + Number(p.away_refill_count || 0), 0);
    const totRes = pools.reduce((a, p) => a + Number(p.reserve_liters || 0), 0);
    const totAvail = pools.reduce((a, p) => a + Number(p.available_liters || 0), 0);
    pillHtml = `Повні: <b style="color:#4ade80;">${totFull}</b> • Порожні: <b>${totEmpty}</b> • На АЗС: <b style="color:#fbbf24;">${totAway}</b> • Резерв: <b style="color:#38bdf8;">${totRes.toFixed(1)} л</b> • Усього: <b>${totAvail.toFixed(1)} л</b>`;
  }
  if (pill) pill.innerHTML = pillHtml;
  if (opPill) opPill.innerHTML = pillHtml;

  const canTransfer = hasPermission('fuel:transfer');
  const canReceipt = hasPermission('fuel:receipt');
  const canConfigure = hasPermission('fuel:configure');

  if (opStrip && opCards) {
    if (!pools || pools.length === 0) {
      opStrip.style.display = 'none';
      opCards.innerHTML = '';
    } else {
      opStrip.style.display = 'block';
      opCards.innerHTML = pools.map((p) => `
        <div class="metric-card" style="text-align: left; padding: 0.9rem 1rem;">
          <div style="display:flex; justify-content:space-between; align-items:center; gap:0.5rem; margin-bottom:0.35rem;">
            <div><b>${escapeHtml(p.name)}</b> <span class="badge badge-stopped">${escapeHtml(p.fuel_type)}</span></div>
            <b style="color:#38bdf8;">${formatLiters(p.available_liters)}</b>
          </div>
          <div style="font-size:0.8rem; color:var(--text-muted); margin-bottom:0.65rem;">
            Склад: ${escapeHtml(p.stock_name || '-')} • Повні: <b style="color:#4ade80;">${Number(p.full_count)}/${Number(p.total_count)}</b> • Порожні: <b>${Number(p.empty_count)}</b> • На АЗС: <b style="color:#fbbf24;">${Number(p.away_refill_count)}</b>
          </div>
          <div style="display:flex; gap:0.45rem; flex-wrap:wrap;">
            <button type="button" class="btn-action" style="padding: 0.35rem 0.65rem; min-height: auto; font-size: 0.8rem;" ${(!canTransfer || Number(p.empty_count) === 0) ? 'disabled' : ''} data-csp-click="openCanisterActionModal" data-csp-arg="${Number(p.id)}" data-csp-arg2="dispatch">📤 На АЗС</button>
            <button type="button" class="btn-action" style="padding: 0.35rem 0.65rem; min-height: auto; font-size: 0.8rem; border-color: #4ade80; color: #4ade80;" ${(!canReceipt || (Number(p.away_refill_count) === 0 && Number(p.empty_count) === 0)) ? 'disabled' : ''} data-csp-click="openUnifiedCanisterReceiveModal" data-csp-arg="${Number(p.id)}">📥 Привезли</button>
            ${Number(p.away_refill_count) > 0 && canTransfer ? `<button type="button" class="btn-action" style="padding: 0.35rem 0.65rem; min-height: auto; font-size: 0.8rem;" data-csp-click="openCanisterActionModal" data-csp-arg="${Number(p.id)}" data-csp-arg2="return" title="Повернути каністри порожніми без заправки">↩️ Порожні</button>` : ''}
          </div>
        </div>
      `).join('');
    }
  }

  if (tbody) {
    if (!pools || pools.length === 0) {
      tbody.innerHTML = '<tr><td colspan="10" style="text-align:center; color:var(--text-muted);">Пули каністр не налаштовані. Натисніть «+ Пул каністр», щоб закріпити каністри за об\'єктом.</td></tr>';
    } else {
      tbody.innerHTML = pools.map((p) => `
        <tr>
          <td><b>${escapeHtml(p.name)}</b></td>
          <td>${escapeHtml(p.stock_name || '-')}</td>
          <td><span class="badge badge-stopped">${escapeHtml(p.fuel_type)}</span></td>
          <td>${Number(p.canister_volume_l).toFixed(0)} л</td>
          <td><b style="color:#4ade80;">${Number(p.full_count)}</b> <span style="color:var(--text-muted); font-size:0.75rem;">з ${Number(p.total_count)}</span></td>
          <td><b>${Number(p.empty_count)}</b></td>
          <td>${Number(p.away_refill_count) > 0 ? `<b style="color:#fbbf24;">${Number(p.away_refill_count)}</b>` : '0'}</td>
          <td><b style="color:#38bdf8;">${Number(p.reserve_liters).toFixed(1).replace('.', ',')} л</b></td>
          <td><b>${formatLiters(p.available_liters)}</b></td>
          <td style="white-space: nowrap; text-align: center;">
            <button type="button" class="btn-action" style="padding: 0.25rem 0.5rem; min-height: auto; font-size: 0.78rem; display: inline-flex;" ${(!canTransfer || Number(p.empty_count) === 0) ? 'disabled' : ''} data-csp-click="openCanisterActionModal" data-csp-arg="${Number(p.id)}" data-csp-arg2="dispatch" title="Віддати порожні каністри на заправку">📤 На АЗС</button>
            <button type="button" class="btn-action" style="padding: 0.25rem 0.5rem; min-height: auto; font-size: 0.78rem; display: inline-flex; border-color: #4ade80; color: #4ade80;" ${(!canReceipt || (Number(p.away_refill_count) === 0 && Number(p.empty_count) === 0)) ? 'disabled' : ''} data-csp-click="openUnifiedCanisterReceiveModal" data-csp-arg="${Number(p.id)}" title="Привезли заправлені каністри на склад">📥 Привезли</button>
            ${Number(p.away_refill_count) > 0 && canTransfer ? `<button type="button" class="btn-action" style="padding: 0.25rem 0.5rem; min-height: auto; font-size: 0.78rem; display: inline-flex;" data-csp-click="openCanisterActionModal" data-csp-arg="${Number(p.id)}" data-csp-arg2="return" title="Повернути каністри порожніми без заправки">↩️</button>` : ''}
            ${canConfigure ? `
              <button type="button" class="btn-action" style="padding: 0.25rem 0.45rem; min-height: auto; font-size: 0.78rem; display: inline-flex;" data-csp-click="openEditCanisterPoolModal" data-csp-arg="${Number(p.id)}" title="Редагувати пул">✏️</button>
              <button type="button" class="btn-action" style="padding: 0.25rem 0.45rem; min-height: auto; font-size: 0.78rem; display: inline-flex; border-color: #ef4444; color: #f87171;" data-csp-click="deleteCanisterPoolById" data-csp-arg="${Number(p.id)}" title="Видалити пул">🗑️</button>
            ` : ''}
          </td>
        </tr>
      `).join('');
    }
  }

  if (txSection) {
    txSection.style.display = (pools.length > 0 || (txs && txs.length > 0)) ? 'block' : 'none';
  }
  if (typeof window.renderPaginatedTable === 'function') {
    window.renderPaginatedTable('canisterTxTable', txs || [], (t) => {
      const meta = CANISTER_OP_UA[t.operation] || { label: t.operation, color: '#cbd5e1' };
      const cntTxt = Number(t.count) > 0 ? `${Number(t.count)} шт.` : '—';
      return `
        <tr>
          <td>${formatDateTime(t.created_at)}</td>
          <td><b>${escapeHtml(t.pool_name || `#${t.pool_id}`)}</b></td>
          <td><span style="color:${meta.color}; font-weight:600;">${escapeHtml(meta.label)}</span></td>
          <td>${cntTxt}</td>
          <td>${Number(t.reserve_before).toFixed(1)} → <b>${Number(t.reserve_after).toFixed(1)} л</b></td>
          <td>повні: <b>${Number(t.full_after)}</b> / порожні: ${Number(t.empty_after)} / АЗС: ${Number(t.away_after)}</td>
          <td>${escapeHtml(t.comment || '-')}</td>
          <td>${escapeHtml(t.user_name || '-')}</td>
        </tr>
      `;
    }, 8, 'Операцій з каністрами ще не зафіксовано', 10);
  }
}

window._canisterModalStocks = [];

window.openCreateCanisterPoolModal = async function () {
  if (!hasPermission('fuel:configure')) {
    showToast('Керування пулами каністр доступне лише Адміністратору', 'warning');
    return;
  }
  await window.ViewLoader?.ensureModal('modalCanisterPool');
  document.getElementById('canPoolId').value = '';
  document.getElementById('canPoolModalTitle').innerText = '🛢️ Налаштувати пул каністр об\'єкта';
  document.getElementById('canPoolName').value = 'Каністри 20л';
  document.getElementById('canPoolVolume').value = '20';
  document.getElementById('canPoolFull').value = '5';
  document.getElementById('canPoolEmpty').value = '0';
  document.getElementById('canPoolAway').value = '0';
  document.getElementById('canPoolReserve').value = '0.0';

  const facSel = document.getElementById('canPoolFacility');
  const stockSel = document.getElementById('canPoolStock');
  if (facSel) facSel.disabled = false;
  if (stockSel) stockSel.disabled = false;

  try {
    const facilities = typeof window.getFacilitiesCached === 'function' ? await window.getFacilitiesCached() : await api('/facilities');
    if (facSel && facilities?.length) {
      facSel.innerHTML = facilities.map(f => `<option value="${Number(f.id)}">${escapeHtml(f.name)}</option>`).join('');
      if (currentFacilityId && facilities.some(f => Number(f.id) === Number(currentFacilityId))) {
        facSel.value = currentFacilityId;
      }
    }
    await window.onCanisterPoolFacilityChange();
    await openModal('modalCanisterPool');
    window.updateCanisterPoolFormPreview();
  } catch (err) {
    showToast(err.message || 'Помилка відкриття форми каністр', 'error');
  }
};

window.onCanisterPoolFacilityChange = async function () {
  const facId = parseInt(document.getElementById('canPoolFacility')?.value || '0', 10);
  const stockSel = document.getElementById('canPoolStock');
  if (!stockSel || !facId) return;
  try {
    const stocks = await api(`/fuel/stocks?facility_id=${encodeURIComponent(facId)}`);
    window._canisterModalStocks = stocks || [];
    if (!stocks || stocks.length === 0) {
      stockSel.innerHTML = '<option value="">(Немає складів ПММ)</option>';
    } else {
      stockSel.innerHTML = stocks.map(s => `<option value="${Number(s.id)}">${escapeHtml(s.name)} (${escapeHtml(s.fuel_type)}, зараз ${Number(s.current_balance_l).toFixed(1)} л)</option>`).join('');
    }
    window.onCanisterPoolStockChange();
  } catch (_) {}
};

window.onCanisterPoolStockChange = function () {
  if (!document.getElementById('canPoolId').value) {
    window.autoFillCanisterCountsFromStock();
  } else {
    window.updateCanisterPoolFormPreview();
  }
};

window.autoFillCanisterCountsFromStock = function () {
  const stockId = parseInt(document.getElementById('canPoolStock')?.value || '0', 10);
  const vol = parseFloat(document.getElementById('canPoolVolume')?.value || '20') || 20;
  const st = (window._canisterModalStocks || []).find(s => Number(s.id) === stockId);
  if (!st) {
    window.updateCanisterPoolFormPreview();
    return;
  }
  const bal = Math.max(0, Number(st.current_balance_l || 0));
  const full = Math.floor((bal + 1e-6) / vol);
  const res = Math.max(0, Number((bal - full * vol).toFixed(2)));
  document.getElementById('canPoolFull').value = String(full);
  document.getElementById('canPoolReserve').value = res.toFixed(1);
  window.updateCanisterPoolFormPreview();
};

window.openEditCanisterPoolModal = async function (poolId) {
  if (!hasPermission('fuel:configure')) {
    showToast('Керування пулами каністр доступне лише Адміністратору', 'warning');
    return;
  }
  const pool = (window._cachedCanisterPools || []).find(p => Number(p.id) === Number(poolId));
  if (!pool) return;

  await window.ViewLoader?.ensureModal('modalCanisterPool');
  document.getElementById('canPoolId').value = String(pool.id);
  document.getElementById('canPoolModalTitle').innerText = `✏️ Редагувати пул «${pool.name}»`;
  document.getElementById('canPoolName').value = pool.name;
  document.getElementById('canPoolVolume').value = String(pool.canister_volume_l);
  document.getElementById('canPoolFull').value = String(pool.full_count);
  document.getElementById('canPoolEmpty').value = String(pool.empty_count);
  document.getElementById('canPoolAway').value = String(pool.away_refill_count);
  document.getElementById('canPoolReserve').value = Number(pool.reserve_liters).toFixed(1);

  const facSel = document.getElementById('canPoolFacility');
  const stockSel = document.getElementById('canPoolStock');
  if (facSel) {
    facSel.innerHTML = `<option value="${Number(pool.facility_id)}">${escapeHtml(pool.facility_name || `Об'єкт #${pool.facility_id}`)}</option>`;
    facSel.disabled = true;
  }
  if (stockSel) {
    stockSel.innerHTML = `<option value="${Number(pool.stock_id)}">${escapeHtml(pool.stock_name || `Склад #${pool.stock_id}`)} (${escapeHtml(pool.fuel_type)})</option>`;
    stockSel.disabled = true;
  }
  await openModal('modalCanisterPool');
  window.updateCanisterPoolFormPreview();
};

window.updateCanisterPoolFormPreview = function () {
  const hint = document.getElementById('canPoolLiveHint');
  if (!hint) return;
  const vol = parseFloat(document.getElementById('canPoolVolume')?.value || '20') || 20;
  const full = Math.max(0, parseInt(document.getElementById('canPoolFull')?.value || '0', 10) || 0);
  const empty = Math.max(0, parseInt(document.getElementById('canPoolEmpty')?.value || '0', 10) || 0);
  const away = Math.max(0, parseInt(document.getElementById('canPoolAway')?.value || '0', 10) || 0);
  const res = Math.max(0, parseFloat(document.getElementById('canPoolReserve')?.value || '0') || 0);
  const total = full + empty + away;
  const avail = full * vol + res;
  if (res >= vol) {
    hint.innerHTML = `<span style="color:#ef4444;">⚠️ Залишок резерву (${res.toFixed(1)} л) має бути меншим за об'єм 1 каністри (${vol.toFixed(1)} л)!</span>`;
    return;
  }
  hint.innerHTML = `Усього закріплено каністр: <b>${total} шт. × ${vol.toFixed(0)} л</b> • Доступний залишок на складі стане: <b style="color:#4ade80;">${avail.toFixed(1)} л</b> (${full} повн. + ${res.toFixed(1)} л резерву)`;
};

document.addEventListener('submit', async (e) => {
  if (!e.target || e.target.id !== 'canisterPoolForm') return;
  e.preventDefault();
  const editId = document.getElementById('canPoolId').value.trim();
  const payload = {
    name: document.getElementById('canPoolName').value.trim(),
    canister_volume_l: parseFloat(document.getElementById('canPoolVolume').value),
    full_count: parseInt(document.getElementById('canPoolFull').value, 10) || 0,
    empty_count: parseInt(document.getElementById('canPoolEmpty').value, 10) || 0,
    away_refill_count: parseInt(document.getElementById('canPoolAway').value, 10) || 0,
    reserve_liters: parseFloat(document.getElementById('canPoolReserve').value) || 0.0,
  };
  try {
    if (editId) {
      await api(`/fuel/canisters/${encodeURIComponent(editId)}`, { method: 'PUT', body: JSON.stringify(payload) });
      showToast('Пул каністр оновлено та синхронізовано зі складом!', 'success');
    } else {
      payload.facility_id = parseInt(document.getElementById('canPoolFacility').value, 10);
      payload.stock_id = parseInt(document.getElementById('canPoolStock').value, 10);
      await api('/fuel/canisters', { method: 'POST', body: JSON.stringify(payload) });
      showToast('Пул каністр створено!', 'success');
    }
    closeModal('modalCanisterPool');
    await loadFuelData();
  } catch (err) {
    showToast(err.message || 'Помилка збереження пулу каністр', 'error');
  }
});

window.deleteCanisterPoolById = function (poolId) {
  const pool = (window._cachedCanisterPools || []).find(p => Number(p.id) === Number(poolId));
  if (!pool) return;
  return window.deleteCanisterPool(pool.id, pool.name, Number(pool.available_liters || 0));
};

window.deleteCanisterPool = async function (poolId, name, avail) {
  if (avail > 0) {
    showToast(`Неможливо видалити пул «${name}», доки в ньому є ${avail.toFixed(1).replace('.', ',')} л палива.`, 'warning');
    return;
  }
  if (!confirm(`Видалити пул каністр "${name}"?`)) return;
  try {
    await api(`/fuel/canisters/${encodeURIComponent(poolId)}`, { method: 'DELETE' });
    showToast(`Пул каністр "${name}" видалено`, 'success');
    await loadFuelData();
  } catch (err) {
    showToast(err.message || 'Помилка видалення пулу каністр', 'error');
  }
};

window.openCanisterActionModal = async function (poolId, mode) {
  const pool = (window._cachedCanisterPools || []).find(p => Number(p.id) === Number(poolId));
  if (!pool) return;

  await window.ViewLoader?.ensureModal('modalCanisterAction');
  document.getElementById('canActionPoolId').value = String(pool.id);
  document.getElementById('canActionMode').value = mode;
  document.getElementById('canActionComment').value = '';

  const vol = Number(pool.canister_volume_l || 20);
  const infoEl = document.getElementById('canActionPoolInfo');
  if (infoEl) {
    infoEl.innerHTML = `Пул: <b>${escapeHtml(pool.name)}</b> (${escapeHtml(pool.fuel_type)}, ${vol.toFixed(0)} л) • Повні: <b style="color:#4ade80;">${Number(pool.full_count)}</b> • Порожні: <b>${Number(pool.empty_count)}</b> • На АЗС: <b style="color:#fbbf24;">${Number(pool.away_refill_count)}</b>`;
  }

  const titleEl = document.getElementById('canActionTitle');
  const countEl = document.getElementById('canActionCount');
  const submitBtn = document.getElementById('canActionSubmitBtn');

  if (mode === 'dispatch') {
    titleEl.innerText = '📤 Віддати порожні каністри на заправку';
    countEl.value = '1';
    countEl.max = String(Math.max(1, Number(pool.empty_count || 0)));
    submitBtn.innerText = '📤 Відправити на заправку';
  } else {
    titleEl.innerText = '↩️ Повернути каністри порожніми';
    countEl.value = '1';
    countEl.max = String(Math.max(1, Number(pool.away_refill_count || 0)));
    submitBtn.innerText = '↩️ Повернути на об\'єкт';
  }

  await openModal('modalCanisterAction');
};

document.addEventListener('submit', async (e) => {
  if (!e.target || e.target.id !== 'canisterActionForm') return;
  e.preventDefault();
  const poolId = document.getElementById('canActionPoolId').value;
  const mode = document.getElementById('canActionMode').value;
  const count = parseInt(document.getElementById('canActionCount').value, 10);
  const comment = document.getElementById('canActionComment').value.trim() || null;

  try {
    const poolObj = (window._cachedCanisterPools || []).find(p => Number(p.id) === Number(poolId));
    if (mode === 'dispatch') {
      const res = await api(`/fuel/canisters/${encodeURIComponent(poolId)}/dispatch`, {
        method: 'POST',
        body: JSON.stringify({ count, comment }),
        offlineMeta: {
          action_type: 'canister_dispatch',
          title: 'Відправка каністр на АЗС',
          summary: `Відправка ${count} порожніх каністр («${poolObj?.name || 'Пул'}»)`,
          facility_id: poolObj?.facility_id || currentFacilityId,
        }
      });
      showToast(res?._queuedOffline ? `📥 Відправку ${count} каністр збережено в офлайн-чергу` : `Відправлено на заправку: ${count} каністр`, res?._queuedOffline ? 'warning' : 'success');
    } else {
      const res = await api(`/fuel/canisters/${encodeURIComponent(poolId)}/return-empty`, {
        method: 'POST',
        body: JSON.stringify({ count, comment }),
        offlineMeta: {
          action_type: 'canister_return_empty',
          title: 'Повернення порожніх каністр',
          summary: `Повернення ${count} порожніх каністр («${poolObj?.name || 'Пул'}»)`,
          facility_id: poolObj?.facility_id || currentFacilityId,
        }
      });
      showToast(res?._queuedOffline ? `📥 Повернення ${count} каністр збережено в офлайн-чергу` : `Повернуто порожніми: ${count} каністр`, res?._queuedOffline ? 'warning' : 'success');
    }
    closeModal('modalCanisterAction');
    await Promise.allSettled([loadFuelData(), loadAllData()]);
  } catch (err) {
    showToast(err.message || 'Помилка операції з каністрами', 'error');
  }
});

window.checkTransferClientBounds = function() {
  const { stock, gen } = window._getSelectedTransferEntities();
  const inputEl = document.getElementById('transLiters');
  if (!gen || !inputEl) return true;
  const val = parseFloat(inputEl.value);
  const { cap, inTank, isRunning, inMeas, effTankSpace, stockBal, fillMax } = window._computeTransferBounds(stock, gen);
  if (isRunning) {
    showToast('Заправка під час роботи генератора заборонена! Спочатку зупиніть генератор.', 'error');
    return false;
  }
  const allowedTankMax = inMeas ? cap : Math.max(effTankSpace, fillMax);

  if (Number.isNaN(val) || val <= 0) {
    showToast('Вкажіть коректну кількість літрів (> 0)', 'error');
    return false;
  }
  if (val > allowedTankMax + 0.001) {
    showToast(
      inMeas
        ? `Перевищення повної ємності баку (${cap.toFixed(1)} л)!`
        : `Перевищення місткості бака (${cap.toFixed(1)} л)! У баку вже ${inTank.toFixed(1)} л, можна додати максимум ${window.formatTransferLitersLabel(allowedTankMax)} л`,
      'error'
    );
    return false;
  }
  if (stock && val > stockBal + 0.001) {
    showToast(`Недостатньо палива на складі! Доступно: ${stockBal.toFixed(1)} л`, 'error');
    return false;
  }
  return true;
};

// ==========================================
// ✏️ Edit Fuel Receipt (Admin / SuperAdmin, <= 72h)
// ==========================================

window.openEditReceiptModal = async function (receiptId) {
  if (typeof isAdmin !== 'function' || !isAdmin()) {
    showToast('Редагування надходжень дозволено лише Адміністратору або Головному адміністратору', 'warning');
    return;
  }
  const rec = window._fuelReceiptsMap?.[receiptId];
  if (!rec) {
    showToast('Не вдалося знайти дані надходження. Оновіть сторінку.', 'error');
    return;
  }

  await window.ViewLoader?.ensureModal('modalEditReceipt');

  const iso = String(rec.created_at || '');
  const utcIso = /([zZ]|[+-]\d{2}:\d{2})$/.test(iso) ? iso : `${iso}Z`;
  const ageHours = (Date.now() - Date.parse(utcIso)) / 3600000;
  const hoursLeft = Math.max(0, 72 - ageHours);

  if (hoursLeft <= 0) {
    showToast('Термін редагування (72 години з моменту створення) вже минув', 'warning');
    return;
  }

  const setVal = (id, v) => {
    const el = document.getElementById(id);
    if (el) el.value = v ?? '';
  };

  setVal('editRecId', rec.id);
  setVal('editRecProvider', ['wog', 'okko', 'other'].includes((rec.fuel_provider || '').toLowerCase()) ? rec.fuel_provider.toLowerCase() : 'wog');
  setVal('editRecLiters', Number(rec.liters || 0).toFixed(2));
  setVal('editRecCostTotal', Number(rec.cost_total || 0).toFixed(2));
  setVal('editRecPricePerL', Number(rec.price_per_liter || 0).toFixed(2));
  setVal('editRecDriver', rec.driver_name || '');
  setVal('editRecNumber', rec.receipt_number || '');
  setVal('editRecComment', rec.comment || '');
  setVal('editRecReason', '');

  const banner = document.getElementById('editRecMetaBanner');
  if (banner) {
    const hrs = Math.floor(hoursLeft);
    const mins = Math.max(0, Math.round((hoursLeft - hrs) * 60));
    banner.innerHTML =
      `📦 Склад: <b>${escapeHtml(rec.stock_name || 'Склад ПММ')}</b> (${escapeHtml(rec.fuel_type || '')}) • Створено: <b>${formatDateTime(rec.created_at)}</b><br>` +
      `⏱️ Залишилось для редагування: <b>${hrs} год ${mins} хв</b> (ліміт 72 год). При зміні літрів баланс складу та пул каністр перерахуються автоматично.`;
  }

  await openModal('modalEditReceipt');
};

window.onEditReceiptLitersOrCostChange = function () {
  const liters = parseFloat(document.getElementById('editRecLiters')?.value || '0');
  const cost = parseFloat(document.getElementById('editRecCostTotal')?.value || '0');
  const priceEl = document.getElementById('editRecPricePerL');
  if (priceEl && liters > 0 && cost > 0) {
    priceEl.value = (cost / liters).toFixed(2);
  }
};

window.onEditReceiptPricePerLChange = function () {
  const liters = parseFloat(document.getElementById('editRecLiters')?.value || '0');
  const price = parseFloat(document.getElementById('editRecPricePerL')?.value || '0');
  const costEl = document.getElementById('editRecCostTotal');
  if (costEl && liters > 0 && price > 0) {
    costEl.value = (liters * price).toFixed(2);
  }
};

document.addEventListener('submit', async (e) => {
  if (!e.target || e.target.id !== 'editReceiptForm') return;
  e.preventDefault();

  const recId = parseInt(document.getElementById('editRecId')?.value || '0', 10);
  const provider = document.getElementById('editRecProvider')?.value || 'wog';
  const liters = parseFloat(document.getElementById('editRecLiters')?.value || '0');
  const costTotal = parseFloat(document.getElementById('editRecCostTotal')?.value || '0');
  const driverName = (document.getElementById('editRecDriver')?.value || '').trim();
  const receiptNumber = (document.getElementById('editRecNumber')?.value || '').trim();
  const comment = (document.getElementById('editRecComment')?.value || '').trim();
  const editReason = (document.getElementById('editRecReason')?.value || '').trim();
  const submitBtn = document.getElementById('btnSubmitEditReceipt');

  if (!recId || Number.isNaN(liters) || liters <= 0) {
    showToast('Вкажіть коректну кількість літрів (> 0)', 'error');
    return;
  }
  if (Number.isNaN(costTotal) || costTotal <= 0) {
    showToast('Вкажіть коректну загальну суму чека (> 0)', 'error');
    return;
  }
  if (editReason.length < 3) {
    showToast('Вкажіть причину редагування (мінімум 3 символи)', 'warning');
    return;
  }

  let forceConfirm = false;
  if (liters > 1000.0) {
    if (!confirm(`⚠️ Запобіжник об'єму палива!\n\nВказано ${liters.toFixed(1)} л (> 1000 л). Продовжити збереження?`)) return;
    forceConfirm = true;
  }
  const pricePerL = costTotal / liters;
  if (pricePerL < 15.0 || pricePerL > 250.0) {
    if (!confirm(`⚠️ Запобіжник вартості палива!\n\nРозрахункова ціна: ${pricePerL.toFixed(2)} грн/л.\nЗберегти зміни?`)) return;
    forceConfirm = true;
  }

  if (submitBtn) {
    submitBtn.disabled = true;
    submitBtn.textContent = '⏳ Збереження...';
  }

  try {
    await api(`/fuel/receipt/${recId}`, {
      method: 'PUT',
      body: JSON.stringify({
        fuel_provider: provider,
        liters: liters,
        cost_total: costTotal,
        driver_name: driverName,
        receipt_number: receiptNumber,
        comment: comment,
        edit_reason: editReason,
        force_confirm: forceConfirm
      })
    });
    closeModal('modalEditReceipt');
    showToast('Надходження ПММ успішно оновлено!', 'success');
    await Promise.allSettled([loadFuelData(), loadAllData()]);
  } catch (err) {
    showToast(`Помилка оновлення надходження: ${err.message}`, 'error');
  } finally {
    if (submitBtn) {
      submitBtn.disabled = false;
      submitBtn.textContent = '💾 Зберегти зміни';
    }
  }
});

// ---------------------------------------------------------------------------
// 🧾 Fuel Receipt Photo Picker, Attach & Lightbox Viewer
// ---------------------------------------------------------------------------
let _rawReceiptPhotoFile = null;
let _selectedReceiptPhotoFile = null;
let _recPhotoPreviewObjectUrl = null;
let _receiptScanMode = 'scan';
let _receiptRotateDeg = 0;
let _receiptCropOverride = null;
let _receiptCropDebounceTimer = null;
let _receiptScanSeq = 0;
let _recViewerObjectUrl = null;
let _recViewerCurrentId = null;
let _attachPhotoTargetReceiptId = null;

function _syncReceiptModeButtons() {
  const scanBtn = document.getElementById('btnRecModeScan');
  const origBtn = document.getElementById('btnRecModeOrig');
  if (scanBtn) {
    const active = _receiptScanMode === 'scan';
    scanBtn.style.borderColor = active ? 'rgba(56, 189, 248, 0.85)' : '';
    scanBtn.style.background = active ? 'rgba(56, 189, 248, 0.18)' : '';
    scanBtn.style.color = active ? '#38bdf8' : '';
  }
  if (origBtn) {
    const active = _receiptScanMode === 'original';
    origBtn.style.borderColor = active ? 'rgba(56, 189, 248, 0.85)' : '';
    origBtn.style.background = active ? 'rgba(56, 189, 248, 0.18)' : '';
    origBtn.style.color = active ? '#38bdf8' : '';
  }
}

function _syncCropSlidersFromBounds(bounds) {
  if (!bounds) return;
  const topPct = Math.round((bounds.top || 0) * 100);
  const botPct = Math.round((1 - (bounds.bottom ?? 1)) * 100);
  const leftPct = Math.round((bounds.left || 0) * 100);
  const rightPct = Math.round((1 - (bounds.right ?? 1)) * 100);
  const pairs = [
    ['recCropTop', 'recCropTopVal', topPct],
    ['recCropBottom', 'recCropBottomVal', botPct],
    ['recCropLeft', 'recCropLeftVal', leftPct],
    ['recCropRight', 'recCropRightVal', rightPct],
  ];
  pairs.forEach(([inId, lblId, val]) => {
    const el = document.getElementById(inId);
    const lbl = document.getElementById(lblId);
    if (el) el.value = String(Math.max(0, Math.min(42, val)));
    if (lbl) lbl.textContent = `${Math.max(0, Math.min(42, val))}%`;
  });
}

async function _runReceiptPhotoProcess() {
  const nameEl = document.getElementById('recPhotoFileName');
  const clearBtn = document.getElementById('btnClearRecPhoto');
  const wrapEl = document.getElementById('recPhotoPreviewWrap');
  const imgEl = document.getElementById('recPhotoPreviewImg');
  const statusEl = document.getElementById('recPhotoScanStatus');

  if (!_rawReceiptPhotoFile) {
    _selectedReceiptPhotoFile = null;
    if (nameEl) nameEl.textContent = 'Файл не обрано';
    if (clearBtn) clearBtn.style.display = 'none';
    if (wrapEl) wrapEl.style.display = 'none';
    if (imgEl) imgEl.removeAttribute('src');
    return;
  }

  const seq = ++_receiptScanSeq;
  _syncReceiptModeButtons();
  if (clearBtn) clearBtn.style.display = 'inline-flex';
  if (wrapEl) wrapEl.style.display = 'block';
  if (statusEl) {
    statusEl.textContent = _receiptScanMode === 'scan'
      ? '⏳ Автосканування та оптимізація чека...'
      : '⏳ Підготовка фото...';
  }

  let finalFile = _rawReceiptPhotoFile;
  let statusText = '';

  if (window.ReceiptScanner && typeof window.ReceiptScanner.processFile === 'function') {
    try {
      const res = await window.ReceiptScanner.processFile(_rawReceiptPhotoFile, {
        mode: _receiptScanMode,
        rotateDeg: _receiptRotateDeg,
        cropOverride: _receiptCropOverride,
      });
      if (seq !== _receiptScanSeq) return;
      finalFile = res.file;
      if (!_receiptCropOverride && res.bounds) {
        _syncCropSlidersFromBounds(res.bounds);
      }
      const origKb = Math.max(1, Math.round(res.originalSize / 1024));
      const newKb = Math.max(1, Math.round(res.finalSize / 1024));
      const modeTag = _receiptScanMode === 'scan'
        ? (res.autoDetected && !_receiptCropOverride ? '✨ Автоскан + кадрування' : '✨ Скан чека')
        : '🖼️ Оригінал';
      statusText = `${modeTag} • ${res.width}×${res.height} • ${newKb} КБ (було ${origKb} КБ)`;
    } catch (err) {
      if (seq !== _receiptScanSeq) return;
      console.warn('ReceiptScanner fallback to raw file:', err);
      finalFile = _rawReceiptPhotoFile;
      statusText = '🖼️ Оригінальне фото';
    }
  }

  _selectedReceiptPhotoFile = finalFile;
  const sizeKb = Math.max(1, Math.round(finalFile.size / 1024));
  if (nameEl) {
    nameEl.textContent = `${finalFile.name} (${sizeKb} КБ)`;
    nameEl.title = finalFile.name;
  }
  if (statusEl) statusEl.textContent = statusText;

  if (_recPhotoPreviewObjectUrl) {
    try { URL.revokeObjectURL(_recPhotoPreviewObjectUrl); } catch (_) {}
    _recPhotoPreviewObjectUrl = null;
  }
  if (imgEl && typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
    _recPhotoPreviewObjectUrl = URL.createObjectURL(finalFile);
    imgEl.src = _recPhotoPreviewObjectUrl;
  }
}

window.setReceiptScanMode = function (mode) {
  _receiptScanMode = mode === 'original' ? 'original' : 'scan';
  _receiptCropOverride = null;
  _runReceiptPhotoProcess();
};

window.rotateReceiptPhotoPreview = function () {
  _receiptRotateDeg = (_receiptRotateDeg + 90) % 360;
  _receiptCropOverride = null;
  _runReceiptPhotoProcess();
};

window.toggleReceiptCropPanel = function () {
  const panel = document.getElementById('recPhotoCropPanel');
  if (!panel) return;
  panel.style.display = panel.style.display === 'none' ? 'block' : 'none';
};

window.onReceiptCropSliderChange = function () {
  const top = Number(document.getElementById('recCropTop')?.value || 0);
  const bottom = Number(document.getElementById('recCropBottom')?.value || 0);
  const left = Number(document.getElementById('recCropLeft')?.value || 0);
  const right = Number(document.getElementById('recCropRight')?.value || 0);
  const setLbl = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = `${v}%`; };
  setLbl('recCropTopVal', top);
  setLbl('recCropBottomVal', bottom);
  setLbl('recCropLeftVal', left);
  setLbl('recCropRightVal', right);

  _receiptCropOverride = {
    top: top / 100,
    bottom: 1 - bottom / 100,
    left: left / 100,
    right: 1 - right / 100,
  };
  if (_receiptCropDebounceTimer) clearTimeout(_receiptCropDebounceTimer);
  _receiptCropDebounceTimer = setTimeout(() => { _runReceiptPhotoProcess(); }, 120);
};

window.resetReceiptAutoCrop = function () {
  _receiptCropOverride = null;
  _runReceiptPhotoProcess();
};

window.handleReceiptPhotoSelect = function (inputEl) {
  if (_recPhotoPreviewObjectUrl) {
    try { URL.revokeObjectURL(_recPhotoPreviewObjectUrl); } catch (_) {}
    _recPhotoPreviewObjectUrl = null;
  }
  const file = inputEl?.files?.[0] || null;
  _rawReceiptPhotoFile = file;
  _receiptScanMode = 'scan';
  _receiptRotateDeg = 0;
  _receiptCropOverride = null;
  const cropPanel = document.getElementById('recPhotoCropPanel');
  if (cropPanel) cropPanel.style.display = 'none';

  if (!file) {
    _runReceiptPhotoProcess();
    return;
  }
  // Clear the sibling input so re-selecting works cleanly
  const otherId = inputEl?.id === 'recPhotoCameraInput' ? 'recPhotoInput' : 'recPhotoCameraInput';
  const otherInput = document.getElementById(otherId);
  if (otherInput) otherInput.value = '';
  if (file.size > 15 * 1024 * 1024) {
    showToast('Розмір фото чека перевищує 15 МБ', 'warning');
    inputEl.value = '';
    window.clearReceiptPhotoSelection();
    return;
  }
  _runReceiptPhotoProcess();
};

window.clearReceiptPhotoSelection = function () {
  _rawReceiptPhotoFile = null;
  _selectedReceiptPhotoFile = null;
  _receiptScanMode = 'scan';
  _receiptRotateDeg = 0;
  _receiptCropOverride = null;
  const inputEl = document.getElementById('recPhotoInput');
  const camEl = document.getElementById('recPhotoCameraInput');
  if (inputEl) inputEl.value = '';
  if (camEl) camEl.value = '';
  window.handleReceiptPhotoSelect(null);
};

window.triggerAttachReceiptPhoto = async function (receiptId, useCamera = false) {
  if (window.ViewLoader?.ensureModal) {
    await window.ViewLoader.ensureModal('modalReceiptPhotoViewer');
  }
  _attachPhotoTargetReceiptId = Number(receiptId);
  const input = document.getElementById(useCamera ? 'attachReceiptPhotoCameraInput' : 'attachReceiptPhotoInput');
  if (input) {
    input.value = '';
    input.click();
  }
};

window.handleAttachReceiptPhotoFile = async function (inputEl) {
  const rawFile = inputEl?.files?.[0];
  const receiptId = _attachPhotoTargetReceiptId;
  _attachPhotoTargetReceiptId = null;
  if (!rawFile || !receiptId) return;
  if (rawFile.size > 15 * 1024 * 1024) {
    showToast('Розмір фото чека перевищує 15 МБ', 'warning');
    inputEl.value = '';
    return;
  }
  try {
    let uploadFile = rawFile;
    let scanned = false;
    if (window.ReceiptScanner && typeof window.ReceiptScanner.processFile === 'function') {
      try {
        const res = await window.ReceiptScanner.processFile(rawFile, { mode: 'scan' });
        uploadFile = res.file;
        scanned = true;
      } catch (scanErr) {
        console.warn('ReceiptScanner attach fallback:', scanErr);
      }
    }
    const fd = new FormData();
    fd.append('file', uploadFile);
    const updated = await api(`/fuel/receipts/${encodeURIComponent(receiptId)}/photo`, {
      method: 'POST',
      body: fd,
    });
    if (window._fuelReceiptsMap && updated?.id) {
      window._fuelReceiptsMap[updated.id] = updated;
    }
    showToast(scanned ? '✨ Чек відскановано та збережено!' : 'Фото чека успішно збережено!', 'success');
    await loadFuelData();
    if (_recViewerCurrentId === receiptId) {
      await window.openReceiptPhotoViewer(receiptId);
    }
  } catch (err) {
    showToast(`Помилка завантаження фото чека: ${err.message}`, 'error');
  } finally {
    inputEl.value = '';
  }
};

window.openReceiptPhotoViewer = async function (receiptId) {
  if (window.ViewLoader?.ensureModal) {
    await window.ViewLoader.ensureModal('modalReceiptPhotoViewer');
  }
  const rec = (window._fuelReceiptsMap || {})[receiptId];
  _recViewerCurrentId = Number(receiptId);

  const titleEl = document.getElementById('receiptPhotoModalTitle');
  const metaEl = document.getElementById('receiptPhotoMeta');
  const imgEl = document.getElementById('receiptPhotoViewerImg');
  const loaderEl = document.getElementById('receiptPhotoViewerLoader');
  const dlBtn = document.getElementById('btnDownloadReceiptPhoto');
  const replaceCamBtn = document.getElementById('btnReplaceReceiptPhotoCam');
  const replaceBtn = document.getElementById('btnReplaceReceiptPhoto');
  const deleteBtn = document.getElementById('btnDeleteReceiptPhoto');

  if (titleEl) {
    titleEl.textContent = rec ? `🧾 Фото чека № ${rec.receipt_number}` : `🧾 Фото чека #${receiptId}`;
  }
  if (metaEl) {
    metaEl.textContent = rec
      ? `${formatDateTime(rec.created_at)} · ${formatLiters(rec.liters)} · ${formatMoney(rec.cost_total)} · ${rec.driver_name || ''}`
      : '';
  }
  if (imgEl) {
    imgEl.style.display = 'none';
    imgEl.removeAttribute('src');
  }
  if (loaderEl) {
    loaderEl.style.display = 'inline';
    loaderEl.textContent = 'Завантаження фото...';
  }
  const canReplace = typeof hasPermission === 'function' && hasPermission('fuel:receipt');
  const canDelete = canReplace && (
    (typeof isAdmin === 'function' && isAdmin()) ||
    (rec && currentUser && Number(rec.user_id) === Number(currentUser.id))
  );
  if (replaceCamBtn) replaceCamBtn.style.display = canReplace ? 'inline-flex' : 'none';
  if (replaceBtn) replaceBtn.style.display = canReplace ? 'inline-flex' : 'none';
  if (deleteBtn) deleteBtn.style.display = canDelete ? 'inline-flex' : 'none';

  await openModal('modalReceiptPhotoViewer');

  if (_recViewerObjectUrl) {
    try { URL.revokeObjectURL(_recViewerObjectUrl); } catch (_) {}
    _recViewerObjectUrl = null;
  }
  try {
    const authToken = (typeof token !== 'undefined' && token) || localStorage.getItem('sd_token') || sessionStorage.getItem('sd_token') || '';
    const resp = await fetch(`/api/v1/fuel/receipts/${encodeURIComponent(receiptId)}/photo?_t=${Date.now()}`, {
      headers: authToken ? { Authorization: `Bearer ${authToken}` } : {},
    });
    if (!resp.ok) {
      throw new Error(`HTTP ${resp.status}`);
    }
    const blob = await resp.blob();
    _recViewerObjectUrl = URL.createObjectURL(blob);
    if (imgEl) {
      imgEl.src = _recViewerObjectUrl;
      imgEl.style.display = 'block';
    }
    if (loaderEl) loaderEl.style.display = 'none';
    if (dlBtn) {
      dlBtn.href = _recViewerObjectUrl;
      dlBtn.download = `receipt_${(rec?.receipt_number || receiptId).toString().replace(/[^a-zA-Z0-9_-]+/g, '_')}.webp`;
    }
  } catch (err) {
    if (loaderEl) {
      loaderEl.style.display = 'inline';
      loaderEl.textContent = `Не вдалося завантажити фото чека (${err.message})`;
    }
  }
};

window.closeReceiptPhotoViewer = function () {
  _recViewerCurrentId = null;
  if (_recViewerObjectUrl) {
    try { URL.revokeObjectURL(_recViewerObjectUrl); } catch (_) {}
    _recViewerObjectUrl = null;
  }
  closeModal('modalReceiptPhotoViewer');
};

window.replaceCurrentReceiptPhoto = function (useCamera = false) {
  if (!_recViewerCurrentId) return;
  window.triggerAttachReceiptPhoto(_recViewerCurrentId, useCamera);
};

window.deleteCurrentReceiptPhoto = async function () {
  const receiptId = _recViewerCurrentId;
  if (!receiptId) return;
  if (!confirm('Видалити фото цього чека?')) return;
  try {
    await api(`/fuel/receipts/${encodeURIComponent(receiptId)}/photo`, { method: 'DELETE' });
    showToast('Фото чека видалено', 'success');
    window.closeReceiptPhotoViewer();
    await loadFuelData();
  } catch (err) {
    showToast(`Помилка видалення фото: ${err.message}`, 'error');
  }
};




// Load All Dashboard Data (parallelized after facility & generator selection)
async function loadAllData() {
  if (!currentFacilityId) {
    await loadFacilitiesList();
  }
  if (!currentGeneratorId) {
    await loadGeneratorsList(currentFacilityId);
  }

  const tasks = [
    loadGeneratorData(),
    loadRecentRuns(),
    loadFacilityOutageSchedule(currentFacilityId),
    loadFacilityIndicators(currentFacilityId)
  ];

  if (typeof window.loadMeasurementStatus === 'function') {
    tasks.push(window.loadMeasurementStatus());
  }

  if (!isViewerOnly() && hasPermission('fuel:view')) {
    tasks.push(loadFuelSummary());
  } else {
    window._lastFuelSummary = null;
    const cardStock = document.getElementById('cardStock');
    if (cardStock) cardStock.innerText = '-';
    const cardStockSub = document.getElementById('cardStockSub');
    if (cardStockSub) cardStockSub.innerText = 'обмежений доступ';
  }

  if (!isViewerOnly() && hasPermission('maintenance:view')) {
    tasks.push(loadMaintenanceSummary());
  } else {
    const cardMaintRem = document.getElementById('cardMaintRem');
    if (cardMaintRem) cardMaintRem.innerHTML = `- <small style="font-size:0.9rem;">год</small>`;
    const cardMaintSub = document.getElementById('cardMaintSub');
    if (cardMaintSub) cardMaintSub.innerText = `доступно для оператора`;
  }

  await Promise.allSettled(tasks);
  if (typeof window.applyMeasurementTankDecor === 'function') {
    window.applyMeasurementTankDecor();
  }
  applyRolePermissionsUI();
}

// Lightweight KPI Summary Loaders (keeps Fuel & Operations modules lazy-loaded)
window.loadFuelSummary = async function () {
  if (isViewerOnly() || !hasPermission('fuel:view')) return;
  try {
    const params = [];
    if (currentFacilityId) params.push(`facility_id=${encodeURIComponent(currentFacilityId)}`);
    if (currentGeneratorId) params.push(`generator_id=${encodeURIComponent(currentGeneratorId)}`);
    const q = params.length ? '?' + params.join('&') : '';

    const s = await api(`/fuel/summary${q}`);
    window._lastFuelSummary = s;
    const cardStock = document.getElementById('cardStock');
    if (cardStock) cardStock.innerText = s.warehouse_balance_l.toFixed(1).replace('.', ',');
    const stockSub = document.getElementById('cardStockSub');
    if (stockSub) {
      const cTotal = Number(s.canisters_total || 0);
      const cFull = Number(s.canisters_full || 0);
      const cMod10 = cTotal % 10;
      const cMod100 = cTotal % 100;
      const canisterWord = (cMod10 === 1 && cMod100 !== 11)
        ? 'каністра'
        : (cMod10 >= 2 && cMod10 <= 4 && (cMod100 < 10 || cMod100 >= 20))
          ? 'каністри'
          : 'каністр';
      stockSub.innerText = cTotal > 0
        ? `${cFull}/${cTotal} повн. ${canisterWord}`
        : 'залишок палива';
    }
    const fuelStockBal = document.getElementById('fuelStockBal');
    if (fuelStockBal) fuelStockBal.innerText = formatLiters(s.warehouse_balance_l);
    const fuelTankBal = document.getElementById('fuelTankBal');
    if (fuelTankBal) {
      fuelTankBal.innerText = formatLiters(s.tank_balance_l);
      fuelTankBal.style.color = (s.has_running_generators && Number(s.tank_balance_l) <= 0) ? '#ef4444' : '';
    }
    const fuelTankBalSub = document.getElementById('fuelTankBalSub');
    if (fuelTankBalSub) {
      if (s.has_running_generators && s.tank_accounting_balance_l != null) {
        fuelTankBalSub.style.display = 'block';
        fuelTankBalSub.style.color = '#38bdf8';
        fuelTankBalSub.innerText = `⚡ в роботі • на старті: ${formatLiters(s.tank_accounting_balance_l)}`;
      } else {
        fuelTankBalSub.style.display = 'none';
        fuelTankBalSub.innerText = '';
      }
    }
    const monthlyDeficitL = Number(s.monthly_deficit_l || 0);
    const deficitLabel = monthlyDeficitL > 0
      ? `⚠️ Дефіцит обліку (${s.monthly_period_label || 'місяць'}): ${formatLiters(monthlyDeficitL)}`
      : '';
    const fuelTankDeficitSub = document.getElementById('fuelTankDeficitSub');
    if (fuelTankDeficitSub) {
      fuelTankDeficitSub.style.display = deficitLabel ? 'block' : 'none';
      fuelTankDeficitSub.innerText = deficitLabel;
    }
    const cardTankDeficitWarn = document.getElementById('cardTankDeficitWarn');
    if (cardTankDeficitWarn) {
      cardTankDeficitWarn.style.display = deficitLabel ? 'block' : 'none';
      cardTankDeficitWarn.innerText = deficitLabel;
    }
    const fuelTotalBought = document.getElementById('fuelTotalBought');
    if (fuelTotalBought) fuelTotalBought.innerText = formatLiters(s.total_received_l);
    const fuelTotalSpent = document.getElementById('fuelTotalSpent');
    if (fuelTotalSpent) fuelTotalSpent.innerText = formatMoney(s.total_spent_uah);
    const fuelAvgPrice = document.getElementById('fuelAvgPrice');
    if (fuelAvgPrice) fuelAvgPrice.innerText = formatPricePerLiter(s.avg_price_per_liter);

    if (typeof window.updateFuelAssessmentBlock === 'function') {
      window.updateFuelAssessmentBlock();
    }
    if (typeof window.updateMetricPlusBadges === 'function') {
      window.updateMetricPlusBadges();
    }
  } catch (_) {}
};

window.onMetricTankClick = function () {
  if (isViewerOnly() || !hasPermission('fuel:transfer')) return;
  if (currentGenerator && String(currentGenerator.status || '').toUpperCase() === 'RUNNING') {
    showToast('Зупиніть генератор перед заправкою бака (безпека праці)', 'warning');
    return;
  }
  openModal('modalTransfer');
};

window.onMetricStockClick = function () {
  if (isViewerOnly() || !hasPermission('fuel:receipt')) return;
  openModal('modalReceipt');
};

window.updateMetricPlusBadges = function () {
  const tankBadge = document.getElementById('tankPlusBadge');
  const stockBadge = document.getElementById('stockPlusBadge');
  const tankCard = document.getElementById('metricCardTank');
  const stockCard = document.getElementById('metricCardStock');

  const canTransfer = !isViewerOnly() && hasPermission('fuel:transfer');
  const canReceipt = !isViewerOnly() && hasPermission('fuel:receipt');

  const nomRate = Number(currentGenerator?.nominal_consumption_l_per_h || 0);
  const factRate = Number(window._lastFuelSummary?.actual_avg_consumption_l_per_h || 0);
  const rateLph = factRate > 0.1 ? factRate : (nomRate > 0.1 ? nomRate : 2.5);

  const tankL = Number(currentGenerator?.fuel_tank_level_l ?? window._lastFuelSummary?.tank_balance_l ?? 0);
  const stockL = Number(window._lastFuelSummary?.warehouse_balance_l ?? 0);

  const tankHours = rateLph > 0 ? tankL / rateLph : 0;
  const stockHours = rateLph > 0 ? stockL / rateLph : 0;

  if (tankBadge) {
    tankBadge.style.display = canTransfer ? 'inline-flex' : 'none';
    tankBadge.classList.remove('metric-plus-alert');
  }
  if (tankCard) {
    tankCard.classList.toggle('metric-card-readonly', !canTransfer);
  }

  if (stockBadge) {
    stockBadge.style.display = canReceipt ? 'inline-flex' : 'none';
    stockBadge.classList.remove('metric-plus-alert');
  }
  if (stockCard) {
    stockCard.classList.toggle('metric-card-readonly', !canReceipt);
  }
};

window.loadMaintenanceSummary = async function () {
  if (isViewerOnly() || !hasPermission('maintenance:view')) return;
  const setText = (id, txt) => { const el = document.getElementById(id); if (el) el.innerText = txt; };
  try {
    if (!currentGeneratorId) {
      const cardRem = document.getElementById('cardMaintRem');
      if (cardRem) cardRem.innerHTML = `0,0 <small style="font-size:0.9rem;">год</small>`;
      setText('cardMaintSub', 'генератор не вибрано');
      setText('maintInterval', '-');
      setText('maintLast', '-');
      setText('maintNext', '-');
      setText('maintRemaining', '-');
      const prog = document.getElementById('maintProgress');
      if (prog) prog.style.width = '0%';
      return;
    }
    const q = `?generator_id=${currentGeneratorId}`;
    const m = await api(`/maintenance/schedule${q}`);
    cachedMaintenanceSchedule = m;
    const cardRem = document.getElementById('cardMaintRem');
    if (cardRem) cardRem.innerHTML = `${m.hours_remaining.toFixed(1).replace('.', ',')} <small style="font-size:0.9rem;">год</small>`;
    setText('cardMaintSub', `план: ${formatHoursCounter(m.next_due_hours)}`);
    setText('maintInterval', `${formatHoursCounter(m.interval_hours)}`);
    setText('maintLast', `${formatHoursCounter(m.last_performed_hours)}`);
    setText('maintNext', `${formatHoursCounter(m.next_due_hours)}`);
    setText('maintRemaining', `${formatHoursCounter(m.hours_remaining)}`);

    const remSpan = document.getElementById('maintRemaining');
    if (remSpan) {
      if (m.is_overdue) {
        remSpan.style.color = '#ef4444';
        remSpan.innerText += ' (ПРОСТРОЧЕНО!)';
      } else if (m.is_due) {
        remSpan.style.color = '#f59e0b';
        remSpan.innerText += ' (СКОРО ТО)';
      } else {
        remSpan.style.color = '#22c55e';
      }
    }

    const workedInCycle = m.current_operating_hours - m.last_performed_hours;
    const progressPct = Math.min(100, Math.max(0, Math.round((workedInCycle / m.interval_hours) * 100)));
    const prog = document.getElementById('maintProgress');
    if (prog) prog.style.width = `${progressPct}%`;

    // Show dynamic maintenance reminder banner on Dashboard ONLY when <= 25h remaining or overdue
    const maintBanner = document.getElementById('genMaintDueBanner');
    if (maintBanner) {
      if (m.is_overdue || m.hours_remaining <= 0) {
        maintBanner.style.display = 'block';
        maintBanner.classList.add('maint-overdue');
        maintBanner.innerHTML = `🔧 <b>ПРОСТРОЧЕНО ПЛАНОВЕ ТО!</b> (план: ${formatHoursCounter(m.next_due_hours)}) — натисніть для переходу в ТО`;
      } else if (m.is_due || m.hours_remaining <= 25) {
        maintBanner.style.display = 'block';
        maintBanner.classList.remove('maint-overdue');
        maintBanner.innerHTML = `🔧 <b>Скоро планове ТО:</b> залишилось ${m.hours_remaining.toFixed(1).replace('.', ',')} год (план: ${formatHoursCounter(m.next_due_hours)})`;
      } else {
        maintBanner.style.display = 'none';
      }
    }
  } catch (_) {}
};

window.loadRecentRuns = async function () {
  try {
    const tbody = document.querySelector('#recentRunsTable tbody');
    if (!tbody) return;
    const q = currentGeneratorId ? '&generator_id=' + encodeURIComponent(currentGeneratorId) : '';
    const runs = await api('/generator/runs?limit=5' + q);
    tbody.innerHTML = runs.map((r) => {
      const durText = r.duration_formatted || (r.duration_seconds != null ? formatDuration(r.duration_seconds) : (r.duration_hours ? formatHoursToHms(r.duration_hours) : '-'));
      const consText = r.calculated_consumption_l != null ? formatLiters(r.calculated_consumption_l) : '-';
      return `
        <tr>
          <td>${formatDateTime(r.start_time)}</td>
          <td>${formatHoursCounter(r.start_hours)}</td>
          <td>${r.end_hours != null ? formatHoursCounter(r.end_hours) : '<i>працює...</i>'}</td>
          <td><b style="color: #38bdf8; font-family: monospace;">${escapeHtml(durText)}</b></td>
          <td>${escapeHtml(consText)}</td>
          <td>${escapeHtml(r.user_name || '-')}</td>
        </tr>
      `;
    }).join('') || '<tr><td colspan="6" style="text-align:center; color:var(--text-muted)">Циклів не знайдено</td></tr>';
  } catch (_) {}
};

// 1. Generator Data
let _genDataSeq = 0;

async function loadGeneratorData() {
  if (!currentGeneratorId) {
    currentGenerator = null;
    const nameEl = document.getElementById('genName');
    if (nameEl) nameEl.innerText = "Немає генератора";
    const modelEl = document.getElementById('genModel');
    if (modelEl) modelEl.innerText = "На обраному об'єкті ще немає генераторів. Додайте його в меню ⚙️ Адміністрування → Об'єкти та Генератори.";
    const cardHours = document.getElementById('cardHours');
    if (cardHours) cardHours.innerText = "0,0";
    const cardTank = document.getElementById('cardTank');
    if (cardTank) cardTank.innerText = "0,0";
    const cardTankCapSub = document.getElementById('cardTankCapSub');
    if (cardTankCapSub) cardTankCapSub.innerText = "немає генератора";
    if (typeof window.updateFuelAssessmentBlock === 'function') {
      window.updateFuelAssessmentBlock();
    }
    const badge = document.getElementById('genStatusBadge');
    if (badge) {
      badge.className = 'badge';
      badge.innerText = 'Відсутній';
    }
    const btn = document.getElementById('mainActionBtn');
    if (btn) {
      btn.className = 'btn-hero btn-disabled-role';
      btn.disabled = true;
      btn.innerHTML = '<span>➕</span><span>ДОДАЙТЕ ГЕНЕРАТОР В АДМІНЦІ</span>';
      btn.title = "Перейдіть у меню ⚙️ Адміністрування → Об'єкти та Генератори";
    }
    const warmupBanner = document.getElementById('genWarmupDueBanner');
    if (warmupBanner) warmupBanner.style.display = 'none';
    const warmupBtn = document.getElementById('btnWarmupStart');
    if (warmupBtn) warmupBtn.style.display = 'none';
    const secondaryWrap = document.getElementById('heroSecondaryActions');
    if (secondaryWrap) {
      secondaryWrap.classList.remove('has-warmup');
      secondaryWrap.style.display = 'none';
    }
    const warmupBadge = document.getElementById('activeRunWarmupBadge');
    if (warmupBadge) warmupBadge.style.display = 'none';
    return;
  }
  const reqSeq = ++_genDataSeq;
  const requestedGenId = currentGeneratorId;
  try {
    const qGenParam = `?generator_id=${encodeURIComponent(requestedGenId)}`;
    const [genData, activeRunData] = await Promise.all([
      api(`/generator${qGenParam}`),
      api(`/generator/active-run${qGenParam}`).catch(() => null)
    ]);
    if (reqSeq !== _genDataSeq || currentGeneratorId !== requestedGenId) return;
    currentGenerator = genData;
    if (!currentGenerator) return;
    currentGeneratorId = currentGenerator.id;
    const sel = document.getElementById('generatorSelect');
    if (sel && sel.value != currentGeneratorId) {
      sel.value = currentGeneratorId;
    }

    document.getElementById('genName').innerText = currentGenerator.name;
    const ratedKw = Number(currentGenerator.rated_power_kw || 0).toFixed(1).replace(/\.0$/, '').replace('.', ',');
    document.getElementById('genModel').innerText = `Модель: ${currentGenerator.model} | Серійний: ${currentGenerator.serial_number} | Потужність: ${ratedKw} кВт`;
    const cardHoursEl = document.getElementById('cardHours');
    if (cardHoursEl) cardHoursEl.innerText = currentGenerator.current_operating_hours.toFixed(1).replace('.', ',');
    if (typeof window.updateMetricPlusBadges === 'function') window.updateMetricPlusBadges();

    const fuelL = currentGenerator.fuel_tank_level_l;
    const cardTank = document.getElementById('cardTank');
    const tankProgress = document.getElementById('tankProgress');
    const cardTankCapSub = document.getElementById('cardTankCapSub');

    cardTank.innerText = fuelL.toFixed(1).replace('.', ',');
    const cap = currentGenerator.tank_capacity_l || 25.0;
    const inMeas = !!(window._measurementState && window._measurementState.is_measuring);
    if (fuelL < 0) {
      if (inMeas) {
        cardTank.style.color = '#38bdf8';
        if (tankProgress) tankProgress.style.width = '0%';
        if (cardTankCapSub) {
          cardTankCapSub.innerHTML = `<span style="color: #38bdf8; font-weight: 600;">📏 Режим заміру (попередження вимкнено)</span>`;
        }
      } else {
        cardTank.style.color = '#ef4444';
        if (tankProgress) tankProgress.style.width = '0%';
        if (cardTankCapSub) {
          cardTankCapSub.innerHTML = `<span style="color: #ef4444; font-weight: 600;">Дефіцит: ${formatLiters(Math.abs(fuelL))}</span>`;
        }
      }
    } else {
      cardTank.style.color = 'inherit';
      const pct = Math.min(100, Math.max(0, Math.round((fuelL / cap) * 100)));
      if (tankProgress) tankProgress.style.width = `${pct}%`;
      if (cardTankCapSub) {
        cardTankCapSub.innerText = (inMeas && fuelL <= 0)
          ? `0,0 з ${cap.toFixed(1).replace('.', ',')} л • 📏 Режим заміру`
          : `з ${cap.toFixed(1).replace('.', ',')} л (${pct}%)`;
      }
    }

    // Status Badge & Action Button
    const badge = document.getElementById('genStatusBadge');
    const btn = document.getElementById('mainActionBtn');
    const banner = document.getElementById('activeRunBanner');
    const btnTransfer = document.getElementById('btnQuickTransfer');

    const isFuelDeficit = (fuelL <= 0) && !inMeas;
    const canStartOrStop = !isViewerOnly() && hasPermission('generator:start');

    badge.className = 'badge';
    if (currentGenerator.status === 'RUNNING') {
      badge.classList.add('badge-running');
      badge.innerText = 'Працює';
      btn.className = 'btn-hero btn-stop' + (canStartOrStop ? '' : ' btn-disabled-role');
      btn.disabled = !canStartOrStop;
      btn.innerHTML = '<span>⏹</span><span>ЗУПИНИТИ ГЕНЕРАТОР</span>';
      if (!canStartOrStop) {
        btn.title = 'Керування генератором недоступне для поточної ролі';
      } else {
        btn.removeAttribute('title');
      }
    } else if (currentGenerator.status === 'MAINTENANCE_REQUIRED') {
      badge.classList.add('badge-maintenance');
      badge.innerText = 'Потрібне ТО';
      btn.className = 'btn-hero btn-start' + (isFuelDeficit ? ' btn-fuel-warning' : '') + (canStartOrStop ? '' : ' btn-disabled-role');
      btn.disabled = !canStartOrStop;
      btn.innerHTML = isFuelDeficit
        ? '<span style="font-size: 1.35rem;">⚠️</span><span style="font-size: 1.4rem;">▶</span><span>ЗАПУСТИТИ ГЕНЕРАТОР</span>'
        : '<span>▶</span><span>ЗАПУСТИТИ ГЕНЕРАТОР</span>';
      if (!canStartOrStop) {
        btn.title = 'Керування генератором недоступне для поточної ролі';
      } else if (isFuelDeficit) {
        btn.title = 'Увага: у баку за обліком 0 л (дефіцит)! Запуск дозволено за фактичним залишком палива.';
      } else {
        btn.removeAttribute('title');
      }
    } else if (currentGenerator.status === 'FAULTY') {
      badge.classList.add('badge-faulty');
      badge.innerText = 'Несправний';
      btn.className = 'btn-hero btn-start' + (canStartOrStop ? '' : ' btn-disabled-role');
      btn.disabled = !canStartOrStop;
      btn.innerHTML = '<span>⚠️</span><span>НЕСПРАВНІСТЬ (БЛОК)</span>';
      if (!canStartOrStop) {
        btn.title = 'Керування генератором недоступне для поточної ролі';
      } else {
        btn.title = 'Генератор у статусі несправності. Усуньте несправність перед запуском.';
      }
    } else if (currentGenerator.status === 'BLOCKED') {
      badge.classList.add('badge-blocked');
      badge.innerText = 'Заблоковано';
      btn.className = 'btn-hero btn-start' + (canStartOrStop ? '' : ' btn-disabled-role');
      btn.disabled = !canStartOrStop;
      btn.innerHTML = '<span>🔒</span><span>ЗАБЛОКОВАНО</span>';
      if (!canStartOrStop) {
        btn.title = 'Керування генератором недоступне для поточної ролі';
      } else {
        btn.title = 'Генератор заблокований адміністратором або графіком роботи.';
      }
    } else {
      badge.classList.add('badge-stopped');
      badge.innerText = 'Зупинено';
      btn.className = 'btn-hero btn-start' + (isFuelDeficit ? ' btn-fuel-warning' : '') + (canStartOrStop ? '' : ' btn-disabled-role');
      btn.disabled = !canStartOrStop;
      btn.innerHTML = isFuelDeficit
        ? '<span style="font-size: 1.35rem;">⚠️</span><span style="font-size: 1.4rem;">▶</span><span>ЗАПУСТИТИ ГЕНЕРАТОР</span>'
        : '<span>▶</span><span>ЗАПУСТИТИ ГЕНЕРАТОР</span>';
      if (!canStartOrStop) {
        btn.title = 'Керування генератором недоступне для поточної ролі';
      } else if (isFuelDeficit) {
        btn.title = 'Увага: у баку за обліком 0 л (дефіцит)! Запуск дозволено за фактичним залишком палива.';
      } else {
        btn.removeAttribute('title');
      }
    }

    if (currentGenerator.status !== 'RUNNING') {
      const serverRem = parseInt(currentGenerator.cooldown_remaining_seconds, 10) || 0;
      const isSameCooldownGen = currentCooldownGenId === currentGenerator.id;
      if (!isSameCooldownGen && currentCooldownSeconds > 0) {
        if (cooldownTimerInterval) {
          clearInterval(cooldownTimerInterval);
          cooldownTimerInterval = null;
        }
        currentCooldownSeconds = 0;
        currentCooldownGenId = null;
      }
      if (serverRem > 0 && currentCooldownSeconds <= 0) {
        startCooldownTimer(serverRem, currentGenerator.id);
      } else if (currentCooldownSeconds > 0 && currentCooldownGenId === currentGenerator.id) {
        btn.disabled = true;
        btn.className = 'btn-hero btn-cooldown';
        btn.innerHTML = `<svg class="ui-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg><span>Охолодження: ${currentCooldownSeconds} с</span>`;
        btn.title = `Захист від випадкового/передчасного запуску. Повторний запуск буде доступний через ${currentCooldownSeconds} с (технологічна пауза 60 с).`;
      }
    } else {
      if (cooldownTimerInterval) {
        clearInterval(cooldownTimerInterval);
        cooldownTimerInterval = null;
      }
      currentCooldownSeconds = 0;
      currentCooldownGenId = null;
    }

    if (btnTransfer) {
      if (isFuelDeficit && !isViewerOnly() && hasPermission('fuel:transfer')) {
        btnTransfer.classList.add('btn-action-refuel-highlight');
      } else {
        btnTransfer.classList.remove('btn-action-refuel-highlight');
      }
    }

    // Preventive Warmup banner & conditional start button visibility
    if (typeof window.updateWarmupAvailabilityUI === 'function') {
      window.updateWarmupAvailabilityUI();
    }

    // Active Run Check
    const btnManual = document.getElementById('btnOpenManualRun');
    const secondaryWrap = document.getElementById('heroSecondaryActions');
    const isRunningNow = Boolean(currentGenerator && currentGenerator.status === 'RUNNING');
    if (btnManual) {
      btnManual.style.display = isRunningNow ? 'none' : 'inline-flex';
    }
    if (secondaryWrap) {
      secondaryWrap.style.display = isRunningNow ? 'none' : '';
    }

    activeRun = activeRunData;
    const warmupBadge = document.getElementById('activeRunWarmupBadge');
    if (activeRun) {
      banner.style.display = 'block';
      if (warmupBadge) {
        const isWarmupActive = typeof activeRun.note === 'string' && activeRun.note.startsWith('Профілактичний прогрів');
        warmupBadge.style.display = isWarmupActive ? 'inline-block' : 'none';
      }
      document.getElementById('activeRunStart').innerText = formatTime(activeRun.start_time);
      document.getElementById('activeRunHours').innerText = activeRun.start_hours.toFixed(1).replace('.', ',');
      startRunStopwatch();
    } else {
      banner.style.display = 'none';
      if (warmupBadge) warmupBadge.style.display = 'none';
      stopRunStopwatch();
    }
    if (typeof window.updateOperationalSafetyBanners === 'function') {
      window.updateOperationalSafetyBanners();
    }
    if (typeof window.updateFuelAssessmentBlock === 'function') {
      window.updateFuelAssessmentBlock();
    }
    applyRolePermissionsUI();
  } catch (_) {}
}

window.updateWarmupAvailabilityUI = function () {
  const warmupBanner = document.getElementById('genWarmupDueBanner');
  const warmupBtn = document.getElementById('btnWarmupStart');
  const warmupBtnLabel = document.getElementById('btnWarmupStartLabel');
  const secondaryWrap = document.getElementById('heroSecondaryActions');

  if (!currentGenerator) {
    if (warmupBanner) warmupBanner.style.display = 'none';
    if (warmupBtn) warmupBtn.style.display = 'none';
    if (secondaryWrap) secondaryWrap.classList.remove('has-warmup');
    return;
  }

  const warmupDurationMin = Number(currentGenerator.warmup_duration_minutes) || 15;
  if (warmupBtnLabel) {
    warmupBtnLabel.innerHTML = `<span class="label-desktop">Профілактичний прогрів (${warmupDurationMin} хв)</span><span class="label-mobile">Прогрів (${warmupDurationMin} хв)</span>`;
  }

  const canStart = hasPermission('generator:start') && !isViewerOnly();
  const canStartWarmup = Boolean(
    canStart
    && currentGenerator.is_active !== false
    && currentGenerator.is_configured !== false
    && currentGenerator.status !== 'RUNNING'
    && currentGenerator.status !== 'FAULTY'
    && currentGenerator.status !== 'BLOCKED'
  );

  const warmupEnabled = currentGenerator.warmup_enabled !== false;
  const recentlyDone = Boolean(currentGenerator.warmup_recently_done);
  const idleDue = Boolean(currentGenerator.warmup_recommended);
  const coldThreshold = currentGenerator.warmup_cold_temp_c != null ? Number(currentGenerator.warmup_cold_temp_c) : -10;
  const w = window._currentWeatherData;
  const curTemp = (w && w.is_available && typeof w.temp_c === 'number') ? w.temp_c : null;
  const coldDue = (curTemp !== null && curTemp <= coldThreshold);
  const triggerMode = String(currentGenerator.warmup_trigger_mode || 'any').toLowerCase();

  let conditionMet = false;
  if (triggerMode === 'idle') conditionMet = idleDue;
  else if (triggerMode === 'cold') conditionMet = coldDue;
  else if (triggerMode === 'both') conditionMet = idleDue && coldDue;
  else conditionMet = idleDue || coldDue;

  const shouldShowWarmup = canStartWarmup && warmupEnabled && !recentlyDone && conditionMet;

  if (warmupBtn) {
    if (shouldShowWarmup) {
      warmupBtn.style.display = 'inline-flex';
      warmupBtn.disabled = currentCooldownSeconds > 0;
      warmupBtn.title = currentCooldownSeconds > 0
        ? `Очікування завершення технологічної паузи (${currentCooldownSeconds} с)`
        : `Запустити короткий профілактичний прогрів (${warmupDurationMin} хв)`;
    } else {
      warmupBtn.style.display = 'none';
    }
  }
  if (secondaryWrap) {
    secondaryWrap.classList.toggle('has-warmup', shouldShowWarmup);
  }

  if (warmupBanner) {
    if (shouldShowWarmup) {
      const reasons = [];
      if (idleDue) {
        const idleDays = currentGenerator.days_since_last_run;
        reasons.push(idleDays != null ? `простій <b>${idleDays} дн.</b>` : 'тривалий простій');
      }
      if (coldDue && curTemp !== null) {
        reasons.push(`мороз <b>${Math.round(curTemp)}°C</b> (≤ ${Math.round(coldThreshold)}°C)`);
      }
      const reasonStr = reasons.length > 0 ? ` (${reasons.join(', ')})` : '';
      warmupBanner.innerHTML = `🔥 <span><b>Рекомендовано профілактичний прогрів</b>${reasonStr}. Запустіть генератор на <b>${warmupDurationMin} хв</b> без критичного навантаження для підтримки АКБ, паливної та мастильної систем.</span>`;
      warmupBanner.style.display = 'flex';
    } else {
      warmupBanner.style.display = 'none';
    }
  }
};

let runTimerInterval = null;
let cooldownTimerInterval = null;
let currentCooldownSeconds = 0;
let currentCooldownGenId = null;

function startCooldownTimer(seconds, generatorId = null) {
  if (cooldownTimerInterval) {
    clearInterval(cooldownTimerInterval);
    cooldownTimerInterval = null;
  }
  currentCooldownSeconds = Math.max(0, parseInt(seconds, 10) || 0);
  currentCooldownGenId = generatorId ?? currentGeneratorId ?? null;
  if (currentCooldownSeconds <= 0) {
    currentCooldownGenId = null;
    return;
  }

  const updateCooldownButton = () => {
    const btn = document.getElementById('mainActionBtn');
    if (!btn) return;
    if (
      (currentGenerator && currentGenerator.status === 'RUNNING') ||
      (currentGenerator && currentCooldownGenId && currentGenerator.id !== currentCooldownGenId)
    ) {
      if (cooldownTimerInterval) {
        clearInterval(cooldownTimerInterval);
        cooldownTimerInterval = null;
      }
      currentCooldownSeconds = 0;
      currentCooldownGenId = null;
      return;
    }
    const warmupBtn = document.getElementById('btnWarmupStart');
    if (currentCooldownSeconds > 0) {
      btn.disabled = true;
      btn.className = 'btn-hero btn-cooldown';
      btn.innerHTML = `<svg class="ui-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg><span>Охолодження: ${currentCooldownSeconds} с</span>`;
      btn.title = `Захист від випадкового/передчасного запуску. Повторний запуск буде доступний через ${currentCooldownSeconds} с (технологічна пауза 60 с).`;
      if (warmupBtn) warmupBtn.disabled = true;
    } else {
      if (cooldownTimerInterval) {
        clearInterval(cooldownTimerInterval);
        cooldownTimerInterval = null;
      }
      currentCooldownSeconds = 0;
      btn.disabled = false;
      btn.removeAttribute('title');
      if (warmupBtn) {
        warmupBtn.disabled = !(hasPermission('generator:start') && !isViewerOnly());
      }
      if (currentGenerator) {
        const isFuelDeficit = (currentGenerator.fuel_tank_level_l <= 0);
        if (currentGenerator.status === 'MAINTENANCE_REQUIRED') {
          btn.className = 'btn-hero btn-start' + (isFuelDeficit ? ' btn-fuel-warning' : '');
          btn.innerHTML = isFuelDeficit
            ? '<span style="font-size: 1.35rem;">⚠️</span><span style="font-size: 1.4rem;">▶</span><span>ЗАПУСТИТИ ГЕНЕРАТОР</span>'
            : '<span>▶</span><span>ЗАПУСТИТИ ГЕНЕРАТОР</span>';
        } else if (currentGenerator.status === 'FAULTY') {
          btn.className = 'btn-hero btn-start';
          btn.innerHTML = '<span>⚠️</span><span>НЕСПРАВНІСТЬ (БЛОК)</span>';
        } else if (currentGenerator.status === 'BLOCKED') {
          btn.className = 'btn-hero btn-start';
          btn.innerHTML = '<span>🔒</span><span>ЗАБЛОКОВАНО</span>';
        } else {
          btn.className = 'btn-hero btn-start' + (isFuelDeficit ? ' btn-fuel-warning' : '');
          btn.innerHTML = isFuelDeficit
            ? '<span style="font-size: 1.35rem;">⚠️</span><span style="font-size: 1.4rem;">▶</span><span>ЗАПУСТИТИ ГЕНЕРАТОР</span>'
            : '<span>▶</span><span>ЗАПУСТИТИ ГЕНЕРАТОР</span>';
        }
      }
    }
  };

  updateCooldownButton();
  cooldownTimerInterval = setInterval(() => {
    currentCooldownSeconds--;
    updateCooldownButton();
  }, 1000);
}

let cachedMaintenanceSchedule = null;

function updateRunStopwatchDisplay() {
  if (!activeRun || !activeRun.start_time) return;
  const startDt = parseUTCDate(activeRun.start_time);
  if (!startDt) return;
  const now = new Date();
  const elapsedSeconds = Math.max(0, Math.floor((now.getTime() - startDt.getTime()) / 1000));
  const durFormatted = formatDuration(elapsedSeconds);

  const bannerDur = document.getElementById('activeRunDuration');
  if (bannerDur) bannerDur.innerText = durFormatted;

  const modalDur = document.getElementById('stopDurationDisplay');
  if (modalDur) modalDur.innerText = durFormatted;

  const elapsedHours = elapsedSeconds / 3600.0;
  const nominal = _getNominalConsumption(currentGenerator);
  const estConsumed = elapsedHours * nominal;

  const modalEstFuel = document.getElementById('stopEstFuelDisplay');
  if (modalEstFuel) {
    modalEstFuel.innerText = formatLiters(estConsumed);
  }

  // Live dynamic update of the 4 dashboard tiles during active run
  if (currentGenerator && currentGenerator.status === 'RUNNING') {
    // 1. Live Operating Hours (accumulative)
    const startH = activeRun.start_hours ?? currentGenerator.current_operating_hours;
    const liveHours = startH + elapsedHours;
    const cardHours = document.getElementById('cardHours');
    if (cardHours) cardHours.innerText = liveHours.toFixed(1).replace('.', ',');

    // 2. Live Tank Level (factual % in KPI card; autonomy estimate renders in #fuelAssessmentPanel)
    const startFuel = activeRun.start_fuel_level_l ?? activeRun.start_fuel ?? currentGenerator.fuel_tank_level_l;
    const liveTank = startFuel - estConsumed;
    const cardTank = document.getElementById('cardTank');
    const tankProgress = document.getElementById('tankProgress');
    const cardTankCapSub = document.getElementById('cardTankCapSub');

    if (cardTank) {
      cardTank.innerText = liveTank.toFixed(1).replace('.', ',');
      const btnTransfer = document.getElementById('btnQuickTransfer');
      const cap = currentGenerator.tank_capacity_l || 25.0;
      const inMeas = !!(window._measurementState && window._measurementState.is_measuring);
      if (liveTank <= 0) {
        if (inMeas) {
          cardTank.style.color = '#38bdf8';
          if (tankProgress) tankProgress.style.width = '0%';
          if (cardTankCapSub) {
            cardTankCapSub.innerHTML = `<span style="color: #38bdf8; font-weight: 600;">📏 Режим заміру (порожній бак ігнор.)</span>`;
          }
          if (btnTransfer) btnTransfer.classList.remove('btn-action-refuel-highlight');
        } else {
          cardTank.style.color = '#ef4444';
          if (tankProgress) tankProgress.style.width = '0%';
          if (cardTankCapSub) {
            cardTankCapSub.innerHTML = liveTank < 0
              ? `<span style="color: #ef4444; font-weight: 600;">Дефіцит: ${formatLiters(Math.abs(liveTank))}</span>`
              : `<span style="color: var(--text-muted);">з ${cap.toFixed(1).replace('.', ',')} л (0%)</span>`;
          }
          if (btnTransfer && !isViewerOnly() && hasPermission('fuel:transfer')) {
            btnTransfer.classList.add('btn-action-refuel-highlight');
          }
        }
      } else {
        cardTank.style.color = 'inherit';
        const pct = Math.min(100, Math.max(0, Math.round((liveTank / cap) * 100)));
        if (tankProgress) tankProgress.style.width = `${pct}%`;
        if (cardTankCapSub) {
          cardTankCapSub.innerText = `з ${cap.toFixed(1).replace('.', ',')} л (${pct}%)`;
        }
        if (btnTransfer) {
          btnTransfer.classList.remove('btn-action-refuel-highlight');
        }
      }
    }

    // 3. Live Maintenance countdown
    const cardMaintRem = document.getElementById('cardMaintRem');
    const cardMaintSub = document.getElementById('cardMaintSub');
    if (cardMaintRem && cachedMaintenanceSchedule) {
      const dueH = cachedMaintenanceSchedule.next_due_hours;
      const remMaint = dueH - liveHours;
      cardMaintRem.innerHTML = `${remMaint.toFixed(1).replace('.', ',')} <small style="font-size: 0.9rem;">год</small>`;
      if (remMaint <= 0) {
        cardMaintRem.style.color = '#ef4444';
        if (cardMaintSub) cardMaintSub.innerText = 'ПОТРІБНЕ ТО!';
      } else {
        cardMaintRem.style.color = 'inherit';
        if (cardMaintSub) cardMaintSub.innerText = `план: ${dueH.toFixed(0)} год`;
      }
    }

    // 4. Periodically refresh unified Fuel Assessment Block during active run (every 10s)
    if (elapsedSeconds % 10 === 0 && typeof window.updateFuelAssessmentBlock === 'function') {
      window.updateFuelAssessmentBlock(liveTank);
    }
  }
}

function _getNominalConsumption(gen) {
  const raw = gen ? gen.nominal_consumption_l_per_h : null;
  if (raw !== null && raw !== undefined && raw !== '') {
    const val = Number(raw);
    if (Number.isFinite(val) && val >= 0) return val;
  }
  return 2.2;
}

function _getFacilityCurrentMinutes() {
  const tz = (currentGenerator && currentGenerator.timezone) || 'Europe/Kyiv';
  try {
    const parts = new Intl.DateTimeFormat('en-GB', {
      timeZone: tz,
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    }).formatToParts(new Date());
    const hh = Number(parts.find(p => p.type === 'hour')?.value || 0) % 24;
    const mm = Number(parts.find(p => p.type === 'minute')?.value || 0);
    if (Number.isFinite(hh) && Number.isFinite(mm)) {
      return hh * 60 + mm;
    }
  } catch (_) {}
  const now = new Date();
  return now.getHours() * 60 + now.getMinutes();
}

function _isYasnoOutageSlotType(slotType) {
  const norm = String(slotType || '').trim().toUpperCase();
  return norm === 'DEFINITE' || norm === 'PROBABLE';
}

function _parseHhMmSafe(str, fallbackMin) {
  if (typeof str === 'string' && str.includes(':')) {
    const [hh, mm] = str.split(':').map(Number);
    if (!Number.isNaN(hh) && !Number.isNaN(mm)) {
      return Math.max(0, Math.min(1440, hh * 60 + mm));
    }
  }
  return fallbackMin;
}

function _fmtMinutesHhMm(m) {
  const clamped = Math.max(0, Math.min(1440, Math.round(m)));
  const hh = Math.floor(clamped / 60);
  const mm = clamped % 60;
  return `${String(hh).padStart(2, '0')}:${String(mm).padStart(2, '0')}`;
}

function _getWorkScheduleWindow(data) {
  const cache = window._sysSettingsCache || {};
  const enforced = (data && typeof data.enforce_work_schedule === 'boolean')
    ? data.enforce_work_schedule
    : (typeof cache.enforce_work_schedule === 'boolean' ? cache.enforce_work_schedule : true);
  if (!enforced) {
    return { enforced: false, startMin: 0, endMin: 1440, label: '00:00–24:00' };
  }
  const startStr = (data && data.work_schedule_start) || cache.work_schedule_start || '08:00';
  const endStr = (data && data.work_schedule_end) || cache.work_schedule_end || '20:00';
  const startMin = _parseHhMmSafe(startStr, 480);
  const endMin = _parseHhMmSafe(endStr, 1200);
  if (endMin <= startMin) {
    return { enforced: false, startMin: 0, endMin: 1440, label: '00:00–24:00' };
  }
  return {
    enforced: true,
    startMin,
    endMin,
    label: `${_fmtMinutesHhMm(startMin)}–${_fmtMinutesHhMm(endMin)}`,
  };
}

function _clipOverlapMinutes(aStart, aEnd, bStart, bEnd) {
  const s = Math.max(aStart, bStart);
  const e = Math.min(aEnd, bEnd);
  return e > s ? (e - s) : 0;
}

function _sumYasnoTodayRemMinutes(data, win = null) {
  if (!data) return 0;
  const w = win || _getWorkScheduleWindow(data);
  const curMin = _getFacilityCurrentMinutes();
  const effStart = Math.max(curMin, w.startMin);
  const effEnd = w.endMin;
  if (effStart >= effEnd) return 0;

  if (Array.isArray(data.slots_today) && data.slots_today.length > 0) {
    return data.slots_today.reduce((acc, s) => {
      if (!_isYasnoOutageSlotType(s.type)) return acc;
      return acc + _clipOverlapMinutes(Number(s.start), Number(s.end), effStart, effEnd);
    }, 0);
  }
  if (Array.isArray(data.timeline_today)) {
    return data.timeline_today.reduce((acc, h) => {
      if (h.status !== 'DEFINITE' && h.status !== 'PROBABLE') return acc;
      const hStart = Number(h.hour) * 60;
      const hEnd = hStart + 60;
      return acc + _clipOverlapMinutes(hStart, hEnd, effStart, effEnd);
    }, 0);
  }
  return 0;
}

function _sumYasnoTomorrowMinutes(data, win = null) {
  if (!data) return 0;
  const w = win || _getWorkScheduleWindow(data);
  if (Array.isArray(data.slots_tomorrow) && data.slots_tomorrow.length > 0) {
    return data.slots_tomorrow.reduce((acc, s) => {
      if (!_isYasnoOutageSlotType(s.type)) return acc;
      return acc + _clipOverlapMinutes(Number(s.start), Number(s.end), w.startMin, w.endMin);
    }, 0);
  }
  if (Array.isArray(data.timeline_tomorrow)) {
    return data.timeline_tomorrow.reduce((acc, h) => {
      if (h.status !== 'DEFINITE' && h.status !== 'PROBABLE') return acc;
      const hStart = Number(h.hour) * 60;
      const hEnd = hStart + 60;
      return acc + _clipOverlapMinutes(hStart, hEnd, w.startMin, w.endMin);
    }, 0);
  }
  return 0;
}

function _findActiveOrNextWorkHoursSlot(data, win) {
  if (!data) return { slot: null, isCurrent: false };
  const curMin = _getFacilityCurrentMinutes();
  const effStart = Math.max(curMin, win.startMin);
  const effEnd = win.endMin;

  // Build normalized today outage intervals [start, end]
  let todayIntervals = [];
  if (Array.isArray(data.slots_today) && data.slots_today.length > 0) {
    todayIntervals = data.slots_today
      .filter(s => _isYasnoOutageSlotType(s.type))
      .map(s => [Number(s.start), Number(s.end)])
      .sort((a, b) => a[0] - b[0]);
  } else if (Array.isArray(data.timeline_today) && data.timeline_today.length > 0) {
    let cur = null;
    for (const h of data.timeline_today) {
      if (h.status === 'DEFINITE' || h.status === 'PROBABLE') {
        const hs = Number(h.hour) * 60;
        if (cur && cur[1] === hs) {
          cur[1] = hs + 60;
        } else {
          if (cur) todayIntervals.push(cur);
          cur = [hs, hs + 60];
        }
      } else if (cur) {
        todayIntervals.push(cur);
        cur = null;
      }
    }
    if (cur) todayIntervals.push(cur);
  }

  if (effStart < effEnd) {
    for (const [rawS, rawE] of todayIntervals) {
      const s = Math.max(rawS, win.startMin);
      const e = Math.min(rawE, win.endMin);
      if (e <= s) continue;
      if (curMin >= s && curMin < e) {
        return {
          slot: { startMin: curMin, endMin: e, start: _fmtMinutesHhMm(s), end: _fmtMinutesHhMm(e) },
          isCurrent: true,
        };
      }
      if (s >= effStart) {
        return {
          slot: { startMin: s, endMin: e, start: _fmtMinutesHhMm(s), end: _fmtMinutesHhMm(e) },
          isCurrent: false,
        };
      }
    }
  }
  return { slot: null, isCurrent: false };
}

window.updateFuelAssessmentBlock = function (liveTankOverride = null) {
  const panel = document.getElementById('fuelAssessmentPanel');
  if (!panel) return;

  if (!currentGenerator) {
    panel.style.display = 'none';
    return;
  }
  panel.style.display = 'block';

  let fuelL = Number(currentGenerator.fuel_tank_level_l || 0);
  if (typeof liveTankOverride === 'number' && !Number.isNaN(liveTankOverride)) {
    fuelL = liveTankOverride;
  } else if (currentGenerator.status === 'RUNNING' && activeRun && activeRun.start_time) {
    const startDt = parseUTCDate(activeRun.start_time);
    if (startDt) {
      const elapsedH = Math.max(0, (Date.now() - startDt.getTime()) / 3600000);
      const nom = _getNominalConsumption(currentGenerator);
      const startFuel = activeRun.start_fuel_level_l ?? activeRun.start_fuel ?? fuelL;
      fuelL = startFuel - elapsedH * nom;
    }
  }

  const nominal = _getNominalConsumption(currentGenerator);
  const cap = Number(currentGenerator.tank_capacity_l || 25.0);
  const effTankL = Math.max(0, fuelL);
  const tankHours = nominal > 0 ? (effTankL / nominal) : 0;

  const summary = window._lastFuelSummary || null;
  const canSeeFuel = !isViewerOnly() && hasPermission('fuel:view') && summary;
  const stockL = canSeeFuel ? Math.max(0, Number(summary.warehouse_balance_l || 0)) : 0;
  const totalFuelL = effTankL + stockL;
  const totalHours = nominal > 0 ? (totalFuelL / nominal) : 0;

  const factRateRaw = summary && summary.monthly_avg_consumption_l_per_h != null
    ? Number(summary.monthly_avg_consumption_l_per_h)
    : null;
  const factRate = (factRateRaw && isFinite(factRateRaw) && factRateRaw > 0) ? factRateRaw : null;

  const rateEl = document.getElementById('fuelAssessRateBadge');
  if (rateEl) {
    const nomStr = nominal.toFixed(2).replace('.', ',');
    if (factRate) {
      const factStr = factRate.toFixed(2).replace('.', ',');
      rateEl.innerText = `${currentGenerator.fuel_type || 'А-95'} • норма ${nomStr} • факт ${factStr} л/год`;
    } else {
      rateEl.innerText = `${currentGenerator.fuel_type || 'А-95'} • норма ${nomStr} л/год`;
    }
  }

  const inMeas = !!(window._measurementState && window._measurementState.is_measuring);

  // 1. Tank autonomy sub-card
  const tHoursEl = document.getElementById('assessTankHours');
  const tSubEl = document.getElementById('assessTankSub');
  if (tHoursEl && tSubEl) {
    if (inMeas && fuelL <= 0) {
      tHoursEl.innerHTML = `<span style="color:#38bdf8;">📏 Режим заміру</span>`;
      tSubEl.innerHTML = `<span style="color:#bae6fd;">Попередження порожнього баку вимкнено під час вимірювання</span>`;
    } else if (fuelL < 0) {
      tHoursEl.innerHTML = `<span style="color:#ef4444;">⚠️ Дефіцит ${formatLiters(Math.abs(fuelL))}</span>`;
      tSubEl.innerHTML = `<span style="color:#fecaca;">Бак за обліком порожній — при зупинці обнулиться автоматично</span>`;
    } else {
      tHoursEl.innerText = `~${formatHoursToHuman(tankHours)}`;
      tSubEl.innerText = `${effTankL.toFixed(1).replace('.', ',')} з ${cap.toFixed(1).replace('.', ',')} л у баку`;
    }
  }

  // 2. Total facility fuel autonomy sub-card (System norm + Monthly factual average)
  const totHoursEl = document.getElementById('assessTotalHours');
  const totFactEl = document.getElementById('assessTotalFactRow');
  const totSubEl = document.getElementById('assessTotalSub');
  if (totHoursEl && totSubEl) {
    if (!canSeeFuel) {
      totHoursEl.innerText = `~${formatHoursToHuman(tankHours)}`;
      if (totFactEl) totFactEl.style.display = 'none';
      totSubEl.innerText = 'Склад та каністри приховані для поточної ролі';
    } else {
      const nomStr = nominal.toFixed(2).replace('.', ',');
      totHoursEl.innerHTML = `~${escapeHtml(formatHoursToHuman(totalHours))} <span style="font-size:0.75rem;font-weight:500;color:var(--text-muted);">(за нормою ${nomStr} л/год)</span>`;
      if (totFactEl) {
        totFactEl.style.display = 'block';
        if (factRate) {
          const factHours = totalFuelL / factRate;
          const factStr = factRate.toFixed(2).replace('.', ',');
          const factColor = factRate <= nominal ? '#4ade80' : '#f59e0b';
          totFactEl.style.color = factColor;
          totFactEl.innerHTML = `За фактом (${factStr} л/год): <b>~${escapeHtml(formatHoursToHuman(factHours))}</b>`;
        } else {
          totFactEl.style.color = 'var(--text-muted)';
          totFactEl.innerHTML = `За фактом (${escapeHtml(summary.monthly_period_label || 'місяць')}): збір даних (мін. 1 год)`;
        }
      }
      if (Number(summary.canisters_total || 0) > 0) {
        const resL = Number(summary.canister_reserve_l || 0);
        const awayNote = Number(summary.canisters_away || 0) > 0 ? ` • ${Number(summary.canisters_away)} на АЗС` : '';
        totSubEl.innerHTML = `<b>${totalFuelL.toFixed(1).replace('.', ',')} л</b>: бак (${effTankL.toFixed(1)}) + ${Number(summary.canisters_full)} повн. каністр + ${resL.toFixed(1)} л рез.${awayNote}`;
      } else {
        totSubEl.innerHTML = `<b>${totalFuelL.toFixed(1).replace('.', ',')} л</b>: бак (${effTankL.toFixed(1)} л) + склад (${stockL.toFixed(1)} л)`;
      }
    }
  }

  // 3. YASNO outage readiness sub-card
  const yasnoEl = document.getElementById('assessYasnoStatus');
  if (!yasnoEl) return;
  const data = window._yasnoLastData;
  if (!data || !data.enabled || !data.configured) {
    yasnoEl.className = 'yasno-fuel-readiness';
    yasnoEl.style.background = 'rgba(148, 163, 184, 0.08)';
    yasnoEl.style.border = '1px solid var(--border-color)';
    yasnoEl.style.color = 'var(--text-muted)';
    yasnoEl.innerHTML = 'Моніторинг графіка YASNO для цього об\'єкта не активний.';
    return;
  }

  yasnoEl.style.background = '';
  yasnoEl.style.border = '';
  yasnoEl.style.color = '';

  const workWin = _getWorkScheduleWindow(data);
  const { slot, isCurrent: isCurrentOutage } = _findActiveOrNextWorkHoursSlot(data, workWin);

  const todayRemMin = _sumYasnoTodayRemMinutes(data, workWin);
  const tomorrowMin = _sumYasnoTomorrowMinutes(data, workWin);
  const plannedRemHours = (todayRemMin + tomorrowMin) / 60.0;
  const plannedNeedL = plannedRemHours * nominal;
  const workScopeLabel = workWin.enforced
    ? `робочий час ${workWin.label}, залишок сьогодні + завтра`
    : 'залишок сьогодні + завтра';
  const planNote = plannedRemHours > 0
    ? `<br><span style="font-size:0.78rem; opacity:0.9;">План (${escapeHtml(workScopeLabel)}): <b>~${escapeHtml(formatHoursToHuman(plannedRemHours))}</b> (~${plannedNeedL.toFixed(1).replace('.', ',')} л)${canSeeFuel ? (totalFuelL + 0.1 >= plannedNeedL ? ' — загального запасу <b>достатньо</b>' : ` — бракує <b>~${(plannedNeedL - totalFuelL).toFixed(1).replace('.', ',')} л</b> на об'єкті`) : ''}.</span>`
    : '';

  if (!slot) {
    const stdHours = 4.0;
    const stdNeed = stdHours * nominal;
    const noOutagePrefix = workWin.enforced
      ? `У межах робочого часу (${escapeHtml(workWin.label)}) планових відключень сьогодні вже немає.`
      : 'Запланованих відключень зараз немає.';
    if (inMeas && fuelL <= 0) {
      yasnoEl.className = 'yasno-fuel-readiness';
      yasnoEl.innerHTML = `<div>📏 Триває контрольний замір витрати палива — попередження порожнього баку призупинено.${planNote}</div>`;
    } else if (tankHours + 0.05 >= stdHours && fuelL > 0) {
      yasnoEl.className = 'yasno-fuel-readiness readiness-ok';
      yasnoEl.innerHTML = `<div>✅ ${noOutagePrefix} Палива в баку вистачить на стандартний 4-год слот.${planNote}</div>`;
    } else {
      const defL = Math.max(0.1, stdNeed - effTankL).toFixed(1).replace('.', ',');
      yasnoEl.className = `yasno-fuel-readiness ${fuelL <= 0 ? 'readiness-crit' : 'readiness-warn'}`;
      yasnoEl.innerHTML = `<div>⚠️ ${noOutagePrefix} Але в баку мало палива для 4-год резерву (бракує ~<b>${defL} л</b>).${planNote}</div>`;
    }
    return;
  }

  const slotMin = Math.max(5, slot.endMin - slot.startMin);
  const slotHours = slotMin / 60.0;
  const needSlotL = slotHours * nominal;
  const slotDesc = isCurrentOutage
    ? `поточне відкл.${workWin.enforced ? ' у робочий час' : ''} до <b>${escapeHtml(slot.end)}</b> (${escapeHtml(formatHoursToHuman(slotHours))})`
    : `слот${workWin.enforced ? ' у робочий час' : ''} <b>${escapeHtml(slot.start)}–${escapeHtml(slot.end)}</b> (${escapeHtml(formatHoursToHuman(slotHours))})`;

  if (inMeas && fuelL <= 0) {
    yasnoEl.className = 'yasno-fuel-readiness';
    yasnoEl.innerHTML = `<div>📏 Триває контрольний замір (на ${slotDesc} потрібно ~${needSlotL.toFixed(1).replace('.', ',')} л).${planNote}</div>`;
  } else if (tankHours + 0.05 >= slotHours && fuelL > 0) {
    yasnoEl.className = 'yasno-fuel-readiness readiness-ok';
    yasnoEl.innerHTML = `<div>✅ На ${slotDesc} палива в баку <b>вистачить</b> (потрібно ~${needSlotL.toFixed(1).replace('.', ',')} л).${planNote}</div>`;
  } else {
    const defL = Math.max(0.1, needSlotL - effTankL).toFixed(1).replace('.', ',');
    yasnoEl.className = `yasno-fuel-readiness ${fuelL <= 0 ? 'readiness-crit' : 'readiness-warn'}`;
    yasnoEl.innerHTML = `<div>⚠️ На ${slotDesc} у баку <b>бракує ~${defL} л</b> — потрібна дозаправка.${planNote}</div>`;
  }
};

window.applyMeasurementTankDecor = function () {
  if (!currentGenerator) return;
  if (currentGenerator.status === 'RUNNING') {
    updateRunStopwatchDisplay();
    return;
  }
  const inMeas = !!(window._measurementState && window._measurementState.is_measuring);
  const fuelL = currentGenerator.fuel_tank_level_l || 0;
  const cap = currentGenerator.tank_capacity_l || 25.0;
  const cardTank = document.getElementById('cardTank');
  const cardTankCapSub = document.getElementById('cardTankCapSub');
  if (cardTank && fuelL < 0 && inMeas) {
    cardTank.style.color = '#38bdf8';
    if (cardTankCapSub) {
      cardTankCapSub.innerHTML = `<span style="color: #38bdf8; font-weight: 600;">📏 Режим заміру (попередження вимкнено)</span>`;
    }
  } else if (cardTankCapSub && inMeas && fuelL <= 0) {
    cardTankCapSub.innerText = `0,0 з ${cap.toFixed(1).replace('.', ',')} л • 📏 Режим заміру`;
  }
  const btn = document.getElementById('mainActionBtn');
  if (btn && inMeas && currentGenerator.status !== 'FAULTY' && currentGenerator.status !== 'BLOCKED') {
    btn.classList.remove('btn-fuel-warning');
  }
  updateFuelAssessmentBlock();
};

function startRunStopwatch() {
  if (runTimerInterval) clearInterval(runTimerInterval);
  updateRunStopwatchDisplay();
  runTimerInterval = setInterval(updateRunStopwatchDisplay, 1000);
}

function stopRunStopwatch() {
  if (runTimerInterval) {
    clearInterval(runTimerInterval);
    runTimerInterval = null;
  }
}

// Start / Stop Main Button Handler with Debounce and Safeguards (Delegated for Lazy Dashboard Mount)
document.addEventListener('click', async (e) => {
  const btn = e.target.closest('#mainActionBtn');
  if (!btn) return;
  if (!currentGenerator) return;
  const isStopping = currentGenerator.status === 'RUNNING';
  const requiredPerm = isStopping ? 'generator:stop' : 'generator:start';
  if (isViewerOnly() || !hasPermission(requiredPerm)) {
    showToast('Керування генератором недоступне для поточної ролі', 'warning');
    return;
  }

  if (btn.disabled || btn.dataset.busy === 'true') return;

  if (currentCooldownSeconds > 0) {
    showToast(`Захист від передчасного запуску: зачекайте ще ${currentCooldownSeconds} с (технологічна пауза 60 с)`, 'warning');
    return;
  }

  if (isStopping) {
    if (window.ViewLoader?.ensureModal) {
      await window.ViewLoader.ensureModal('modalStopGen');
    }
    const stopForm = document.getElementById('stopGenForm');
    if (stopForm) stopForm.reset();

    const endHoursInput = document.getElementById('stopEndHours');
    if (endHoursInput) {
      endHoursInput.value = '';
      endHoursInput.min = currentGenerator.current_operating_hours;
    }
    const endFuelInput = document.getElementById('stopEndFuel');
    if (endFuelInput) {
      endFuelInput.value = '';
      endFuelInput.min = '0';
      if (currentGenerator.tank_capacity_l != null) {
        endFuelInput.max = String(currentGenerator.tank_capacity_l);
      }
    }
    const stopNoteInput = document.getElementById('stopNote');
    if (stopNoteInput) stopNoteInput.value = '';

    let elapsedSec = null;
    if (activeRun && activeRun.start_time) {
      const startDisp = document.getElementById('stopStartTimeDisplay');
      if (startDisp) startDisp.innerText = formatDateTime(activeRun.start_time);
      updateRunStopwatchDisplay();
      const startDt = typeof parseUTCDate === 'function' ? parseUTCDate(activeRun.start_time) : new Date(activeRun.start_time);
      if (startDt && !isNaN(startDt.getTime())) {
        elapsedSec = Math.max(0, Math.floor((Date.now() - startDt.getTime()) / 1000));
      }
    } else {
      const startDisp = document.getElementById('stopStartTimeDisplay');
      const durDisp = document.getElementById('stopDurationDisplay');
      const fuelDisp = document.getElementById('stopEstFuelDisplay');
      if (startDisp) startDisp.innerText = '-';
      if (durDisp) durDisp.innerText = '00:00:00';
      if (fuelDisp) fuelDisp.innerText = '0.000 л';
    }

    const thresholdSec = Number(currentGenerator?.test_run_threshold_seconds ?? 120);
    const autoTest = (thresholdSec > 0 && elapsedSec !== null && elapsedSec < thresholdSec);
    const stopIsTestEl = document.getElementById('stopIsTest');
    const stopIsTestHintEl = document.getElementById('stopIsTestHint');
    if (stopIsTestEl) {
      stopIsTestEl.checked = autoTest;
    }
    if (stopIsTestHintEl) {
      if (autoTest) {
        const thrLabel = thresholdSec >= 60 ? `${Math.round(thresholdSec / 60)} хв` : `${thresholdSec} с`;
        stopIsTestHintEl.textContent = `⏱️ Пуск тривав менше ${thrLabel} — автоматично позначено як тестовий. Зніміть галочку, якщо це був реальний запуск.`;
        stopIsTestHintEl.style.display = 'block';
      } else {
        stopIsTestHintEl.textContent = '';
        stopIsTestHintEl.style.display = 'none';
      }
    }
    if (typeof syncStopTestRunUi === 'function') syncStopTestRunUi(autoTest);

    openModal('modalStopGen');
  } else {
    await executeGeneratorStart(btn, { isWarmup: false });
  }
});

async function executeGeneratorStart(triggerBtn, { isWarmup = false } = {}) {
  if (!currentGenerator || !triggerBtn || triggerBtn.dataset.busy === 'true') return;
  if (isViewerOnly() || !hasPermission('generator:start')) {
    showToast('Керування генератором недоступне для поточної ролі', 'warning');
    return;
  }
  if (currentGenerator.status === 'FAULTY' || currentGenerator.status === 'BLOCKED' || currentGenerator.status === 'RUNNING') {
    showToast('Генератор зараз недоступний для запуску', 'warning');
    return;
  }

  let forceStart = false;
  if (currentGenerator.status === 'MAINTENANCE_REQUIRED') {
    const confirmStart = confirm(
      '⚠️ УВАГА: Регламент технічного обслуговування (ТО) цього генератора прострочено!\n\nВи впевнені, що хочете запустити генератор до виконання регламентних робіт?'
    );
    if (!confirmStart) return;
    forceStart = true;
  } else if (isWarmup) {
    const warmupMins = Number(currentGenerator.warmup_duration_minutes) || 15;
    const okWarmup = confirm(
      `🔥 Запустити профілактичний прогрів генератора (${warmupMins} хв)?\n\nСистема зафіксує сеанс як «Профілактичний прогрів» та надішле нагадування через ${warmupMins} хв, щоб ви не забули його зупинити.`
    );
    if (!okWarmup) return;
  }

  triggerBtn.disabled = true;
  triggerBtn.dataset.busy = 'true';
  const oldHtml = triggerBtn.innerHTML;
  triggerBtn.innerHTML = '⏳ Запуск...';

  try {
    const startRes = await api('/generator/start', {
      method: 'POST',
      body: JSON.stringify({
        generator_id: currentGeneratorId,
        fuel_level_l: currentGenerator.fuel_tank_level_l,
        force_start: forceStart,
        is_warmup: Boolean(isWarmup),
      }),
      offlineMeta: {
        action_type: 'gen_start',
        title: isWarmup ? 'Профілактичний прогрів генератора' : 'Запуск генератора',
        summary: `${currentGenerator.name || 'Генератор'} (бак ${Number(currentGenerator.fuel_tank_level_l || 0).toFixed(1)} л${isWarmup ? ' • прогрів' : ''})`,
        facility_id: currentFacilityId,
        generator_id: currentGeneratorId,
      }
    });
    if (startRes && startRes._queuedOffline) {
      showToast('📥 Запуск генератора збережено в офлайн-чергу (буде надіслано при появі мережі)', 'warning');
    } else {
      showToast(
        isWarmup ? '🔥 Профілактичний прогрів запущено!' : 'Генератор успішно запущено!',
        'success'
      );
    }
    await loadAllData();
  } catch (_) {
    triggerBtn.innerHTML = oldHtml;
  } finally {
    triggerBtn.disabled = false;
    triggerBtn.dataset.busy = 'false';
  }
}

window.startWarmupRun = async function () {
  const btn = document.getElementById('btnWarmupStart');
  await executeGeneratorStart(btn, { isWarmup: true });
};

// Manual Run Entry (Offline/Paper Log)
window.openManualRunModal = async function () {
  if (isViewerOnly() || !hasPermission('generator:start')) {
    showToast('Ручне внесення мотогодин недоступне для ролі Спостерігач', 'warning');
    return;
  }
  if (!currentGenerator) {
    showToast('Будь ласка, спочатку оберіть генератор', 'warning');
    return;
  }
  if (window.ViewLoader?.ensureModal) {
    await window.ViewLoader.ensureModal('modalManualRun');
  }
  const now = new Date();
  const pad = (n) => String(n).padStart(2, '0');
  const fmtLocal = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;

  const startD = new Date(now.getTime() - 2 * 3600 * 1000);
  const endD = new Date(now.getTime() - 1 * 3600 * 1000);

  const startInput = document.getElementById('manualRunStartTime');
  const endInput = document.getElementById('manualRunEndTime');
  if (startInput) startInput.value = fmtLocal(startD);
  if (endInput) endInput.value = fmtLocal(endD);

  const startHoursInput = document.getElementById('manualRunStartHours');
  if (startHoursInput) {
    startHoursInput.value = currentGenerator.current_operating_hours != null ? currentGenerator.current_operating_hours.toFixed(1) : '0.0';
  }

  const endHoursInput = document.getElementById('manualRunEndHours');
  if (endHoursInput) {
    endHoursInput.value = '';
    endHoursInput.removeAttribute('data-manual-edited');
  }

  const fuelInput = document.getElementById('manualRunFuelConsumed');
  if (fuelInput) fuelInput.value = '';

  const noteInput = document.getElementById('manualRunNote');
  if (noteInput) noteInput.value = '';

  calculateManualRunEstimates();
  openModal('modalManualRun');
};

window.calculateManualRunEstimates = function() {
  const startVal = document.getElementById('manualRunStartTime')?.value;
  const endVal = document.getElementById('manualRunEndTime')?.value;
  const durTextEl = document.getElementById('manualRunDurationText');
  const fuelTextEl = document.getElementById('manualRunFuelText');
  const endHoursEl = document.getElementById('manualRunEndHours');
  const startHoursEl = document.getElementById('manualRunStartHours');

  if (!startVal || !endVal || !durTextEl || !fuelTextEl) return;

  const startD = new Date(startVal);
  const endD = new Date(endVal);

  if (isNaN(startD.getTime()) || isNaN(endD.getTime()) || endD <= startD) {
    durTextEl.innerText = '00:00:00 (0.0 год)';
    durTextEl.style.color = '#ef4444';
    fuelTextEl.innerText = '~0.0 л';
    return;
  }

  durTextEl.style.color = '#38bdf8';
  const diffSec = Math.floor((endD.getTime() - startD.getTime()) / 1000);
  const diffHours = diffSec / 3600.0;
  const formatted = formatDuration(diffSec);

  durTextEl.innerText = `${formatted} (${diffHours.toFixed(2)} год)`;

  const consumptionRate = (currentGenerator && currentGenerator.nominal_consumption_l_per_h) || 2.2;
  const estFuel = diffHours * consumptionRate;
  fuelTextEl.innerText = `~${estFuel.toFixed(2)} л (при ${consumptionRate.toFixed(2)} л/год)`;

  if (startHoursEl && endHoursEl && !endHoursEl.getAttribute('data-manual-edited')) {
    const startH = parseFloat(startHoursEl.value) || 0.0;
    endHoursEl.value = (startH + diffHours).toFixed(1);
  }
};

document.addEventListener('input', (e) => {
  if (e.target && e.target.id === 'manualRunEndHours') {
    e.target.setAttribute('data-manual-edited', 'true');
  }
});

document.addEventListener('submit', async (e) => {
  const form = e.target;
  if (!form || !form.id) return;

  if (form.id === 'manualRunForm') {
    e.preventDefault();
    if (!currentGeneratorId) {
      showToast('Генератор не обрано', 'error');
      return;
    }
    const startVal = document.getElementById('manualRunStartTime').value;
    const endVal = document.getElementById('manualRunEndTime').value;
    if (!startVal || !endVal) {
      showToast('Вкажіть час запуску та зупинки', 'warning');
      return;
    }
    const startD = new Date(startVal);
    const endD = new Date(endVal);
    if (endD <= startD) {
      showToast('Час зупинки повинен бути пізнішим за час запуску', 'warning');
      return;
    }

    const startHVal = document.getElementById('manualRunStartHours').value;
    const endHVal = document.getElementById('manualRunEndHours').value;
    const fuelVal = document.getElementById('manualRunFuelConsumed').value;
    const noteVal = document.getElementById('manualRunNote').value.trim();

    const body = {
      generator_id: currentGeneratorId,
      start_time: startD.toISOString(),
      end_time: endD.toISOString(),
      start_hours: startHVal !== '' && !isNaN(parseFloat(startHVal)) ? parseFloat(startHVal) : null,
      end_hours: endHVal !== '' && !isNaN(parseFloat(endHVal)) ? parseFloat(endHVal) : null,
      fuel_consumed_l: fuelVal !== '' && !isNaN(parseFloat(fuelVal)) ? parseFloat(fuelVal) : null,
      note: noteVal || 'Внесено вручну (запис з паперового журналу)'
    };

    try {
      const res = await api('/generator/manual-run', {
        method: 'POST',
        body: JSON.stringify(body),
        offlineMeta: {
          action_type: 'gen_manual_run',
          title: 'Ручний запис роботи (журнал)',
          summary: `${currentGenerator?.name || 'Генератор'}: ${startVal} → ${endVal}`,
          facility_id: currentFacilityId,
          generator_id: currentGeneratorId,
        }
      });
      closeModal('modalManualRun');
      if (res && res._queuedOffline) {
        showToast('📥 Ручний запис роботи збережено в офлайн-чергу', 'warning');
      } else {
        const durText = res.duration_formatted || `${res.duration_hours} год`;
        const fuelText = res.calculated_consumption_l != null ? `${res.calculated_consumption_l.toFixed(1)} л` : '-';
        showToast(`Сеанс роботи успішно внесено в журнал! Час: ${durText}, витрата: ${fuelText}`, 'success');
      }
      loadAllData();
      if (typeof loadRunsData === 'function') loadRunsData();
    } catch (err) {
      showToast(err.message || 'Помилка при збереженні сеансу роботи', 'error');
    }
    return;
  }

  if (form.id === 'stopGenForm') {
    e.preventDefault();
    const submitBtn = form.querySelector('button[type="submit"]');
    if (submitBtn && submitBtn.disabled) return;

    const isTestRun = !!document.getElementById('stopIsTest')?.checked;
    const endHoursVal = document.getElementById('stopEndHours').value;
    const endHours = (!isTestRun && endHoursVal !== '' && !isNaN(parseFloat(endHoursVal))) ? parseFloat(endHoursVal) : null;
    const endFuelVal = document.getElementById('stopEndFuel').value;
    const endFuel = (!isTestRun && endFuelVal !== '' && !isNaN(parseFloat(endFuelVal))) ? parseFloat(endFuelVal) : null;
    const note = document.getElementById('stopNote').value;

    let forceConfirm = false;

    if (!isTestRun && endHours !== null && currentGenerator) {
      const startH = activeRun?.start_hours ?? currentGenerator.current_operating_hours;
      const deltaH = endHours - startH;
      let elapsedH = 0;
      if (activeRun?.start_time) {
        const startDt = typeof parseUTCDate === 'function' ? parseUTCDate(activeRun.start_time) : new Date(activeRun.start_time);
        elapsedH = Math.max(0, (Date.now() - startDt.getTime()) / 3600000);
      }

      const isSuspicious = (deltaH > 14.0) || (elapsedH > 0.02 && Math.abs(deltaH - elapsedH) > 2.0);
      if (isSuspicious) {
        const confirmed = confirm(
          `⚠️ Запобіжник помилки вводу мотогодин!\n\n` +
          `Напрацювання за введеним лічильником: ${deltaH.toFixed(2)} год.\n` +
          `Час роботи за таймером: ${elapsedH.toFixed(2)} год.\n\n` +
          `Різниця суттєва. Можлива помилка вводу (зайва цифра або пропущена крапка)!\n` +
          `Ви впевнені, що показник ${endHours} правильний?`
        );
        if (!confirmed) {
          return;
        }
        forceConfirm = true;
      }
    }

    if (!isTestRun && endFuel !== null && currentGenerator) {
      const startTank = Number(currentGenerator.fuel_tank_level_l ?? 0);
      const rate = Number(currentGenerator.nominal_consumption_l_per_h || 2.2);
      let elapsedH = 0;
      if (endHours !== null) {
        const startH = activeRun?.start_hours ?? currentGenerator.current_operating_hours ?? 0;
        elapsedH = Math.max(0, endHours - startH);
      } else if (activeRun?.start_time) {
        const startDt = typeof parseUTCDate === 'function' ? parseUTCDate(activeRun.start_time) : new Date(activeRun.start_time);
        elapsedH = Math.max(0, (Date.now() - startDt.getTime()) / 3600000);
      }
      const expectedAfter = Math.max(0, startTank - (elapsedH * rate));
      if (Math.abs(endFuel - expectedAfter) > 10.0) {
        const confirmedFuel = confirm(
          `⚠️ Розбіжність залишку пального в баку!\n\n` +
          `Ви вказали фактичний залишок: ${endFuel.toFixed(1)} л.\n` +
          `Розрахунковий залишок після сеансу: ~${expectedAfter.toFixed(1)} л.\n\n` +
          `Підтвердити перезапис залишку бака до ${endFuel.toFixed(1)} л?`
        );
        if (!confirmedFuel) {
          return;
        }
      }
    }

    if (submitBtn) {
      submitBtn.disabled = true;
      submitBtn.innerHTML = '⏳ Зупинка...';
    }

    try {
      const res = await api('/generator/stop', {
        method: 'POST',
        body: JSON.stringify({
          generator_id: currentGeneratorId,
          end_hours: endHours,
          end_fuel_level_l: endFuel,
          note: note,
          force_confirm: forceConfirm,
          is_test: isTestRun
        }),
        offlineMeta: {
          action_type: 'gen_stop',
          title: isTestRun ? 'Тестова зупинка генератора' : 'Зупинка генератора',
          summary: `${currentGenerator?.name || 'Генератор'}${isTestRun ? ' (ТЕСТ)' : (endHours != null ? ` (мотогод: ${endHours})` : '')}`,
          facility_id: currentFacilityId,
          generator_id: currentGeneratorId,
        }
      });
      form.reset();
      syncStopTestRunUi(false);
      closeModal('modalStopGen');
      stopRunStopwatch();
      if (res && res._queuedOffline) {
        showToast('📥 Зупинку генератора збережено в офлайн-чергу', 'warning');
      } else if (res && (res.is_test || res.status === 'TEST')) {
        showToast('🧪 Тестовий пуск завершено (не враховано у звітах, мотогодинах і паливі)', 'info');
      } else {
        startCooldownTimer(60);
        const durText = res.duration_formatted || formatDuration(res.duration_seconds) || `${res.duration_hours} год`;
        const fuelText = res.calculated_consumption_l != null ? `${res.calculated_consumption_l} л` : '-';
        showToast(`Генератор зупинено! Відпрацьовано: ${durText}, витрата: ${fuelText}`, 'success');
      }
      loadAllData();
    } catch (err) {
      showToast(err.message || 'Помилка при зупинці генератора', 'error');
    } finally {
      if (submitBtn) {
        submitBtn.disabled = false;
        submitBtn.innerHTML = 'Підтвердити зупинку';
      }
    }
  }
});

function syncStopTestRunUi(isTest) {
  const endHoursEl = document.getElementById('stopEndHours');
  const endFuelEl = document.getElementById('stopEndFuel');
  const submitBtn = document.getElementById('btnConfirmStopGen');
  const checked = !!isTest;
  if (endHoursEl) {
    endHoursEl.disabled = checked;
    if (checked) endHoursEl.value = '';
  }
  if (endFuelEl) {
    endFuelEl.disabled = checked;
    if (checked) endFuelEl.value = '';
  }
  if (submitBtn && !submitBtn.disabled) {
    submitBtn.innerText = checked ? '🧪 Завершити як тестовий пуск' : 'Підтвердити зупинку';
  }
}
window.syncStopTestRunUi = syncStopTestRunUi;


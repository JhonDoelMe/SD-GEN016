/* ==========================================================================
   SD-GEN016 — Interactive Demo Sandbox Mode (Zero-Trust Isolated Preview)
   Allows newly registered Viewers (facility_id == null) to explore the UI
   and simulate Start/Stop, Fuel, Maintenance, and Faults entirely in memory
   without touching or exposing any real PostgreSQL production data.
   ========================================================================== */
(function () {
  const DEMO_REMINDER_MS = 60000; // 60 seconds
  let _active = false;
  let _reminderTimer = null;
  let _state = null;

  function _isoAgo(hoursAgo) {
    return new Date(Date.now() - hoursAgo * 3600 * 1000).toISOString();
  }

  function _initState() {
    const userName = (typeof currentUser !== 'undefined' && currentUser?.full_name) || 'Демо-користувач';
    const userLogin = (typeof currentUser !== 'undefined' && currentUser?.login) || 'demo_viewer';
    _state = {
      nextId: 100,
      facility: {
        id: 999001,
        name: "🧪 Демо-об'єкт (Приклад)",
        address: 'вул. Демонстраційна, 1',
        city: 'Київ',
        region: 'Київська область',
        fuel_provider: 'wog',
        is_active: true,
        timezone: 'Europe/Kyiv',
      },
      generator: {
        id: 999001,
        facility_id: 999001,
        name: 'DemoGen 15 кВт',
        model: 'DG-15000D',
        manufacturer: 'DemoPower',
        serial_number: 'DEMO-2026-001',
        rated_power_kw: 15.0,
        tank_capacity_l: 30.0,
        fuel_type: 'ДП',
        nominal_consumption_l_per_h: 3.0,
        current_operating_hours: 50.0,
        fuel_tank_level_l: 30.0,
        status: 'STOPPED',
        is_configured: true,
        is_active: true,
        timezone: 'Europe/Kyiv',
        schedules: [
          { id: 1, weekday: -1, start_time: '08:00', end_time: '20:00', timezone: 'Europe/Kyiv', is_active: true }
        ],
      },
      activeRun: null,
      stocks: [
        {
          id: 999001,
          facility_id: 999001,
          name: 'Демо-склад ПММ (ДП)',
          fuel_type: 'ДП',
          current_balance_l: 20.0,
          is_active: true,
        },
      ],
      runs: [
        {
          id: 901,
          generator_id: 999001,
          user_id: 1,
          user_name: userName,
          start_time: _isoAgo(26),
          end_time: _isoAgo(24),
          start_hours: 46.0,
          end_hours: 48.0,
          duration_hours: 2.0,
          duration_seconds: 7200,
          start_fuel_level_l: 30.0,
          end_fuel_level_l: 24.0,
          calculated_consumption_l: 6.0,
          status: 'COMPLETED',
          is_test: false,
          note: 'Планове відключення (Демо)',
        },
        {
          id: 902,
          generator_id: 999001,
          user_id: 1,
          user_name: userName,
          start_time: _isoAgo(8),
          end_time: _isoAgo(6),
          start_hours: 48.0,
          end_hours: 50.0,
          duration_hours: 2.0,
          duration_seconds: 7200,
          start_fuel_level_l: 30.0,
          end_fuel_level_l: 24.0,
          calculated_consumption_l: 6.0,
          status: 'COMPLETED',
          is_test: false,
          note: 'Тестовий цикл (Демо)',
        },
      ],
      receipts: [
        {
          id: 801,
          facility_id: 999001,
          stock_id: 999001,
          fuel_type: 'ДП',
          fuel_provider: 'wog',
          liters: 40.0,
          cost_total: 2356.0,
          price_per_liter: 58.9,
          driver_name: 'Демо Водій',
          receipt_number: 'DEMO-001',
          comment: 'Демонстраційне надходження',
          user_name: userName,
          has_photo: false,
          created_at: _isoAgo(48),
        },
      ],
      transfers: [
        {
          id: 701,
          facility_id: 999001,
          stock_id: 999001,
          generator_id: 999001,
          liters: 20.0,
          source_balance_before: 40.0,
          source_balance_after: 20.0,
          tank_balance_before: 10.0,
          tank_balance_after: 30.0,
          comment: 'Демо-заправка бака до повного',
          user_name: userName,
          created_at: _isoAgo(5),
        },
      ],
      maintSchedules: [
        {
          id: 601,
          generator_id: 999001,
          name: 'Планове ТО (олива + фільтри)',
          interval_hours: 300.0,
          last_performed_hours: 0.0,
          next_due_hours: 300.0,
          is_active: true,
        },
      ],
      maintRecords: [
        {
          id: 651,
          generator_id: 999001,
          maintenance_type: 'SCHEDULED',
          operating_hours: 25.0,
          description: 'Обкатка, заміна оливи та перевірка фільтра (Демо)',
          parts_used: 'Олива 10W-40, фільтр',
          cost: 1200.0,
          performed_by: userName,
          created_at: _isoAgo(120),
        },
      ],
      faults: [
        {
          id: 501,
          generator_id: 999001,
          user_id: 1,
          user_name: userName,
          title: 'Підвищена вібрація кожуха (Демо)',
          description: 'Приклад зареєстрованої несправності для ознайомлення з інтерфейсом.',
          operating_hours: 141.0,
          priority: 'MEDIUM',
          status: 'OPEN',
          created_at: _isoAgo(10),
          updated_at: _isoAgo(10),
        },
      ],
      audit: [
        {
          id: 401,
          action: 'DEMO_MODE_ENTERED',
          ua_action: '🧪 Вхід у Демо-режим',
          entity_type: 'System',
          ua_entity: 'Демо-пісочниця',
          entity_id: 'demo',
          user_login: userLogin,
          user_name: userName,
          ip_address: 'demo-local',
          details: { info: 'Локальна пісочниця без зміни реальної БД' },
          ua_details: 'Локальна пісочниця без зміни реальної БД',
          created_at: new Date().toISOString(),
        },
      ],
    };
  }

  function _pushAudit(action, uaAction, detailsText) {
    const userName = (typeof currentUser !== 'undefined' && currentUser?.full_name) || 'Демо-користувач';
    const userLogin = (typeof currentUser !== 'undefined' && currentUser?.login) || 'demo_viewer';
    _state.audit.unshift({
      id: ++_state.nextId,
      action,
      ua_action: uaAction,
      entity_type: 'Demo',
      ua_entity: 'Демо-пісочниця',
      entity_id: String(_state.generator.id),
      user_login: userLogin,
      user_name: userName,
      ip_address: 'demo-local',
      details: { info: detailsText },
      ua_details: detailsText,
      created_at: new Date().toISOString(),
    });
  }

  function _parseJson(raw) {
    if (!raw) return {};
    if (typeof raw === 'string') {
      try { return JSON.parse(raw); } catch (_) { return {}; }
    }
    return raw;
  }

  function _getPrimaryStock() {
    return _state.stocks[0];
  }

  function _totalStocksBalance() {
    return _state.stocks.reduce((acc, s) => acc + Number(s.current_balance_l || 0), 0);
  }

  function _buildGeneratorStatus() {
    const g = _state.generator;
    const st0 = _getPrimaryStock();
    const sched = _state.maintSchedules[0];
    const remainingToMaint = Math.max(0, (sched?.next_due_hours || 300) - g.current_operating_hours);
    const estHoursTank = g.nominal_consumption_l_per_h > 0 ? g.fuel_tank_level_l / g.nominal_consumption_l_per_h : 0;
    const totalFuel = g.fuel_tank_level_l + _totalStocksBalance();
    return {
      generator: { ...g },
      active_run: _state.activeRun ? { ..._state.activeRun } : null,
      fuel_stock: st0 ? { ...st0 } : null,
      total_facility_fuel_l: Number(totalFuel.toFixed(2)),
      estimated_tank_runtime_hours: Number(estHoursTank.toFixed(2)),
      estimated_total_runtime_hours: Number((totalFuel / g.nominal_consumption_l_per_h).toFixed(2)),
      actual_avg_consumption_l_per_h: 3.0,
      estimated_total_runtime_actual_hours: Number((totalFuel / 3.0).toFixed(2)),
      next_maintenance_due_hours: sched?.next_due_hours || 300.0,
      hours_until_maintenance: Number(remainingToMaint.toFixed(1)),
      open_faults_count: _state.faults.filter((f) => f.status !== 'RESOLVED' && f.status !== 'CLOSED').length,
      open_critical_faults_count: _state.faults.filter((f) => f.priority === 'CRITICAL' && f.status !== 'RESOLVED' && f.status !== 'CLOSED').length,
      within_work_schedule: true,
      work_schedule_start: '08:00',
      work_schedule_end: '20:00',
      cooldown_remaining_seconds: 0,
      is_demo: true,
    };
  }

  async function handleRequest(endpoint, method = 'GET', rawBody = null) {
    if (!_state) _initState();
    const path = String(endpoint || '').split('?')[0];
    const body = _parseJson(rawBody);
    const m = String(method || 'GET').toUpperCase();

    // Facilities
    if (path === '/facilities' || path === '/facilities/') {
      return [{ ..._state.facility }];
    }
    if (path === '/facilities/overview') {
      return {
        facilities: [{
          facility: { ..._state.facility },
          generators_total: 1,
          generators_running: _state.generator.status === 'RUNNING' ? 1 : 0,
          total_fuel_l: _state.generator.fuel_tank_level_l + _totalStocksBalance(),
          open_faults: _state.faults.filter((f) => f.status !== 'RESOLVED').length,
        }],
      };
    }
    if (path.includes('/outage-schedule')) {
      return {
        configured: false,
        status: 'demo',
        message: 'У Демо-режимі графік відключень YASNO вимкнено',
        today: [],
        tomorrow: [],
      };
    }
    if (path.includes('/indicators')) {
      return {
        weather: {
          configured: true,
          city: 'Київ (Демо)',
          temp_c: 4.5,
          feels_like_c: 2.0,
          humidity: 68,
          wind_ms: 3.2,
          description: 'мінлива хмарність (Демо)',
          icon: '⛅',
          provider_label: 'Демо-метео',
          forecast: [],
          warnings: [],
        },
        air_alert: {
          configured: true,
          active: false,
          level: 'green',
          region_name: 'Київ (Демо)',
          status_text: 'Відбій тривоги (Демо)',
        },
      };
    }

    // System & Weather & Alerts
    if (path === '/system/status') {
      return {
        status: 'online',
        organization_name: '🧪 ДЕМО-РЕЖИМ (SD-GEN016)',
        timezone: 'Europe/Kyiv',
        server_time: new Date().toISOString(),
        default_facility_id: 999001,
        default_generator_id: 999001,
        default_fuel_stock_id: 999001,
      };
    }
    if (path === '/system/fuel-prices') {
      return {
        fuels: {
          'ДП': { effective_price: 58.9, internet_price: 58.9 },
          'А-95': { effective_price: 56.5, internet_price: 56.5 },
          'А-92': { effective_price: 54.0, internet_price: 54.0 },
        },
        internet_prices_source: 'Демо-дані',
      };
    }
    if (path.startsWith('/weather')) {
      return {
        configured: true,
        city: 'Київ (Демо)',
        temp_c: 4.5,
        feels_like_c: 2.0,
        humidity: 68,
        wind_ms: 3.2,
        description: 'мінлива хмарність (Демо)',
        icon: '⛅',
        provider_label: 'Демо-метео',
        forecast: [],
        warnings: [],
      };
    }
    if (path.startsWith('/alerts')) {
      return {
        configured: true,
        active: false,
        level: 'green',
        region_name: 'Київ (Демо)',
        status_text: 'Відбій тривоги (Демо)',
      };
    }

    // Generator
    if (path === '/generator' || path === '/generator/') {
      return {
        ..._state.generator,
        cooldown_remaining_seconds: 0,
        within_work_schedule: true,
        work_schedule_start: '08:00',
        work_schedule_end: '20:00',
        warmup_due: false,
      };
    }
    if (path === '/generator/active-run') {
      return _state.activeRun ? { ..._state.activeRun } : null;
    }
    if (path === '/generator/list') {
      return [{ ..._state.generator }];
    }
    if (path === '/generator/status') {
      return _buildGeneratorStatus();
    }
    if (path === '/generator/runs') {
      return _state.runs.map((r) => ({ ...r }));
    }
    if (path === '/generator/monthly-deficit') {
      return { total_deficit_l: 0, entries: [] };
    }
    if (path === '/generator/start' && m === 'POST') {
      if (_state.generator.status === 'RUNNING') {
        throw new Error('Демо-генератор вже працює');
      }
      const run = {
        id: ++_state.nextId,
        generator_id: _state.generator.id,
        user_id: currentUser?.id || 1,
        user_name: currentUser?.full_name || 'Демо-користувач',
        start_time: new Date().toISOString(),
        end_time: null,
        start_hours: _state.generator.current_operating_hours,
        end_hours: null,
        duration_hours: 0,
        duration_seconds: 0,
        start_fuel_level_l: _state.generator.fuel_tank_level_l,
        end_fuel_level_l: null,
        calculated_consumption_l: 0,
        status: 'RUNNING',
        is_test: false,
        note: 'Запуск у Демо-режимі',
      };
      _state.generator.status = 'RUNNING';
      _state.activeRun = run;
      _state.runs.unshift(run);
      _pushAudit('GENERATOR_START', '▶️ Запуск генератора (Демо)', `Запущено ${_state.generator.name}`);
      if (typeof showToast === 'function') showToast('🧪 Демо: генератор запущено (без запису в реальну БД)', 'success');
      return { ...run };
    }
    if (path === '/generator/stop' && m === 'POST') {
      if (_state.generator.status !== 'RUNNING' || !_state.activeRun) {
        throw new Error('Демо-генератор вже зупинено');
      }
      const elapsedSec = Math.max(15, Math.round((Date.now() - new Date(_state.activeRun.start_time).getTime()) / 1000));
      const elapsedHrs = Number((elapsedSec / 3600).toFixed(3));
      const fuelUsed = Number(Math.max(0.1, elapsedHrs * _state.generator.nominal_consumption_l_per_h).toFixed(2));
      _state.generator.current_operating_hours = Number((_state.generator.current_operating_hours + elapsedHrs).toFixed(2));
      _state.generator.fuel_tank_level_l = Number(Math.max(0, _state.generator.fuel_tank_level_l - fuelUsed).toFixed(2));
      _state.generator.status = 'STOPPED';
      _state.activeRun.end_time = new Date().toISOString();
      _state.activeRun.end_hours = _state.generator.current_operating_hours;
      _state.activeRun.duration_seconds = elapsedSec;
      _state.activeRun.duration_hours = elapsedHrs;
      _state.activeRun.end_fuel_level_l = _state.generator.fuel_tank_level_l;
      _state.activeRun.calculated_consumption_l = fuelUsed;
      _state.activeRun.status = 'COMPLETED';
      const finished = { ..._state.activeRun };
      _state.activeRun = null;
      _pushAudit('GENERATOR_STOP', '⏹️ Зупинка генератора (Демо)', `Зупинено ${_state.generator.name} (${elapsedSec} с)`);
      if (typeof showToast === 'function') showToast('🧪 Демо: генератор зупинено (без запису в реальну БД)', 'info');
      return finished;
    }

    // Fuel & Stocks
    if (path === '/fuel/stocks') return _state.stocks.map((s) => ({ ...s }));
    if (path === '/fuel/stock/new' && m === 'POST') {
      const newSt = {
        id: ++_state.nextId,
        facility_id: 999001,
        name: body.name || `Демо-склад #${_state.stocks.length + 1}`,
        fuel_type: body.fuel_type || 'ДП',
        current_balance_l: Number(body.initial_balance_l || body.current_balance_l || 0),
        is_active: true,
      };
      _state.stocks.push(newSt);
      _pushAudit('FUEL_STOCK_CREATED', '⛽ Створено склад ПММ (Демо)', newSt.name);
      if (typeof showToast === 'function') showToast(`🧪 Демо: склад «${newSt.name}» створено`, 'success');
      return { ...newSt };
    }
    if (path === '/fuel/summary') {
      const totalRecL = _state.receipts.reduce((acc, r) => acc + Number(r.liters || 0), 0);
      const totalSpent = _state.receipts.reduce((acc, r) => acc + Number(r.cost_total || 0), 0);
      const avgPrice = totalRecL > 0 ? Number((totalSpent / totalRecL).toFixed(2)) : 58.9;
      return {
        warehouse_balance_l: _totalStocksBalance(),
        tank_balance_l: Number(_state.generator.fuel_tank_level_l || 0),
        tank_accounting_balance_l: Number(_state.generator.fuel_tank_level_l || 0),
        has_running_generators: _state.generator.status === 'RUNNING',
        canisters_total: 0,
        canisters_full: 0,
        total_received_l: totalRecL,
        total_spent_uah: totalSpent,
        avg_price_per_liter: avgPrice,
        monthly_deficit_l: 0,
        stocks: _state.stocks.map((s) => ({ ...s })),
        total_balance_l: _totalStocksBalance(),
        canister_pools: [],
      };
    }
    if (path === '/fuel/canisters' || path === '/fuel/canisters/transactions') return [];
    if (path === '/fuel/receipts') return _state.receipts.map((r) => ({ ...r }));
    if (path === '/fuel/transfers') return _state.transfers.map((t) => ({ ...t }));
    if (path === '/fuel/receipt' && m === 'POST') {
      const targetStock = _state.stocks.find((s) => Number(s.id) === Number(body.stock_id)) || _getPrimaryStock();
      const liters = Number(body.liters || 20);
      const cost = Number(body.cost_total || liters * 58.9);
      targetStock.current_balance_l = Number((targetStock.current_balance_l + liters).toFixed(2));
      const rec = {
        id: ++_state.nextId,
        facility_id: 999001,
        stock_id: targetStock.id,
        fuel_type: body.fuel_type || targetStock.fuel_type,
        fuel_provider: body.fuel_provider || 'wog',
        liters,
        cost_total: cost,
        price_per_liter: Number((cost / Math.max(0.1, liters)).toFixed(2)),
        driver_name: body.driver_name || 'Демо Водій',
        receipt_number: body.receipt_number || `DEMO-${_state.nextId}`,
        comment: body.comment || 'Демо-прийом',
        user_name: currentUser?.full_name || 'Демо-користувач',
        has_photo: false,
        created_at: new Date().toISOString(),
      };
      _state.receipts.unshift(rec);
      _pushAudit('FUEL_RECEIPT', '📥 Прийом палива (Демо)', `+${liters} л на ${targetStock.name}`);
      if (typeof showToast === 'function') showToast(`🧪 Демо: прийнято +${liters} л на склад`, 'success');
      return rec;
    }
    if (path === '/fuel/transfer' && m === 'POST') {
      const targetStock = _state.stocks.find((s) => Number(s.id) === Number(body.stock_id)) || _getPrimaryStock();
      const liters = Number(body.liters || 10);
      const freeSpace = Math.max(0, _state.generator.tank_capacity_l - _state.generator.fuel_tank_level_l);
      const actual = Math.min(liters, targetStock.current_balance_l, freeSpace);
      if (actual <= 0) throw new Error('Бак повний (30/30 л) або недостатньо палива на демо-складі');
      const sBefore = targetStock.current_balance_l;
      const tBefore = _state.generator.fuel_tank_level_l;
      targetStock.current_balance_l = Number((sBefore - actual).toFixed(2));
      _state.generator.fuel_tank_level_l = Number((tBefore + actual).toFixed(2));
      const tr = {
        id: ++_state.nextId,
        facility_id: 999001,
        stock_id: targetStock.id,
        generator_id: _state.generator.id,
        liters: actual,
        source_balance_before: sBefore,
        source_balance_after: targetStock.current_balance_l,
        tank_balance_before: tBefore,
        tank_balance_after: _state.generator.fuel_tank_level_l,
        comment: body.comment || 'Демо-заправка',
        user_name: currentUser?.full_name || 'Демо-користувач',
        created_at: new Date().toISOString(),
      };
      _state.transfers.unshift(tr);
      _pushAudit('FUEL_TRANSFER', '⛽ Заправка бака (Демо)', `+${actual} л у бак`);
      if (typeof showToast === 'function') showToast(`🧪 Демо: заправлено +${actual} л у бак`, 'success');
      return tr;
    }

    // Maintenance
    if (path === '/maintenance/schedule' || path === '/maintenance/schedule/recalculate') {
      const sched = _state.maintSchedules[0];
      const curH = Number(_state.generator.current_operating_hours || 0);
      const nextDue = Number(sched?.next_due_hours || 300);
      const rem = Number(Math.max(0, nextDue - curH).toFixed(1));
      return {
        id: sched.id,
        generator_id: _state.generator.id,
        name: sched.name,
        interval_hours: sched.interval_hours,
        last_performed_hours: sched.last_performed_hours,
        next_due_hours: nextDue,
        current_operating_hours: curH,
        current_hours: curH,
        hours_remaining: rem,
        remaining_hours: rem,
        is_overdue: rem <= 0,
        is_due: rem <= 20,
        status: rem <= 0 ? 'OVERDUE' : (rem <= 20 ? 'WARNING' : 'OK'),
      };
    }
    if (path === '/maintenance/schedules') return _state.maintSchedules.map((s) => ({ ...s }));
    if (path === '/maintenance/records') return _state.maintRecords.map((r) => ({ ...r }));
    if (path === '/maintenance/record' && m === 'POST') {
      const mType = body.maintenance_type || 'INTERMEDIATE';
      const rec = {
        id: ++_state.nextId,
        generator_id: _state.generator.id,
        maintenance_type: mType,
        operating_hours: _state.generator.current_operating_hours,
        description: body.description || 'Демонстраційне ТО',
        parts_used: body.parts_used || '',
        cost: Number(body.cost || 0),
        performed_by: currentUser?.full_name || 'Демо-користувач',
        created_at: new Date().toISOString(),
      };
      if (mType === 'SCHEDULED' && _state.maintSchedules[0]) {
        _state.maintSchedules[0].last_performed_hours = _state.generator.current_operating_hours;
        _state.maintSchedules[0].next_due_hours = Number((_state.generator.current_operating_hours + _state.maintSchedules[0].interval_hours).toFixed(1));
      }
      _state.maintRecords.unshift(rec);
      _pushAudit('MAINTENANCE_PERFORMED', '🔧 Виконано ТО (Демо)', rec.description);
      if (typeof showToast === 'function') showToast('🧪 Демо: запис ТО додано', 'success');
      return rec;
    }

    // Faults
    if (path === '/faults' && m === 'GET') return _state.faults.map((f) => ({ ...f }));
    if (path === '/faults' && m === 'POST') {
      const f = {
        id: ++_state.nextId,
        generator_id: _state.generator.id,
        user_id: currentUser?.id || 1,
        user_name: currentUser?.full_name || 'Демо-користувач',
        title: body.title || 'Демо-несправність',
        description: body.description || '',
        operating_hours: _state.generator.current_operating_hours,
        priority: body.priority || 'MEDIUM',
        status: 'OPEN',
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
      };
      _state.faults.unshift(f);
      _pushAudit('FAULT_CREATED', '⚠️ Несправність (Демо)', f.title);
      if (typeof showToast === 'function') showToast('🧪 Демо: несправність зареєстровано', 'warning');
      return f;
    }
    if (path.startsWith('/faults/') && path.endsWith('/status') && (m === 'PUT' || m === 'PATCH')) {
      const fid = parseInt(path.split('/')[2], 10);
      const target = _state.faults.find((f) => f.id === fid);
      if (target) {
        target.status = body.status || 'RESOLVED';
        target.resolution_notes = body.resolution_notes || 'Усунено в Демо-режимі';
        target.updated_at = new Date().toISOString();
        _pushAudit('FAULT_RESOLVED', '✅ Статус несправності (Демо)', `${target.title} → ${target.status}`);
        if (typeof showToast === 'function') showToast('🧪 Демо: статус несправності оновлено', 'success');
        return { ...target };
      }
    }

    // Audit, Reports, Adjustments & Notifications & Measurement
    if (path.startsWith('/audit')) return _state.audit.map((a) => ({ ...a }));
    if (path.startsWith('/adjustments')) return [];
    if (path.startsWith('/reports/summary')) {
      const totalH = _state.runs.reduce((a, r) => a + Number(r.duration_hours || 0), 0);
      const totalCons = _state.runs.reduce((a, r) => a + Number(r.calculated_consumption_l || 0), 0);
      const totalRec = _state.receipts.reduce((a, r) => a + Number(r.liters || 0), 0);
      const totalSpent = _state.receipts.reduce((a, r) => a + Number(r.cost_total || 0), 0);
      return {
        total_runs: _state.runs.length,
        total_hours: Number(totalH.toFixed(2)),
        total_fuel_consumed_l: Number(totalCons.toFixed(2)),
        total_fuel_received_l: Number(totalRec.toFixed(2)),
        total_fuel_cost_uah: Number(totalSpent.toFixed(2)),
        avg_consumption_l_per_h: totalH > 0 ? Number((totalCons / totalH).toFixed(2)) : 3.0,
        cost_per_hour_uah: totalH > 0 ? Number(((totalCons * 58.9) / totalH).toFixed(2)) : 176.7,
        daily_stats: [],
      };
    }
    if (path === '/notifications/feed') {
      return {
        unread_count: 1,
        items: [{
          id: 1,
          event_type: 'SYSTEM_ALERT',
          title: '🧪 Ви працюєте у Демо-режимі',
          body: 'Усі дії виконуються локально без впливу на реальні об\'єкти. Очікуйте схвалення адміністратора.',
          is_read: false,
          created_at: new Date().toISOString(),
        }],
      };
    }
    if (path === '/notifications/settings') return { notifications_enabled: false };
    if (path.startsWith('/measurement')) return { active: false, session: null };

    // Fallback for any other demo write/read
    if (m !== 'GET') {
      if (typeof showToast === 'function') showToast('🧪 Демо-режим: дія доступна після прив\'язки до реального об\'єкта', 'info');
      return { status: 'demo_ok' };
    }
    return [];
  }

  function _showReminderModal() {
    if (!_active) return;
    const overlay = document.getElementById('pendingAccessOverlay');
    if (overlay && overlay.style.display !== 'flex') {
      overlay.style.display = 'flex';
    }
  }

  function _startReminderLoop() {
    _stopReminderLoop();
    _reminderTimer = setInterval(_showReminderModal, DEMO_REMINDER_MS);
  }

  function _stopReminderLoop() {
    if (_reminderTimer) {
      clearInterval(_reminderTimer);
      _reminderTimer = null;
    }
  }

  function _syncBanner(show) {
    const banner = document.getElementById('demoModeBanner');
    if (banner) banner.style.display = show ? 'flex' : 'none';
    const pill = document.getElementById('headerDemoPill');
    if (pill) pill.style.display = show ? 'inline-flex' : 'none';
  }

  window.DemoSandbox = {
    isActive: () => _active,
    handleRequest,
    async enter() {
      const wasActive = _active && Boolean(_state);
      _active = true;
      if (!_state) _initState();
      _syncBanner(true);
      const overlay = document.getElementById('pendingAccessOverlay');
      if (overlay) overlay.style.display = 'none';
      _startReminderLoop();
      if (wasActive) return;

      if (typeof applyRolePermissionsUI === 'function') applyRolePermissionsUI();
      if (window.ViewLoader?.ensureTab) {
        await window.ViewLoader.ensureTab('tab-dashboard').catch(() => {});
      }
      window.invalidateFacilitiesCache?.();
      if (typeof loadFacilitiesList === 'function') await loadFacilitiesList(true).catch(() => {});
      currentFacilityId = _state.facility.id;
      currentGeneratorId = _state.generator.id;
      if (typeof loadGeneratorsList === 'function') await loadGeneratorsList(currentFacilityId).catch(() => {});
      if (typeof loadAllData === 'function') await loadAllData().catch(() => {});
      if (typeof showToast === 'function') {
        showToast('🧪 Демо-режим активовано! Бак 30 л · Склад 20 л · 50 мотогодин (локальна пісочниця).', 'info');
      }
    },
    exit() {
      _active = false;
      _state = null;
      _stopReminderLoop();
      _syncBanner(false);
    },
    showReminderNow() {
      _showReminderModal();
    },
  };
})();

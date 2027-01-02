(function () {
  'use strict';

  /**
   * Explicit allowlist dispatcher for declarative data-csp-* actions:
   * click, click-self, change, input, submit.
   * Eliminates inline on*="..." attributes without eval/Function.
   */
  const CLICK_ACTIONS = {
    // Phase 2 (index.html)
    openForgotPasswordModal: () => window.openForgotPasswordModal?.(),
    startTelegramLoginFlow: () => window.startTelegramLoginFlow?.(),
    cancelTelegramLoginFlow: () => window.cancelTelegramLoginFlow?.(),
    startGoogleLoginFlow: () => window.startGoogleLoginFlow?.(),
    cancelGoogleLoginFlow: () => window.cancelGoogleLoginFlow?.(),
    openModal: (el) => window.openModal?.(el.dataset.cspArg),
    closeModal: (el) => window.closeModal?.(el.dataset.cspArg),
    closeThenOpenModal: (el) => {
      window.closeModal?.(el.dataset.cspArg);
      window.openModal?.(el.dataset.cspArg2);
    },
    closeThenSwitchTab: (el) => {
      window.closeModal?.(el.dataset.cspArg);
      window.switchTab?.(el.dataset.cspArg2);
    },
    openServerSettingsModal: () => window.openServerSettingsModal?.(),
    enterDemoMode: () => window.DemoSandbox?.enter(),
    showDemoReminderNow: () => window.DemoSandbox?.showReminderNow(),
    checkPendingAccessStatus: (el) => window.checkPendingAccessStatus?.(el),
    logout: () => window.logout?.(),
    toggleNavDrawer: (el) => {
      if (el.dataset.cspArg === 'false') {
        window.toggleNavDrawer?.(false);
      } else {
        window.toggleNavDrawer?.();
      }
    },
    drawerOpenInstallApp: () => {
      window.toggleNavDrawer?.(false);
      window.openInstallAppModal?.();
    },
    drawerOpenModal: (el) => {
      window.toggleNavDrawer?.(false);
      window.openModal?.(el.dataset.cspArg);
    },
    switchTab: (el) => window.switchTab?.(el.dataset.cspArg),
    openWeatherModal: () => window.openWeatherModal?.(),
    toggleNotificationsBell: (_el, ev) => window.toggleNotificationsBell?.(ev),
    markAllNotificationsRead: () => window.markAllNotificationsRead?.(),
    loadBellFeed: (el) => window.loadBellFeed?.(el.dataset.cspArg === 'true'),
    openAllNotificationsLog: () => window.openAllNotificationsLog?.(),
    openAlertModal: () => window.openAlertModal?.(),
    openMeasurementStatusModal: () => window.openMeasurementStatusModal?.(),
    openOfflineQueueModal: () => window.openOfflineQueueModal?.(),
    toggleHeaderTray: (_el, ev) => window.toggleHeaderTray?.(ev),
    toggleAccountMenu: (_el, ev) => window.toggleAccountMenu?.(ev),
    openAccountProfileModal: (el) => {
      if (el.dataset.cspArg) {
        window.openAccountProfileModal?.(el.dataset.cspArg);
      } else {
        window.openAccountProfileModal?.();
      }
    },
    toggleMyQuietMode: (_el, ev) => window.toggleMyQuietMode?.(ev),
    cycleTheme: () => window.cycleTheme?.(),
    accountOpenServerSettings: () => {
      window.closeAccountMenu?.();
      window.openServerSettingsModal?.();
    },
    hardRefreshApp: () => window.hardRefreshApp?.(),
    accountOpenModal: (el) => {
      window.closeAccountMenu?.();
      window.openModal?.(el.dataset.cspArg);
    },
    syncOfflineQueue: () => window.OfflineQueue?.syncOfflineQueue({ silent: false }),

    // Phase 3 (small/medium views/*.html)
    renderQueueModal: () => window.OfflineQueue?.renderQueueModal(),
    copyAboutAppDiagnostics: () => window.copyAboutAppDiagnostics?.(),
    deleteMyAvatar: () => window.deleteMyAvatar?.(),
    dismissOtaUpdateModal: () => window.dismissOtaUpdateModal?.(),
    downloadReportExcel: () => window.downloadReportExcel?.(),
    downloadReportPdf: () => window.downloadReportPdf?.(),
    downloadFuelLedgerPdf: () => window.downloadFuelLedgerPdf?.(),
    cleanupShortRunsPrompt: () => window.cleanupShortRunsPrompt?.(),
    loadMeasurementTab: () => window.loadMeasurementTab?.(),
    loadNetworkOverview: (el) => window.loadNetworkOverview?.(el.dataset.cspArg === 'true'),
    loadReport: (el) => window.loadReport?.(el.dataset.cspArg === 'true'),
    onMetricStockClick: () => window.onMetricStockClick?.(),
    onMetricTankClick: () => window.onMetricTankClick?.(),
    openAdjustmentModal: () => window.openAdjustmentModal?.(),
    openAdminResetMaintModal: () => window.openAdminResetMaintModal?.(),
    openAuditExportModal: () => window.openAuditExportModal?.(),
    openManualRunModal: () => window.openManualRunModal?.(),
    recalculateMaintenanceSchedule: () => window.recalculateMaintenanceSchedule?.(),
    refreshFacilityIndicators: (el) => window.refreshFacilityIndicators?.(el.dataset.cspArg === 'true'),
    refreshYasnoSchedule: (el) => window.refreshYasnoSchedule?.(el.dataset.cspArg === 'true'),
    resetServerSettings: () => window.resetServerSettings?.(),
    saveServerSettings: () => window.saveServerSettings?.(),
    setReportPeriod: (el) => window.setReportPeriod?.(el.dataset.cspArg),
    startLinkMyGoogle: () => window.startLinkMyGoogle?.(),
    startLinkMyTelegram: () => window.startLinkMyTelegram?.(),
    startOtaDownloadAndInstall: () => window.startOtaDownloadAndInstall?.(),
    startWarmupRun: () => window.startWarmupRun?.(),
    subscribeDevicePush: () => window.subscribeDevicePush?.(),
    switchReportSubtab: (el) => window.switchReportSubtab?.(el.dataset.cspArg),
    switchYasnoTimelineDay: (el) => window.switchYasnoTimelineDay?.(el.dataset.cspArg),
    triggerAboutAppUpdateCheck: () => window.triggerAboutAppUpdateCheck?.(),
    triggerTestPushNotification: () => window.triggerTestPushNotification?.(),
    unlinkMyGoogle: () => window.unlinkMyGoogle?.(),
    unlinkMyTelegram: () => window.unlinkMyTelegram?.(),
    unsubscribeDevicePush: () => window.unsubscribeDevicePush?.(),
    checkGeoLocationNow: () => window.checkGeoLocationNow?.(true),
    resetAlertLocationToFacility: () => window.resetAlertLocationToFacility?.(),
    confirmGeoLocationChange: () => window.confirmGeoLocationChange?.(),
    dismissGeoLocationPrompt: () => window.dismissGeoLocationPrompt?.(),

    // Phase 4 (modals-ops.html, admin.html, modals-admin.html)
    applySystemUpdateFromOta: (el) => window.applySystemUpdateFromOta?.(el),
    applySystemUpdateFromZip: (el) => window.applySystemUpdateFromZip?.(el),
    clearNotificationLogs: () => window.clearNotificationLogs?.(),
    clearReceiptPhotoSelection: () => window.clearReceiptPhotoSelection?.(),
    clearServerSecretKey: (el) => window.clearServerSecretKey?.(el.dataset.cspArg, el.dataset.cspArg2),
    closeReceiptPhotoViewer: () => window.closeReceiptPhotoViewer?.(),
    confirmDeleteCurrentBackup: () => window.confirmDeleteCurrentBackup?.(),
    confirmDeleteCurrentFacility: () => window.confirmDeleteCurrentFacility?.(),
    confirmDeleteCurrentGenerator: () => window.confirmDeleteCurrentGenerator?.(),
    deleteCurrentReceiptPhoto: () => window.deleteCurrentReceiptPhoto?.(),
    deleteManagedUserAvatar: () => window.deleteManagedUserAvatar?.(),
    executeSendWeeklyReport: () => window.executeSendWeeklyReport?.(),
    executeSmtpModalTest: () => window.executeSmtpModalTest?.(),
    fillTransferTankMax: () => window.fillTransferTankMax?.(),
    loadAdminServerConfig: () => window.loadAdminServerConfig?.(),
    loadBackupsList: (el) => window.loadBackupsList?.(el.dataset.cspArg === 'true'),
    loadMoreUserAnalytics: () => window.loadMoreUserAnalytics?.(),
    loadNotificationLogs: () => window.loadNotificationLogs?.(),
    loadSystemUpdateStatus: (el) => window.loadSystemUpdateStatus?.(el.dataset.cspArg === 'true', el),
    loadYasnoOptionsRefresh: (el) => {
      const prefix = el.dataset.cspArg;
      const dsoEl = document.getElementById(el.dataset.cspArg2);
      window.loadYasnoOptionsForModal?.(prefix, dsoEl?.value, null, true);
    },
    migrateServerToZeroEnv: (el) => window.migrateServerToZeroEnv?.(el),
    copyGoogleRedirectUri: () => {
      const val = document.getElementById('srvGoogleRedirectUri')?.value || '';
      navigator.clipboard?.writeText(val).then(() => window.showToast?.('Redirect URI скопійовано!', 'success'));
    },
    openBackupSettingsModal: () => window.openBackupSettingsModal?.(),
    openCreateBackupModal: () => window.openCreateBackupModal?.(),
    openCreateCanisterPoolModal: () => window.openCreateCanisterPoolModal?.(),
    openCreateFacilityModal: () => window.openCreateFacilityModal?.(),
    openCreateGeneratorModal: () => window.openCreateGeneratorModal?.(),
    openSendWeeklyReportModal: () => window.openSendWeeklyReportModal?.(),
    openSmtpTestModal: (el) => window.openSmtpTestModal?.(el.dataset.cspArg),
    openSystemResetModal: () => window.openSystemResetModal?.(),
    openUploadRestoreModal: () => window.openUploadRestoreModal?.(),
    refreshFuelPricesFromInternet: () => window.refreshFuelPricesFromInternet?.(),
    replaceCurrentReceiptPhoto: (el) => window.replaceCurrentReceiptPhoto?.(el.dataset.cspArg === 'true'),
    resetReceiptAutoCrop: () => window.resetReceiptAutoCrop?.(),
    rotateReceiptPhotoPreview: () => window.rotateReceiptPhotoPreview?.(),
    saveAdminServerConfig: (el) => window.saveAdminServerConfig?.(el),
    saveDefaultChainSettings: () => window.saveDefaultChainSettings?.(),
    saveSystemSection: (el) => window.saveSystemSection?.(el.dataset.cspArg, el),
    setAuditExportPeriod: (el) => window.setAuditExportPeriod?.(el.dataset.cspArg),
    setReceiptScanMode: (el) => window.setReceiptScanMode?.(el.dataset.cspArg),
    setUserAnalyticsCategory: (el) => window.setUserAnalyticsCategory?.(el.dataset.cspArg),
    setUserAnalyticsPeriod: (el) => window.setUserAnalyticsPeriod?.(Number(el.dataset.cspArg)),
    submitAssignExternalUser: (el) => window.submitAssignExternalUser?.(el),
    submitLinkExternalToExisting: (el) => window.submitLinkExternalToExisting?.(el),
    switchAdminSubtab: (el) => window.switchAdminSubtab?.(el.dataset.cspArg),
    switchSettingsFuelProvider: (el) => window.switchSettingsFuelProvider?.(el.dataset.cspArg),
    switchSmtpTestTab: (el) => window.switchSmtpTestTab?.(el.dataset.cspArg),
    testSelectedWeatherProvider: (el) => window.testSelectedWeatherProvider?.(el),
    testServerIntegration: (el) => window.testServerIntegration?.(el.dataset.cspArg, el),
    toggleReceiptCropPanel: () => window.toggleReceiptCropPanel?.(),

    // Phase 5 (dynamic templates in frontend/js/*.js)
    openDeleteFacilityModal: (el) => window.openDeleteFacilityModal?.(Number(el.dataset.cspArg)),
    openQuickEditFacilityModal: (el) => window.openQuickEditFacilityModal?.(Number(el.dataset.cspArg)),
    openQuickEditGeneratorModal: (el) => window.openQuickEditGeneratorModal?.(Number(el.dataset.cspArg)),
    openDeleteGeneratorModal: (el) => window.openDeleteGeneratorModal?.(Number(el.dataset.cspArg)),
    openUserAnalyticsModal: (el) => window.openUserAnalyticsModal?.(Number(el.dataset.cspArg)),
    openLinkExternalUserModal: (el) => window.openLinkExternalUserModal?.(Number(el.dataset.cspArg)),
    adminUnlinkTelegram: (el) => window.adminUnlinkExternal?.(Number(el.dataset.cspArg), 'telegram'),
    adminUnlinkGoogle: (el) => window.adminUnlinkExternal?.(Number(el.dataset.cspArg), 'google'),
    openEditUserModal: (el) => window.openEditUserModal?.(Number(el.dataset.cspArg)),
    openResetPasswordModal: (el) => window.openResetPasswordModal?.(Number(el.dataset.cspArg)),
    openDeleteUserModal: (el) => window.openDeleteUserModal?.(Number(el.dataset.cspArg)),
    downloadMeasurementPdf: (el) => window.downloadMeasurementPdf?.(Number(el.dataset.cspArg)),
    downloadBackup: (el) => window.downloadBackup?.(el.dataset.cspArg),
    openRestoreModal: (el) => window.openRestoreModal?.(el.dataset.cspArg),
    openDeleteBackupModal: (el) => window.openDeleteBackupModal?.(el.dataset.cspArg),
    openEditStockModalById: (el) => window.openEditStockModalById?.(Number(el.dataset.cspArg)),
    deleteFuelStockById: (el) => window.deleteFuelStockById?.(Number(el.dataset.cspArg)),
    openReceiptPhotoViewer: (el) => window.openReceiptPhotoViewer?.(Number(el.dataset.cspArg)),
    triggerAttachReceiptPhoto: (el) => window.triggerAttachReceiptPhoto?.(Number(el.dataset.cspArg), el.dataset.cspArg2 === 'true'),
    openEditReceiptModal: (el) => window.openEditReceiptModal?.(Number(el.dataset.cspArg)),
    openCanisterActionModal: (el) => window.openCanisterActionModal?.(Number(el.dataset.cspArg), el.dataset.cspArg2),
    openUnifiedCanisterReceiveModal: (el) => window.openUnifiedCanisterReceiveModal?.(Number(el.dataset.cspArg)),
    openEditCanisterPoolModal: (el) => window.openEditCanisterPoolModal?.(Number(el.dataset.cspArg)),
    deleteCanisterPoolById: (el) => window.deleteCanisterPoolById?.(Number(el.dataset.cspArg)),
    startMeasurementMode: () => window.startMeasurementMode?.(),
    openCancelMeasurementModal: (el) => window.openCancelMeasurementModal?.(Number(el.dataset.cspArg)),
    finishMeasurementFull: (el) => window.finishMeasurementFull?.(Number(el.dataset.cspArg)),
    addCommissionMemberRow: () => window.addCommissionMemberRow?.(),
    approveMeasurementMode: (el) => window.approveMeasurementMode?.(Number(el.dataset.cspArg)),
    removeCommissionMemberRow: (el) => window.removeCommissionMemberRow?.(el),
    openNetworkFacility: (el) => window.openNetworkFacility?.(Number(el.dataset.cspArg), el.dataset.cspArg2 === 'null' ? null : Number(el.dataset.cspArg2)),
    oqSaveAndRetry: (el) => window.OfflineQueue?.saveAndRetry(el.dataset.cspArg),
    oqToggleEdit: (el) => window.OfflineQueue?.toggleEdit(el.dataset.cspArg || el.parentElement?.dataset?.oqId),
    oqRetryItem: (el) => window.OfflineQueue?.retryItem(el.parentElement?.dataset?.oqId),
    oqRemoveItem: (el) => window.OfflineQueue?.removeItem(el.parentElement?.dataset?.oqId),
    openResolveFaultModalById: (el) => window.openResolveFaultModalById?.(Number(el.dataset.cspArg)),
    toggleRunTestFlag: (el) => window.toggleRunTestFlag?.(Number(el.dataset.cspArg), el.dataset.cspArg2 === 'true'),
    deleteTestRunById: (el) => window.deleteTestRunById?.(Number(el.dataset.cspArg)),
    openEditRunTimesModal: (el) => window.openEditRunTimesModal?.(Number(el.dataset.cspArg)),
    changeTablePage: (el) => window.changeTablePage?.(el.dataset.cspArg, Number(el.dataset.cspArg2)),
  };

  const CHANGE_ACTIONS = {
    // Phase 3
    loadRunsData: () => window.loadRunsData?.(),
    onReportCustomDateChange: () => window.onReportCustomDateChange?.(),
    uploadMyAvatar: (el) => window.uploadMyAvatar?.(el),
    onGeoModeChange: (el) => window.onGeoModeChange?.(el.value),

    // Phase 4
    calculateManualRunEstimates: () => window.calculateManualRunEstimates?.(),
    handleAttachReceiptPhotoFile: (el) => window.handleAttachReceiptPhotoFile?.(el),
    handleFirebaseJsonFileUpload: (el) => window.handleFirebaseJsonFileUpload?.(el),
    handleReceiptPhotoSelect: (el) => window.handleReceiptPhotoSelect?.(el),
    handleSystemUpdateZipSelect: (el) => window.handleSystemUpdateZipSelect?.(el),
    syncStopTestRunUi: (el) => window.syncStopTestRunUi?.(el.checked),
    loadYasnoOptionsForModal: (el) => window.loadYasnoOptionsForModal?.(el.dataset.cspArg, el.value),
    onAdjFacilityOrEntityChange: () => window.onAdjFacilityOrEntityChange?.(),
    onAdjFieldChange: () => window.onAdjFieldChange?.(),
    onAdjTargetItemChange: () => window.onAdjTargetItemChange?.(),
    onAdminDefaultFacilityChange: () => window.onAdminDefaultFacilityChange?.(),
    onAdminEmailWeeklyFacilityChange: () => window.onAdminEmailWeeklyFacilityChange?.(),
    onCanisterPoolFacilityChange: () => window.onCanisterPoolFacilityChange?.(),
    onCanisterPoolStockChange: () => window.onCanisterPoolStockChange?.(),
    onFacilityYasnoGroupChange: (el) => window.onFacilityYasnoGroupChange?.(el.dataset.cspArg),
    onFacilityYasnoToggle: (el) => window.onFacilityYasnoToggle?.(el.dataset.cspArg, el.checked),
    onReceiptFuelProviderChange: () => window.onReceiptFuelProviderChange?.(),
    onReceiptStockChange: () => window.onReceiptStockChange?.(),
    onWeeklyReportModalFacilityChange: () => window.onWeeklyReportModalFacilityChange?.(),
    toggleResetFacilitySelect: () => window.toggleResetFacilitySelect?.(),
    updateReceiptPriceEstimate: () => window.updateReceiptPriceEstimate?.(),
    updateTransferCapacityHint: () => window.updateTransferCapacityHint?.(),
    uploadManagedUserAvatar: (el) => window.uploadManagedUserAvatar?.(el),
    onMeasStartGenChange: () => window.onMeasStartGenChange?.(),
  };

  const INPUT_ACTIONS = {
    onEditReceiptLitersOrCostChange: () => window.onEditReceiptLitersOrCostChange?.(),
    onEditReceiptPricePerLChange: () => window.onEditReceiptPricePerLChange?.(),
    onReceiptCropSliderChange: () => window.onReceiptCropSliderChange?.(),
    updateCanisterPoolFormPreview: () => window.updateCanisterPoolFormPreview?.(),
    updateReceiptPriceEstimate: () => window.updateReceiptPriceEstimate?.(),
    validateTransferLitersInput: () => window.validateTransferLitersInput?.(),
    recalcInvStockRow: (el) => window.recalcInvStockRow?.(el),
  };

  const SUBMIT_ACTIONS = {
    handleExportAuditExcel: (_el, ev) => window.handleExportAuditExcel?.(ev),
    saveNotificationSettings: (_el, ev) => window.saveNotificationSettings?.(ev),
    submitAdminResetMaint: (_el, ev) => window.submitAdminResetMaint?.(ev),
    submitMeasurementInventoryForm: (el, ev) => window.submitMeasurementInventoryForm?.(ev, Number(el.dataset.cspArg)),
  };

  function getHandler(map, name) {
    return Object.prototype.hasOwnProperty.call(map, name) ? map[name] : null;
  }

  document.addEventListener('click', (event) => {
    const rawTarget = event.target instanceof Element ? event.target : null;
    if (!rawTarget) return;

    if (rawTarget.hasAttribute('data-csp-click-self')) {
      const handler = getHandler(CLICK_ACTIONS, rawTarget.dataset.cspClickSelf);
      if (handler) handler(rawTarget, event);
      return;
    }

    const target = rawTarget.closest('[data-csp-click]');
    if (!target) return;
    const handler = getHandler(CLICK_ACTIONS, target.dataset.cspClick);
    if (handler) {
      if (target.tagName === 'A' && target.getAttribute('href') === '#') {
        event.preventDefault();
      }
      handler(target, event);
    }
  });

  document.addEventListener('change', (event) => {
    const target = event.target instanceof Element ? event.target.closest('[data-csp-change]') : null;
    if (!target) return;
    const handler = getHandler(CHANGE_ACTIONS, target.dataset.cspChange);
    if (handler) handler(target, event);
  });

  document.addEventListener('input', (event) => {
    const target = event.target instanceof Element ? event.target.closest('[data-csp-input]') : null;
    if (!target) return;
    const handler = getHandler(INPUT_ACTIONS, target.dataset.cspInput);
    if (handler) handler(target, event);
  });

  document.addEventListener('submit', (event) => {
    const target = event.target instanceof Element ? event.target.closest('[data-csp-submit]') : null;
    if (!target) return;
    const handler = getHandler(SUBMIT_ACTIONS, target.dataset.cspSubmit);
    if (handler) handler(target, event);
  });

  // Error events on <img> do not bubble, so listen in capture phase
  document.addEventListener('error', (event) => {
    const target = event.target instanceof Element ? event.target : null;
    if (!target || target.dataset.cspImgError !== 'hideShowNext') return;
    target.style.display = 'none';
    if (target.nextElementSibling) {
      target.nextElementSibling.style.display = 'inline-flex';
    }
  }, true);
})();

(function () {
  'use strict';

  /**
   * Explicit allowlist dispatcher for declarative data-csp-click, data-csp-click-self,
   * and data-csp-change actions. Eliminates inline on*="..." attributes without eval/Function.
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
  };

  const CHANGE_ACTIONS = {
    loadRunsData: () => window.loadRunsData?.(),
    onReportCustomDateChange: () => window.onReportCustomDateChange?.(),
    uploadMyAvatar: (el) => window.uploadMyAvatar?.(el),
  };

  function getHandler(map, name) {
    return Object.prototype.hasOwnProperty.call(map, name) ? map[name] : null;
  }

  document.addEventListener('click', (event) => {
    const rawTarget = event.target instanceof Element ? event.target : null;
    if (!rawTarget) return;

    // Self-only click (e.g., modal backdrop close)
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
})();

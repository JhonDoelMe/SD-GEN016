(function () {
  'use strict';

  /**
   * Explicit allowlist dispatcher for declarative data-csp-click actions.
   * Eliminates inline onclick="..." attributes without eval/Function.
   */
  const CLICK_ACTIONS = {
    openForgotPasswordModal: () => window.openForgotPasswordModal?.(),
    startTelegramLoginFlow: () => window.startTelegramLoginFlow?.(),
    cancelTelegramLoginFlow: () => window.cancelTelegramLoginFlow?.(),
    startGoogleLoginFlow: () => window.startGoogleLoginFlow?.(),
    cancelGoogleLoginFlow: () => window.cancelGoogleLoginFlow?.(),
    openModal: (el) => window.openModal?.(el.dataset.cspArg),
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
  };

  document.addEventListener('click', (event) => {
    const target = event.target instanceof Element ? event.target.closest('[data-csp-click]') : null;
    if (!target) return;
    const actionName = target.dataset.cspClick;
    const handler = Object.prototype.hasOwnProperty.call(CLICK_ACTIONS, actionName)
      ? CLICK_ACTIONS[actionName]
      : null;
    if (handler) {
      if (target.tagName === 'A' && target.getAttribute('href') === '#') {
        event.preventDefault();
      }
      handler(target, event);
    }
  });
})();

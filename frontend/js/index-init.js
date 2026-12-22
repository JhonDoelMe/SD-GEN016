(function () {
  if ('serviceWorker' in navigator && !window.Capacitor && window.location.protocol !== 'capacitor:' && window.location.protocol !== 'file:') {
    window.addEventListener('load', () => {
      const hadController = !!navigator.serviceWorker.controller;
      let swReloading = false;
      navigator.serviceWorker.addEventListener('controllerchange', () => {
        if (hadController && !swReloading) {
          swReloading = true;
          window.location.reload();
        }
      });
      navigator.serviceWorker.register('/sw.js')
        .then((reg) => {
          console.log('ServiceWorker registered:', reg.scope);
          return reg.update().catch((err) => console.debug('ServiceWorker update skipped:', err));
        })
        .catch((err) => console.warn('ServiceWorker error:', err));
    });
  }
})();

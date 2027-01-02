(function () {
  try {
    fetch('/api/tracebox-config', { credentials: 'same-origin' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (cfg) {
        if (cfg && cfg.enabled && window.TraceBox) {
          window.TraceBox.init({
            url: cfg.url,
            apiKey: cfg.api_key,
            environment: cfg.environment || 'production',
            release: cfg.release || '6.13.0',
            platform: window.Capacitor ? 'android' : 'javascript',
            captureConsole: true,
            captureFetch: true,
          });
        }
      })
      .catch(function () {});
  } catch (_) {}
})();

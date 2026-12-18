(function () {
  try {
    var pref = localStorage.getItem('sd_theme_preference') || 'auto';
    var isDark = true;
    if (pref === 'light') {
      isDark = false;
    } else if (pref === 'dark') {
      isDark = true;
    } else {
      var hour = new Date().getHours();
      var isNight = (hour < 7 || hour >= 20);
      var systemDark = (typeof window.__nativeSystemDark === 'boolean')
        ? window.__nativeSystemDark
        : !!(window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
      isDark = isNight || systemDark;
    }
    if (!isDark) {
      document.documentElement.setAttribute('data-theme', 'light');
    }
  } catch (_) {}
})();

package ua.pp.sdgen.app;

import android.content.Intent;
import android.content.res.Configuration;
import android.graphics.Color;
import android.os.Build;
import android.os.Bundle;
import android.view.View;
import android.webkit.JavascriptInterface;
import android.webkit.WebView;

import androidx.activity.OnBackPressedCallback;
import androidx.annotation.NonNull;
import androidx.appcompat.app.AppCompatDelegate;
import androidx.core.graphics.Insets;
import androidx.core.view.ViewCompat;
import androidx.core.view.WindowCompat;
import androidx.core.view.WindowInsetsCompat;
import androidx.core.view.WindowInsetsControllerCompat;

import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {
    private static final int DARK_BAR_BG = Color.parseColor("#141415");
    private static final int LIGHT_BAR_BG = Color.parseColor("#fafafa");
    private OnBackPressedCallback backCallback;
    private volatile Boolean appRequestedDark = null;

    @Override
    public void onCreate(Bundle savedInstanceState) {
        AppCompatDelegate.setDefaultNightMode(AppCompatDelegate.MODE_NIGHT_FOLLOW_SYSTEM);
        SdgenFirebaseMessagingService.ensureChannels(this);
        boolean hasPendingWebBoot = WebOtaManager.prepareBeforeBridgeCreate(this);
        registerPlugin(OtaUpdaterPlugin.class);
        registerPlugin(FcmPushPlugin.class);
        registerPlugin(FileDownloadPlugin.class);
        registerPlugin(OfflineSyncPlugin.class);
        registerPlugin(CoarseLocationPlugin.class);
        super.onCreate(savedInstanceState);

        if (WebOtaManager.consumePendingCacheClear() && bridge != null) {
            WebView initWv = bridge.getWebView();
            if (initWv != null) {
                initWv.clearCache(true);
                initWv.post(() -> bridge.reload());
            }
        }
        if (hasPendingWebBoot) {
            WebOtaManager.scheduleRollbackWatchdog(this, bridge);
        }

        // Android 15/16/17 Edge-to-Edge: keep WebView cleanly inset between status bar/cutout
        // and 3-button/gesture navigation bar (plus IME when keyboard is open), with opaque
        // theme-matched bar backdrop so system buttons never overlap app text or buttons.
        WindowCompat.setDecorFitsSystemWindows(getWindow(), false);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            getWindow().setNavigationBarContrastEnforced(false);
        }
        boolean effectiveDark = (appRequestedDark != null)
            ? appRequestedDark
            : isSystemNightMode(getResources().getConfiguration());
        applySystemBarAppearance(effectiveDark);

        View contentView = findViewById(android.R.id.content);
        if (contentView != null) {
            ViewCompat.setOnApplyWindowInsetsListener(contentView, (v, windowInsets) -> {
                Insets sysBars = windowInsets.getInsets(
                    WindowInsetsCompat.Type.systemBars() | WindowInsetsCompat.Type.displayCutout()
                );
                Insets ime = windowInsets.getInsets(WindowInsetsCompat.Type.ime());
                int bottomPad = Math.max(sysBars.bottom, ime.bottom);
                v.setPadding(sysBars.left, sysBars.top, sysBars.right, bottomPad);
                return WindowInsetsCompat.CONSUMED;
            });
            ViewCompat.requestApplyInsets(contentView);
        }

        backCallback = new OnBackPressedCallback(true) {
            @Override
            public void handleOnBackPressed() {
                WebView webView = (bridge != null) ? bridge.getWebView() : null;
                if (webView == null) {
                    performSystemBack();
                    return;
                }
                webView.evaluateJavascript(
                    "(function(){ return (typeof window.__handleNativeBack === 'function') ? Boolean(window.__handleNativeBack()) : false; })()",
                    value -> {
                        if ("true".equals(value)) {
                            return;
                        }
                        if (webView.canGoBack()) {
                            webView.goBack();
                        } else {
                            performSystemBack();
                        }
                    }
                );
            }
        };
        if (bridge != null && bridge.getWebView() != null) {
            bridge.getWebView().addJavascriptInterface(new Object() {
                @JavascriptInterface
                public void setDark(boolean isDark) {
                    appRequestedDark = isDark;
                    runOnUiThread(() -> applySystemBarAppearance(isDark));
                }
            }, "__sdgenNativeTheme");
        }
        getOnBackPressedDispatcher().addCallback(this, backCallback);
        syncSystemThemeToWebView(getResources().getConfiguration());
    }

    @Override
    public void onResume() {
        super.onResume();
        OfflineAuthVault.setAppInForeground(true);
        if (backCallback != null) {
            backCallback.setEnabled(true);
        }
        boolean effectiveDark = (appRequestedDark != null)
            ? appRequestedDark
            : isSystemNightMode(getResources().getConfiguration());
        applySystemBarAppearance(effectiveDark);
        syncSystemThemeToWebView(getResources().getConfiguration());
        FcmPushPlugin.flushPendingToken(this);
        notifyWebViewResume("resume");
    }

    @Override
    public void onConfigurationChanged(@NonNull Configuration newConfig) {
        super.onConfigurationChanged(newConfig);
        applySystemBarAppearance(isSystemNightMode(newConfig));
        syncSystemThemeToWebView(newConfig);
    }

    private void applySystemBarAppearance(boolean isDark) {
        int bgColor = isDark ? DARK_BAR_BG : LIGHT_BAR_BG;
        View decorView = getWindow().getDecorView();
        decorView.setBackgroundColor(bgColor);
        View contentView = findViewById(android.R.id.content);
        if (contentView != null) {
            contentView.setBackgroundColor(bgColor);
        }
        WindowInsetsControllerCompat controller = WindowCompat.getInsetsController(getWindow(), decorView);
        if (controller != null) {
            controller.setAppearanceLightStatusBars(!isDark);
            controller.setAppearanceLightNavigationBars(!isDark);
        }
    }

    private boolean isSystemNightMode(Configuration config) {
        if (config == null) return false;
        return (config.uiMode & Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES;
    }

    private void syncSystemThemeToWebView(Configuration config) {
        WebView webView = (bridge != null) ? bridge.getWebView() : null;
        if (webView == null) {
            return;
        }
        final boolean isDark = isSystemNightMode(config);
        final String js = "window.__nativeSystemDark=" + isDark
            + ";if(typeof window.__onNativeThemeChanged==='function'){window.__onNativeThemeChanged(" + isDark + ");}";
        webView.post(() -> webView.evaluateJavascript(js, null));
        // Re-sync shortly after initial page load in case onCreate ran before JS executed
        webView.postDelayed(() -> webView.evaluateJavascript(js, null), 600);
    }

    @Override
    public void onPause() {
        OfflineAuthVault.setAppInForeground(false);
        super.onPause();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        if (intent != null && intent.getData() != null) {
            String scheme = intent.getData().getScheme();
            if (scheme != null && !"sdgen016".equalsIgnoreCase(scheme)
                && !"https".equalsIgnoreCase(scheme)
                && !"ua.pp.sdgen.app".equalsIgnoreCase(scheme)) {
                return;
            }
        }
        setIntent(intent);
        notifyWebViewResume("intent");
    }

    private void notifyWebViewResume(String reason) {
        WebView webView = (bridge != null) ? bridge.getWebView() : null;
        if (webView == null) {
            return;
        }
        String safeReason = "intent".equals(reason) ? "intent" : "resume";
        webView.post(() -> webView.evaluateJavascript(
            "if (typeof window.__onNativeResume === 'function') { window.__onNativeResume('" + safeReason + "'); }",
            null
        ));
    }

    private void performSystemBack() {
        if (backCallback != null) {
            backCallback.setEnabled(false);
        }
        getOnBackPressedDispatcher().onBackPressed();
    }
}

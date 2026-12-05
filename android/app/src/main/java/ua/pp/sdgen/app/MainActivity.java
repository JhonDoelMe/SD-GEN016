package ua.pp.sdgen.app;

import android.content.Intent;
import android.content.res.Configuration;
import android.graphics.Color;
import android.os.Bundle;
import android.view.View;
import android.webkit.WebView;

import androidx.activity.OnBackPressedCallback;
import androidx.annotation.NonNull;
import androidx.appcompat.app.AppCompatDelegate;
import androidx.core.view.WindowCompat;
import androidx.core.view.WindowInsetsControllerCompat;

import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {
    private OnBackPressedCallback backCallback;

    @Override
    public void onCreate(Bundle savedInstanceState) {
        AppCompatDelegate.setDefaultNightMode(AppCompatDelegate.MODE_NIGHT_FOLLOW_SYSTEM);
        boolean hasPendingWebBoot = WebOtaManager.prepareBeforeBridgeCreate(this);
        registerPlugin(OtaUpdaterPlugin.class);
        registerPlugin(FcmPushPlugin.class);
        registerPlugin(FileDownloadPlugin.class);
        registerPlugin(OfflineSyncPlugin.class);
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

        // Capacitor 8 SystemBars handles WindowInsets (system bars + IME) on decorView;
        // do not re-apply IME padding on android.R.id.content or the keyboard gap doubles.
        View decorView = getWindow().getDecorView();
        decorView.setBackgroundColor(Color.parseColor("#0f172a"));
        WindowInsetsControllerCompat controller = WindowCompat.getInsetsController(getWindow(), decorView);
        if (controller != null) {
            controller.setAppearanceLightStatusBars(false);
            controller.setAppearanceLightNavigationBars(false);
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
        syncSystemThemeToWebView(getResources().getConfiguration());
        notifyWebViewResume("resume");
    }

    @Override
    public void onConfigurationChanged(@NonNull Configuration newConfig) {
        super.onConfigurationChanged(newConfig);
        syncSystemThemeToWebView(newConfig);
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

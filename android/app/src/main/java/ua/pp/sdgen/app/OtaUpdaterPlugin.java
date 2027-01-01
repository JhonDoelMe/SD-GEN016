package ua.pp.sdgen.app;

import android.content.Context;
import android.content.Intent;
import android.content.pm.InstallSourceInfo;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.webkit.WebView;

import com.getcapacitor.Bridge;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

import java.io.BufferedInputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.KeyFactory;
import java.security.MessageDigest;
import java.security.PublicKey;
import java.security.Signature;
import java.security.spec.X509EncodedKeySpec;
import android.util.Base64;
import android.util.Log;
import net.i2p.crypto.eddsa.EdDSAEngine;
import net.i2p.crypto.eddsa.EdDSAPublicKey;
import net.i2p.crypto.eddsa.spec.EdDSANamedCurveTable;
import net.i2p.crypto.eddsa.spec.EdDSAParameterSpec;
import net.i2p.crypto.eddsa.spec.EdDSAPublicKeySpec;
import org.json.JSONObject;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.regex.Pattern;

/**
 * Safe Web-OTA updater plugin for Capacitor.
 * Downloads signed-by-hash Web-OTA ZIP bundles over HTTPS and applies them via
 * Capacitor's setServerBasePath without requiring REQUEST_INSTALL_PACKAGES.
 */
@CapacitorPlugin(name = "OtaUpdater")
public class OtaUpdaterPlugin extends Plugin {

    private static final int CONNECT_TIMEOUT_MS = 15000;
    private static final int READ_TIMEOUT_MS = 60000;
    private static final long MAX_WEB_ZIP_BYTES = 50L * 1024L * 1024L;
    private static final Pattern SHA256_PATTERN = Pattern.compile("^[0-9a-f]{64}$");
    private static final String TAG = "SdgenOtaPlugin";
    // Pinned raw Ed25519 public key (SubjectPublicKeyInfo DER prefix for RFC 8410 Ed25519)
    private static final String PINNED_WEB_ED25519_PUB_B64 = "aykOerRMFMxo4aSudqjBjIKFr1cTD0Z0bXNHlr3/k1s=";
    private static final byte[] ED25519_SPKI_PREFIX = new byte[] {
        0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00
    };
    // Mandatory Ed25519 manifest signature verification on ALL supported Android versions (API 24-36)
    private static final boolean REQUIRE_WEB_ED25519_SIGNATURE = true;

    private final ExecutorService executor = Executors.newSingleThreadExecutor();

    @PluginMethod
    public void getAppInfo(PluginCall call) {
        try {
            Context ctx = getContext();
            WebOtaManager.WebOtaState state = WebOtaManager.getState(ctx);

            JSObject ret = new JSObject();
            ret.put("packageName", ctx.getPackageName());
            ret.put("versionName", state.effectiveVersionName);
            ret.put("versionCode", state.nativeVersionCode);
            ret.put("nativeVersionCode", state.nativeVersionCode);
            ret.put("nativeVersionName", state.nativeVersionName);
            ret.put("webBuild", state.effectiveWebBuild);
            ret.put("isWebOtaActive", state.isWebOtaActive);
            ret.put("hasPendingBoot", state.hasPendingBoot);
            call.resolve(ret);
        } catch (Exception e) {
            call.reject("Не вдалося отримати версію додатка: " + e.getMessage(), e);
        }
    }

    @PluginMethod
    public void getAppDiagnostics(PluginCall call) {
        try {
            Context ctx = getContext();
            WebOtaManager.WebOtaState state = WebOtaManager.getState(ctx);
            String pkg = ctx.getPackageName();

            String installerPkg = null;
            try {
                PackageManager pm = ctx.getPackageManager();
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                    InstallSourceInfo srcInfo = pm.getInstallSourceInfo(pkg);
                    if (srcInfo != null) {
                        installerPkg = srcInfo.getInstallingPackageName();
                        if (installerPkg == null || installerPkg.isEmpty()) {
                            installerPkg = srcInfo.getInitiatingPackageName();
                        }
                    }
                } else {
                    @SuppressWarnings("deprecation")
                    String legacyInstaller = pm.getInstallerPackageName(pkg);
                    installerPkg = legacyInstaller;
                }
            } catch (Exception ignored) {
                installerPkg = null;
            }

            boolean isGooglePlay = "com.android.vending".equals(installerPkg);
            String installSource = isGooglePlay ? "google_play" : "direct_apk";
            String installSourceLabel = isGooglePlay
                ? "Google Play (Офіційний)"
                : "Офіційна сторінка сервісу (sdgen.pp.ua)";

            String webviewVersion = "";
            try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    PackageInfo wvPkg = WebView.getCurrentWebViewPackage();
                    if (wvPkg != null && wvPkg.versionName != null) {
                        webviewVersion = wvPkg.versionName;
                    }
                }
            } catch (Exception ignored) {
                webviewVersion = "";
            }

            String primaryAbi = (Build.SUPPORTED_ABIS != null && Build.SUPPORTED_ABIS.length > 0)
                ? Build.SUPPORTED_ABIS[0]
                : "";
            String securityPatch = (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M && Build.VERSION.SECURITY_PATCH != null)
                ? Build.VERSION.SECURITY_PATCH
                : "";

            JSObject ret = new JSObject();
            ret.put("packageName", pkg);
            ret.put("versionName", state.effectiveVersionName);
            ret.put("versionCode", state.nativeVersionCode);
            ret.put("nativeVersionCode", state.nativeVersionCode);
            ret.put("nativeVersionName", state.nativeVersionName);
            ret.put("webBuild", state.effectiveWebBuild);
            ret.put("isWebOtaActive", state.isWebOtaActive);
            ret.put("hasPendingBoot", state.hasPendingBoot);
            boolean isDebuggable = (ctx.getApplicationInfo().flags & android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE) != 0;
            ret.put("buildType", isDebuggable ? "debug" : "release");
            ret.put("installerPackage", installerPkg != null ? installerPkg : "");
            ret.put("installSource", installSource);
            ret.put("installSourceLabel", installSourceLabel);
            ret.put("deviceManufacturer", Build.MANUFACTURER != null ? Build.MANUFACTURER : "");
            ret.put("deviceBrand", Build.BRAND != null ? Build.BRAND : "");
            ret.put("deviceModel", Build.MODEL != null ? Build.MODEL : "");
            ret.put("androidVersion", Build.VERSION.RELEASE != null ? Build.VERSION.RELEASE : "");
            ret.put("sdkInt", Build.VERSION.SDK_INT);
            ret.put("securityPatch", securityPatch);
            ret.put("abi", primaryAbi);
            ret.put("webviewVersion", webviewVersion);
            call.resolve(ret);
        } catch (Exception e) {
            call.reject("Не вдалося отримати технічні дані додатка: " + e.getMessage(), e);
        }
    }

    @PluginMethod
    public void confirmWebBundle(PluginCall call) {
        try {
            WebOtaManager.WebOtaState state = WebOtaManager.confirmBundleBoot(getContext());
            JSObject ret = new JSObject();
            ret.put("confirmed", true);
            ret.put("webBuild", state.effectiveWebBuild);
            ret.put("versionName", state.effectiveVersionName);
            ret.put("isWebOtaActive", state.isWebOtaActive);
            call.resolve(ret);
        } catch (Exception e) {
            call.reject("Не вдалося підтвердити Web-OTA бандл: " + e.getMessage(), e);
        }
    }

    @PluginMethod
    public void cleanupDownloadedUpdates(PluginCall call) {
        try {
            int removed = WebOtaManager.cleanupTemporaryDirs(getContext());

            // Clean legacy cacheDir/ota APK files from pre-5.8.0 versions
            File legacyOtaDir = new File(getContext().getCacheDir(), "ota");
            if (legacyOtaDir.exists() && legacyOtaDir.isDirectory()) {
                File[] files = legacyOtaDir.listFiles();
                if (files != null) {
                    for (File f : files) {
                        if (f.delete()) {
                            removed++;
                        }
                    }
                }
            }

            JSObject ret = new JSObject();
            ret.put("removed", removed);
            call.resolve(ret);
        } catch (Exception e) {
            call.reject("Помилка очищення кешу OTA: " + e.getMessage(), e);
        }
    }

    @PluginMethod
    public void downloadAndApplyWebBundle(PluginCall call) {
        String downloadUrl = call.getString("url");
        String expectedSha256 = call.getString("sha256", "");
        String versionName = call.getString("versionName", "");
        String signatureEd25519 = call.getString("signatureEd25519", "");
        String signedManifest = call.getString("signedManifest", "");
        long targetWebBuild = call.getInt("webBuild", 0);

        final URL parsedDownloadUrl = validateHttpsUrl(downloadUrl);
        if (parsedDownloadUrl == null) {
            call.reject("Небезпечна або некоректна URL-адреса завантаження Web-оновлення (потрібен HTTPS).");
            return;
        }

        if (targetWebBuild <= 0) {
            call.reject("Некоректний webBuild релізу.");
            return;
        }

        final String normalizedExpectedSha = expectedSha256 != null
            ? expectedSha256.trim().toLowerCase(Locale.ROOT)
            : "";
        if (!SHA256_PATTERN.matcher(normalizedExpectedSha).matches()) {
            call.reject("Відсутня або некоректна контрольна сума SHA-256 Web-бандлу.");
            return;
        }

        executor.execute(() -> {
            File tmpZip = null;
            try {
                long nativeCode = WebOtaManager.getNativeVersionCode(getContext());
                if (targetWebBuild <= nativeCode) {
                    throw new IllegalStateException("Вбудована версія додатка вже новіша або дорівнює обраному Web-бандлу.");
                }
                WebOtaManager.WebOtaState currentState = WebOtaManager.getState(getContext());
                if (targetWebBuild <= currentState.effectiveWebBuild) {
                    throw new SecurityException("Блокування downgrade: цільовий webBuild не новіший за поточний.");
                }

                verifySignedWebManifestIfPresent(
                    signedManifest,
                    signatureEd25519,
                    versionName,
                    targetWebBuild,
                    normalizedExpectedSha
                );

                File otaCache = new File(getContext().getCacheDir(), "web_ota_dl");
                if (!otaCache.exists() && !otaCache.mkdirs()) {
                    throw new IllegalStateException("Не вдалося створити тимчасову директорію кешу Web-OTA.");
                }
                tmpZip = new File(otaCache, "bundle-" + targetWebBuild + "-" + System.currentTimeMillis() + ".zip.part");

                HttpURLConnection conn = (HttpURLConnection) parsedDownloadUrl.openConnection();
                conn.setInstanceFollowRedirects(false);
                conn.setConnectTimeout(CONNECT_TIMEOUT_MS);
                conn.setReadTimeout(READ_TIMEOUT_MS);
                conn.setRequestProperty("Cache-Control", "no-cache");

                int statusCode = conn.getResponseCode();
                if (statusCode != HttpURLConnection.HTTP_OK) {
                    throw new IllegalStateException("Сервер повернув HTTP " + statusCode);
                }

                long totalBytes = conn.getContentLengthLong();
                long downloadedBytes = 0;
                int lastPercent = -1;
                MessageDigest digest = MessageDigest.getInstance("SHA-256");

                try (
                    InputStream in = new BufferedInputStream(conn.getInputStream());
                    FileOutputStream out = new FileOutputStream(tmpZip)
                ) {
                    byte[] buffer = new byte[32 * 1024];
                    int read;
                    while ((read = in.read(buffer)) != -1) {
                        downloadedBytes += read;
                        if (downloadedBytes > MAX_WEB_ZIP_BYTES) {
                            throw new SecurityException("Розмір Web-OTA бандлу перевищує допустимий ліміт.");
                        }
                        out.write(buffer, 0, read);
                        digest.update(buffer, 0, read);

                        if (totalBytes > 0) {
                            int pct = (int) Math.min(95, (downloadedBytes * 95L) / totalBytes);
                            if (pct >= lastPercent + 3 || pct == 0) {
                                lastPercent = pct;
                                emitProgress(pct, downloadedBytes, totalBytes);
                            }
                        } else if (downloadedBytes % (128 * 1024) < 32 * 1024) {
                            emitProgress(-1, downloadedBytes, -1);
                        }
                    }
                    out.flush();
                } finally {
                    conn.disconnect();
                }

                String actualSha = bytesToHex(digest.digest());
                if (!normalizedExpectedSha.equals(actualSha)) {
                    throw new SecurityException("Контрольна сума SHA-256 Web-бандлу не збігається.");
                }

                emitProgress(98, downloadedBytes, totalBytes > 0 ? totalBytes : downloadedBytes);

                final Bridge bridge = getBridge();
                final String activeBundlePath = WebOtaManager.stageAndActivateBundle(
                    getContext(),
                    null,
                    tmpZip,
                    targetWebBuild,
                    versionName
                );
                emitProgress(100, downloadedBytes, totalBytes > 0 ? totalBytes : downloadedBytes);

                JSObject ret = new JSObject();
                ret.put("status", "applied");
                ret.put("webBuild", targetWebBuild);
                ret.put("versionName", versionName);
                call.resolve(ret);

                WebOtaManager.clearWebViewHttpCache(bridge);
                final Context appCtx = getContext().getApplicationContext();
                new Handler(Looper.getMainLooper()).postDelayed(() -> {
                    WebOtaManager.scheduleRollbackWatchdog(appCtx, bridge);
                    if (bridge != null) {
                        WebOtaManager.clearWebViewHttpCache(bridge);
                        bridge.setServerBasePath(activeBundlePath);
                    }
                }, 150L);
            } catch (Exception e) {
                call.reject("Не вдалося завантажити Web-оновлення: " + e.getMessage(), e);
            } finally {
                if (tmpZip != null && tmpZip.exists()) {
                    //noinspection ResultOfMethodCallIgnored
                    tmpZip.delete();
                }
            }
        });
    }

    @PluginMethod
    public void openBrowserUrl(PluginCall call) {
        String rawUrl = call.getString("url");
        URL parsed = validateHttpsUrl(rawUrl);
        if (parsed == null) {
            call.reject("Некоректне або небезпечне посилання (потрібен HTTPS).");
            return;
        }
        try {
            Intent intent = new Intent(Intent.ACTION_VIEW, Uri.parse(parsed.toString()));
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            getContext().startActivity(intent);
            JSObject ret = new JSObject();
            ret.put("opened", true);
            call.resolve(ret);
        } catch (Exception e) {
            call.reject("Не вдалося відкрити браузер: " + e.getMessage(), e);
        }
    }

    private void verifySignedWebManifestIfPresent(
        String signedManifest,
        String signatureB64,
        String expectedVersionName,
        long expectedWebBuild,
        String expectedSha256
    ) throws Exception {
        String sigTrim = signatureB64 != null ? signatureB64.trim() : "";
        String manTrim = signedManifest != null ? signedManifest.trim() : "";

        if (sigTrim.isEmpty() || manTrim.isEmpty()) {
            if (REQUIRE_WEB_ED25519_SIGNATURE) {
                throw new SecurityException("Відсутній обов'язковий Ed25519-підпис маніфесту Web-OTA.");
            }
            return;
        }

        // Bind manifest metadata strictly before signature check (protects against tampering & downgrade)
        JSONObject obj = new JSONObject(manTrim);
        if (obj.optInt("schema_version", 0) != 1) {
            throw new SecurityException("Непідтримувана schema_version маніфесту Web-OTA.");
        }
        if (!"web".equalsIgnoreCase(obj.optString("channel", ""))) {
            throw new SecurityException("Невірний канал маніфесту Web-OTA.");
        }
        if (!expectedVersionName.equals(obj.optString("version_name", ""))) {
            throw new SecurityException("version_name у маніфесті Web-OTA не збігається.");
        }
        if (obj.optLong("version_code", -1L) != expectedWebBuild) {
            throw new SecurityException("version_code у маніфесті Web-OTA не збігається.");
        }
        if (!expectedSha256.equalsIgnoreCase(obj.optString("sha256", ""))) {
            throw new SecurityException("SHA-256 у маніфесті Web-OTA не збігається.");
        }

        // Verify Ed25519 signature cryptographically on ALL supported Android versions (API 24-36)
        byte[] rawPub = Base64.decode(PINNED_WEB_ED25519_PUB_B64, Base64.DEFAULT);
        byte[] sigBytes = Base64.decode(sigTrim, Base64.DEFAULT);
        byte[] manifestBytes = manTrim.getBytes(StandardCharsets.UTF_8);

        boolean valid;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            byte[] spki = new byte[ED25519_SPKI_PREFIX.length + rawPub.length];
            System.arraycopy(ED25519_SPKI_PREFIX, 0, spki, 0, ED25519_SPKI_PREFIX.length);
            System.arraycopy(rawPub, 0, spki, ED25519_SPKI_PREFIX.length, rawPub.length);

            KeyFactory kf = KeyFactory.getInstance("Ed25519");
            PublicKey pubKey = kf.generatePublic(new X509EncodedKeySpec(spki));
            Signature sig = Signature.getInstance("Ed25519");
            sig.initVerify(pubKey);
            sig.update(manifestBytes);
            valid = sig.verify(sigBytes);
        } else {
            EdDSAParameterSpec spec = EdDSANamedCurveTable.getByName("Ed25519");
            EdDSAPublicKeySpec pubKeySpec = new EdDSAPublicKeySpec(rawPub, spec);
            PublicKey pubKey = new EdDSAPublicKey(pubKeySpec);
            Signature sig = new EdDSAEngine(MessageDigest.getInstance(spec.getHashAlgorithm()));
            sig.initVerify(pubKey);
            sig.update(manifestBytes);
            valid = sig.verify(sigBytes);
        }
        if (!valid) {
            throw new SecurityException("Недійсний криптографічний підпис Ed25519 маніфесту Web-OTA!");
        }
    }

    private URL validateHttpsUrl(String rawUrl) {
        if (rawUrl == null || !rawUrl.startsWith("https://")) {
            return null;
        }
        try {
            URL parsed = new URL(rawUrl);
            String host = parsed.getHost() != null
                ? parsed.getHost().trim().toLowerCase(Locale.ROOT)
                : "";
            if (host.isEmpty() || "localhost".equals(host) || host.startsWith("127.") || "169.254.169.254".equals(host)) {
                return null;
            }
            return parsed;
        } catch (Exception e) {
            return null;
        }
    }

    private void emitProgress(int percent, long downloadedBytes, long totalBytes) {
        JSObject data = new JSObject();
        data.put("percent", percent);
        data.put("downloadedBytes", downloadedBytes);
        data.put("totalBytes", totalBytes);
        notifyListeners("otaDownloadProgress", data);
    }

    private static String bytesToHex(byte[] bytes) {
        StringBuilder sb = new StringBuilder(bytes.length * 2);
        for (byte b : bytes) {
            sb.append(String.format(Locale.ROOT, "%02x", b & 0xff));
        }
        return sb.toString();
    }
}

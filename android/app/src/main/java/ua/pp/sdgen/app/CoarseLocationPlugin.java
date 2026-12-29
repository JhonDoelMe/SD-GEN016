package ua.pp.sdgen.app;

import android.Manifest;
import android.content.Context;
import android.content.pm.PackageManager;
import android.location.Location;
import android.location.LocationManager;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;

import androidx.core.content.ContextCompat;
import androidx.core.location.LocationManagerCompat;
import androidx.core.os.CancellationSignal;

import com.getcapacitor.JSObject;
import com.getcapacitor.PermissionState;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import com.getcapacitor.annotation.Permission;
import com.getcapacitor.annotation.PermissionCallback;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Native coarse-only location plugin using Android LocationManager.
 * Avoids Capacitor WebView BridgeWebChromeClient's mandatory ACCESS_FINE_LOCATION check
 * so apps declaring only ACCESS_COARSE_LOCATION work reliably on Android 8-17+.
 */
@CapacitorPlugin(
    name = "CoarseLocation",
    permissions = {
        @Permission(
            strings = { Manifest.permission.ACCESS_COARSE_LOCATION },
            alias = "coarseLocation"
        )
    }
)
public class CoarseLocationPlugin extends Plugin {
    private static final long DEFAULT_MAX_AGE_MS = 10L * 60L * 1000L;       // 10 min
    private static final long FALLBACK_MAX_AGE_MS = 6L * 60L * 60L * 1000L; // 6 h
    private static final long DEFAULT_TIMEOUT_MS = 12_000L;                 // 12 s

    @PluginMethod
    public void getStatus(PluginCall call) {
        JSObject ret = new JSObject();
        ret.put("permissionState", resolvePermissionState());
        ret.put("locationEnabled", isSystemLocationEnabled());
        call.resolve(ret);
    }

    @PluginMethod
    public void getCurrentPosition(PluginCall call) {
        if (!hasCoarsePermission()) {
            requestPermissionForAlias("coarseLocation", call, "coarsePermCallback");
            return;
        }
        resolvePosition(call);
    }

    @PermissionCallback
    private void coarsePermCallback(PluginCall call) {
        if (call == null) {
            return;
        }
        if (!hasCoarsePermission()) {
            JSObject ret = new JSObject();
            ret.put("ok", false);
            ret.put("code", "permission_denied");
            ret.put("permissionState", resolvePermissionState());
            call.resolve(ret);
            return;
        }
        resolvePosition(call);
    }

    @SuppressWarnings("MissingPermission")
    private void resolvePosition(PluginCall call) {
        Context context = getContext();
        LocationManager lm = (LocationManager) context.getSystemService(Context.LOCATION_SERVICE);
        if (lm == null) {
            resolveError(call, "unavailable");
            return;
        }
        if (!LocationManagerCompat.isLocationEnabled(lm)) {
            resolveError(call, "location_disabled");
            return;
        }

        long maxAgeMs = call.getLong("maximumAge", DEFAULT_MAX_AGE_MS);
        long timeoutMs = call.getLong("timeout", DEFAULT_TIMEOUT_MS);
        if (timeoutMs < 2000L) timeoutMs = 2000L;
        if (timeoutMs > 30_000L) timeoutMs = 30_000L;

        Location bestRecent = getBestLastKnownLocation(lm, maxAgeMs);
        if (bestRecent != null) {
            resolveSuccess(call, bestRecent, true);
            return;
        }

        List<String> providers = getCandidateProviders(lm);
        if (providers.isEmpty()) {
            Location stale = getBestLastKnownLocation(lm, FALLBACK_MAX_AGE_MS);
            if (stale != null) {
                resolveSuccess(call, stale, true);
            } else {
                resolveError(call, "unavailable");
            }
            return;
        }

        final String primaryProvider = providers.get(0);
        final AtomicBoolean finished = new AtomicBoolean(false);
        final CancellationSignal signal = new CancellationSignal();
        final Handler mainHandler = new Handler(Looper.getMainLooper());

        final Runnable timeoutRunnable = () -> {
            if (!finished.compareAndSet(false, true)) {
                return;
            }
            signal.cancel();
            Location fallback = getBestLastKnownLocation(lm, FALLBACK_MAX_AGE_MS);
            if (fallback != null) {
                resolveSuccess(call, fallback, true);
            } else {
                resolveError(call, "timeout");
            }
        };
        mainHandler.postDelayed(timeoutRunnable, timeoutMs);

        try {
            LocationManagerCompat.getCurrentLocation(
                lm,
                primaryProvider,
                signal,
                ContextCompat.getMainExecutor(context),
                location -> {
                    if (!finished.compareAndSet(false, true)) {
                        return;
                    }
                    mainHandler.removeCallbacks(timeoutRunnable);
                    if (location != null) {
                        resolveSuccess(call, location, false);
                        return;
                    }
                    Location fallback = getBestLastKnownLocation(lm, FALLBACK_MAX_AGE_MS);
                    if (fallback != null) {
                        resolveSuccess(call, fallback, true);
                    } else {
                        resolveError(call, "unavailable");
                    }
                }
            );
        } catch (SecurityException se) {
            if (finished.compareAndSet(false, true)) {
                mainHandler.removeCallbacks(timeoutRunnable);
                resolveError(call, "permission_denied");
            }
        } catch (IllegalArgumentException iae) {
            if (finished.compareAndSet(false, true)) {
                mainHandler.removeCallbacks(timeoutRunnable);
                Location fallback = getBestLastKnownLocation(lm, FALLBACK_MAX_AGE_MS);
                if (fallback != null) {
                    resolveSuccess(call, fallback, true);
                } else {
                    resolveError(call, "unavailable");
                }
            }
        }
    }

    private List<String> getCandidateProviders(LocationManager lm) {
        List<String> list = new ArrayList<>();
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            try {
                if (lm.isProviderEnabled(LocationManager.FUSED_PROVIDER)) {
                    list.add(LocationManager.FUSED_PROVIDER);
                }
            } catch (Exception ignored) {}
        }
        try {
            if (lm.isProviderEnabled(LocationManager.NETWORK_PROVIDER)) {
                list.add(LocationManager.NETWORK_PROVIDER);
            }
        } catch (Exception ignored) {}
        try {
            if (lm.isProviderEnabled(LocationManager.PASSIVE_PROVIDER)) {
                list.add(LocationManager.PASSIVE_PROVIDER);
            }
        } catch (Exception ignored) {}
        return list;
    }

    @SuppressWarnings("MissingPermission")
    private Location getBestLastKnownLocation(LocationManager lm, long maxAgeMs) {
        long now = System.currentTimeMillis();
        String[] candidates = Build.VERSION.SDK_INT >= Build.VERSION_CODES.S
            ? new String[] { LocationManager.FUSED_PROVIDER, LocationManager.NETWORK_PROVIDER, LocationManager.PASSIVE_PROVIDER }
            : new String[] { LocationManager.NETWORK_PROVIDER, LocationManager.PASSIVE_PROVIDER };

        Location best = null;
        for (String provider : candidates) {
            try {
                Location loc = lm.getLastKnownLocation(provider);
                if (loc == null) continue;
                long age = now - loc.getTime();
                if (age < 0 || age > maxAgeMs) continue;
                if (best == null || loc.getTime() > best.getTime()) {
                    best = loc;
                }
            } catch (Exception ignored) {}
        }
        return best;
    }

    private void resolveSuccess(PluginCall call, Location location, boolean cached) {
        // Round to 2 decimals (~1.1 km) before crossing the JS bridge; never log raw coordinates.
        double lat = Math.round(location.getLatitude() * 100.0) / 100.0;
        double lon = Math.round(location.getLongitude() * 100.0) / 100.0;
        JSObject ret = new JSObject();
        ret.put("ok", true);
        ret.put("latitude", lat);
        ret.put("longitude", lon);
        ret.put("cached", cached);
        call.resolve(ret);
    }

    private void resolveError(PluginCall call, String code) {
        JSObject ret = new JSObject();
        ret.put("ok", false);
        ret.put("code", code);
        call.resolve(ret);
    }

    private boolean hasCoarsePermission() {
        return ContextCompat.checkSelfPermission(
            getContext(),
            Manifest.permission.ACCESS_COARSE_LOCATION
        ) == PackageManager.PERMISSION_GRANTED;
    }

    private boolean isSystemLocationEnabled() {
        LocationManager lm = (LocationManager) getContext().getSystemService(Context.LOCATION_SERVICE);
        return lm != null && LocationManagerCompat.isLocationEnabled(lm);
    }

    private String resolvePermissionState() {
        if (hasCoarsePermission()) {
            return "granted";
        }
        PermissionState state = getPermissionState("coarseLocation");
        if (state == PermissionState.DENIED) {
            return "denied";
        }
        return "prompt";
    }
}

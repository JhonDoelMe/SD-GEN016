package ua.pp.sdgen.app;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Color;
import android.os.Build;

import androidx.annotation.NonNull;
import androidx.core.app.NotificationCompat;
import androidx.core.app.NotificationManagerCompat;
import androidx.core.content.ContextCompat;

import com.google.firebase.messaging.FirebaseMessagingService;
import com.google.firebase.messaging.RemoteMessage;

import java.util.Map;

public class SdgenFirebaseMessagingService extends FirebaseMessagingService {

    public static final String CHANNEL_ALERTS = "sdgen_alerts";
    public static final String CHANNEL_EVENTS = "sdgen_events";
    public static final String FCM_PREFS_NAME = "sdgen_fcm_prefs";
    public static final String KEY_PENDING_TOKEN = "pending_fcm_token";

    public static void ensureChannels(Context ctx) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) {
            return;
        }
        NotificationManager manager = ctx.getSystemService(NotificationManager.class);
        if (manager == null) {
            return;
        }

        if (manager.getNotificationChannel(CHANNEL_ALERTS) == null) {
            NotificationChannel alerts = new NotificationChannel(
                CHANNEL_ALERTS,
                "Тривоги та аварії",
                NotificationManager.IMPORTANCE_HIGH
            );
            alerts.setDescription("Повітряні тривоги, критичні несправності, аварійні зупинки та низьке паливо");
            alerts.enableVibration(true);
            alerts.enableLights(true);
            alerts.setLockscreenVisibility(Notification.VISIBILITY_PUBLIC);
            manager.createNotificationChannel(alerts);
        }

        if (manager.getNotificationChannel(CHANNEL_EVENTS) == null) {
            NotificationChannel events = new NotificationChannel(
                CHANNEL_EVENTS,
                "Робота генератора",
                NotificationManager.IMPORTANCE_HIGH
            );
            events.setDescription("Запуск та зупинка генератора, планове ТО, графіки YASNO та системні сповіщення");
            events.enableVibration(true);
            events.setLockscreenVisibility(Notification.VISIBILITY_PUBLIC);
            manager.createNotificationChannel(events);
        }
    }

    @Override
    public void onNewToken(@NonNull String token) {
        super.onNewToken(token);
        try {
            SharedPreferences prefs = getSharedPreferences(FCM_PREFS_NAME, Context.MODE_PRIVATE);
            prefs.edit().putString(KEY_PENDING_TOKEN, token).apply();
        } catch (Throwable ignored) {}
        FcmPushPlugin.emitTokenRefresh(token);
    }

    @Override
    public void onMessageReceived(@NonNull RemoteMessage remoteMessage) {
        super.onMessageReceived(remoteMessage);
        ensureChannels(this);

        Map<String, String> data = remoteMessage.getData();
        RemoteMessage.Notification notif = remoteMessage.getNotification();

        String title = (notif != null && notif.getTitle() != null)
            ? notif.getTitle()
            : data.getOrDefault("title", "SD-GEN016");
        String body = (notif != null && notif.getBody() != null)
            ? notif.getBody()
            : data.getOrDefault("body", "");
        String eventType = data.getOrDefault("event_type", "");
        String logIdStr = data.getOrDefault("log_id", "");

        FcmPushPlugin.emitPushReceived(title, body, eventType, logIdStr);

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
                return;
            }
        }

        boolean isHigh = "AIR_ALERT_START".equals(eventType)
            || "CRITICAL_FAULT".equals(eventType)
            || "GENERATOR_SAFETY_STOP".equals(eventType)
            || "GENERATOR_AUTO_STOP".equals(eventType)
            || "EMPTY_TANK".equals(eventType)
            || "LOW_FUEL".equals(eventType)
            || "WEATHER_WARNING".equals(eventType)
            || "YASNO_OUTAGE_SOON".equals(eventType)
            || "TEST".equals(eventType);

        int notifId;
        try {
            notifId = !logIdStr.isEmpty() ? Integer.parseInt(logIdStr) : (int) (System.currentTimeMillis() & 0x7fffffff);
        } catch (NumberFormatException ignored) {
            notifId = (int) (System.currentTimeMillis() & 0x7fffffff);
        }

        Intent launchIntent = new Intent(this, MainActivity.class);
        launchIntent.addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        if (eventType != null && !eventType.isEmpty()) {
            launchIntent.putExtra("event_type", eventType);
        }

        int pendingFlags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            pendingFlags |= PendingIntent.FLAG_IMMUTABLE;
        }
        PendingIntent pendingIntent = PendingIntent.getActivity(this, notifId, launchIntent, pendingFlags);

        Bitmap largeIcon = BitmapFactory.decodeResource(getResources(), R.mipmap.ic_launcher_round);
        int accentColor = Color.parseColor(isHigh ? "#EF4444" : "#38BDF8");

        NotificationCompat.Builder builder = new NotificationCompat.Builder(
            this,
            isHigh ? CHANNEL_ALERTS : CHANNEL_EVENTS
        )
            .setSmallIcon(R.drawable.ic_stat_sdgen)
            .setColor(accentColor)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(new NotificationCompat.BigTextStyle().bigText(body))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setCategory(isHigh ? NotificationCompat.CATEGORY_ALARM : NotificationCompat.CATEGORY_STATUS)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setDefaults(NotificationCompat.DEFAULT_ALL)
            .setAutoCancel(true)
            .setContentIntent(pendingIntent);

        if (largeIcon != null) {
            builder.setLargeIcon(largeIcon);
        }

        NotificationManagerCompat.from(this).notify(notifId, builder.build());
    }
}

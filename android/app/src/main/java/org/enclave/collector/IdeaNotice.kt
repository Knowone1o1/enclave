package org.enclave.collector

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build

/**
 * The "new idea" notification (task 66): the idea's one line, tapping it opens the app on that
 * card. No Do it button here: the OK always happens in the app's card. On the lock screen only
 * "A new idea from your laptop" shows, not the line itself. All of them are removed on unpair,
 * lock or when the app closes, so no idea text stays behind on the phone.
 */
object IdeaNotice {
    const val PERMISSION = Manifest.permission.POST_NOTIFICATIONS
    const val EXTRA_IDEA = "org.enclave.collector.IDEA"
    private const val CHANNEL = "ideas"
    private const val TAG = "idea"

    /** Android 13+ asks the user; older phones allow notifications by default. */
    fun allowed(context: Context): Boolean =
        Build.VERSION.SDK_INT < 33 || context.checkSelfPermission(PERMISSION) == PackageManager.PERMISSION_GRANTED

    fun needsAsking(context: Context): Boolean = Build.VERSION.SDK_INT >= 33 && !allowed(context)

    fun show(context: Context, idea: Idea) {
        if (!allowed(context)) return                       // refused: no buzz, everything else works
        val nm = context.getSystemService(NotificationManager::class.java) ?: return
        nm.createNotificationChannel(NotificationChannel(CHANNEL, "New ideas", NotificationManager.IMPORTANCE_DEFAULT)
            .apply { description = "When your paired laptop has a new idea for you." })
        val open = Intent(context, MainActivity::class.java)
            .putExtra(EXTRA_IDEA, idea.id)
            .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        val tap = PendingIntent.getActivity(context, idea.id.hashCode(), open,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val onLockScreen = Notification.Builder(context, CHANNEL)
            .setSmallIcon(android.R.drawable.ic_dialog_info)
            .setContentTitle("Enclave")
            .setContentText("A new idea from your laptop")
            .build()
        val n = Notification.Builder(context, CHANNEL)
            .setSmallIcon(android.R.drawable.ic_dialog_info)
            .setContentTitle(idea.label)
            .setContentText(idea.text)
            .setStyle(Notification.BigTextStyle().bigText(idea.text))
            .setContentIntent(tap)
            .setAutoCancel(true)
            .setVisibility(Notification.VISIBILITY_PRIVATE)
            .setPublicVersion(onLockScreen)
            .build()
        try {
            nm.notify(TAG, idea.id.hashCode(), n)
        } catch (e: SecurityException) { /* permission taken back meanwhile: just don't buzz */ }
    }

    fun clearAll(context: Context) {
        context.getSystemService(NotificationManager::class.java)?.cancelAll()
    }
}

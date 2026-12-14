package com.wealthos.connect

import android.app.Notification
import android.content.ComponentName
import android.os.Build
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import java.security.MessageDigest

class MessagesNotificationListener : NotificationListenerService() {
    private val supportedPackages = setOf(
        "com.google.android.apps.messaging",
        "com.samsung.android.messaging",
        "com.android.messaging",
        "com.android.mms",
    )

    override fun onNotificationPosted(sbn: StatusBarNotification) {
        if (sbn.packageName !in supportedPackages) return
        val config = BridgeConfig(this)
        if (!config.paired) return
        enqueueNotificationMessages(sbn)
    }

    override fun onListenerConnected() {
        super.onListenerConnected()
        if (!BridgeConfig(this).paired) return
        // Google Messages can update an existing grouped notification while
        // the listener is reconnecting. Re-read the active notification
        // history; server-side fingerprints make this recovery idempotent.
        activeNotifications.orEmpty()
            .filter { it.packageName in supportedPackages }
            .forEach(::enqueueNotificationMessages)
    }

    private fun enqueueNotificationMessages(sbn: StatusBarNotification) {
        val extras = sbn.notification.extras
        val fallbackSender = extras.getCharSequence(Notification.EXTRA_TITLE)?.toString().orEmpty()
        val bundledMessages = Notification.MessagingStyle.Message.getMessagesFromBundleArray(
            extras.getParcelableArray(Notification.EXTRA_MESSAGES),
        )
        if (bundledMessages.isNotEmpty()) {
            bundledMessages.forEach { message ->
                val body = message.text?.toString().orEmpty()
                val bundledSender = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                    message.senderPerson?.name?.toString()
                } else {
                    @Suppress("DEPRECATION")
                    message.sender?.toString()
                }
                val sender = bundledSender.orEmpty().ifBlank { fallbackSender }
                enqueueRecord(
                    sourceId = stableSourceId(sbn, message.timestamp, body),
                    sender = sender,
                    body = body,
                    receivedAt = message.timestamp.takeIf { it > 0 } ?: sbn.postTime,
                )
            }
            return
        }
        val body = (extras.getCharSequence(Notification.EXTRA_BIG_TEXT)
            ?: extras.getCharSequence(Notification.EXTRA_TEXT))?.toString().orEmpty()
        enqueueRecord(
            sourceId = stableSourceId(sbn, sbn.postTime, body),
            sender = fallbackSender,
            body = body,
            receivedAt = sbn.postTime,
        )
    }

    private fun enqueueRecord(sourceId: String, sender: String, body: String, receivedAt: Long) {
        val record = SmsRepository.fromNotification(
            sourceId,
            sender,
            body,
            receivedAt,
            // Sender authorization is enforced by the server so changes from
            // WealthOS apply immediately without re-pairing the phone.
            emptySet(),
        ) ?: return
        SmsSyncWorker.enqueue(this, record)
    }

    private fun stableSourceId(sbn: StatusBarNotification, receivedAt: Long, body: String): String =
        MessageDigest.getInstance("SHA-256")
            .digest("${sbn.packageName}|${sbn.key}|$receivedAt|$body".toByteArray())
            .joinToString("") { byte -> "%02x".format(byte.toInt() and 0xff) }

    override fun onListenerDisconnected() {
        super.onListenerDisconnected()
        requestRebind(this)
    }

    companion object {
        fun requestRebind(context: android.content.Context) {
            NotificationListenerService.requestRebind(
                ComponentName(context, MessagesNotificationListener::class.java),
            )
        }
    }
}

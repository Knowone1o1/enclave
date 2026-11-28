package org.enclave.collector

import android.content.Context
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import com.garmin.android.connectiq.ConnectIQ
import com.garmin.android.connectiq.IQApp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.time.LocalTime
import java.time.format.DateTimeFormatter

/**
 * Task 25c: receives the Enclave watch widget's day summaries through the Garmin Connect app on
 * this phone (Connect IQ Mobile SDK, over Bluetooth; no Garmin login, no cloud, no internet) and
 * sends them on to the paired laptop like "Send today's health".
 * Days wait in memory only (never saved on the phone) until the laptop has them.
 */
object WatchLink {
    var status by mutableStateOf("")
    var waiting by mutableStateOf<List<WatchDay>>(emptyList())
        private set
    private var ciq: ConnectIQ? = null
    private val widget = IQApp(WatchMessage.APP_ID)
    private fun now() = LocalTime.now().format(DateTimeFormatter.ofPattern("HH:mm"))

    /** Starts listening once; does nothing if the Garmin Connect app isn't on the phone. */
    fun start(context: Context) {
        if (ciq != null) return
        val appContext = context.applicationContext
        val c = ConnectIQ.getInstance(appContext, ConnectIQ.IQConnectType.WIRELESS)
        ciq = c
        try {
            c.initialize(appContext, false, object : ConnectIQ.ConnectIQListener {
                override fun onSdkReady() = listen(c)
                override fun onInitializeError(e: ConnectIQ.IQSdkErrorStatus) {
                    ciq = null
                    status = when (e) {
                        ConnectIQ.IQSdkErrorStatus.GCM_NOT_INSTALLED -> ""       // no Garmin: say nothing
                        ConnectIQ.IQSdkErrorStatus.GCM_UPGRADE_NEEDED -> "Garmin watch: update the Garmin Connect app."
                        else -> "Garmin watch: Garmin Connect isn't answering."
                    }
                }
                override fun onSdkShutDown() { ciq = null }
            })
        } catch (e: Exception) {
            ciq = null
        }
    }

    private fun listen(c: ConnectIQ) {
        val watches = try { c.knownDevices.orEmpty() } catch (e: Exception) { emptyList() }
        if (watches.isEmpty()) { status = "Garmin watch: none paired in Garmin Connect."; return }
        for (w in watches) {
            try {
                c.registerForAppEvents(w, widget) { _, _, message, result ->
                    if (result == ConnectIQ.IQMessageStatus.SUCCESS) receive(message)
                }
            } catch (e: Exception) { /* that watch can't run the widget */ }
        }
        if (status.isEmpty()) status = "Garmin watch: waiting for the Enclave widget."
    }

    /** One message from the widget (the SDK passes the transmitted dictionary as an item). */
    fun receive(message: List<Any?>?) {
        for (item in message.orEmpty()) when (val r = WatchMessage.parse(item)) {
            is WatchParse.Ok -> {
                waiting = WatchMessage.merge(waiting, r.days)
                status = "Garmin watch: ${r.days.size} ${if (r.days.size == 1) "day" else "days"} received at ${now()}."
            }
            is WatchParse.Bad -> status = "Garmin watch: ${r.message}"
        }
    }

    /** Sends the waiting days to the paired laptop. True when the laptop has them. */
    suspend fun forward(onUnpaired: () -> Unit): Boolean {
        val link = PhoneSession.link ?: return false
        val token = PhoneSession.token ?: return false
        val days = waiting
        if (days.isEmpty()) return true
        val result = withContext(Dispatchers.IO) {
            LaptopLink.health(link, token).sendJson(WatchMessage.json(days))
        }
        if (result is SendResult.Sent) {
            waiting = waiting.filter { w -> days.none { it === w } }    // keep days that came in meanwhile
            status = "Garmin watch: sent to the laptop at ${now()}."
            return true
        }
        if (result is SendResult.NotPaired) onUnpaired()
        status = "Garmin watch: not sent yet. ${result.message}"
        return false
    }

    /** When the app closes: stop listening (the pairing ends then too). */
    fun stop(context: Context) {
        val c = ciq ?: return
        ciq = null
        try { c.unregisterAllForEvents(); c.shutdown(context.applicationContext) } catch (e: Exception) { }
    }
}

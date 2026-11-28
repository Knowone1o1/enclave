package org.enclave.collector

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.time.LocalTime
import java.time.format.DateTimeFormatter

/** Shares the phone's calendar with the paired laptop: right after pairing, then every
 *  15 minutes while the app is open, and from Settings → Share now. In memory only. */
object CalendarSync {
    const val EVERY_MS = 15 * 60_000L
    var status by mutableStateOf("")
    var busy by mutableStateOf(false)
    var allowedTick by mutableStateOf(0)      // bumped after the permission answer

    suspend fun share(reader: CalendarReader, onLost: () -> Unit) {
        val link = PhoneSession.link
        val token = PhoneSession.token
        if (link == null || token == null || busy) return
        busy = true
        val result = try {
            withContext(Dispatchers.IO) { LaptopLink.calendar(link, token).send(reader.read()) }
        } catch (e: SecurityException) {
            null
        }
        busy = false
        if (result is CalendarResult.NotPaired) onLost()
        status = (result?.message ?: "Calendar access was turned off. Allow it under Settings → Calendar.") +
            (if (result is CalendarResult.Sent) " (" + LocalTime.now().format(DateTimeFormatter.ofPattern("HH:mm")) + ")" else "")
    }
}

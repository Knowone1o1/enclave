package org.enclave.collector

// "Share my calendar with the laptop" (backlog task 60). Plain Kotlin + java.* only, so it is
// unit-tested against a fake server like HealthSend. Laptop side: keystone/phone_calendar.py:
//   POST /api/phone/calendar  {"events": [...]}  with  Authorization: Bearer <token>
//   -> 200 {"events": 12}   kept encrypted in the laptop's vault, read-only for Enclave
//   -> 400 no events list · 401 not paired · 409 Enclave is locked
// Only titles and times leave the phone: no places, notes or guests.

import java.io.IOException
import java.net.HttpURLConnection

/** One event as the phone shows it. Times are local, "2026-11-25T09:00". */
data class CalEvent(
    val id: String,
    val title: String,
    val start: String,
    val end: String,
    val allDay: Boolean = false,
    val calendar: String = "",
)

object CalendarJson {
    const val MAX_EVENTS = 300

    /** {"source": "enclave-android", "version": 1, "events": [...]} sorted by start. */
    fun build(events: List<CalEvent>): String {
        val parts = events.sortedBy { it.start }.take(MAX_EVENTS).map { e ->
            val f = mutableListOf(
                "\"id\": ${ExportJson.str(e.id)}",
                "\"title\": ${ExportJson.str(e.title.take(200))}",
                "\"start\": ${ExportJson.str(e.start)}",
                "\"end\": ${ExportJson.str(e.end)}",
            )
            if (e.allDay) f += "\"all_day\": true"
            if (e.calendar.isNotEmpty()) f += "\"calendar\": ${ExportJson.str(e.calendar.take(60))}"
            "{" + f.joinToString(", ") + "}"
        }
        return "{\"source\": \"enclave-android\", \"version\": 1, \"events\": [" + parts.joinToString(", ") + "]}"
    }
}

/** What happened, with a sentence the screen can show as-is. */
sealed class CalendarResult(val message: String) {
    class Sent(val events: Int) : CalendarResult(
        "Shared $events ${if (events == 1) "event" else "events"} from your phone's calendar with the laptop.")
    class NotPaired : CalendarResult("The laptop doesn't know this phone any more. Pair again.")
    class Locked : CalendarResult("Enclave is locked — plug in your key.")
    class Refused : CalendarResult("The laptop couldn't use the calendar.")
    class Unreachable : CalendarResult(LOCKED_OR_AWAY)
}

class CalendarSend(private val token: String, private val open: (String) -> HttpURLConnection) {
    /** Blocking: call it off the main thread. */
    fun send(events: List<CalEvent>): CalendarResult {
        val conn = try { open("/api/phone/calendar") } catch (e: IOException) { return CalendarResult.Unreachable() }
        return try {
            conn.requestMethod = "POST"
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/json")
            conn.setRequestProperty("Authorization", "Bearer $token")
            conn.outputStream.use { it.write(CalendarJson.build(events).toByteArray()) }
            when (conn.responseCode) {
                200 -> {
                    val body = conn.inputStream.use { it.readBytes().decodeToString() }
                    val n = ((MiniJson.parse(body) as? Map<*, *>)?.get("events") as? Number)?.toInt()
                    CalendarResult.Sent(n ?: events.size)
                }
                401 -> CalendarResult.NotPaired()
                409 -> CalendarResult.Locked()
                else -> CalendarResult.Refused()
            }
        } catch (e: IOException) {
            CalendarResult.Unreachable()
        } catch (e: IllegalArgumentException) {
            CalendarResult.Refused()
        } finally {
            conn.disconnect()
        }
    }
}

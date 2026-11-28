package org.enclave.collector

import android.Manifest
import android.content.ContentUris
import android.content.Context
import android.content.pm.PackageManager
import android.provider.CalendarContract
import java.time.Duration
import java.time.Instant
import java.time.LocalDateTime
import java.time.ZoneId
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter

/** Reads the phone's own calendar (every account on it) from yesterday to two weeks ahead.
 *  Read-only, titles and times only: no places, notes or guests. Declined and cancelled
 *  events are left out. Nothing is saved on the phone. */
class CalendarReader(private val context: Context) {
    companion object {
        const val PERMISSION = Manifest.permission.READ_CALENDAR
        const val DAYS_BACK = 1L
        const val DAYS_AHEAD = 14L
        private val FMT: DateTimeFormatter = DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm")
    }

    fun allowed(): Boolean = context.checkSelfPermission(PERMISSION) == PackageManager.PERMISSION_GRANTED

    fun read(): List<CalEvent> {
        if (!allowed()) return emptyList()
        val now = Instant.now()
        val begin = now.minus(Duration.ofDays(DAYS_BACK)).toEpochMilli()
        val end = now.plus(Duration.ofDays(DAYS_AHEAD)).toEpochMilli()
        val uri = CalendarContract.Instances.CONTENT_URI.buildUpon().also {
            ContentUris.appendId(it, begin)
            ContentUris.appendId(it, end)
        }.build()
        val cols = arrayOf(
            CalendarContract.Instances.EVENT_ID,
            CalendarContract.Instances.BEGIN,
            CalendarContract.Instances.END,
            CalendarContract.Instances.TITLE,
            CalendarContract.Instances.ALL_DAY,
            CalendarContract.Instances.CALENDAR_DISPLAY_NAME,
            CalendarContract.Instances.STATUS,
            CalendarContract.Instances.SELF_ATTENDEE_STATUS,
        )
        val zone = ZoneId.systemDefault()
        val out = mutableListOf<CalEvent>()
        context.contentResolver.query(uri, cols, null, null, "${CalendarContract.Instances.BEGIN} ASC")?.use { c ->
            while (c.moveToNext() && out.size < CalendarJson.MAX_EVENTS) {
                if (c.getInt(6) == CalendarContract.Instances.STATUS_CANCELED) continue
                if (c.getInt(7) == CalendarContract.Attendees.ATTENDEE_STATUS_DECLINED) continue
                val allDay = c.getInt(4) == 1
                val tz = if (allDay) ZoneOffset.UTC else zone        // all-day times are UTC midnights
                val s = LocalDateTime.ofInstant(Instant.ofEpochMilli(c.getLong(1)), tz)
                var e = LocalDateTime.ofInstant(Instant.ofEpochMilli(c.getLong(2)), tz)
                if (allDay) e = e.minusMinutes(1)                   // ends 23:59 the day before
                out += CalEvent(
                    id = "${c.getLong(0)}-${c.getLong(1)}",
                    title = (c.getString(3) ?: "").ifBlank { "(no title)" },
                    start = s.format(FMT), end = e.format(FMT), allDay = allDay,
                    calendar = c.getString(5) ?: "",
                )
            }
        }
        return out
    }
}

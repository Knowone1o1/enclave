package org.enclave.collector

// Task 25c: the day summaries the Enclave watch widget sends (docs/GARMIN_WIDGET.md, version 1).
// Plain Kotlin, no Android or Garmin classes, so it is unit-tested on the build machine with the
// laptop's own sample files (tests/data/garmin_watch/). The Connect IQ SDK hands the watch's
// dictionary over as a java.util.Map; MiniJson gives the same shape for the sample files.
// Same checks as keystone/garmin_watch.py: a bad value is dropped, never guessed.

/** One watch day: its date plus the numbers the watch could read (names as in the format). */
data class WatchDay(val date: String, val numbers: Map<String, Double> = emptyMap(), val workoutType: String? = null)

/** What came out of one watch message, with a sentence the screen can show for a bad one. */
sealed class WatchParse {
    class Ok(val days: List<WatchDay>) : WatchParse()
    class Bad(val message: String) : WatchParse()
}

object WatchMessage {
    const val APP_ID = "6ebbb0bdb5ab4a1eb49d0d0045e0c3d5"   // the widget's id in watch/manifest.xml
    const val SOURCE = "garmin-watch"
    const val VERSION = 1                                     // the newest format this app reads
    const val MAX_DAYS = 14

    /** field -> highest sensible value (the lowest is always 0), as in keystone/garmin_watch.py */
    val NUMBERS = linkedMapOf(
        "resting_hr" to 250.0, "steps" to 200_000.0, "stress_avg" to 100.0,
        "body_battery_low" to 100.0, "body_battery_high" to 100.0,
        "vigorous_min" to 1440.0, "moderate_min" to 1440.0,
        "workout_min" to 1440.0, "workout_km" to 1000.0, "workout_hr" to 250.0,
    )

    fun parse(message: Any?): WatchParse {
        val m = message as? Map<*, *> ?: return WatchParse.Bad("That message is not from the Enclave watch widget.")
        if (m["source"] != SOURCE) return WatchParse.Bad("That message is not from the Enclave watch widget.")
        val version = (m["version"] as? Number)?.toDouble()
        if (version == null || version != Math.floor(version) || version < 1)
            return WatchParse.Bad("The watch sent no format version, so nothing was sent on.")
        if (version > VERSION)
            return WatchParse.Bad("The watch sent format version ${version.toInt()}, but this app reads up to " +
                "version $VERSION. Update the Enclave phone app.")
        val items = m["days"] as? List<*>
        if (items.isNullOrEmpty()) return WatchParse.Bad("The watch sent no days.")
        val days = linkedMapOf<String, WatchDay>()
        for (item in items.take(MAX_DAYS)) {
            val d = item as? Map<*, *> ?: continue
            val date = date(d["date"]) ?: continue
            val old = days[date] ?: WatchDay(date)              // the same date twice: later values win
            val nums = old.numbers.toMutableMap()
            for ((key, top) in NUMBERS) {
                val x = (d[key] as? Number)?.toDouble() ?: continue
                if (x.isFinite() && x >= 0 && x <= top) nums[key] = x
            }
            val type = (d["workout_type"] as? String)?.trim()?.takeIf { it.isNotEmpty() }?.take(40)
            days[date] = WatchDay(date, nums, type ?: old.workoutType)
        }
        if (days.isEmpty()) return WatchParse.Bad("The watch sent no day with a valid date.")
        return WatchParse.Ok(days.values.sortedBy { it.date })
    }

    /** Days waiting for the laptop plus newly received ones: one per date (the new one wins),
     *  at most the newest [MAX_DAYS], oldest first. */
    fun merge(waiting: List<WatchDay>, received: List<WatchDay>): List<WatchDay> {
        val byDate = linkedMapOf<String, WatchDay>()
        for (d in waiting + received) byDate[d.date] = d
        return byDate.values.sortedBy { it.date }.takeLast(MAX_DAYS)
    }

    /** The body for the laptop's POST /api/phone/health: the watch format, only checked fields. */
    fun json(days: List<WatchDay>): String {
        val parts = days.sortedBy { it.date }.map { d ->
            val f = mutableListOf("\"date\": ${ExportJson.str(d.date)}")
            for (key in NUMBERS.keys) d.numbers[key]?.let { f += "\"$key\": ${number(it)}" }
            d.workoutType?.let { f += "\"workout_type\": ${ExportJson.str(it)}" }
            "{" + f.joinToString(", ") + "}"
        }
        return "{\"source\": \"$SOURCE\", \"version\": $VERSION, \"days\": [" + parts.joinToString(", ") + "]}"
    }

    private fun number(x: Double): String =
        if (x == Math.floor(x) && x < 1e15) x.toLong().toString() else x.toString()

    private fun date(v: Any?): String? {
        if (v !is String || v.length != 10) return null
        return try { java.time.LocalDate.parse(v).toString() } catch (e: java.time.format.DateTimeParseException) { null }
    }
}

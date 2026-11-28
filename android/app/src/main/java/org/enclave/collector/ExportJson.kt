package org.enclave.collector

// Plain Kotlin, no Android classes, so it is unit-tested on the build machine.
// The output is the file Enclave reads: keystone/health.py -> parse_enclave_json.

/** One day's numbers. Null = the phone had no value for it (left out of the JSON). */
data class Day(
    val date: String,                      // "2026-11-21"; sleep is dated by the morning you woke up
    val sleepHours: Double? = null,
    val steps: Long? = null,
    val restingHr: Long? = null,
    val workoutType: String? = null,       // "running", "biking", ...
    val workoutMin: Long? = null,
    val screenTime: Map<String, Long> = emptyMap(),   // app name -> minutes
)

/** Minutes asleep from sleep sessions. Overlapping sessions (two apps writing the same night
 *  to Health Connect) are joined first, so one night is never counted twice. */
fun sleepMinutes(sessions: List<Pair<java.time.Instant, java.time.Instant>>): Long {
    var total = 0L
    var start: java.time.Instant? = null
    var end: java.time.Instant? = null
    for ((s, e) in sessions.filter { it.second > it.first }.sortedBy { it.first }) {
        if (end != null && s <= end) {
            if (e > end) end = e                 // overlaps the current block: stretch it
        } else {
            if (start != null) total += java.time.Duration.between(start, end).toMinutes()
            start = s; end = e                   // a new, separate block (e.g. a nap)
        }
    }
    if (start != null) total += java.time.Duration.between(start, end).toMinutes()
    return total
}

object ExportJson {
    /** File name the key's inbox recognises: it must start with "enclave" and end with ".json". */
    fun fileName(today: String) = "enclave-$today.json"

    /** {"source": "enclave-android", "version": 1, "days": [...]} with days oldest first. */
    fun build(days: List<Day>): String {
        val parts = days.sortedBy { it.date }.map { day(it) }
        return "{\"source\": \"enclave-android\", \"version\": 1, \"days\": [" +
            parts.joinToString(", ") + "]}"
    }

    private fun day(d: Day): String {
        val f = mutableListOf("\"date\": ${str(d.date)}")
        d.sleepHours?.let { f += "\"sleep_hours\": ${"%.2f".format(java.util.Locale.ROOT, it)}" }
        d.steps?.let { f += "\"steps\": $it" }
        d.restingHr?.let { f += "\"resting_hr\": $it" }
        d.workoutType?.let { f += "\"workout_type\": ${str(it)}" }
        d.workoutMin?.let { f += "\"workout_min\": $it" }
        val apps = d.screenTime.filterValues { it > 0 }.entries.sortedByDescending { it.value }
        if (apps.isNotEmpty()) {
            f += "\"screen_time\": {" + apps.joinToString(", ") { "${str(it.key)}: ${it.value}" } + "}"
        }
        return "{" + f.joinToString(", ") + "}"
    }

    /** A JSON string: quotes, backslashes and control characters escaped. */
    fun str(s: String): String {
        val b = StringBuilder("\"")
        for (c in s) when {
            c == '"' -> b.append("\\\"")
            c == '\\' -> b.append("\\\\")
            c < ' ' -> b.append("\\u%04x".format(c.code))
            else -> b.append(c)
        }
        return b.append('"').toString()
    }
}

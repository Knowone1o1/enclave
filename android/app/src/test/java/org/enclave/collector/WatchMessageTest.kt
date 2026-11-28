package org.enclave.collector

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/** Task 25c: the watch widget's message, read with the laptop's own sample files (task 25a). */
class WatchMessageTest {
    // Gradle runs unit tests from android/app, so the repo's tests/ folder is two levels up.
    private fun sample(name: String): Any? =
        MiniJson.parse(File("../../tests/data/garmin_watch/$name").readText())

    private fun ok(message: Any?): List<WatchDay> {
        val r = WatchMessage.parse(message)
        assertTrue("expected Ok, got ${(r as? WatchParse.Bad)?.message}", r is WatchParse.Ok)
        return (r as WatchParse.Ok).days
    }

    @Test
    fun fullDay() {
        val days = ok(sample("garmin_watch_20261125_081200.json"))
        assertEquals(listOf("2026-11-24", "2026-11-25"), days.map { it.date })
        val d = days[0]
        assertEquals(11234.0, d.numbers["steps"])
        assertEquals(22.0, d.numbers["body_battery_low"])
        assertEquals(8.2, d.numbers["workout_km"])
        assertEquals("running", d.workoutType)
        assertNull(days[1].numbers["workout_min"])          // left out by the watch: stays out
    }

    @Test
    fun missingAndBadFieldsAreDroppedNotGuessed() {
        val days = ok(sample("garmin_watch_20261125_093000_missing.json"))
        assertEquals(1, days.size)                          // "not-a-date" and no date: skipped
        assertEquals(mapOf("steps" to 2400.0), days[0].numbers)   // null, "n/a", -1, 5000 min: dropped
    }

    @Test
    fun newerVersionIsRefusedWithAReason() {
        val r = WatchMessage.parse(sample("garmin_watch_20261125_100000_v2.json"))
        assertTrue(r is WatchParse.Bad)
        assertTrue((r as WatchParse.Bad).message.contains("version 2"))
    }

    @Test
    fun notFromTheWidget() {
        assertTrue(WatchMessage.parse(null) is WatchParse.Bad)
        assertTrue(WatchMessage.parse("hello") is WatchParse.Bad)
        assertTrue(WatchMessage.parse(mapOf("source" to "enclave-android", "version" to 1)) is WatchParse.Bad)
        assertTrue(WatchMessage.parse(mapOf("source" to "garmin-watch", "days" to listOf<Any>())) is WatchParse.Bad)
        assertTrue(WatchMessage.parse(mapOf("source" to "garmin-watch", "version" to 1, "days" to listOf<Any>())) is WatchParse.Bad)
    }

    @Test
    fun sdkShapeWithIntegersWorks() {
        // What the Connect IQ SDK gives: java maps with Integer/Float values instead of Doubles.
        val msg = hashMapOf<Any, Any>("source" to "garmin-watch", "version" to 1, "days" to arrayListOf(
            hashMapOf<Any, Any>("date" to "2026-11-25", "steps" to 8123, "workout_km" to 3.5f, "resting_hr" to 52)))
        val d = ok(msg).single()
        assertEquals(8123.0, d.numbers["steps"])
        assertEquals(3.5, d.numbers["workout_km"])
    }

    @Test
    fun mergeKeepsOneDayPerDateNewestWins() {
        val a = WatchDay("2026-11-24", mapOf("steps" to 100.0))
        val b = WatchDay("2026-11-25", mapOf("steps" to 200.0))
        val b2 = WatchDay("2026-11-25", mapOf("steps" to 900.0))
        assertEquals(listOf(a, b2), WatchMessage.merge(listOf(b, a), listOf(b2)))
        val many = (1..20).map { WatchDay("2026-11-%02d".format(it)) }
        val kept = WatchMessage.merge(many, emptyList())
        assertEquals(WatchMessage.MAX_DAYS, kept.size)
        assertEquals("2026-11-20", kept.last().date)
    }

    @Test
    fun jsonForTheLaptopRoundTrips() {
        val days = ok(sample("garmin_watch_20261125_081200.json"))
        val body = WatchMessage.json(days)
        assertTrue(body.startsWith("{\"source\": \"garmin-watch\", \"version\": 1, \"days\": ["))
        assertTrue(body.contains("\"steps\": 11234,"))        // whole numbers stay whole
        assertTrue(body.contains("\"workout_km\": 8.2"))
        val again = ok(MiniJson.parse(body))
        assertEquals(days, again)
    }
}

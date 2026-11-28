package org.enclave.collector

import org.junit.Assert.assertEquals
import org.junit.Test
import java.time.Instant

class ExportJsonTest {
    @Test
    fun fullDay() {
        val json = ExportJson.build(listOf(
            Day("2026-11-21", sleepHours = 6.4, steps = 8123, restingHr = 52,
                workoutType = "running", workoutMin = 42,
                screenTime = mapOf("YouTube" to 30L, "Instagram" to 74L, "Clock" to 0L)),
        ))
        assertEquals(
            "{\"source\": \"enclave-android\", \"version\": 1, \"days\": [{\"date\": \"2026-11-21\", " +
                "\"sleep_hours\": 6.40, \"steps\": 8123, \"resting_hr\": 52, \"workout_type\": \"running\", " +
                "\"workout_min\": 42, \"screen_time\": {\"Instagram\": 74, \"YouTube\": 30}}]}",
            json)
    }

    @Test
    fun missingValuesAreLeftOutAndDaysSorted() {
        val json = ExportJson.build(listOf(Day("2026-11-22", steps = 10), Day("2026-11-20")))
        assertEquals(
            "{\"source\": \"enclave-android\", \"version\": 1, \"days\": " +
                "[{\"date\": \"2026-11-20\"}, {\"date\": \"2026-11-22\", \"steps\": 10}]}",
            json)
    }

    @Test
    fun appNamesAreEscaped() {
        assertEquals("\"a\\\"b\\\\c\\u000a\"", ExportJson.str("a\"b\\c\n"))
    }

    @Test
    fun fileNameMatchesTheInbox() {
        assertEquals("enclave-2026-11-23.json", ExportJson.fileName("2026-11-23"))
    }

    private fun t(s: String) = Instant.parse(s)

    @Test
    fun sameNightFromTwoAppsCountsOnce() {
        val night = t("2026-11-20T23:00:00Z") to t("2026-11-21T06:00:00Z")
        assertEquals(420L, sleepMinutes(listOf(night, night)))
    }

    @Test
    fun napIsAddedToTheNight() {
        val night = t("2026-11-20T23:00:00Z") to t("2026-11-21T06:00:00Z")
        val nap = t("2026-11-21T14:00:00Z") to t("2026-11-21T14:30:00Z")
        assertEquals(450L, sleepMinutes(listOf(nap, night)))
    }

    @Test
    fun partlyOverlappingSessionsAreJoined() {
        val a = t("2026-11-20T23:00:00Z") to t("2026-11-21T05:00:00Z")
        val b = t("2026-11-21T04:00:00Z") to t("2026-11-21T06:00:00Z")
        assertEquals(420L, sleepMinutes(listOf(b, a)))
        assertEquals(0L, sleepMinutes(emptyList()))
    }
}

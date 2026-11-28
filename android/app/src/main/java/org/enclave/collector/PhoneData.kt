package org.enclave.collector

import android.app.usage.UsageStatsManager
import android.content.Context
import android.content.pm.PackageManager
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.permission.HealthPermission
import androidx.health.connect.client.records.ExerciseSessionRecord
import androidx.health.connect.client.records.RestingHeartRateRecord
import androidx.health.connect.client.records.SleepSessionRecord
import androidx.health.connect.client.records.StepsRecord
import androidx.health.connect.client.request.AggregateRequest
import androidx.health.connect.client.request.ReadRecordsRequest
import androidx.health.connect.client.time.TimeRangeFilter
import java.time.Duration
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId

/** Reads the last DAYS days from Health Connect and from Android's screen-time counters.
 *  Read-only: nothing is written to Health Connect, nothing leaves the phone from here. */
class PhoneData(private val context: Context) {
    companion object {
        const val DAYS = 7L
        val HEALTH_PERMISSIONS = setOf(
            HealthPermission.getReadPermission(SleepSessionRecord::class),
            HealthPermission.getReadPermission(StepsRecord::class),
            HealthPermission.getReadPermission(RestingHeartRateRecord::class),
            HealthPermission.getReadPermission(ExerciseSessionRecord::class),
        )
        private val EXERCISE_NAMES = mapOf(
            ExerciseSessionRecord.EXERCISE_TYPE_RUNNING to "running",
            ExerciseSessionRecord.EXERCISE_TYPE_WALKING to "walking",
            ExerciseSessionRecord.EXERCISE_TYPE_BIKING to "biking",
            ExerciseSessionRecord.EXERCISE_TYPE_SWIMMING_POOL to "swimming",
            ExerciseSessionRecord.EXERCISE_TYPE_SWIMMING_OPEN_WATER to "swimming",
            ExerciseSessionRecord.EXERCISE_TYPE_HIKING to "hiking",
            ExerciseSessionRecord.EXERCISE_TYPE_STRENGTH_TRAINING to "strength",
            ExerciseSessionRecord.EXERCISE_TYPE_YOGA to "yoga",
        )
    }

    private val zone = ZoneId.systemDefault()
    private val today = LocalDate.now(zone)
    private val dates = (DAYS - 1 downTo 0).map { today.minusDays(it) }

    fun healthConnectAvailable() =
        HealthConnectClient.getSdkStatus(context) == HealthConnectClient.SDK_AVAILABLE

    suspend fun grantedHealthPermissions(): Set<String> =
        HealthConnectClient.getOrCreate(context).permissionController.getGrantedPermissions()

    /** One Day per date; values the user did not allow (or the phone lacks) stay null. */
    suspend fun read(): List<Day> {
        val health = if (healthConnectAvailable()) readHealth() else emptyMap()
        val screen = readScreenTime()
        return dates.map { d ->
            (health[d] ?: Day(d.toString())).copy(screenTime = screen[d] ?: emptyMap())
        }
    }

    private suspend fun readHealth(): Map<LocalDate, Day> {
        val client = HealthConnectClient.getOrCreate(context)
        val granted = client.permissionController.getGrantedPermissions()
        fun allowed(p: String) = p in granted
        val start = dates.first().atStartOfDay(zone).toInstant()
        val end = Instant.now()
        val range = TimeRangeFilter.between(start, end)
        val days = dates.associateWith { Day(it.toString()) }.toMutableMap()
        fun day(t: Instant) = t.atZone(zone).toLocalDate()

        if (allowed(HealthPermission.getReadPermission(SleepSessionRecord::class))) {
            val sleep = client.readRecords(ReadRecordsRequest(SleepSessionRecord::class, range)).records
            // Dated by the morning the night ended, like the Garmin import.
            sleep.groupBy { day(it.endTime) }.forEach { (d, nights) ->
                val hours = sleepMinutes(nights.map { it.startTime to it.endTime }) / 60.0
                days[d]?.let { days[d] = it.copy(sleepHours = hours) }
            }
        }
        if (allowed(HealthPermission.getReadPermission(StepsRecord::class))) {
            for (d in dates) {
                val dayRange = TimeRangeFilter.between(d.atStartOfDay(zone).toInstant(),
                    d.plusDays(1).atStartOfDay(zone).toInstant())
                val steps = client.aggregate(AggregateRequest(setOf(StepsRecord.COUNT_TOTAL), dayRange))
                steps[StepsRecord.COUNT_TOTAL]?.let { days[d] = days.getValue(d).copy(steps = it) }
            }
        }
        if (allowed(HealthPermission.getReadPermission(RestingHeartRateRecord::class))) {
            val hr = client.readRecords(ReadRecordsRequest(RestingHeartRateRecord::class, range)).records
            hr.groupBy { day(it.time) }.forEach { (d, rs) ->
                days[d]?.let { days[d] = it.copy(restingHr = rs.maxBy { r -> r.time }.beatsPerMinute) }
            }
        }
        if (allowed(HealthPermission.getReadPermission(ExerciseSessionRecord::class))) {
            val ex = client.readRecords(ReadRecordsRequest(ExerciseSessionRecord::class, range)).records
            ex.groupBy { day(it.startTime) }.forEach { (d, sessions) ->
                val longest = sessions.maxBy { Duration.between(it.startTime, it.endTime) }
                days[d]?.let {
                    days[d] = it.copy(
                        workoutType = EXERCISE_NAMES[longest.exerciseType] ?: "workout",
                        workoutMin = Duration.between(longest.startTime, longest.endTime).toMinutes())
                }
            }
        }
        return days
    }

    /** Minutes in the foreground per app per day. Empty until "Usage access" is turned on. */
    fun readScreenTime(): Map<LocalDate, Map<String, Long>> {
        val usm = context.getSystemService(UsageStatsManager::class.java) ?: return emptyMap()
        val pm = context.packageManager
        return dates.associateWith { d ->
            val from = d.atStartOfDay(zone).toInstant().toEpochMilli()
            val to = d.plusDays(1).atStartOfDay(zone).toInstant().toEpochMilli()
            usm.queryAndAggregateUsageStats(from, to).values
                .filter { it.packageName != context.packageName }
                .groupBy { label(pm, it.packageName) }
                .mapValues { (_, s) -> s.sumOf { it.totalTimeInForeground } / 60_000 }
                .filterValues { it > 0 }
        }
    }

    fun hasUsageAccess(): Boolean {
        val now = System.currentTimeMillis()
        val usm = context.getSystemService(UsageStatsManager::class.java) ?: return false
        return usm.queryAndAggregateUsageStats(now - 86_400_000, now).isNotEmpty()
    }

    private fun label(pm: PackageManager, pkg: String): String = try {
        pm.getApplicationLabel(pm.getApplicationInfo(pkg, 0)).toString()
    } catch (e: PackageManager.NameNotFoundException) {
        pkg
    }
}

package org.enclave.collector

import kotlinx.coroutines.delay

// Task 66: the phone buzzes for a new idea. Plain Kotlin (no Android classes), so it is
// unit-tested against a fake laptop in IdeaAlertsTest. The notification itself is IdeaNotice.kt.

/**
 * Which ideas make the phone buzz. An idea id the app hasn't seen yet -> buzz once; the same id
 * again -> nothing. Ideas that are already done never buzz. The seen ids live in memory only and
 * are forgotten on unpair, lock, or when the app closes. Nothing is saved on the phone.
 */
class IdeaAlerts {
    private val seen = HashSet<String>()

    /** The ideas in this list that should buzz now (each one only the first time it is seen). */
    @Synchronized
    fun fresh(ideas: List<Idea>): List<Idea> = ideas.filter { it.done.isEmpty() && seen.add(it.id) }

    @Synchronized
    fun forget() = seen.clear()

    companion object {
        const val EVERY_MS = 60_000L
    }
}

/**
 * The check while paired: ask the laptop for its ideas, buzz once per new one, wait a minute,
 * again. It stops (and returns why) when the laptop no longer knows this phone or is locked
 * (locking ends the pairing on the laptop). A laptop that is only out of reach or busy is
 * simply tried again next minute.
 */
suspend fun watchIdeas(
    fetch: suspend () -> IdeasEnd,
    alerts: IdeaAlerts,
    notify: (Idea) -> Unit,
    wait: suspend () -> Unit = { delay(IdeaAlerts.EVERY_MS) },
): IdeasEnd {
    while (true) {
        when (val end = fetch()) {
            is IdeasEnd.Got -> alerts.fresh(end.ideas).forEach(notify)
            is IdeasEnd.NotPaired, is IdeasEnd.Locked -> { alerts.forget(); return end }
            else -> Unit
        }
        wait()
    }
}

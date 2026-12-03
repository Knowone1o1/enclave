package org.enclave.collector

// Phone "For you" ideas and Allow cards (backlog task 51b, P3b). Plain Kotlin + java.* only, so
// it is unit-tested against a fake server like PhoneChat. Laptop side: keystone/phone_link.py:
//   GET  /api/phone/ideas                       -> {"ready": true, "suggestions": [{id, kind, text, tool?, ask?, done?}],
//                                                   "done_for_you": [{at, line, rule, ok, ...}]}  (task 55)
//   POST /api/phone/do {"id"}                   -> NDJSON: {"type":"approve",...} ... {"type":"done","ok":true,"result":"..."}
//   POST /api/phone/approve {"id","ok","picks","pin"} -> 200 {"ok": true} · 401 {"error":"Wrong PIN..."} · 429 too many
// The phone never decides whether something may run: it only shows the laptop's own card and
// sends Allow / Don't allow. Nothing here is saved on the phone.

import java.io.IOException
import java.net.HttpURLConnection
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.format.DateTimeFormatter
import java.util.Locale

/** One "For you" idea. `canDo` = it has a ready action and hasn't been done yet. */
data class Idea(val id: String, val label: String, val text: String, val canDo: Boolean, val done: String)

private val KIND_LABELS = mapOf(
    "short_sleep" to "Sleep", "short_sleep_tomorrow" to "Sleep", "clash" to "Calendar", "deadline" to "Deadline", "prep" to "Prep",
    "focus" to "Focus", "dinner" to "Dinner", "recovery" to "Recovery", "break" to "Break",
    "late_night" to "Late night", "activity_setup" to "Laptop", "wind_down" to "Wind down",
)

fun ideaFrom(s: Map<*, *>): Idea? {
    val id = s["id"] as? String ?: return null
    val text = (s["text"] as? String)?.takeIf { it.isNotBlank() } ?: s["fact"] as? String ?: ""
    val done = when (val d = s["done"]) { null, false -> ""; is String -> d.take(60); else -> "Done" }
    return Idea(id, KIND_LABELS[s["kind"]] ?: "Idea", text, s["tool"] is Map<*, *> && done.isEmpty(), done)
}

/**
 * One "Done for you" line (task 55): a standing rule that ran today without asking.
 * `text` is the laptop's own sentence (`rules.run_line`), `at` is "08:00", `ok` = false if it failed.
 */
data class DoneLine(val at: String, val text: String, val ok: Boolean)

fun doneFrom(d: Map<*, *>): DoneLine? {
    val text = (d["line"] as? String)?.takeIf { it.isNotBlank() } ?: (d["result"] as? String)?.takeIf { it.isNotBlank() } ?: return null
    val at = (d["at"] as? String)?.substringAfter('T', "")?.take(5).orEmpty()
    return DoneLine(at, text, d["ok"] != false)
}

/** "today at 07:00", "tomorrow at 10:00", "Wed 26 Nov at 09:00" — like the laptop window. */
fun whenText(iso: Any?, today: LocalDate = LocalDate.now()): String {
    val s = iso as? String ?: return ""
    val t = try { LocalDateTime.parse(s.take(16)) } catch (e: Exception) { return s }
    val day = when (t.toLocalDate().toEpochDay() - today.toEpochDay()) {
        0L -> "today"; 1L -> "tomorrow"; -1L -> "yesterday"
        else -> t.format(DateTimeFormatter.ofPattern("EEE d MMM", Locale.ENGLISH))
    }
    return "$day at " + t.format(DateTimeFormatter.ofPattern("HH:mm"))
}

/** One plain sentence for a change, same words as the laptop's approval card, or null. */
fun describeCall(tool: String, args: Map<*, *>, today: LocalDate = LocalDate.now()): String? {
    fun q(k: String) = "“${args[k]?.let { if (it is Double && it % 1.0 == 0.0) it.toLong() else it } ?: ""}”"
    val mins = (args["duration_minutes"] as? Double)?.toLong()
    return when (tool) {
        "add_event" -> "Add ${q("title")} ${whenText(args["start"], today)}" + (mins?.let { " for $it min" } ?: "") + "."
        "move_event" -> "Move ${q("title_or_id")} to ${whenText(args["new_start"], today)}."
        "change_event" -> "Change ${q("title_or_id")}" + (if (args["new_title"] != null) " to ${q("new_title")}" else "") +
            (mins?.let { ", $it min" } ?: "") + "."
        "delete_event" -> "Delete ${q("title_or_id")} from your calendar."
        "set_activity" -> when (args["on"]) {
            false -> "Stop noticing your work and breaks."
            true -> "Notice your work and breaks: app minutes only, kept on your key."
            else -> "Change how Enclave notices your work and breaks."
        }
        "name_this_place" -> "Call this Wi-Fi network ${q("label")}."
        "write_file" -> "Save the file ${q("path")}."
        else -> null
    }
}

private val TOOL_NAMES = mapOf(
    "write_file" to "save a file", "add_event" to "add a calendar event", "move_event" to "move a calendar event",
    "change_event" to "change a calendar event", "delete_event" to "delete a calendar event",
    "set_activity" to "change laptop activity", "name_this_place" to "name this place",
)

/** One change on an Allow card. `pin` = Allow needs the PIN for this one. */
data class AllowItem(val text: String, val pin: Boolean)

/** The laptop's approval card, as the phone shows it. `list` = several changes with tick boxes (task 48). */
data class AllowCard(val id: String, val question: String, val items: List<AllowItem>, val list: Boolean) {
    /** Does Allow need the PIN, given which boxes are ticked? */
    fun needsPin(picks: List<Int>): Boolean = items.withIndex().any { (i, it) -> it.pin && (!list || i in picks) }

    companion object {
        private fun item(m: Map<*, *>, today: LocalDate): AllowItem {
            val tool = m["tool"] as? String ?: "?"
            val args = (m["args"] as? Map<*, *>).orEmpty().toMutableMap()
            (m["label"] as? String)?.let { args["title_or_id"] = it }   // the event's name, not its id
            val text = describeCall(tool, args, today) ?: "${TOOL_NAMES[tool] ?: tool}: $args"
            return AllowItem(text, m["pin"] == true)
        }

        /** Reads an {"type":"approve"} event; null if it isn't one. */
        fun from(ev: Map<String, Any?>, today: LocalDate = LocalDate.now()): AllowCard? {
            if (ev["type"] != "approve") return null
            val id = ev["id"] as? String ?: return null
            val many = ev["items"] as? List<*>
            if (many != null) {
                val items = many.filterIsInstance<Map<*, *>>().map { item(it, today) }
                return AllowCard(id, "Enclave wants to make ${items.size} changes. Untick any you don't want, then Allow.", items, true)
            }
            val tool = ev["tool"] as? String ?: "?"
            return AllowCard(id, "Enclave wants to ${TOOL_NAMES[tool] ?: tool}. Allow?", listOf(item(ev, today)), false)
        }
    }
}

/** How an Allow / Don't allow answer went. */
sealed class ApproveEnd(val message: String) {
    class Sent : ApproveEnd("")
    class WrongPin(why: String) : ApproveEnd(why)          // stay on the card, try again
    class TooManyTries(why: String) : ApproveEnd(why)      // the laptop refused the action
    class Gone : ApproveEnd("That question has expired on the laptop.")
    class NotPaired : ApproveEnd("The laptop doesn't know this phone anymore. Pair again.")
    class Unreachable : ApproveEnd(LOCKED_OR_AWAY)
}

sealed class IdeasEnd(val message: String) {
    class Got(val ready: Boolean, val ideas: List<Idea>, val doneForYou: List<DoneLine> = emptyList()) : IdeasEnd("")
    class NotPaired : IdeasEnd("The laptop doesn't know this phone anymore. Pair again.")
    class Locked(why: String) : IdeasEnd(why)               // 409 {"locked": true}: the pairing is over (task 66)
    class Refused(why: String) : IdeasEnd(why)
    class Unreachable : IdeasEnd(LOCKED_OR_AWAY)
}

/** Ideas, "Do it" and Allow / Don't allow. Blocking: call off the main thread. */
class PhoneIdeas(private val token: String, private val open: (String) -> HttpURLConnection) {
    private fun connect(path: String, body: String?): HttpURLConnection {
        val conn = open(path)
        conn.setRequestProperty("Authorization", "Bearer $token")
        if (body != null) {
            conn.requestMethod = "POST"
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/json")
            conn.outputStream.use { it.write(body.toByteArray()) }
        }
        return conn
    }

    private fun errorJson(conn: HttpURLConnection): Map<*, *>? = try {
        val body = conn.errorStream?.use { it.readBytes().decodeToString() }
        body?.let { MiniJson.parse(it) as? Map<*, *> }
    } catch (e: Exception) { null }

    private fun errorFrom(conn: HttpURLConnection): String? = errorJson(conn)?.get("error") as? String

    fun ideas(): IdeasEnd {
        val conn = try { connect("/api/phone/ideas", null) } catch (e: IOException) { return IdeasEnd.Unreachable() }
        return try {
            when (val code = conn.responseCode) {
                200 -> {
                    val out = MiniJson.parse(conn.inputStream.use { it.readBytes().decodeToString() }) as? Map<*, *>
                    val list = (out?.get("suggestions") as? List<*>).orEmpty().filterIsInstance<Map<*, *>>().mapNotNull(::ideaFrom)
                    val done = (out?.get("done_for_you") as? List<*>).orEmpty().filterIsInstance<Map<*, *>>().mapNotNull(::doneFrom)
                    IdeasEnd.Got(out?.get("ready") == true, list, done)
                }
                401 -> IdeasEnd.NotPaired()
                else -> {
                    val err = errorJson(conn)
                    val why = err?.get("error") as? String ?: "The laptop said no (HTTP $code)."
                    if (code == 409 && err?.get("locked") == true) IdeasEnd.Locked(why) else IdeasEnd.Refused(why)
                }
            }
        } catch (e: IOException) { IdeasEnd.Unreachable() } catch (e: IllegalArgumentException) {
            IdeasEnd.Refused("The laptop sent something the phone can't read.")
        } finally { conn.disconnect() }
    }

    /** "Do it" on an idea: streams the laptop's events (an approve card, then done). */
    fun doIt(id: String, onEvent: (Map<String, Any?>) -> Unit): ChatEnd {
        val conn = try { connect("/api/phone/do", "{\"id\": ${MiniJson.quote(id)}}") } catch (e: IOException) { return ChatEnd.Unreachable() }
        return try {
            when (val code = conn.responseCode) {
                200 -> { PhoneChat.readEvents(conn.inputStream, onEvent); ChatEnd.Finished() }
                401 -> ChatEnd.NotPaired()
                else -> ChatEnd.Refused(errorFrom(conn) ?: "The laptop said no (HTTP $code).")
            }
        } catch (e: IOException) { ChatEnd.Unreachable() } finally { conn.disconnect() }
    }

    /** Allow (with the ticked boxes and, if asked, the PIN) or Don't allow. */
    fun approve(card: AllowCard, ok: Boolean, picks: List<Int> = card.items.indices.toList(), pin: String? = null): ApproveEnd {
        val allow = ok && (!card.list || picks.isNotEmpty())   // nothing ticked = Don't allow
        val body = StringBuilder("{\"id\": ${MiniJson.quote(card.id)}, \"ok\": $allow")
        if (card.list) body.append(", \"picks\": [${picks.joinToString(", ")}]")
        if (allow && pin != null) body.append(", \"pin\": ${MiniJson.quote(pin)}")
        body.append("}")
        val conn = try { connect("/api/phone/approve", body.toString()) } catch (e: IOException) { return ApproveEnd.Unreachable() }
        return try {
            when (conn.responseCode) {
                200 -> ApproveEnd.Sent()
                401 -> errorFrom(conn).let { if (it == null || it == "Not paired.") ApproveEnd.NotPaired() else ApproveEnd.WrongPin(it) }
                429 -> ApproveEnd.TooManyTries(errorFrom(conn) ?: "Too many wrong PINs.")
                else -> ApproveEnd.Gone()
            }
        } catch (e: IOException) { ApproveEnd.Unreachable() } finally { conn.disconnect() }
    }
}

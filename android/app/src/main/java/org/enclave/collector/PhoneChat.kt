package org.enclave.collector

// Phone chat (backlog task 51a, P3a). Plain Kotlin + java.* only, so it is unit-tested on the
// build machine against a fake server. Laptop side: keystone/phone_link.py (task 50b):
//   POST /api/phone/chat {"text": "..."}  with  Authorization: Bearer <token>
//   -> 200, one JSON event per line (NDJSON), the same events as the laptop window:
//      {"type":"token","text":"Hel"}  {"type":"reset"}  {"type":"engine","note":"..."}
//      {"type":"approve",...}  {"type":"learned","facts":[...]}  {"type":"ideas"}
//      {"type":"done","reply":"...","mode":"chat","first":2.1,"secs":4.0,"wps":38,"engine":"on this laptop"}
//      {"type":"error","message":"..."}
//   -> 401 not paired, 409 busy or locked (with {"error": "..."}).
// Nothing here is saved on the phone: the conversation lives in memory while the app is open.

import java.io.IOException
import java.io.InputStream
import java.net.HttpURLConnection

/** Task 53: Lock, closing the laptop window, Eject or unplugging the key close the phone link,
 *  so "can't connect" almost always means "locked". Shown whenever the laptop can't be reached. */
const val LOCKED_OR_AWAY = "Enclave is locked — plug in your key. (Or this phone isn't on the laptop's Wi-Fi.)"

/** A very small JSON reader (objects, arrays, strings, numbers, true/false/null).
 *  Android's org.json isn't usable in plain unit tests, and the laptop's events are simple. */
object MiniJson {
    fun parse(text: String): Any? {
        val r = Reader(text)
        val v = r.value()
        r.space()
        if (r.i != text.length) throw IllegalArgumentException("Extra text after JSON")
        return v
    }

    private class Reader(val s: String) {
        var i = 0
        fun space() { while (i < s.length && s[i].isWhitespace()) i++ }
        fun value(): Any? {
            space()
            if (i >= s.length) throw IllegalArgumentException("Empty JSON")
            return when (s[i]) {
                '{' -> obj()
                '[' -> arr()
                '"' -> str()
                't' -> word("true", true)
                'f' -> word("false", false)
                'n' -> word("null", null)
                else -> num()
            }
        }
        fun word(w: String, v: Any?): Any? {
            if (!s.startsWith(w, i)) throw IllegalArgumentException("Bad JSON at $i")
            i += w.length
            return v
        }
        fun num(): Double {
            val start = i
            while (i < s.length && (s[i].isDigit() || s[i] in "+-.eE")) i++
            return s.substring(start, i).toDoubleOrNull() ?: throw IllegalArgumentException("Bad number at $start")
        }
        fun str(): String {
            i++                                   // opening quote
            val out = StringBuilder()
            while (true) {
                if (i >= s.length) throw IllegalArgumentException("Unfinished string")
                val c = s[i++]
                when (c) {
                    '"' -> return out.toString()
                    '\\' -> {
                        if (i >= s.length) throw IllegalArgumentException("Unfinished string")
                        when (val e = s[i++]) {
                            'n' -> out.append('\n'); 't' -> out.append('\t'); 'r' -> out.append('\r')
                            'b' -> out.append('\b'); 'f' -> out.append('\u000C')
                            'u' -> {
                                if (i + 4 > s.length) throw IllegalArgumentException("Bad \\u escape")
                                out.append(s.substring(i, i + 4).toInt(16).toChar()); i += 4
                            }
                            else -> out.append(e)     // \" \\ \/
                        }
                    }
                    else -> out.append(c)
                }
            }
        }
        fun arr(): List<Any?> {
            i++
            val out = mutableListOf<Any?>()
            space()
            if (i < s.length && s[i] == ']') { i++; return out }
            while (true) {
                out += value()
                space()
                if (i >= s.length) throw IllegalArgumentException("Unfinished array")
                when (s[i++]) { ',' -> continue; ']' -> return out; else -> throw IllegalArgumentException("Bad array") }
            }
        }
        fun obj(): Map<String, Any?> {
            i++
            val out = mutableMapOf<String, Any?>()
            space()
            if (i < s.length && s[i] == '}') { i++; return out }
            while (true) {
                space()
                if (i >= s.length || s[i] != '"') throw IllegalArgumentException("Bad object key")
                val k = str()
                space()
                if (i >= s.length || s[i++] != ':') throw IllegalArgumentException("Missing :")
                out[k] = value()
                space()
                if (i >= s.length) throw IllegalArgumentException("Unfinished object")
                when (s[i++]) { ',' -> continue; '}' -> return out; else -> throw IllegalArgumentException("Bad object") }
            }
        }
    }

    /** A string as a JSON string literal, e.g. for the request body. */
    fun quote(text: String): String {
        val out = StringBuilder("\"")
        for (c in text) when {
            c == '"' -> out.append("\\\"")
            c == '\\' -> out.append("\\\\")
            c == '\n' -> out.append("\\n")
            c == '\r' -> out.append("\\r")
            c == '\t' -> out.append("\\t")
            c < ' ' -> out.append("\\u%04x".format(c.code))
            else -> out.append(c)
        }
        return out.append('"').toString()
    }
}

/** One message on the phone's chat screen. `meta` is the small grey line under an answer. */
data class ChatMessage(val fromMe: Boolean, val text: String, val meta: String = "", val streaming: Boolean = false)

/** The small line under an answer, same words as the laptop window:
 *  "Chat · 2.1 s · 38 words/s · on this laptop". */
fun metaLine(done: Map<String, Any?>): String {
    val mode = when (done["mode"]) { "agent" -> "Used tools"; "memory" -> "Saved to memory"; else -> "Chat" }
    val first = done["first"] as? Double
    val secs = done["secs"] as? Double
    val wps = done["wps"] as? Double
    val bits = mutableListOf(mode)
    (first ?: secs)?.let { bits += "${num(it)} s" }
    wps?.let { bits += "${num(it)} words/s" }
    (done["engine"] as? String)?.takeIf { it.isNotBlank() }?.let { bits += it }
    return bits.joinToString(" · ")
}

private fun num(d: Double): String = if (d == Math.floor(d) && d < 1e9) d.toLong().toString() else d.toString()

/**
 * The conversation shown on the phone, in memory only. `apply` takes one event from the laptop
 * and updates the last answer, like the window does.
 */
class ChatLog {
    val messages = mutableListOf<ChatMessage>()
    /** A short status under the answer while it is being written ("Waiting for your OK…"). */
    var note: String = ""

    fun ask(text: String) {
        messages += ChatMessage(true, text)
        messages += ChatMessage(false, "", streaming = true)
        note = "Thinking…"
    }

    private fun setAnswer(f: (ChatMessage) -> ChatMessage) {
        val i = messages.indexOfLast { !it.fromMe }
        if (i >= 0) messages[i] = f(messages[i])
    }

    /** Returns true when the answer is finished (done or error). */
    fun apply(ev: Map<String, Any?>): Boolean {
        when (ev["type"]) {
            "token" -> { note = ""; setAnswer { it.copy(text = it.text + (ev["text"] as? String ?: "")) } }
            "reset" -> setAnswer { it.copy(text = "") }
            "engine" -> note = ev["note"] as? String ?: ""
            "approve" -> note = "Waiting for your OK — answer the card below."
            "learned" -> {
                val facts = (ev["facts"] as? List<*>)?.filterIsInstance<String>().orEmpty()
                if (facts.isNotEmpty()) note = "Remembered: " + facts.joinToString(" · ")
            }
            "done" -> {
                val fallback = ev["fallback"] as? String
                note = fallback ?: ""
                setAnswer {
                    val reply = (ev["reply"] as? String)?.takeIf { r -> r.isNotBlank() } ?: it.text.ifBlank { "(no reply)" }
                    it.copy(text = reply, meta = metaLine(ev), streaming = false)
                }
                return true
            }
            "error" -> { fail(ev["message"] as? String ?: "Something went wrong on the laptop."); return true }
        }
        return false
    }

    /** The answer couldn't be written: say why in the answer's place. */
    fun fail(message: String) {
        note = ""
        setAnswer { it.copy(text = it.text.ifBlank { message }, meta = if (it.text.isBlank()) "" else message, streaming = false) }
    }
}

/** How a chat request ended, with a sentence the screen can show. */
sealed class ChatEnd(val message: String) {
    class Finished : ChatEnd("")
    class NotPaired : ChatEnd("The laptop doesn't know this phone anymore. Pair again.")
    class Refused(why: String) : ChatEnd(why)
    class Unreachable : ChatEnd(LOCKED_OR_AWAY)
}

/**
 * Sends one message and streams the answer. `open(path)` gives a connection to the laptop
 * (HTTPS pinned to the QR certificate in the app, plain HTTP to a fake server in tests).
 * Blocking: call it off the main thread. `onEvent` is called for every event line.
 */
class PhoneChat(private val token: String, private val open: (String) -> HttpURLConnection) {
    fun send(text: String, onEvent: (Map<String, Any?>) -> Unit): ChatEnd {
        val conn = try { open("/api/phone/chat") } catch (e: IOException) { return ChatEnd.Unreachable() }
        return try {
            conn.requestMethod = "POST"
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/json")
            conn.setRequestProperty("Authorization", "Bearer $token")
            conn.outputStream.use { it.write("{\"text\": ${MiniJson.quote(text)}}".toByteArray()) }
            when (val code = conn.responseCode) {
                200 -> { readEvents(conn.inputStream, onEvent); ChatEnd.Finished() }
                401 -> ChatEnd.NotPaired()
                else -> ChatEnd.Refused(errorFrom(conn) ?: "The laptop said no (HTTP $code).")
            }
        } catch (e: IOException) {
            ChatEnd.Unreachable()
        } finally {
            conn.disconnect()
        }
    }

    private fun errorFrom(conn: HttpURLConnection): String? = try {
        val body = conn.errorStream?.use { it.readBytes().decodeToString() } ?: return null
        (MiniJson.parse(body) as? Map<*, *>)?.get("error") as? String
    } catch (e: Exception) { null }

    companion object {
        /** Reads NDJSON lines as they arrive; skips blank or broken lines. */
        fun readEvents(input: InputStream, onEvent: (Map<String, Any?>) -> Unit) {
            input.bufferedReader(Charsets.UTF_8).use { r ->
                while (true) {
                    val line = r.readLine() ?: break
                    if (line.isBlank()) continue
                    val ev = try { MiniJson.parse(line) } catch (e: IllegalArgumentException) { null }
                    @Suppress("UNCHECKED_CAST")
                    (ev as? Map<String, Any?>)?.let(onEvent)
                }
            }
        }
    }
}

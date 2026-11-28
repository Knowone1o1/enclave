package org.enclave.collector

// "Send today's health" (backlog task 52, P4). Plain Kotlin + java.* only, so it is unit-tested
// against a fake server like PhoneChat. Laptop side: keystone/phone_link.py:
//   POST /api/phone/health  (the same JSON as the Export file, or the watch widget's days,
//                            task 25c)  with  Authorization: Bearer <token>
//   -> 200 {"days": ["2026-11-23", "2026-11-24"]}   stored in the laptop's encrypted vault
//   -> 400 nothing dated · 401 not paired · 409 Enclave is locked
// The laptop then looks at your day again, so a new idea can appear in its window.

import java.io.IOException
import java.net.HttpURLConnection

/** What happened, with a sentence the screen can show as-is. */
sealed class SendResult(val message: String) {
    class Sent(val days: Int) : SendResult(
        "Sent $days ${if (days == 1) "day" else "days"} to the laptop. New ideas show up there in a few seconds.")
    class NotPaired : SendResult("The laptop doesn't know this phone any more. Pair again.")
    class Locked : SendResult("Enclave is locked — plug in your key.")
    class Refused : SendResult("The laptop couldn't use that data (nothing dated).")
    class Unreachable : SendResult(LOCKED_OR_AWAY)
}

class HealthSend(private val token: String, private val open: (String) -> HttpURLConnection) {
    /** Blocking: call it off the main thread. Sends every day the phone read (oldest first). */
    fun send(days: List<Day>): SendResult = sendJson(ExportJson.build(days))

    /** Blocking. Any health body the laptop's route reads: the Export JSON, or the watch
     *  widget's days (task 25c, [WatchMessage.json]). */
    fun sendJson(body: String): SendResult {
        val conn = try { open("/api/phone/health") } catch (e: IOException) { return SendResult.Unreachable() }
        return try {
            conn.requestMethod = "POST"
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/json")
            conn.setRequestProperty("Authorization", "Bearer $token")
            conn.outputStream.use { it.write(body.toByteArray()) }
            when (conn.responseCode) {
                200 -> {
                    val body = conn.inputStream.use { it.readBytes().decodeToString() }
                    val sent = (MiniJson.parse(body) as? Map<*, *>)?.get("days") as? List<*>
                    SendResult.Sent(sent?.size ?: 0)
                }
                401 -> SendResult.NotPaired()
                409 -> SendResult.Locked()
                else -> SendResult.Refused()
            }
        } catch (e: IOException) {
            SendResult.Unreachable()
        } catch (e: IllegalArgumentException) {
            SendResult.Refused()
        } finally {
            conn.disconnect()
        }
    }
}

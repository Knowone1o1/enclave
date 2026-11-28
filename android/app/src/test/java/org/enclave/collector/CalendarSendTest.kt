package org.enclave.collector

import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.ServerSocket
import java.net.URL
import kotlin.concurrent.thread

/** "Share my calendar" (task 60) against a fake laptop (plain HTTP on 127.0.0.1, same route). */
class CalendarSendTest {
    private val token = "AbC_d-12345678901234"
    private var server: ServerSocket? = null
    @Volatile private var gotPath: String? = null
    @Volatile private var gotAuth: String? = null
    @Volatile private var gotBody: String? = null

    private fun fakeLaptop(status: Int, body: String): CalendarSend {
        val s = ServerSocket(0, 5, InetAddress.getByName("127.0.0.1"))
        server = s
        thread(isDaemon = true) {
            try {
                s.accept().use { sock ->
                    val input = sock.getInputStream()
                    val headers = mutableMapOf<String, String>()
                    gotPath = readLine(input).split(" ").getOrNull(1)
                    while (true) {
                        val line = readLine(input)
                        if (line.isEmpty()) break
                        val i = line.indexOf(':')
                        if (i > 0) headers[line.substring(0, i).trim().lowercase()] = line.substring(i + 1).trim()
                    }
                    gotAuth = headers["authorization"]
                    val n = headers["content-length"]?.toIntOrNull() ?: 0
                    gotBody = ByteArray(n).also { var off = 0; while (off < n) off += input.read(it, off, n - off) }.decodeToString()
                    val bytes = body.toByteArray()
                    val head = "HTTP/1.1 $status X\r\nContent-Type: application/json\r\nContent-Length: ${bytes.size}\r\nConnection: close\r\n\r\n"
                    sock.getOutputStream().apply { write(head.toByteArray()); write(bytes); flush() }
                }
            } catch (e: Exception) { /* closed by stop() */ }
        }
        val port = s.localPort
        return CalendarSend(token) { path -> URL("http", "127.0.0.1", port, path).openConnection() as HttpURLConnection }
    }

    private fun readLine(input: InputStream): String {
        val out = StringBuilder()
        while (true) {
            val c = input.read()
            if (c < 0 || c == '\n'.code) break
            if (c != '\r'.code) out.append(c.toChar())
        }
        return out.toString()
    }

    @After
    fun stop() { server?.close() }

    private val events = listOf(
        CalEvent("42-1", "Dentist", "2026-11-25T14:00", "2026-11-25T14:30"),
        CalEvent("41-1", "Team \"standup\"\nnow", "2026-11-25T08:30", "2026-11-25T09:00", calendar = "Work"),
        CalEvent("43-1", "Holiday", "2026-11-26T00:00", "2026-11-26T23:59", allDay = true),
    )

    @Test
    fun jsonIsSortedEscapedAndHasOnlyTitlesAndTimes() {
        val json = CalendarJson.build(events)
        assertTrue(json.startsWith("{\"source\": \"enclave-android\", \"version\": 1, \"events\": ["))
        assertTrue(json.indexOf("Team") < json.indexOf("Dentist"))          // sorted by start
        assertTrue(json.contains("\\\"standup\\\"\\u000anow"))          // quotes + newline escaped
        assertTrue(json.contains("\"all_day\": true") && json.contains("\"calendar\": \"Work\""))
        val parsed = MiniJson.parse(json) as Map<*, *>
        val first = (parsed["events"] as List<*>)[0] as Map<*, *>
        assertEquals(setOf("id", "title", "start", "end", "calendar"), first.keys)
    }

    @Test
    fun capsTheNumberOfEvents() {
        val many = (1..500).map { CalEvent("$it", "E$it", "2026-11-25T08:%02d".format(it % 60), "2026-11-25T09:00") }
        val parsed = MiniJson.parse(CalendarJson.build(many)) as Map<*, *>
        assertEquals(CalendarJson.MAX_EVENTS, (parsed["events"] as List<*>).size)
    }

    @Test
    fun sendsWithTheToken() {
        val r = fakeLaptop(200, """{"events": 3}""").send(events)
        assertTrue(r is CalendarResult.Sent)
        assertEquals(3, (r as CalendarResult.Sent).events)
        assertEquals("/api/phone/calendar", gotPath)
        assertEquals("Bearer $token", gotAuth)
        assertEquals(CalendarJson.build(events), gotBody)
    }

    @Test
    fun notPairedLockedAndRefused() {
        assertTrue(fakeLaptop(401, """{"error": "Not paired."}""").send(events) is CalendarResult.NotPaired)
        stop()
        assertTrue(fakeLaptop(409, """{"error": "locked"}""").send(events) is CalendarResult.Locked)
        stop()
        assertTrue(fakeLaptop(400, """{"error": "No events list."}""").send(events) is CalendarResult.Refused)
    }
}

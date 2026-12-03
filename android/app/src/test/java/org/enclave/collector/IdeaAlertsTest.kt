package org.enclave.collector

import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.ServerSocket
import java.net.URL
import java.util.concurrent.atomic.AtomicInteger
import kotlin.concurrent.thread

/** Task 66: the phone buzzes once per new idea, and stops checking on unpair or lock. */
class IdeaAlertsTest {
    private var server: ServerSocket? = null
    private val asked = AtomicInteger(0)

    /** A fake laptop that answers the n-th GET /api/phone/ideas with answers[n] (status to body). */
    private fun fakeLaptop(vararg answers: Pair<Int, String>): PhoneIdeas {
        val s = ServerSocket(0, 10, InetAddress.getByName("127.0.0.1"))
        server = s
        thread(isDaemon = true) {
            while (true) {
                val sock = try { s.accept() } catch (e: Exception) { break }
                sock.use {
                    val input = it.getInputStream()
                    while (readLine(input).isNotEmpty()) Unit      // request line + headers, no body
                    val (status, body) = answers[minOf(asked.getAndIncrement(), answers.size - 1)]
                    val bytes = body.toByteArray()
                    it.getOutputStream().apply {
                        write("HTTP/1.1 $status X\r\nContent-Type: application/json\r\nContent-Length: ${bytes.size}\r\nConnection: close\r\n\r\n".toByteArray())
                        write(bytes); flush()
                    }
                }
            }
        }
        val port = s.localPort
        return PhoneIdeas("tok") { path -> URL("http", "127.0.0.1", port, path).openConnection() as HttpURLConnection }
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

    private fun ideasJson(vararg ids: String) = """{"ready": true, "suggestions": [""" +
        ids.joinToString(", ") { """{"id": "$it", "kind": "short_sleep", "text": "Idea $it"}""" } + "]}"

    @After
    fun stop() { server?.close() }

    @Test
    fun newIdBuzzesOnceAndUnpairStopsPolling() = runBlocking {
        val laptop = fakeLaptop(200 to ideasJson("s1"), 200 to ideasJson("s1"), 200 to ideasJson("s1", "s2"),
            401 to """{"error": "Not paired."}""")
        val buzzed = mutableListOf<String>()
        var waits = 0
        val end = watchIdeas({ laptop.ideas() }, IdeaAlerts(), notify = { buzzed += it.id }, wait = { waits++ })
        assertEquals(listOf("s1", "s2"), buzzed)            // s1 once, though the laptop sent it three times
        assertTrue(end is IdeasEnd.NotPaired)
        assertEquals(4, asked.get())                          // nothing asked after the 401
        assertEquals(3, waits)
    }

    @Test
    fun lockedLaptopStopsPolling() = runBlocking {
        val laptop = fakeLaptop(200 to ideasJson("s1"),
            409 to """{"error": "Enclave is locked — plug in your key.", "locked": true}""",
            200 to ideasJson("s9"))
        val buzzed = mutableListOf<String>()
        val alerts = IdeaAlerts()
        val end = watchIdeas({ laptop.ideas() }, alerts, notify = { buzzed += it.id }, wait = {})
        assertTrue(end is IdeasEnd.Locked)
        assertEquals("Enclave is locked — plug in your key.", end.message)
        assertEquals(listOf("s1"), buzzed)
        assertEquals(2, asked.get())                          // the 3rd answer is never asked for
        assertEquals(1, alerts.fresh(listOf(Idea("s1", "Sleep", "x", false, ""))).size)  // seen ids forgotten on lock
    }

    @Test
    fun busyOrAwayLaptopKeepsPolling() = runBlocking {
        val answers = ArrayDeque<IdeasEnd>(listOf(IdeasEnd.Unreachable(), IdeasEnd.Refused("Busy"),
            IdeasEnd.Got(true, listOf(Idea("s1", "Sleep", "x", false, ""))), IdeasEnd.NotPaired()))
        val buzzed = mutableListOf<String>()
        watchIdeas({ answers.removeFirst() }, IdeaAlerts(), notify = { buzzed += it.id }, wait = {})
        assertEquals(listOf("s1"), buzzed)
        assertTrue(answers.isEmpty())
    }

    @Test
    fun doneIdeasNeverBuzz() {
        val alerts = IdeaAlerts()
        assertEquals(emptyList<Idea>(), alerts.fresh(listOf(Idea("s1", "Sleep", "x", false, "Done"))))
        assertEquals(listOf("s2"), alerts.fresh(listOf(Idea("s2", "Sleep", "y", true, ""))).map { it.id })
        assertEquals(emptyList<Idea>(), alerts.fresh(listOf(Idea("s2", "Sleep", "y", true, ""))))
    }

    @Test
    fun a409WithoutLockedIsJustRefused() {
        val laptop = fakeLaptop(409 to """{"error": "Busy writing an answer."}""")
        val end = laptop.ideas()
        assertTrue(end is IdeasEnd.Refused)
        assertEquals("Busy writing an answer.", end.message)
    }
}

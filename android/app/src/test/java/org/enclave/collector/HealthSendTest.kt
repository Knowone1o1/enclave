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

/** "Send today's health" against a fake laptop (plain HTTP on 127.0.0.1, same route). */
class HealthSendTest {
    private val token = "AbC_d-12345678901234"
    private var server: ServerSocket? = null
    @Volatile private var gotPath: String? = null
    @Volatile private var gotAuth: String? = null
    @Volatile private var gotBody: String? = null

    private fun fakeLaptop(status: Int, body: String): HealthSend {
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
        return HealthSend(token) { path -> URL("http", "127.0.0.1", port, path).openConnection() as HttpURLConnection }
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

    private val days = listOf(Day("2026-11-24", sleepHours = 5.2, restingHr = 58), Day("2026-11-23", steps = 14000))

    @Test
    fun sendsTheExportJsonWithTheToken() {
        val r = fakeLaptop(200, """{"days": ["2026-11-23", "2026-11-24"]}""").send(days)
        assertTrue(r is SendResult.Sent)
        assertEquals(2, (r as SendResult.Sent).days)
        assertEquals("/api/phone/health", gotPath)
        assertEquals("Bearer $token", gotAuth)
        assertEquals(ExportJson.build(days), gotBody)      // same JSON as the Export file
    }

    @Test
    fun notPairedLockedAndRefused() {
        assertTrue(fakeLaptop(401, """{"error": "Not paired."}""").send(days) is SendResult.NotPaired)
        stop()
        assertTrue(fakeLaptop(409, """{"error": "Enclave is locked"}""").send(days) is SendResult.Locked)
        stop()
        assertTrue(fakeLaptop(400, """{"error": "Nothing to import"}""").send(days) is SendResult.Refused)
    }

    @Test
    fun laptopGone() {
        val s = ServerSocket(0, 5, InetAddress.getByName("127.0.0.1"))
        val port = s.localPort
        s.close()
        val r = HealthSend(token) { path -> URL("http", "127.0.0.1", port, path).openConnection() as HttpURLConnection }
            .send(days)
        assertTrue(r is SendResult.Unreachable)
    }
}

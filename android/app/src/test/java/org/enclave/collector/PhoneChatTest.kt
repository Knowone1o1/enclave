package org.enclave.collector

import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.ServerSocket
import java.net.URL
import kotlin.concurrent.thread

/** The phone chat against a fake laptop (plain HTTP on 127.0.0.1, same routes and events).
 *  The fake is a bare ServerSocket so the test needs nothing beyond what android.jar has. */
class PhoneChatTest {
    private val token = "AbC_d-12345678901234"
    private var server: ServerSocket? = null
    @Volatile private var gotPath: String? = null
    @Volatile private var gotAuth: String? = null
    @Volatile private var gotBody: String? = null

    /** A fake laptop answering one request with `status` and `body`. */
    private fun fakeLaptop(status: Int, body: String, type: String = "application/x-ndjson"): PhoneChat {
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
                    val head = "HTTP/1.1 $status X\r\nContent-Type: $type\r\nContent-Length: ${bytes.size}\r\nConnection: close\r\n\r\n"
                    sock.getOutputStream().apply { write(head.toByteArray()); write(bytes); flush() }
                }
            } catch (e: Exception) { /* closed by stop() */ }
        }
        val port = s.localPort
        return PhoneChat(token) { path -> URL("http", "127.0.0.1", port, path).openConnection() as HttpURLConnection }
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

    private val stream = listOf(
        """{"type": "token", "text": "Hel"}""",
        """{"type": "token", "text": "lo \"Sam\" é"}""",
        "",
        "not json",
        """{"type": "done", "reply": "Hello \"Sam\" é", "mode": "chat", "first": 2.1, "secs": 4.0, "wps": 38, "engine": "on this laptop", "actions": []}""",
        """{"type": "learned", "facts": ["Runs a 10K"]}""",
    ).joinToString("\n") + "\n"

    @Test
    fun streamsTheAnswerWithTheEngineLabel() {
        val chat = fakeLaptop(200, stream)
        val log = ChatLog()
        log.ask("Hi \"there\"\nhow are you?")
        val seen = mutableListOf<String>()
        val end = chat.send("Hi \"there\"\nhow are you?") { ev -> seen += ev["type"] as String; log.apply(ev) }

        assertTrue(end is ChatEnd.Finished)
        assertEquals(listOf("token", "token", "done", "learned"), seen)     // blank + broken lines skipped
        assertEquals("/api/phone/chat", gotPath)
        assertEquals("Bearer $token", gotAuth)
        assertEquals("Hi \"there\"\nhow are you?", (MiniJson.parse(gotBody!!) as Map<*, *>)["text"])
        val answer = log.messages.last()
        assertFalse(answer.fromMe)
        assertFalse(answer.streaming)
        assertEquals("Hello \"Sam\" é", answer.text)
        assertEquals("Chat · 2.1 s · 38 words/s · on this laptop", answer.meta)
        assertEquals("Remembered: Runs a 10K", log.note)
    }

    @Test
    fun tokensBuildTheAnswerAndResetWipesIt() {
        val log = ChatLog()
        log.ask("q")
        log.apply(mapOf("type" to "token", "text" to "I've done "))
        log.apply(mapOf("type" to "token", "text" to "it"))
        assertEquals("I've done it", log.messages.last().text)
        assertTrue(log.messages.last().streaming)
        log.apply(mapOf("type" to "reset"))
        assertEquals("", log.messages.last().text)
        log.apply(mapOf("type" to "approve", "id" to "a1"))
        assertTrue(log.note.startsWith("Waiting for your OK"))
        assertTrue(log.apply(mapOf("type" to "done", "reply" to "", "engine" to "Cloud boost", "secs" to 3.0)))
        assertEquals("(no reply)", log.messages.last().text)
        assertEquals("Chat · 3 s · Cloud boost", log.messages.last().meta)
    }

    @Test
    fun cloudFallbackIsSaidPlainly() {
        val log = ChatLog()
        log.ask("q")
        log.apply(mapOf("type" to "engine", "engine" to "key", "note" to "Cloud boost unreachable — answered on this laptop."))
        assertEquals("Cloud boost unreachable — answered on this laptop.", log.note)
        log.apply(mapOf("type" to "done", "reply" to "ok", "mode" to "agent", "engine" to "on this laptop",
            "fallback" to "Cloud boost unreachable — answered on this laptop."))
        assertEquals("Used tools · on this laptop", log.messages.last().meta)
        assertEquals("Cloud boost unreachable — answered on this laptop.", log.note)
    }

    @Test
    fun anErrorEventEndsTheAnswer() {
        val chat = fakeLaptop(200, """{"type": "token", "text": ""}""" + "\n" + """{"type": "error", "message": "Model crashed"}""" + "\n")
        val log = ChatLog()
        log.ask("q")
        val end = chat.send("q") { log.apply(it) }
        assertTrue(end is ChatEnd.Finished)
        assertEquals("Model crashed", log.messages.last().text)
        assertFalse(log.messages.last().streaming)
    }

    @Test
    fun notPairedAnymore() {
        val end = fakeLaptop(401, """{"error": "Not paired."}""", "application/json").send("q") {}
        assertTrue(end is ChatEnd.NotPaired)
    }

    @Test
    fun busyOrLockedShowsTheLaptopsReason() {
        val end = fakeLaptop(409, """{"error": "Still answering the last message."}""", "application/json").send("q") {}
        assertTrue(end is ChatEnd.Refused)
        assertEquals("Still answering the last message.", end.message)
    }

    @Test
    fun laptopGone() {
        val chat = fakeLaptop(200, "")
        server!!.close()                       // the laptop went away (locked, unplugged, other Wi-Fi)
        val end = chat.send("q") {}
        assertTrue(end is ChatEnd.Unreachable)
        assertTrue(end.message.startsWith("Enclave is locked — plug in your key."))   // task 53
    }

    @Test
    fun lockedLaptopSaysPlugInYourKey() {
        val end = fakeLaptop(409, """{"error": "Enclave is locked — plug in your key.", "locked": true}""", "application/json").send("q") {}
        assertTrue(end is ChatEnd.Refused)
        assertEquals("Enclave is locked — plug in your key.", end.message)
    }

    @Test
    fun miniJsonReadsWhatTheLaptopSends() {
        val v = MiniJson.parse("""{"a": [1, 2.5, -3e2, true, false, null], "b": {"c": "x\u00e9\n\/"}, "d": []}""") as Map<*, *>
        assertEquals(listOf(1.0, 2.5, -300.0, true, false, null), v["a"])
        assertEquals("xé\n/", (v["b"] as Map<*, *>)["c"])
        assertEquals(emptyList<Any?>(), v["d"])
        for (bad in listOf("", "{", "{\"a\" 1}", "[1,]x", "\"open", "{} extra"))
            try { MiniJson.parse(bad); throw AssertionError("should refuse: $bad") } catch (e: IllegalArgumentException) { }
        assertEquals("\"a\\\"b\\\\c\\nd\\u0001\"", MiniJson.quote("a\"b\\c\nd\u0001"))
        assertNull(MiniJson.parse("null"))
    }
}

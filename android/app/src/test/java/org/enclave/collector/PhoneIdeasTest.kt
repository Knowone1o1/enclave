package org.enclave.collector

import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.InputStream
import java.io.OutputStream
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.ServerSocket
import java.net.URL
import java.time.LocalDate
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/** Ideas, "Do it" and Allow cards against a fake laptop (plain HTTP on 127.0.0.1). */
class PhoneIdeasTest {
    private val token = "AbC_d-12345678901234"
    private val today = LocalDate.of(2026, 11, 24)
    private var server: ServerSocket? = null

    /** One request the fake laptop got. */
    data class Got(val path: String, val auth: String?, val body: String)
    private val got = CopyOnWriteArrayList<Got>()

    /** A fake laptop: `answer(path, body, out)` writes the whole HTTP response for each request. */
    private fun fakeLaptop(answer: (String, String, OutputStream) -> Unit): PhoneIdeas {
        val s = ServerSocket(0, 10, InetAddress.getByName("127.0.0.1"))
        server = s
        thread(isDaemon = true) {
            while (true) {
                val sock = try { s.accept() } catch (e: Exception) { break }
                thread(isDaemon = true) {
                    sock.use {
                        val input = it.getInputStream()
                        val path = readLine(input).split(" ").getOrNull(1) ?: ""
                        val headers = mutableMapOf<String, String>()
                        while (true) {
                            val line = readLine(input)
                            if (line.isEmpty()) break
                            val i = line.indexOf(':')
                            if (i > 0) headers[line.substring(0, i).trim().lowercase()] = line.substring(i + 1).trim()
                        }
                        val n = headers["content-length"]?.toIntOrNull() ?: 0
                        val body = ByteArray(n).also { b -> var off = 0; while (off < n) off += input.read(b, off, n - off) }.decodeToString()
                        got += Got(path, headers["authorization"], body)
                        answer(path, body, it.getOutputStream())
                    }
                }
            }
        }
        val port = s.localPort
        return PhoneIdeas(token) { path -> URL("http", "127.0.0.1", port, path).openConnection() as HttpURLConnection }
    }

    private fun reply(out: OutputStream, status: Int, body: String) {
        val bytes = body.toByteArray()
        out.write("HTTP/1.1 $status X\r\nContent-Type: application/json\r\nContent-Length: ${bytes.size}\r\nConnection: close\r\n\r\n".toByteArray())
        out.write(bytes); out.flush()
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

    @Test
    fun readsTheIdeas() {
        val ideas = fakeLaptop { _, _, out ->
            reply(out, 200, """{"ready": true, "suggestions": [
                {"id": "s1", "kind": "clash", "text": "Move \"Gym\" to 15:00?", "tool": {"name": "move_event", "arguments": {}}},
                {"id": "s2", "kind": "prep", "text": "Open your notes?", "ask": "Help me prep"},
                {"id": "s3", "kind": "nope", "fact": "Plain sentence", "tool": {"name": "add_event", "arguments": {}}, "done": "Added Break"},
                {"kind": "clash", "text": "no id, skipped"}]}""")
        }
        val end = ideas.ideas() as IdeasEnd.Got
        assertTrue(end.ready)
        assertEquals(listOf("s1", "s2", "s3"), end.ideas.map { it.id })
        assertEquals(Idea("s1", "Calendar", "Move \"Gym\" to 15:00?", true, ""), end.ideas[0])
        assertFalse(end.ideas[1].canDo)                          // nothing to run, only a question
        assertEquals(Idea("s3", "Idea", "Plain sentence", false, "Added Break"), end.ideas[2])
        assertEquals("/api/phone/ideas", got[0].path)
        assertEquals("Bearer $token", got[0].auth)
        assertTrue(end.doneForYou.isEmpty())                     // no "done_for_you" key = section hidden
    }

    @Test
    fun readsDoneForYou() {   // task 55
        val ideas = fakeLaptop { _, _, out ->
            reply(out, 200, """{"ready": true, "suggestions": [], "done_for_you": [
                {"rule_id": "r1", "rule": "if I sleep under 6h, block my first hour", "at": "2026-11-24T06:40:12",
                 "tool": "add_event", "result": "Added", "ok": true, "line": "Blocked 08:00–09:00 because you slept 5.2 h."},
                {"at": "2026-11-24T07:00:00", "ok": false, "line": "Didn't work: Moved your first meeting to 10:00."},
                {"at": "2026-11-24T07:05:00", "result": "Ran add_event"},
                {"at": "2026-11-24T07:10:00", "line": ""}]}""")
        }
        val end = ideas.ideas() as IdeasEnd.Got
        assertEquals(listOf(
            DoneLine("06:40", "Blocked 08:00–09:00 because you slept 5.2 h.", true),
            DoneLine("07:00", "Didn't work: Moved your first meeting to 10:00.", false),
            DoneLine("07:05", "Ran add_event", true),                // no line: the result text instead
        ), end.doneForYou)                                           // nothing to show = skipped
        assertTrue(end.ideas.isEmpty())
    }

    @Test
    fun emptyDoneForYou() {
        val ideas = fakeLaptop { _, _, out -> reply(out, 200, """{"ready": true, "suggestions": [], "done_for_you": []}""") }
        assertTrue((ideas.ideas() as IdeasEnd.Got).doneForYou.isEmpty())
        assertEquals(DoneLine("", "x", true), doneFrom(mapOf("line" to "x")))   // no time: no time shown
    }

    @Test
    fun lockedOrUnpaired() {
        var status = 409
        val ideas = fakeLaptop { _, _, out -> reply(out, status, """{"error": "Enclave is locked - plug in your key."}""") }
        assertEquals("Enclave is locked - plug in your key.", ideas.ideas().message)
        status = 401
        assertTrue(ideas.ideas() is IdeasEnd.NotPaired)
        assertTrue(ideas.doIt("s1") {} is ChatEnd.NotPaired)
    }

    @Test
    fun doItShowsTheAllowCardAndAllowSendsTheTickedBoxesAndPin() {
        val answered = CountDownLatch(1)
        val ideas = fakeLaptop { path, _, out ->
            when (path) {
                "/api/phone/do" -> {
                    // Streamed like the laptop: no length, one event per line, closed at the end.
                    out.write("HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\nConnection: close\r\n\r\n".toByteArray())
                    out.write(("""{"type": "approve", "id": "a1", "pin": true, "items": [""" +
                        """{"tool": "add_event", "args": {"title": "Break", "start": "2026-11-24T15:00", "duration_minutes": 15}, "pin": false},""" +
                        """{"tool": "delete_event", "args": {"title_or_id": "uid-9"}, "label": "Gym", "pin": true},""" +
                        """{"tool": "move_event", "args": {"title_or_id": "Standup", "new_start": "2026-11-25T10:00"}, "pin": false}]}""" + "\n").toByteArray())
                    out.flush()
                    answered.await(5, TimeUnit.SECONDS)           // the laptop waits for the OK
                    out.write("""{"type": "done", "id": "s1", "ok": true, "result": "Done"}""".toByteArray() + "\n".toByteArray())
                    out.flush()
                }
                "/api/phone/approve" -> { reply(out, 200, """{"ok": true}"""); answered.countDown() }
                else -> reply(out, 404, """{"error": "not found"}""")
            }
        }
        val events = mutableListOf<Map<String, Any?>>()
        var card: AllowCard? = null
        var approve: ApproveEnd? = null
        val end = ideas.doIt("s1") { ev ->
            events += ev
            AllowCard.from(ev, today)?.let { c ->
                card = c
                approve = ideas.approve(c, ok = true, picks = listOf(0, 1), pin = "1234")
            }
        }
        assertTrue(end is ChatEnd.Finished)
        assertNotNull(card)
        val c = card!!
        assertTrue(c.list)
        assertEquals(listOf(
            AllowItem("Add “Break” today at 15:00 for 15 min.", false),
            AllowItem("Delete “Gym” from your calendar.", true),           // the name, not the id
            AllowItem("Move “Standup” to tomorrow at 10:00.", false)), c.items)
        assertTrue(c.needsPin(listOf(0, 1)))
        assertFalse(c.needsPin(listOf(0, 2)))                              // the PIN one unticked
        assertTrue(approve is ApproveEnd.Sent)
        assertEquals(listOf("/api/phone/do", "/api/phone/approve"), got.map { it.path })
        assertEquals("""{"id": "s1"}""", got[0].body)
        assertEquals("""{"id": "a1", "ok": true, "picks": [0, 1], "pin": "1234"}""", got[1].body)
        assertEquals("Bearer $token", got[1].auth)
        assertEquals("done", events.last()["type"])
    }

    @Test
    fun dontAllowAndNothingTickedSendNoPin() {
        val ideas = fakeLaptop { _, _, out -> reply(out, 200, """{"ok": true}""") }
        val single = AllowCard.from(mapOf("type" to "approve", "id" to "a2", "tool" to "move_event",
            "args" to mapOf("title_or_id" to "uid-1", "new_start" to "2026-11-27T09:00"), "label" to "Standup", "pin" to false), today)!!
        assertEquals("Enclave wants to move a calendar event. Allow?", single.question)
        assertEquals("Move “Standup” to Fri 27 Nov at 09:00.", single.items[0].text)
        ideas.approve(single, ok = false, pin = "1234")
        assertEquals("""{"id": "a2", "ok": false}""", got[0].body)
        val list = AllowCard(id = "a3", question = "", items = listOf(AllowItem("x", true)), list = true)
        ideas.approve(list, ok = true, picks = emptyList(), pin = "1234")
        assertEquals("""{"id": "a3", "ok": false, "picks": []}""", got[1].body)
    }

    @Test
    fun wrongPinKeepsTheCardButUnpairedDoesNot() {
        var status = 401
        var error = "Wrong PIN. 4 tries left."
        val ideas = fakeLaptop { _, _, out -> reply(out, status, """{"error": "$error"}""") }
        val card = AllowCard("a1", "q", listOf(AllowItem("Delete “Gym” from your calendar.", true)), false)
        val wrong = ideas.approve(card, true, pin = "0000")
        assertTrue(wrong is ApproveEnd.WrongPin)
        assertEquals("Wrong PIN. 4 tries left.", wrong.message)
        error = "Not paired."
        assertTrue(ideas.approve(card, true, pin = "0000") is ApproveEnd.NotPaired)
        status = 429; error = "Too many wrong PINs. Try again in 5 min."
        assertTrue(ideas.approve(card, true, pin = "0000") is ApproveEnd.TooManyTries)
        status = 404
        assertTrue(ideas.approve(card, true, pin = "0000") is ApproveEnd.Gone)
    }

    @Test
    fun unreachableLaptop() {
        val s = ServerSocket(0); val port = s.localPort; s.close()
        val ideas = PhoneIdeas(token) { path -> URL("http", "127.0.0.1", port, path).openConnection() as HttpURLConnection }
        assertTrue(ideas.ideas() is IdeasEnd.Unreachable)
        assertTrue(ideas.approve(AllowCard("a", "q", emptyList(), false), true) is ApproveEnd.Unreachable)
    }

    @Test
    fun describesChangesLikeTheWindow() {
        assertEquals("Change “Gym” to “Run”, 45 min.",
            describeCall("change_event", mapOf("title_or_id" to "Gym", "new_title" to "Run", "duration_minutes" to 45.0), today))
        assertEquals("Notice your work and breaks: app minutes only, kept on your key.", describeCall("set_activity", mapOf("on" to true), today))
        assertEquals(null, describeCall("pay_someone", emptyMap<String, Any>(), today))
        val odd = AllowCard.from(mapOf("type" to "approve", "id" to "a", "tool" to "pay_someone", "args" to mapOf("to" to "x")), today)!!
        assertEquals("Enclave wants to pay_someone. Allow?", odd.question)
        assertTrue(odd.items[0].text.startsWith("pay_someone:"))
        assertEquals(null, AllowCard.from(mapOf("type" to "token", "text" to "hi"), today))
    }
}

package org.enclave.collector

import java.io.IOException
import java.net.URL
import java.security.cert.CertificateException
import javax.net.ssl.HttpsURLConnection
import javax.net.ssl.SSLException

/** Result of trying to pair, with a sentence the screen can show as-is. */
sealed class PairResult(val message: String) {
    class Paired(val token: String, host: String) : PairResult("Paired with the laptop at $host.")
    class WrongCode : PairResult("The laptop refused the code. Make a new QR on the laptop and scan again.")
    class WrongLaptop : PairResult("This is not your laptop: its certificate doesn't match the QR. Not paired.")
    class Unreachable : PairResult("Can't reach the laptop. Same Wi-Fi? Is Enclave unlocked with Pair phone open?")
}

/**
 * Sends the one-time code to the laptop over HTTPS, trusting only the certificate in the QR.
 * POST https://<h>:<p>/api/phone/pair  {"code": "123456"}  ->  200 {"token": "..."}
 * Blocking: call it off the main thread.
 */
object LaptopLink {
    /** An HTTPS connection to the paired laptop that trusts only the certificate in the QR. */
    fun open(link: PairLink, path: String, timeoutMs: Int = 8000): HttpsURLConnection {
        val conn = URL("https", link.host, link.port, path).openConnection() as HttpsURLConnection
        conn.sslSocketFactory = PinnedTrustManager(link.fingerprint).sslContext().socketFactory
        // The certificate is checked by its fingerprint, so its name ("Enclave") need not match the IP.
        conn.hostnameVerifier = javax.net.ssl.HostnameVerifier { host, _ -> host == link.host }
        conn.connectTimeout = timeoutMs
        conn.readTimeout = timeoutMs
        return conn
    }

    /** Chat with the paired laptop. A slow model may think for a while, so reads wait up to 5 min. */
    fun chat(link: PairLink, token: String): PhoneChat =
        PhoneChat(token) { path -> open(link, path, timeoutMs = 8000).apply { readTimeout = 300_000 } }

    /** Ideas, "Do it" and Allow cards. "Do it" may wait for your OK, so reads wait up to 5 min. */
    fun ideas(link: PairLink, token: String): PhoneIdeas =
        PhoneIdeas(token) { path -> open(link, path, timeoutMs = 8000).apply { readTimeout = 300_000 } }

    /** "Send today's health" (task 52): a short request, normal timeouts. */
    fun health(link: PairLink, token: String): HealthSend = HealthSend(token) { path -> open(link, path) }

    /** "Share my calendar" (task 60): a short request, normal timeouts. */
    fun calendar(link: PairLink, token: String): CalendarSend = CalendarSend(token) { path -> open(link, path) }

    fun pair(link: PairLink, timeoutMs: Int = 8000): PairResult {
        val conn = open(link, "/api/phone/pair", timeoutMs)
        return try {
            conn.requestMethod = "POST"
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/json")
            conn.outputStream.use { it.write("{\"code\": \"${link.code}\"}".toByteArray()) }
            when (conn.responseCode) {
                200 -> {
                    val body = conn.inputStream.use { it.readBytes().decodeToString() }
                    tokenFrom(body)?.let { PairResult.Paired(it, link.host) } ?: PairResult.WrongCode()
                }
                else -> PairResult.WrongCode()
            }
        } catch (e: SSLException) {
            if (generateSequence<Throwable>(e) { it.cause }.any { it is CertificateException })
                PairResult.WrongLaptop() else PairResult.Unreachable()
        } catch (e: IOException) {
            PairResult.Unreachable()
        } finally {
            conn.disconnect()
        }
    }
}

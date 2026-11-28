package org.enclave.collector

// Plain Kotlin + java.* only (no Android classes), so it is unit-tested on the build machine.
// Laptop side: keystone/phone.py (task 49a). The QR there holds:
//   enclave://pair?h=<laptop LAN IPv4>&p=<port>&c=<6-digit one-time code>&f=<SHA-256 of the cert>

import java.net.URI
import java.security.MessageDigest
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import javax.net.ssl.SSLContext
import javax.net.ssl.X509TrustManager

/** What the laptop's "Pair phone" QR says. */
data class PairLink(val host: String, val port: Int, val code: String, val fingerprint: String) {
    companion object {
        private val IPV4 = Regex("""^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$""")
        private val CODE = Regex("""^\d{6}$""")
        private val FP = Regex("""^[0-9A-F]{64}$""")

        /** Read the QR text. Anything that isn't exactly an Enclave pairing link -> null. */
        fun parse(text: String?): PairLink? {
            if (text == null) return null
            val uri = try { URI(text.trim()) } catch (e: Exception) { return null }
            if (uri.scheme != "enclave" || uri.host != "pair") return null
            val q = (uri.rawQuery ?: return null).split("&").mapNotNull {
                val i = it.indexOf('=')
                if (i <= 0) null else it.substring(0, i) to it.substring(i + 1)
            }.toMap()
            val host = q["h"] ?: return null
            val ip = IPV4.matchEntire(host) ?: return null          // a LAN address, never a name
            if (ip.groupValues.drop(1).any { it.toInt() > 255 }) return null
            val port = q["p"]?.toIntOrNull() ?: return null
            if (port !in 1..65535) return null
            val code = q["c"] ?: return null
            if (!CODE.matches(code)) return null
            val fp = (q["f"] ?: return null).replace(":", "").uppercase()
            if (!FP.matches(fp)) return null
            return PairLink(host, port, code, fp)
        }
    }
}

/** SHA-256 of a certificate's DER bytes as 64 upper-case hex characters (same as phone.py). */
fun sha256Hex(der: ByteArray): String =
    MessageDigest.getInstance("SHA-256").digest(der).joinToString("") { "%02X".format(it) }

/**
 * Trusts exactly one certificate: the one whose fingerprint was in the QR.
 * The laptop's certificate is self-signed, so the normal "is it signed by a known company"
 * check can't work; instead we check it is *the same* certificate the laptop showed us.
 * Anything else (another device on the Wi-Fi pretending to be the laptop) is refused.
 */
class PinnedTrustManager(fingerprint: String) : X509TrustManager {
    private val expected = fingerprint.replace(":", "").uppercase().toByteArray()

    override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) {
        val cert = chain?.firstOrNull() ?: throw CertificateException("No certificate")
        val seen = sha256Hex(cert.encoded).toByteArray()
        if (!MessageDigest.isEqual(seen, expected)) {
            throw CertificateException("Certificate does not match the pairing QR")
        }
    }

    override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) {
        throw CertificateException("Not a server")
    }

    override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()

    fun sslContext(): SSLContext =
        SSLContext.getInstance("TLS").apply { init(null, arrayOf(this@PinnedTrustManager), null) }
}

/** The laptop's answer to /api/phone/pair: {"token": "..."} (token_urlsafe characters). */
fun tokenFrom(json: String): String? =
    Regex(""""token"\s*:\s*"([A-Za-z0-9_\-]{16,})"""").find(json)?.groupValues?.get(1)

/**
 * The paired laptop and the session token. In memory only: never saved on the phone, so
 * closing the app (or locking Enclave on the laptop) means pairing again.
 */
object PhoneSession {
    @Volatile var link: PairLink? = null
        private set
    @Volatile var token: String? = null
        private set

    fun start(link: PairLink, token: String) { this.link = link; this.token = token }
    fun end() { link = null; token = null }
    val paired: Boolean get() = token != null
}

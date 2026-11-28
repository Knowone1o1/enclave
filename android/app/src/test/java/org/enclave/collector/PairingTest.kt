package org.enclave.collector

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.security.cert.CertificateException
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate

class PairingTest {
    private val fp = "62F61C44AF9460E96C0FB35C7919A7B87036D3C58629BEC2A689CA4D09962FB5"
    private val good = "enclave://pair?h=192.168.1.20&p=8443&c=042917&f=$fp"

    // A self-signed "Enclave" certificate made like keystone/phone.py's make_cert; fp above is its SHA-256.
    private val certPem = """
        -----BEGIN CERTIFICATE-----
        MIIBEDCBt6ADAgECAgEBMAoGCCqGSM49BAMCMBIxEDAOBgNVBAMMB0VuY2xhdmUw
        HhcNMjYxMTIzMDAwMDAwWhcNMzYxMTIwMDAwMDAwWjASMRAwDgYDVQQDDAdFbmNs
        YXZlMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEZSkJw7rj0XazbAmPIvdCGnLk
        P4E7uTO7sceBry4ykQiD8RcDDe/2Mm0JOoFRffS8ikbgz8cUSY9i660yAfe79jAK
        BggqhkjOPQQDAgNIADBFAiEAyolMFEm8pBqPfZWS6sWOizEacg12SwU/0zLdUj17
        i48CIA5657U7uqT1LhCbkVuO7B3aj8xspDInN/pGc0D502kg
        -----END CERTIFICATE-----
    """.trimIndent()

    private fun cert(): X509Certificate =
        CertificateFactory.getInstance("X.509").generateCertificate(certPem.byteInputStream()) as X509Certificate

    @Test
    fun readsTheLaptopQr() {
        assertEquals(PairLink("192.168.1.20", 8443, "042917", fp), PairLink.parse(good))
    }

    @Test
    fun fingerprintWithColonsOrLowerCaseIsTheSame() {
        val colons = fp.chunked(2).joinToString(":").lowercase()
        assertEquals(fp, PairLink.parse("enclave://pair?h=10.0.0.5&p=8443&c=123456&f=$colons")?.fingerprint)
    }

    @Test
    fun refusesAnythingElse() {
        val bad = listOf(
            null, "", "hello", "https://example.com/?h=1.2.3.4",
            "enclave://other?h=192.168.1.20&p=8443&c=042917&f=$fp",
            "enclave://pair?h=evil.example.com&p=8443&c=042917&f=$fp",   // names, not LAN IPs
            "enclave://pair?h=192.168.1.300&p=8443&c=042917&f=$fp",
            "enclave://pair?h=192.168.1.20&p=0&c=042917&f=$fp",
            "enclave://pair?h=192.168.1.20&p=70000&c=042917&f=$fp",
            "enclave://pair?h=192.168.1.20&p=8443&c=42917&f=$fp",        // 5 digits
            "enclave://pair?h=192.168.1.20&p=8443&c=abcdef&f=$fp",
            "enclave://pair?h=192.168.1.20&p=8443&c=042917&f=${fp.drop(2)}",
            "enclave://pair?h=192.168.1.20&p=8443&c=042917",
        )
        for (text in bad) assertNull(text, PairLink.parse(text))
    }

    @Test
    fun trustsTheCertificateFromTheQr() {
        assertEquals(fp, sha256Hex(cert().encoded))
        PinnedTrustManager(fp).checkServerTrusted(arrayOf(cert()), "ECDHE_ECDSA")   // no exception
    }

    @Test
    fun refusesAWrongFingerprint() {
        val other = "00" + fp.drop(2)
        try {
            PinnedTrustManager(other).checkServerTrusted(arrayOf(cert()), "ECDHE_ECDSA")
            fail("a certificate that isn't in the QR must be refused")
        } catch (e: CertificateException) { /* expected */ }
        try {
            PinnedTrustManager(fp).checkServerTrusted(arrayOf(), "ECDHE_ECDSA")
            fail("no certificate must be refused")
        } catch (e: CertificateException) { /* expected */ }
    }

    @Test
    fun readsTheTokenFromTheAnswer() {
        assertEquals("AbC_d-12345678901234", tokenFrom("{\"token\": \"AbC_d-12345678901234\"}"))
        assertNull(tokenFrom("{\"error\": \"wrong code\"}"))
        assertNull(tokenFrom("{\"token\": \"short\"}"))
    }

    @Test
    fun sessionIsMemoryOnlyAndEnds() {
        PhoneSession.end()
        assertFalse(PhoneSession.paired)
        PhoneSession.start(PairLink.parse(good)!!, "AbC_d-12345678901234")
        assertTrue(PhoneSession.paired)
        PhoneSession.end()
        assertFalse(PhoneSession.paired)
        assertNull(PhoneSession.link)
    }
}

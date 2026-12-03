package com.example.crabit_watch_app

import java.security.KeyPairGenerator
import java.security.Signature
import java.security.spec.ECGenParameterSpec
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PublicManifestSignatureTest {
    private fun newKey(curve: String) = KeyPairGenerator.getInstance("EC").run {
        initialize(ECGenParameterSpec(curve))
        generateKeyPair()
    }

    @Test
    fun acceptsOnlyTheExactManifestFromTheTrustedKey() {
        val key = newKey("secp256r1")
        val manifest = """{"version":"0.3.0-rc.1"}""".toByteArray()
        val signature = Signature.getInstance("SHA256withECDSA").run {
            initSign(key.private)
            update(manifest)
            sign()
        }
        val trusted = key.public.encoded
        assertTrue(PublicManifestSignature.verify(manifest, signature, trusted))
        assertFalse(PublicManifestSignature.verify(manifest + 10.toByte(), signature, trusted))
        assertFalse(PublicManifestSignature.verify(manifest, signature, newKey("secp256r1").public.encoded))
        assertFalse(PublicManifestSignature.verify(manifest, signature, newKey("secp384r1").public.encoded))
        assertFalse(PublicManifestSignature.verify(manifest, signature, byteArrayOf()))
        assertFalse(PublicManifestSignature.verify(manifest, signature, byteArrayOf(1, 2)))
        assertFalse(PublicManifestSignature.verify(manifest, byteArrayOf(), trusted))
        assertFalse(PublicManifestSignature.verify(manifest, ByteArray(70), trusted))
    }
}

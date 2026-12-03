package com.example.crabit_watch_app

import java.io.File
import java.security.KeyPairGenerator
import java.security.Signature
import java.security.spec.ECGenParameterSpec
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class SignedPublicReleaseTest {
    @get:Rule val temporary = TemporaryFolder()

    @Test
    fun unsignedOrUntrustedManifestIsRejectedBeforeReadingPayloads() {
        val reads = mutableListOf<String>()
        assertThrows(IllegalArgumentException::class.java) {
            AndroidWorkshopRelease.loadPublic("v0.3.0-rc.1", "0".repeat(64), byteArrayOf()) { name, _ ->
                reads.add(name)
                byteArrayOf(0)
            }
        }
        assertEquals(listOf("manifest.json", "manifest.sig"), reads)
    }

    @Test
    fun stagesSignedRc1FromCacheAndRejectsChanges() {
        val fixture = System.getenv("CRABIT_TEST_PUBLIC_RELEASE")
        assumeTrue("Requires the downloaded RC1 fixture", !fixture.isNullOrBlank())
        val root = temporary.newFolder()
        val folder = File(root, "public-firmware-cache/latest").apply { check(mkdirs()) }
        for (name in listOf("manifest.json", "stm32-app.elf", "bw16-main.bin", "bw16-extension.bin",
            "bw16-report.json", "bw16-inputs.json")) {
            File(fixture!!, name).copyTo(File(folder, name))
        }
        val manifest = File(folder, "manifest.json").readBytes()
        val digest = "3c948004219549a395a774b18142b823836b6c5eb7e3d411cfc3d0ac47e07416"
        assertEquals(digest, a7Sha256(manifest))
        val keys = KeyPairGenerator.getInstance("EC").run {
            initialize(ECGenParameterSpec("secp256r1"))
            generateKeyPair()
        }
        val signature = Signature.getInstance("SHA256withECDSA").run {
            initSign(keys.private)
            update(manifest)
            sign()
        }
        val sigFile = File(folder, "manifest.sig")
        sigFile.writeBytes(signature)
        val cache = PublicReleaseCache(root)
        fun stage(tag: String = "v0.3.0-rc.1") =
            AndroidWorkshopRelease.loadPublic(tag, digest, keys.public.encoded, cache::read)

        val release = stage()
        assertTrue(release.publicRelease)
        assertTrue(release.needsPairWrite(verifiedPairMatches = true))
        assertEquals("unsupported_source", assertThrows(DfuFailure::class.java) {
            release.requireRomRecoverySource()
        }.code)
        assertEquals("8b0ad588c994477dc089d9063ed1699c", release.buildId)
        release.preparePair()
        assertThrows(IllegalArgumentException::class.java) { stage("v0.3.0-rc.2") }
        val tamperedSignature = signature.clone().also {
            it[it.lastIndex] = (it.last().toInt() xor 1).toByte()
        }
        sigFile.writeBytes(tamperedSignature)
        assertThrows(IllegalArgumentException::class.java) { stage() }
        sigFile.writeBytes(signature)
        File(folder, "bw16-extension.bin").appendBytes(byteArrayOf(0))
        assertThrows(IllegalArgumentException::class.java) { stage() }
    }
}

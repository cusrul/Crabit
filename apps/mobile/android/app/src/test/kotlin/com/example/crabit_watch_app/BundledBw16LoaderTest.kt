package com.example.crabit_watch_app

import java.io.ByteArrayInputStream
import java.io.FileNotFoundException
import java.security.MessageDigest
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class BundledBw16LoaderTest {
    private val bytes = byteArrayOf(1, 2, 3, 4)
    private val spec = Bw16LoaderSpec(
        sha256 = MessageDigest.getInstance("SHA-256").digest(bytes)
            .joinToString("") { "%02x".format(it.toInt() and 0xff) },
        address = PINNED_BW16_LOADER.address,
        length = bytes.size,
    )

    @Test
    fun acceptsVerifiedAssetAndClosesStream() {
        var closed = false
        val input = object : ByteArrayInputStream(bytes) {
            override fun close() {
                closed = true
                super.close()
            }
        }
        assertArrayEquals(bytes, readBundledBw16Loader({ input }, spec))
        assertTrue(closed)
    }

    @Test
    fun missingAssetFailsWithoutFilePicker() {
        val failure = assertThrows(Bw16Failure::class.java) {
            readBundledBw16Loader({ throw FileNotFoundException() }, spec)
        }
        assertEquals("bundled_loader_missing", failure.code)
    }

    @Test
    fun rejectsTruncatedOversizedAndChangedAssets() {
        for (invalid in listOf(bytes.dropLast(1).toByteArray(), bytes + 5, byteArrayOf(4, 3, 2, 1))) {
            val failure = assertThrows(Bw16Failure::class.java) {
                readBundledBw16Loader({ ByteArrayInputStream(invalid) }, spec)
            }
            assertEquals("bundled_loader_invalid", failure.code)
        }
    }
}

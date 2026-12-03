package com.example.crabit_watch_app

import java.nio.ByteBuffer
import java.nio.ByteOrder
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertThrows
import org.junit.Test

class A7ReleasePayloadTest {
    private val buildId = "0123456789abcdef0123456789abcdef"
    private val payload = ByteArray(128).also {
        byteArrayOf(0, 0, 1, 0x20, 9, 0x48, 0, 8).copyInto(it)
        "CRABIT-A7-SDK-UPDATE-v1\u0000update\u0000$buildId\u0000"
            .toByteArray(Charsets.US_ASCII).copyInto(it, 16)
    }

    private fun fixture(): ByteArray {
        val elf = ByteArray(512)
        byteArrayOf(0x7f, 69, 76, 70, 1, 1, 1).copyInto(elf)
        val buf = ByteBuffer.wrap(elf).order(ByteOrder.LITTLE_ENDIAN)
        buf.putShort(16, 2).putShort(18, 40).putInt(20, 1)
            .putInt(24, 0x0800_4809).putInt(28, 52).putShort(42, 32).putShort(44, 3)
        fun load(at: Int, offset: Int, paddr: Int, bytes: Int, memBytes: Int) {
            buf.putInt(at, 1).putInt(at + 4, offset).putInt(at + 8, 0x2000_0000)
                .putInt(at + 12, paddr).putInt(at + 16, bytes).putInt(at + 20, memBytes)
        }
        load(52, 384, 0x0800_4840, 64, 64)
        load(84, 256, 0x0800_4800, 64, 64)
        load(116, 0, 0x2000_0000, 0, 512)
        payload.copyInto(elf, 256, 0, 64)
        payload.copyInto(elf, 384, 64)
        return elf
    }

    @Test
    fun `takes file bytes in physical load order and omits BSS`() {
        val elf = fixture()
        assertArrayEquals(payload, extractA7ReleasePayload(elf, a7Sha256(elf), buildId))
    }

    @Test
    fun `wrong digest or build ID cannot prepare an update`() {
        val elf = fixture()
        assertThrows(IllegalArgumentException::class.java) {
            extractA7ReleasePayload(elf, "0".repeat(64), buildId)
        }
        assertThrows(IllegalArgumentException::class.java) {
            extractA7ReleasePayload(elf, a7Sha256(elf), "0".repeat(32))
        }
    }

    @Test
    fun `rejects gaps overlaps overflow out of partition and invalid vectors`() {
        val invalid = listOf(
            28 to -1,             // program header offset interpreted unsigned
            56 to -4,             // file offset interpreted unsigned
            64 to 0x0800_4848,    // gap
            64 to 0x0800_4838,    // overlap
            64 to 0x0803_A800,    // identity page
            68 to 65,             // filesz greater than memsz
            256 to 0,             // invalid initial MSP
        )
        for ((at, value) in invalid) {
            val elf = fixture()
            ByteBuffer.wrap(elf).order(ByteOrder.LITTLE_ENDIAN).putInt(at, value)
            assertThrows("bad word at $at", IllegalArgumentException::class.java) {
                extractA7ReleasePayload(elf, a7Sha256(elf), buildId)
            }
        }
    }
}

package com.example.crabit_watch_app

import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * Extracts the canonical App bytes from an ELF already audited by the host
 * release builder. The caller supplies the trusted manifest pin, not a digest
 * learned from the file. No USB or release-selection policy belongs here.
 */
internal fun extractA7ReleasePayload(elf: ByteArray, elfSha256: String, buildId: String): ByteArray {
    require(elf.size in 52..MAX_A7_ELF_BYTES) { "A7 ELF size is out of bounds" }
    require(buildId.matches(Regex("[0-9a-f]{32}"))) { "Invalid A7 build ID" }
    val data = elf.copyOf()
    require(a7Sha256(data) == elfSha256) { "A7 ELF does not match the release digest" }
    val header = ByteBuffer.wrap(data).order(ByteOrder.LITTLE_ENDIAN)
    fun u32(at: Int) = header.getInt(at).toLong() and 0xffff_ffffL
    fun u16(at: Int) = header.getShort(at).toInt() and 0xffff
    require(data.copyOfRange(0, 7).contentEquals(byteArrayOf(0x7f, 69, 76, 70, 1, 1, 1)) &&
        u16(16) == 2 && u16(18) == 40 && u32(20) == 1L
    ) { "Expected a little-endian ARM ELF32 executable" }
    val programOffset = u32(28)
    val count = u16(44)
    require(u16(42) == 32 && count > 0 && programOffset >= 52 &&
        programOffset + 32L * count <= data.size &&
        u32(24) in A7Layout.APP.toLong() until A7Layout.IDENTITY.toLong()
    ) { "Invalid A7 ELF program table or entry point" }

    data class Segment(val address: Int, val offset: Int, val size: Int)
    val segments = buildList {
        repeat(count) { index ->
            val at = programOffset.toInt() + index * 32
            if (u32(at) != 1L) return@repeat
            val size = u32(at + 16)
            if (size == 0L) return@repeat // BSS-only segment contributes no Flash bytes.
            val address = u32(at + 12) // Physical load address, not RAM VMA.
            val offset = u32(at + 4)
            require(size <= u32(at + 20) && offset + size <= data.size &&
                address >= A7Layout.APP && address + size <= A7Layout.IDENTITY
            ) { "A7 ELF load segment exceeds its file or the App window" }
            add(Segment(address.toInt(), offset.toInt(), size.toInt()))
        }
    }.sortedBy { it.address }

    var end = A7Layout.APP
    for (segment in segments) {
        require(segment.address == end) { "A7 ELF Flash segments overlap or have a gap" }
        end += segment.size
    }
    val size = end - A7Layout.APP
    require(size >= 8 && size % 8 == 0) { "A7 ELF payload is empty or not doubleword aligned" }
    val payload = ByteArray(size)
    for (segment in segments) {
        data.copyInto(payload, segment.address - A7Layout.APP, segment.offset, segment.offset + segment.size)
    }
    require(payload.containsAscii("CRABIT-A7-SDK-UPDATE-v1\u0000") &&
        payload.containsAscii("update\u0000") && !payload.containsAscii("rollback\u0000") &&
        payload.containsAscii("$buildId\u0000")
    ) { "A7 ELF payload is not the selected SDK update build" }
    A7BootRecord.encodeCommitRecord(payload) // Same vector checks as the writer, before USB.
    return payload
}

private const val MAX_A7_ELF_BYTES = 16 * 1024 * 1024

private fun ByteArray.containsAscii(text: String): Boolean {
    val pattern = text.toByteArray(Charsets.US_ASCII)
    return (0..size - pattern.size).any { start ->
        pattern.indices.all { i -> this[start + i] == pattern[i] }
    }
}

package com.example.crabit_watch_app

import java.security.MessageDigest

/**
 * The fixed A7 Flash geometry from tools/crabit_stm32_layout_gate.py.
 *
 * All ranges are half-open. Pages 0-7 (resident), 117 (identity), 118-119
 * (App KV) and 120-127 (Store/Settings) are never erased or programmed by
 * [A7AppTransaction].
 */
internal object A7Layout {
    const val BASE = 0x0800_0000
    const val PAGE_BYTES = 0x800
    const val COMMIT = BASE + 8 * PAGE_BYTES
    const val APP = BASE + 9 * PAGE_BYTES
    const val IDENTITY = BASE + 117 * PAGE_BYTES
    const val STORE = BASE + 120 * PAGE_BYTES
    const val SETTINGS = BASE + 127 * PAGE_BYTES
    const val FLASH_END = BASE + 128 * PAGE_BYTES
    const val APP_CAPACITY = IDENTITY - APP
    const val COMMIT_PAGE = 8
    const val FIRST_APP_PAGE = 9
    const val LAST_APP_PAGE = 116
    const val COMMIT_RECORD_BYTES = 32
}

/**
 * The resident-compatible commit record codec from tools/crabit_boot_record.py.
 *
 * The CRC is the STM32 CRC unit default: polynomial 0x04C11DB7, initial value
 * 0xFFFFFFFF, no reflection and no final xor. The App CRC pads the payload with
 * 0xFF to a four-byte boundary in memory order.
 */
internal object A7BootRecord {
    const val MAGIC = 0x31424352 // "RCB1"
    const val VERSION = 1
    const val FLAG_VALID = 1
    const val APP_BASE = A7Layout.APP
    const val APP_END = A7Layout.BASE + 120 * A7Layout.PAGE_BYTES
    const val RECORD_BYTES = A7Layout.COMMIT_RECORD_BYTES
    const val PAGE_BYTES = A7Layout.PAGE_BYTES

    fun stm32Crc32(data: ByteArray): Int {
        var crc = 0xFFFF_FFFF.toInt()
        for (byte in data) {
            crc = crc xor ((byte.toInt() and 0xFF) shl 24)
            repeat(8) {
                crc = if ((crc and Int.MIN_VALUE) != 0) {
                    (crc shl 1) xor 0x04C1_1DB7
                } else {
                    crc shl 1
                }
            }
        }
        return crc
    }

    fun applicationCrc(payload: ByteArray): Int {
        val padded = if (payload.size % 4 == 0) payload else {
            payload.copyOf(payload.size + (4 - payload.size % 4)).also {
                it.fill(0xFF.toByte(), payload.size, it.size)
            }
        }
        return stm32Crc32(padded)
    }

    fun encodeCommitRecord(payload: ByteArray): ByteArray {
        if (payload.size > APP_END - APP_BASE) {
            throw IllegalArgumentException("Application payload exceeds the recovery partition")
        }
        val (msp, reset) = checkedVectors(payload)
        val record = ByteArray(RECORD_BYTES)
        putLe32(record, 0, MAGIC)
        putLe32(record, 4, VERSION)
        putLe32(record, 8, payload.size)
        putLe32(record, 12, applicationCrc(payload))
        putLe32(record, 16, msp)
        putLe32(record, 20, reset)
        putLe32(record, 24, FLAG_VALID)
        putLe32(record, 28, stm32Crc32(record.copyOfRange(0, 28)))
        return record
    }

    fun commitPage(record: ByteArray): ByteArray {
        if (record.size != RECORD_BYTES) {
            throw IllegalArgumentException("Commit record must be exactly 32 bytes")
        }
        val page = ByteArray(PAGE_BYTES) { 0xFF.toByte() }
        record.copyInto(page)
        return page
    }

    fun deriveCommitPage(payload: ByteArray): ByteArray =
        commitPage(encodeCommitRecord(payload))

    private fun checkedVectors(payload: ByteArray): Pair<Int, Int> {
        if (payload.size < 8) {
            throw IllegalArgumentException("Application payload lacks reset vectors")
        }
        val msp = le32(payload, 0)
        val reset = le32(payload, 4)
        if (
            !(msp > 0x2000_0000 && msp <= 0x2001_0000) &&
            !(msp > 0x1000_0000 && msp <= 0x1000_4000)
        ) {
            throw IllegalArgumentException("Application initial MSP is outside STM32 RAM")
        }
        if (msp % 8 != 0) {
            throw IllegalArgumentException("Application initial MSP is not 8-byte aligned")
        }
        if ((reset and 1) == 0) {
            throw IllegalArgumentException("Application reset vector lacks the Thumb bit")
        }
        val entry = reset and -2
        if (entry < APP_BASE + 8 || entry > APP_BASE + payload.size - 2) {
            throw IllegalArgumentException("Application reset vector is outside the image")
        }
        return msp to reset
    }
}

/**
 * One independently pinned A7 App artifact.
 *
 * This is deliberately only a payload digest pin. It is not a device
 * attestation. The caller must separately hold the live A7 protocol-1 response
 * from the selected watch and session before calling [A7AppTransaction.run].
 */
internal data class A7AppPin(
    val payloadSha256: String,
    val protocol: Int = PROTOCOL_1,
) {
    init {
        require(HEX64.matches(payloadSha256)) {
            "A7 payload pin must be 64 lowercase hexadecimal characters"
        }
        require(protocol == PROTOCOL_1) {
            "A7 transaction requires the confirmed update protocol 1"
        }
    }

    companion object {
        const val PROTOCOL_1 = 1
        private val HEX64 = Regex("[0-9a-f]{64}")
    }
}

/**
 * The small byte/erase surface used by [A7AppTransaction]. Tests implement it
 * with an in-memory Flash; production implementations are supplied later.
 *
 * An implementation must return an exact-length copy from [read], erase exactly
 * one page from [erase] (rejecting anything except page 8 or App pages 9-116),
 * and program only a range that this transaction erased. It must not retry,
 * reset, jump (GO) or fall back to another transport.
 */
internal interface A7Transport {
    fun read(start: Int, length: Int): ByteArray

    fun erase(page: Int)

    fun program(start: Int, data: ByteArray)
}

internal class A7TransactionFailure(
    val code: String,
    override val message: String,
) : Exception(message)

internal data class A7AppTransactionResult(
    val appSha256: String,
    val commitPageSha256: String,
    val storeSha256: String,
    val settingsSha256: String,
)

/**
 * The pure offline App/commit transaction for the A7 protocol-1 handoff.
 *
 * This is the `verify_layout=False` path from tools/crabit_stm32_a7_cube.py:
 * the live A7 application already answered protocol 1, so resident pages 0-7
 * and identity page 117 are not re-proved here. The transaction still verifies
 * the pinned payload digest, the exact A7 geometry, every readback including
 * the erased tail, and the Store/Settings invariants before and after commit.
 *
 * Caller-owned preconditions:
 * - The selected watch has answered A7 update protocol 1 on the same live
 *   session that [transport] is bound to. This class cannot prove identity.
 * - [pin] is the SHA-256 of the exact artifact bytes the user approved.
 * - [transport] is already bound to that watch/session and implements at most
 *   one operation per call. This class never retries, resets, powers, or GOes.
 *
 * The payload is copied when the transaction is constructed. Local pin,
 * geometry and commit-record validation all happen before the first transport
 * call. The mandatory [precondition] must throw unless A7 layout 3 and
 * protocol 1 were proven on the CDC side and the transport is still bound
 * to that same watch's freshly enumerated ROM session.
 * The transaction is one-shot even when validation or transport throws.
 */
internal class A7AppTransaction(
    payloadBytes: ByteArray,
    private val pin: A7AppPin,
    private val transport: A7Transport,
    private val precondition: () -> Unit,
) {
    private val payload: ByteArray = payloadBytes.copyOf()
    private val erased = ArrayList<Span>()
    private var started = false

    fun run(): A7AppTransactionResult {
        check(!started) { "A7AppTransaction is one-shot" }
        started = true

        val actualSha256 = a7Sha256(payload)
        if (actualSha256 != pin.payloadSha256) {
            fail("pin_mismatch", "A7 载荷 SHA-256 与固定值不一致；未调用传输")
        }
        if (payload.size < 8 || payload.size > A7Layout.APP_CAPACITY || payload.size % 8 != 0) {
            fail(
                "payload_geometry",
                "A7 载荷必须按 8 字节对齐并位于第 9-116 页内",
            )
        }
        val programEnd = A7Layout.APP + payload.size
        val eraseEnd = roundUp(programEnd, A7Layout.PAGE_BYTES)
        if (programEnd > eraseEnd || eraseEnd > A7Layout.IDENTITY) {
            fail("payload_geometry", "对齐后的 A7 操作离开受保护分区")
        }
        val commitPage = try {
            A7BootRecord.deriveCommitPage(payload)
        } catch (error: IllegalArgumentException) {
            fail("payload_vector", error.message ?: "A7 载荷向量无效")
        }
        try {
            precondition()
        } catch (failure: A7TransactionFailure) {
            throw failure
        } catch (error: Exception) {
            fail("precondition_failed", error.message ?: "A7 前置条件失败")
        }

        val storeBefore = read(A7Layout.STORE, A7Layout.SETTINGS)
        val settingsBefore = read(A7Layout.SETTINGS, A7Layout.FLASH_END)
        val storeSha256 = a7Sha256(storeBefore)
        val settingsSha256 = a7Sha256(settingsBefore)

        // Invalidate the old record first, then require a full erased page.
        erasePage(A7Layout.COMMIT_PAGE)
        val invalidCommit = read(A7Layout.COMMIT, A7Layout.APP)
        if (!allErased(invalidCommit)) {
            fail("commit_invalidate_failed", "旧提交页未完全擦除；未写应用")
        }

        // Erase exactly the page-rounded App extent, one verified page at a
        // time, and never page 117 or later.
        val firstPage = (A7Layout.APP - A7Layout.BASE) / A7Layout.PAGE_BYTES
        val lastPage = (eraseEnd - A7Layout.BASE) / A7Layout.PAGE_BYTES - 1
        if (firstPage != A7Layout.FIRST_APP_PAGE || lastPage > A7Layout.LAST_APP_PAGE) {
            fail("payload_geometry", "A7 应用页范围超出第 9-116 页")
        }
        for (page in firstPage..lastPage) {
            erasePage(page)
        }

        programErased(A7Layout.APP, payload.copyOf())
        val appReadback = read(A7Layout.APP, eraseEnd)
        val expectedReadback = ByteArray(eraseEnd - A7Layout.APP) { 0xFF.toByte() }
        payload.copyInto(expectedReadback)
        if (!appReadback.contentEquals(expectedReadback)) {
            fail("app_readback_mismatch", "应用或擦除尾部回读不一致；未发送提交")
        }

        // Re-check the protected owner ranges immediately before commit.
        val storeBeforeCommit = read(A7Layout.STORE, A7Layout.SETTINGS)
        val settingsBeforeCommit = read(A7Layout.SETTINGS, A7Layout.FLASH_END)
        if (
            !storeBeforeCommit.contentEquals(storeBefore) ||
            !settingsBeforeCommit.contentEquals(settingsBefore)
        ) {
            fail("protected_changed", "Store 或 Settings 在提交前发生变化；未发送提交")
        }

        programErased(A7Layout.COMMIT, commitPage.copyOf())
        val commitReadback = read(A7Layout.COMMIT, A7Layout.APP)
        if (!commitReadback.contentEquals(commitPage)) {
            fail("commit_readback_mismatch", "最终提交页回读不一致")
        }

        // A commit is only reported after the same protected ranges still match.
        val storeAfter = read(A7Layout.STORE, A7Layout.SETTINGS)
        val settingsAfter = read(A7Layout.SETTINGS, A7Layout.FLASH_END)
        if (
            !storeAfter.contentEquals(storeBefore) ||
            !settingsAfter.contentEquals(settingsBefore)
        ) {
            fail("protected_changed", "Store 或 Settings 在提交后发生变化")
        }

        return A7AppTransactionResult(
            appSha256 = actualSha256,
            commitPageSha256 = a7Sha256(commitPage),
            storeSha256 = storeSha256,
            settingsSha256 = settingsSha256,
        )
    }

    private fun erasePage(page: Int) {
        if (page != A7Layout.COMMIT_PAGE &&
            page !in A7Layout.FIRST_APP_PAGE..A7Layout.LAST_APP_PAGE
        ) {
            fail("erase_range", "擦除页 $page 不在 A7 提交页或应用页范围内")
        }
        try {
            transport.erase(page)
        } catch (failure: A7TransactionFailure) {
            throw failure
        } catch (error: Exception) {
            fail("erase_failed", error.message ?: "擦除 A7 页 $page 失败")
        }
        val start = A7Layout.BASE + page * A7Layout.PAGE_BYTES
        erased.add(Span(start, start + A7Layout.PAGE_BYTES))
    }

    private fun programErased(start: Int, data: ByteArray) {
        val end = start + data.size
        if (!isErased(start, end)) {
            fail("program_range", "编程范围不在本次已擦除的 A7 范围内")
        }
        try {
            transport.program(start, data.copyOf())
        } catch (failure: A7TransactionFailure) {
            throw failure
        } catch (error: Exception) {
            fail("program_failed", error.message ?: "编程 A7 范围失败")
        }
    }

    private fun isErased(start: Int, end: Int): Boolean {
        var cursor = start
        while (cursor < end) {
            val span = erased.firstOrNull { cursor >= it.start && cursor < it.end }
                ?: return false
            cursor = minOf(end, span.end)
        }
        return true
    }

    private fun read(start: Int, end: Int): ByteArray {
        val length = end - start
        if (length <= 0 || start < A7Layout.BASE || end > A7Layout.FLASH_END) {
            fail("read_range", "读取范围超出固定 Flash 边界")
        }
        val data = try {
            transport.read(start, length)
        } catch (failure: A7TransactionFailure) {
            throw failure
        } catch (error: Exception) {
            fail("read_failed", error.message ?: "读取 A7 范围失败")
        }
        if (data.size != length) {
            fail("short_read", "A7 回读长度为 ${data.size}，期望 $length")
        }
        return data.copyOf()
    }

    private fun fail(code: String, message: String): Nothing =
        throw A7TransactionFailure(code, message)

    private data class Span(val start: Int, val end: Int)

    private companion object {
        fun roundUp(value: Int, alignment: Int): Int =
            ((value + alignment - 1) / alignment) * alignment

        fun allErased(data: ByteArray, from: Int = 0): Boolean {
            for (index in from until data.size) {
                if (data[index] != 0xFF.toByte()) return false
            }
            return true
        }
    }
}

internal fun a7Sha256(data: ByteArray): String {
    val digest = MessageDigest.getInstance("SHA-256").digest(data)
    val text = StringBuilder(digest.size * 2)
    for (byte in digest) {
        val value = byte.toInt() and 0xFF
        text.append(HEX[value ushr 4]).append(HEX[value and 0x0F])
    }
    return text.toString()
}

private val HEX = "0123456789abcdef".toCharArray()

private fun putLe32(target: ByteArray, offset: Int, value: Int) {
    target[offset] = (value and 0xFF).toByte()
    target[offset + 1] = ((value ushr 8) and 0xFF).toByte()
    target[offset + 2] = ((value ushr 16) and 0xFF).toByte()
    target[offset + 3] = ((value ushr 24) and 0xFF).toByte()
}

private fun le32(source: ByteArray, offset: Int): Int =
    (source[offset].toInt() and 0xFF) or
        ((source[offset + 1].toInt() and 0xFF) shl 8) or
        ((source[offset + 2].toInt() and 0xFF) shl 16) or
        ((source[offset + 3].toInt() and 0xFF) shl 24)

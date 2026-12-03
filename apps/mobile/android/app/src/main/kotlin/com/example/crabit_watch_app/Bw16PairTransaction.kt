package com.example.crabit_watch_app

/**
 * The fixed BW16 pair geometry from tools/flash_bw16.py and
 * docs/guide/build-and-flash.md.
 *
 * All ranges are half-open absolute XIP addresses. The transaction never
 * targets the boot image [FLASH_BASE, MAIN_ADDR), the protected
 * [PROTECTED_START, OTA2_ADDR) gap, the OTA2 validity sector except for its one
 * fixed erase, or anything at or beyond [EXT_END].
 */
internal object Bw16PairLayout {
    const val FLASH_BASE = 0x0800_0000
    const val MAIN_ADDR = 0x0800_6000
    const val MAIN_MAX = 0xF4000
    const val MAIN_END = MAIN_ADDR + MAIN_MAX
    const val PROTECTED_START = MAIN_END
    const val OTA2_ADDR = 0x0810_6000
    const val OTA2_SIZE = 0x1000
    const val PROTECTED_END = OTA2_ADDR
    const val EXT_ADDR = 0x0810_7000
    const val EXT_MAX = 0xF1000
    const val EXT_END = EXT_ADDR + EXT_MAX
    const val PROGRAM_CHUNK = 1024
    const val ERASE_SECTOR = 4096
}

/** The two independently pinned image digests, exactly as approved by the caller. */
internal data class Bw16PairPin(
    val mainSha256: String,
    val extensionSha256: String,
) {
    init {
        require(SHA256.matches(mainSha256)) {
            "BW16 main pin must be 64 lowercase hexadecimal characters"
        }
        require(SHA256.matches(extensionSha256)) {
            "BW16 extension pin must be 64 lowercase hexadecimal characters"
        }
    }

    private companion object {
        val SHA256 = Regex("[0-9a-f]{64}")
    }
}

/**
 * The build report fields ImagePair.validate checks, not a hardware approval.
 *
 * Sizes are JSON numbers; the three placement fields are the report's
 * hexadecimal strings. The transaction re-derives every value from the copied
 * bytes and rejects any mismatch before the first transport byte.
 */
internal data class Bw16PairEvidence(
    val status: String,
    val mainBytes: Long,
    val extensionBytes: Long,
    val mainSha256: String,
    val extensionSha256: String,
    val mainPhysicalEnd: String,
    val extensionOffset: String,
    val extensionEnd: String,
)

/**
 * The caller-owned bridge session after a confirmed READY and RAM loader start.
 *
 * The caller must already have entered the bridge with [bridgeNonce], stopped
 * managed BLE, proven the same watch identity and started the exact
 * [PINNED_BW16_LOADER]. This transaction never sends ENTER, EXIT, BLE-stop,
 * reset, power or line-control bytes; the caller retains bridge EXIT and every
 * recovery decision after a failure.
 */
internal data class Bw16PairSession(
    val target: Bw16Target,
    val loader: Bw16LoaderSpec,
    val bridgeNonce: String,
    val baud: Int = BW16_DEFAULT_BAUD,
)

/**
 * The already-open byte channel of the caller-owned bridge session.
 *
 * [readByte] returns the next byte or -1 when [timeoutMs] expires. [write] must
 * bound its own device write (the host uses 10 s) and throw on failure.
 * Implementations must not retry, reset, change bridge ownership or send bridge
 * control lines.
 */
internal interface Bw16PairTransport {
    fun readByte(timeoutMs: Int): Int

    fun write(data: ByteArray)

    fun setLineCoding(baud: Int)
}

internal data class Bw16PairOutcomes(
    val phase: String = "not_started",
    val spiInitialized: Boolean = false,
    val eraseMayHaveStarted: Boolean = false,
    val eraseStepsCompleted: Int = 0,
    val mainWritten: Boolean = false,
    val extensionWritten: Boolean = false,
    val checksumsVerified: Boolean = false,
)

/**
 * A stopped transaction. [retrySafe] is only a conservative local statement: it
 * is false from the first erase command onward (including a lost erase ACK) and
 * after any checksum-verified write.
 */
internal class Bw16PairFailure(
    val code: String,
    override val message: String,
    val outcomes: Bw16PairOutcomes,
) : Exception(message) {
    val retrySafe: Boolean
        get() = !outcomes.eraseMayHaveStarted && !outcomes.checksumsVerified
}

internal data class Bw16PairResult(
    val mainSha256: String,
    val extensionSha256: String,
    val mainChecksum: Long,
    val extensionChecksum: Long,
    val mainProgramBytes: Int,
    val extensionProgramBytes: Int,
    val mainEraseSectors: Int,
    val extensionEraseSectors: Int,
    val outcomes: Bw16PairOutcomes,
    val imageBaud: Int = BW16_DEFAULT_BAUD,
)

/**
 * The offline paired Flash transaction that starts after the pinned RAM loader
 * is already running.
 *
 * This is the post-loader prefix of tools/flash_bw16.py's `execute`: exactly one
 * SPI-flash init, three bounded erases in host order (OTA2 validity sector,
 * main, extension), a post-erase handshake, one block sequence continuing from
 * main into extension, one execute, then the host's two checksum verifies.
 *
 * Caller-owned preconditions:
 * - [session] is the live READY bridge session and [transport] carries only that
 *   session's bytes. This class cannot prove watch identity or bridge ownership.
 * - [pin] is the SHA-256 of the exact approved pair; [evidence] is the matching
 *   split-build report.
 * - [precondition] runs after all local validation and before the first SPI-init
 *   byte. It must prove the pinned RAM loader has started on that same session
 *   and must not send Flash commands.
 *
 * The pair is copied at construction; [prepare] validates it before opening
 * USB or starting the RAM loader. The transaction is one-shot even when
 * validation, precondition or transport throws. Every timeout or mismatch stops
 * immediately: there is no retry, no reset/power, no recovery and no bridge
 * exit. A lost erase ACK does not prove the previous firmware is intact.
 */
internal class Bw16PairTransaction(
    mainBytes: ByteArray,
    extensionBytes: ByteArray,
    private val pin: Bw16PairPin,
    private val evidence: Bw16PairEvidence,
    private val clock: () -> Long = { System.nanoTime() / 1_000_000L },
    private val pause: (Long) -> Unit = { Thread.sleep(it) },
    val baud: Int = BW16_DEFAULT_BAUD,
) {
    private val main: ByteArray = mainBytes.copyOf()
    private val extension: ByteArray = extensionBytes.copyOf()
    private val outcomes = MutableOutcomes()
    private var prepared: Plan? = null
    private lateinit var transport: Bw16PairTransport
    private var used = false

    init {
        require(baud == BW16_DEFAULT_BAUD || baud == BW16_FAST_BAUD) {
            "BW16 image transfer supports only 115200 or 921600 baud"
        }
    }

    fun prepare() {
        check(!used) { "Bw16PairTransaction is one-shot" }
        if (prepared == null) prepared = validateArtifacts()
    }

    fun run(
        session: Bw16PairSession,
        transport: Bw16PairTransport,
        precondition: () -> Unit,
    ): Bw16PairResult {
        check(!used) { "Bw16PairTransaction is one-shot" }
        used = true
        val plan = prepared ?: validateArtifacts()
        validateSession(session)
        this.transport = transport
        outcomes.phase = "precondition"
        try {
            precondition()
        } catch (failure: Bw16PairFailure) {
            throw failure
        } catch (error: Exception) {
            fail("precondition_failed", error.message ?: "BW16 配对前置条件失败")
        }

        outcomes.phase = "spi_init"
        send(SPI_INIT_COMMAND, ACK_TIMEOUT_MS)
        outcomes.spiInitialized = true

        outcomes.phase = "erase_ota2"
        eraseBlock(Bw16PairLayout.OTA2_ADDR, Bw16PairLayout.OTA2_SIZE / Bw16PairLayout.ERASE_SECTOR)
        outcomes.phase = "erase_main"
        eraseBlock(Bw16PairLayout.MAIN_ADDR, plan.mainEraseSectors)
        outcomes.phase = "erase_extension"
        eraseBlock(Bw16PairLayout.EXT_ADDR, plan.extensionEraseSectors)

        outcomes.phase = if (baud == BW16_DEFAULT_BAUD) "post_erase_handshake" else "post_erase_sync"
        waitSync(1, SYNC_TIMEOUT_MS)

        if (baud != BW16_DEFAULT_BAUD) {
            outcomes.phase = "negotiate_fast"
            send(BW16_FAST_BAUD_COMMAND, ACK_TIMEOUT_MS)
            outcomes.phase = "set_fast_line_coding"
            setLineCoding(baud)
            outcomes.phase = "confirm_fast_handshake"
            handshake()
        } else {
            handshake()
        }

        outcomes.phase = "write_main"
        val nextSequence = writeBlock(main, Bw16PairLayout.MAIN_ADDR, 1)
        outcomes.mainWritten = true
        outcomes.phase = "write_extension"
        writeBlock(extension, Bw16PairLayout.EXT_ADDR, nextSequence)
        outcomes.extensionWritten = true

        outcomes.phase = "finish_write"
        send(EXECUTE_COMMAND, ACK_TIMEOUT_MS)
        if (baud != BW16_DEFAULT_BAUD) {
            outcomes.phase = "restore_default_baud"
            setLineCoding(BW16_DEFAULT_BAUD)
        }
        outcomes.phase = "pre_verify_sync"
        waitSync(1, SYNC_TIMEOUT_MS)

        outcomes.phase = "verify_main"
        val mainChecksum = verify(Bw16PairLayout.MAIN_ADDR, main)
        outcomes.phase = "verify_extension"
        val extensionChecksum = verify(Bw16PairLayout.EXT_ADDR, extension)
        outcomes.checksumsVerified = true
        outcomes.phase = "complete"

        return Bw16PairResult(
            mainSha256 = plan.mainSha256,
            extensionSha256 = plan.extensionSha256,
            mainChecksum = mainChecksum,
            extensionChecksum = extensionChecksum,
            mainProgramBytes = plan.mainProgramBytes,
            extensionProgramBytes = plan.extensionProgramBytes,
            mainEraseSectors = plan.mainEraseSectors,
            extensionEraseSectors = plan.extensionEraseSectors,
            outcomes = outcomes.snapshot(),
            imageBaud = baud,
        )
    }

    private fun validateArtifacts(): Plan {
        outcomes.phase = "validate"
        if (main.isEmpty() || main.size > Bw16PairLayout.MAIN_MAX || main.size % 4 != 0) {
            fail(
                "main_geometry",
                "主镜像必须非空、按 4 字节对齐且不超过 0xF4000 字节",
            )
        }
        if (
            extension.isEmpty() ||
            extension.size > Bw16PairLayout.EXT_MAX ||
            extension.size % 4 != 0
        ) {
            fail(
                "extension_geometry",
                "扩展镜像必须非空、按 4 字节对齐且不超过 0xF1000 字节",
            )
        }

        val mainProgramBytes = roundUp(main.size, Bw16PairLayout.PROGRAM_CHUNK)
        val mainEraseBytes = roundUp(main.size, Bw16PairLayout.ERASE_SECTOR)
        val extensionProgramBytes = roundUp(extension.size, Bw16PairLayout.PROGRAM_CHUNK)
        val extensionEraseBytes = roundUp(extension.size, Bw16PairLayout.ERASE_SECTOR)
        if (
            mainProgramBytes > Bw16PairLayout.MAIN_MAX ||
            mainEraseBytes > Bw16PairLayout.MAIN_MAX ||
            Bw16PairLayout.MAIN_ADDR + mainProgramBytes > Bw16PairLayout.PROTECTED_START ||
            Bw16PairLayout.MAIN_ADDR + mainEraseBytes > Bw16PairLayout.PROTECTED_START
        ) {
            fail("main_geometry", "主镜像按 1 KiB 编程/4 KiB 擦除取整后越过保护边界")
        }
        if (
            extensionProgramBytes > Bw16PairLayout.EXT_MAX ||
            extensionEraseBytes > Bw16PairLayout.EXT_MAX ||
            Bw16PairLayout.EXT_ADDR + extensionProgramBytes > Bw16PairLayout.EXT_END ||
            Bw16PairLayout.EXT_ADDR + extensionEraseBytes > Bw16PairLayout.EXT_END
        ) {
            fail("extension_geometry", "扩展镜像按 1 KiB 编程/4 KiB 擦除取整后越过固定区")
        }

        val mainSha256 = bw16Sha256(main)
        val extensionSha256 = bw16Sha256(extension)
        if (mainSha256 != pin.mainSha256) {
            fail("main_pin_mismatch", "主镜像 SHA-256 与批准值不一致；未发送任何字节")
        }
        if (extensionSha256 != pin.extensionSha256) {
            fail("extension_pin_mismatch", "扩展镜像 SHA-256 与批准值不一致；未发送任何字节")
        }
        validateEvidence(mainSha256, extensionSha256)

        return Plan(
            mainSha256 = mainSha256,
            extensionSha256 = extensionSha256,
            mainProgramBytes = mainProgramBytes,
            extensionProgramBytes = extensionProgramBytes,
            mainEraseSectors = mainEraseBytes / Bw16PairLayout.ERASE_SECTOR,
            extensionEraseSectors = extensionEraseBytes / Bw16PairLayout.ERASE_SECTOR,
            mainChecksum = wordChecksum(main),
            extensionChecksum = wordChecksum(extension),
        )
    }

    private fun validateEvidence(mainSha256: String, extensionSha256: String) {
        if (evidence.status != "PASS") {
            fail("evidence_status", "构建报告状态不是 PASS；未发送任何字节")
        }
        if (evidence.mainBytes != main.size.toLong()) {
            fail("evidence_main_bytes", "构建报告主镜像长度不一致")
        }
        if (evidence.extensionBytes != extension.size.toLong()) {
            fail("evidence_extension_bytes", "构建报告扩展镜像长度不一致")
        }
        if (evidence.mainSha256 != mainSha256) {
            fail("evidence_main_sha", "构建报告主镜像 SHA-256 不一致")
        }
        if (evidence.extensionSha256 != extensionSha256) {
            fail("evidence_extension_sha", "构建报告扩展镜像 SHA-256 不一致")
        }
        val expectedMainPhysicalEnd =
            (Bw16PairLayout.MAIN_ADDR - Bw16PairLayout.FLASH_BASE + main.size).toLong()
        if (parseEvidence(evidence.mainPhysicalEnd, "main_end") != expectedMainPhysicalEnd) {
            fail("evidence_main_end", "构建报告主镜像物理结束地址不一致")
        }
        val expectedExtensionOffset =
            (Bw16PairLayout.EXT_ADDR - Bw16PairLayout.FLASH_BASE).toLong()
        if (parseEvidence(evidence.extensionOffset, "extension_offset") != expectedExtensionOffset) {
            fail("evidence_extension_offset", "构建报告扩展镜像起点不一致")
        }
        val expectedExtensionEnd =
            (Bw16PairLayout.EXT_ADDR - Bw16PairLayout.FLASH_BASE + extension.size).toLong()
        if (parseEvidence(evidence.extensionEnd, "extension_end") != expectedExtensionEnd) {
            fail("evidence_extension_end", "构建报告扩展镜像结束地址不一致")
        }
    }

    private fun validateSession(session: Bw16PairSession) {
        if (session.loader != PINNED_BW16_LOADER) {
            fail("session_loader", "会话不是固定的 BW16 RAM 加载器；未发送任何字节")
        }
        if (!BRIDGE_NONCE.matches(session.bridgeNonce)) {
            fail("session_bridge", "桥接会话 nonce 必须是 8 位小写十六进制")
        }
        if (!Regex("[0-9A-F]{12}").matches(session.target.serial) ||
            session.target.scheme != "a7" || session.target.layout != 3L ||
            !Regex("[0-9a-f]{32}").matches(session.target.build)
        ) {
            fail("session_target", "目标不是已经确认身份的 A7 布局 3 手表")
        }
        if (session.baud != baud) {
            fail("session_baud", "会话速率与本次配对写入的速率不一致；未发送任何字节")
        }
    }

    private fun parseEvidence(raw: String, field: String): Long {
        val text = raw.trim()
        val value = if (text.startsWith("0x", ignoreCase = true)) {
            text.substring(2).toLongOrNull(16)
        } else {
            text.toLongOrNull(10)
        }
        if (value == null || value < 0) {
            fail("evidence_$field", "构建报告字段 $field 不是有效的非负整数")
        }
        return value
    }

    private fun eraseBlock(address: Int, sectors: Int) {
        if (sectors <= 0 || sectors > 0xFFFF) {
            fail("erase_range", "擦除扇区数 $sectors 超出 16 位协议范围")
        }
        val command = ByteArray(6)
        command[0] = ERASE.toByte()
        putLe24(command, 1, address and 0xFFFFFF)
        command[4] = (sectors and 0xFF).toByte()
        command[5] = ((sectors ushr 8) and 0xFF).toByte()
        waitSync(1, SYNC_TIMEOUT_MS)
        // Set before the write: a lost ACK cannot prove an erase did not happen.
        outcomes.eraseMayHaveStarted = true
        write(command)
        waitAck(ERASE_ACK_TIMEOUT_MS)
        outcomes.eraseStepsCompleted += 1
    }

    private fun writeBlock(data: ByteArray, address: Int, seqId: Int): Int {
        val chunks = (data.size + CHUNK_SIZE - 1) / CHUNK_SIZE
        waitSync(1, SYNC_TIMEOUT_MS)
        var sequence = seqId
        for (index in 0 until chunks) {
            val packet = ByteArray(PACKET_SIZE)
            packet[0] = BLOCK.toByte()
            packet[1] = (sequence and 0xFF).toByte()
            packet[2] = (sequence.inv() and 0xFF).toByte()
            putLe32(packet, 3, address + index * CHUNK_SIZE)
            val start = index * CHUNK_SIZE
            val end = minOf(start + CHUNK_SIZE, data.size)
            data.copyInto(packet, 7, start, end)
            for (padding in 7 + (end - start) until PACKET_SIZE - 1) {
                packet[padding] = 0xFF.toByte()
            }
            packet[PACKET_SIZE - 1] = uint8Checksum(packet).toByte()
            write(packet)
            waitAck(ACK_TIMEOUT_MS)
            sequence = (sequence + 1) and 0xFF
        }
        return sequence
    }

    private fun verify(address: Int, data: ByteArray): Long {
        waitSync(1, SYNC_TIMEOUT_MS)
        val command = ByteArray(7)
        command[0] = VERIFY.toByte()
        putLe24(command, 1, address and 0xFFFFFF)
        putLe24(command, 4, data.size)
        write(command)

        val response = ByteArray(5)
        var size = 0
        val deadline = clock() + VERIFY_TIMEOUT_MS
        while (clock() < deadline) {
            val byte = readByte()
            if (byte < 0) {
                pauseForRead()
                continue
            }
            if (size == 0 && byte == SYNC) continue
            if (size == 0 && byte != VERIFY) {
                fail(
                    "verify_unexpected_response",
                    "${outcomes.snapshot().phase}: 收到意外校验响应 0x%02X".format(byte),
                )
            }
            response[size] = byte.toByte()
            size += 1
            if (size == response.size) break
        }
        if (size != response.size) {
            fail("verify_timeout", "${outcomes.snapshot().phase}: 校验响应超时")
        }
        val actual = le32(response, 1)
        val expected = wordChecksum(data)
        if (actual != expected) {
            fail(
                "checksum_mismatch",
                "%s: 校验和 0x%08X，期望 0x%08X".format(
                    outcomes.snapshot().phase,
                    actual,
                    expected,
                ),
            )
        }
        return actual
    }

    private fun send(data: ByteArray, ackTimeoutMs: Long) {
        if ((data[0].toInt() and 0xFF) != HANDSHAKE) {
            waitSync(1, SYNC_TIMEOUT_MS)
        }
        write(data)
        waitAck(ackTimeoutMs)
    }

    private fun handshake() {
        send(byteArrayOf(HANDSHAKE.toByte()), ACK_TIMEOUT_MS)
        waitSync(1, SYNC_TIMEOUT_MS)
    }

    private fun waitSync(count: Int, timeoutMs: Long) {
        val deadline = clock() + timeoutMs
        var remaining = count
        while (clock() < deadline) {
            val byte = readByte()
            if (byte < 0) {
                pauseForRead()
                continue
            }
            if (byte == SYNC) {
                remaining -= 1
                if (remaining == 0) return
            } else {
                remaining = count
            }
        }
        fail(
            "sync_timeout",
            "${outcomes.snapshot().phase}: 未在限定时间内收到 $count 个同步字节",
        )
    }

    private fun waitAck(timeoutMs: Long) {
        val deadline = clock() + timeoutMs
        while (clock() < deadline) {
            val byte = readByte()
            if (byte == ACK) return
            if (byte < 0) {
                pauseForRead()
                continue
            }
            if (byte != SYNC) {
                fail(
                    "unexpected_response",
                    "${outcomes.snapshot().phase}: 收到意外响应 0x%02X".format(byte),
                )
            }
        }
        fail("ack_timeout", "${outcomes.snapshot().phase}: 未在限定时间内收到 ACK")
    }

    private fun pauseForRead() {
        try {
            pause(READ_SLICE_MS)
        } catch (_: InterruptedException) {
            Thread.currentThread().interrupt()
            fail("cancelled", "BW16 配对操作已中断")
        }
    }

    private fun classifyCancellation(error: Exception) {
        if (error is InterruptedException) {
            Thread.currentThread().interrupt()
            fail("cancelled", "BW16 配对操作已中断")
        }
        if (error is DfuFailure && error.code == "cancelled") fail("cancelled", error.message)
    }

    private fun readByte(): Int =
        try {
            transport.readByte(READ_SLICE_MS.toInt())
        } catch (failure: Bw16PairFailure) {
            throw failure
        } catch (error: Exception) {
            classifyCancellation(error)
            fail(
                "read_failed",
                "${outcomes.snapshot().phase}: ${error.message ?: "读取手表数据失败"}",
            )
        }

    private fun write(data: ByteArray) {
        try {
            transport.write(data)
        } catch (failure: Bw16PairFailure) {
            throw failure
        } catch (error: Exception) {
            classifyCancellation(error)
            fail(
                "write_failed",
                "${outcomes.snapshot().phase}: ${error.message ?: "写入手表失败"}",
            )
        }
    }

    private fun setLineCoding(value: Int) {
        try {
            transport.setLineCoding(value)
        } catch (failure: Bw16PairFailure) {
            throw failure
        } catch (error: Exception) {
            classifyCancellation(error)
            fail(
                "line_coding_failed",
                "${outcomes.snapshot().phase}: ${error.message ?: "无法设置 CDC 线编码"}",
            )
        }
    }

    private fun fail(code: String, message: String): Nothing =
        throw Bw16PairFailure(code, message, outcomes.snapshot())

    private fun roundUp(value: Int, alignment: Int): Int =
        ((value + alignment - 1) / alignment) * alignment

    private fun uint8Checksum(packet: ByteArray): Int {
        var sum = 0xFF
        for (index in 0 until PACKET_SIZE - 1) {
            sum += packet[index].toInt() and 0xFF
        }
        return sum and 0xFF
    }

    private fun wordChecksum(data: ByteArray): Long {
        var sum = 0L
        var offset = 0
        while (offset < data.size) {
            val word = (data[offset].toLong() and 0xFF) or
                ((data[offset + 1].toLong() and 0xFF) shl 8) or
                ((data[offset + 2].toLong() and 0xFF) shl 16) or
                ((data[offset + 3].toLong() and 0xFF) shl 24)
            sum = (sum + word) and 0xFFFF_FFFFL
            offset += 4
        }
        return sum
    }

    private fun putLe24(target: ByteArray, offset: Int, value: Int) {
        target[offset] = (value and 0xFF).toByte()
        target[offset + 1] = ((value ushr 8) and 0xFF).toByte()
        target[offset + 2] = ((value ushr 16) and 0xFF).toByte()
    }

    private fun putLe32(target: ByteArray, offset: Int, value: Int) {
        target[offset] = (value and 0xFF).toByte()
        target[offset + 1] = ((value ushr 8) and 0xFF).toByte()
        target[offset + 2] = ((value ushr 16) and 0xFF).toByte()
        target[offset + 3] = ((value ushr 24) and 0xFF).toByte()
    }

    private fun le32(source: ByteArray, offset: Int): Long =
        (source[offset].toLong() and 0xFF) or
            ((source[offset + 1].toLong() and 0xFF) shl 8) or
            ((source[offset + 2].toLong() and 0xFF) shl 16) or
            ((source[offset + 3].toLong() and 0xFF) shl 24)

    private data class Plan(
        val mainSha256: String,
        val extensionSha256: String,
        val mainProgramBytes: Int,
        val extensionProgramBytes: Int,
        val mainEraseSectors: Int,
        val extensionEraseSectors: Int,
        val mainChecksum: Long,
        val extensionChecksum: Long,
    )

    private class MutableOutcomes {
        var phase = "not_started"
        var spiInitialized = false
        var eraseMayHaveStarted = false
        var eraseStepsCompleted = 0
        var mainWritten = false
        var extensionWritten = false
        var checksumsVerified = false

        fun snapshot() = Bw16PairOutcomes(
            phase = phase,
            spiInitialized = spiInitialized,
            eraseMayHaveStarted = eraseMayHaveStarted,
            eraseStepsCompleted = eraseStepsCompleted,
            mainWritten = mainWritten,
            extensionWritten = extensionWritten,
            checksumsVerified = checksumsVerified,
        )
    }

    private companion object {
        const val SYNC = 0x15
        const val ACK = 0x06
        const val HANDSHAKE = 0x07
        const val BLOCK = 0x02
        const val EXECUTE = 0x04
        const val ERASE = 0x17
        const val VERIFY = 0x27
        const val CHUNK_SIZE = 1024
        const val PACKET_SIZE = 1032
        const val READ_SLICE_MS = 50L
        const val SYNC_TIMEOUT_MS = 10_000L
        const val ACK_TIMEOUT_MS = 10_000L
        const val ERASE_ACK_TIMEOUT_MS = 120_000L
        const val VERIFY_TIMEOUT_MS = 10_000L
        val SPI_INIT_COMMAND = byteArrayOf(0x26, 0x01, 0x01, 0x00)
        val EXECUTE_COMMAND = byteArrayOf(EXECUTE.toByte())
        val BRIDGE_NONCE = Regex("[0-9a-f]{8}")
    }
}

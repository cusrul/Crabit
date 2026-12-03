package com.example.crabit_watch_app

import java.security.MessageDigest
import java.security.SecureRandom

/**
 * The fixed RAM-loader entry ported from tools/flash_bw16.py.
 *
 * It writes exactly the approved flashloader bytes to [Bw16LoaderSpec.address]
 * and sends the one-byte execute command. The RAM-only entry never sends an
 * erase, verify, SPI initialization or Flash-write command.
 */
internal data class Bw16LoaderSpec(
    val sha256: String,
    val address: Int,
    val length: Int,
)

internal val PINNED_BW16_LOADER = Bw16LoaderSpec(
    sha256 = "9307121385cb390dfd2da64da2c6c515f17b5a9556b3d04021487c9b9f220b55",
    address = 0x082000,
    length = 4688,
)

internal const val BW16_DEFAULT_BAUD = 115200
internal const val BW16_FAST_BAUD = 921600

internal val BW16_FAST_BAUD_COMMAND = byteArrayOf(0x05, 0x14)

internal data class Bw16Target(
    val serial: String,
    val scheme: String,
    val layout: Long,
    val build: String,
)

internal data class Bw16UsbIdentity(
    val name: String,
    val serial: String,
)

internal object Bw16UsbSelection {
    fun select(
        watches: List<Bw16UsbIdentity>,
        dfuPresent: Boolean,
    ): Bw16UsbIdentity {
        if (dfuPresent) {
            throw Bw16Failure(
                "dfu_present",
                "检测到 STM32 ROM DFU；DFU 会话期间不执行 BW16 预检",
                Bw16Outcomes(),
            )
        }
        if (watches.isEmpty()) {
            throw Bw16Failure("device_missing", "没有检测到 Crabit 手表", Bw16Outcomes())
        }
        if (watches.size > 1) {
            throw Bw16Failure(
                "ambiguous_device",
                "检测到多块 Crabit 手表，无法确定单一 CDC 目标",
                Bw16Outcomes(),
            )
        }
        return watches.single()
    }
}

/** The byte/control surface used by [Bw16Preflight]. Fake transports implement this in tests. */
internal interface Bw16Transport {
    /** Returns the next byte, or -1 when [timeoutMs] expires with no byte. */
    fun readByte(timeoutMs: Int): Int

    fun write(data: ByteArray)

    /** A short or failed Flash frame is ambiguous and must not be resent. */
    fun writeFlashFrame(data: ByteArray) {
        error("This transport does not support single-transfer Flash frames")
    }

    fun resetInput()

    fun setLineCoding(baud: Int)

    fun setControlLines(dtr: Boolean, rts: Boolean)

    fun setBreak(asserted: Boolean)

    fun isPresent(): Boolean
}

internal class Bw16Link(
    val target: Bw16Target,
    val transport: Bw16Transport,
    val identityCertain: () -> Boolean,
    val close: () -> Unit,
)

internal data class Bw16Outcomes(
    val ram: String = "not_started",
    val bridgeEnter: String = "not_attempted",
    val bridgeExit: String = "not_attempted",
)

internal class Bw16PreflightResult(
    val target: Bw16Target,
    val outcomes: Bw16Outcomes,
    val loader: Bw16LoaderSpec,
    val baud: Int,
)

internal class Bw16Failure(
    val code: String,
    override val message: String,
    val outcomes: Bw16Outcomes,
    val pairOutcomes: Bw16PairOutcomes? = null,
) : Exception(message) {
    val retrySafe: Boolean
        get() {
            if (code == "bridge_state_uncertain") return false
            if (outcomes.bridgeEnter == "ready" && outcomes.bridgeExit != "exited") return false
            if (outcomes.bridgeEnter == "unconfirmed") return false
            return outcomes.bridgeExit != "failed" && outcomes.bridgeExit != "not_confirmed"
        }
}

internal class Bw16Preflight(
    private val loaderBytes: ByteArray,
    private val linkFactory: () -> Bw16Link,
    private val precondition: () -> Unit = {},
    private val loaderSpec: Bw16LoaderSpec = PINNED_BW16_LOADER,
    private val clock: () -> Long = { System.nanoTime() / 1_000_000L },
    private val pause: (Long) -> Unit = { Thread.sleep(it) },
    private val nonceFactory: () -> String = ::bw16Nonce,
) {
    private val outcomes = MutableOutcomes()
    private var used = false
    private var lastPresenceCheck = 0L
    private var sessionNonce: String? = null

    private class MutableOutcomes {
        var ram = "not_started"
        var bridgeEnter = "not_attempted"
        var bridgeExit = "not_attempted"

        fun snapshot() = Bw16Outcomes(ram, bridgeEnter, bridgeExit)
    }

    fun run(highSpeed: Boolean = false): Bw16PreflightResult {
        return runSession(probeHighSpeed = highSpeed)
    }

    /**
     * Prepare both artifacts before any USB activity, then consume the same
     * READY handle and buffered stream after the pinned loader has started.
     */
    fun runPair(pair: Bw16PairTransaction): Pair<Bw16PreflightResult, Bw16PairResult> {
        check(!used) { "Bw16Preflight is one-shot" }
        pair.prepare()
        val fast = pair.baud != BW16_DEFAULT_BAUD
        val probed = if (fast) {
            Bw16Preflight(
                loaderBytes, linkFactory, precondition, loaderSpec, clock, pause, nonceFactory,
            ).run(highSpeed = true)
        } else {
            null
        }
        var verified: Bw16PairResult? = null
        val bridge = try {
            runSession(expectedTarget = probed?.target) { link ->
                val session = Bw16PairSession(link.target, loaderSpec, requiredSessionNonce(), pair.baud)
                val adapter = object : Bw16PairTransport {
                    override fun readByte(timeoutMs: Int): Int = link.transport.readByte(timeoutMs)

                    override fun setLineCoding(baud: Int) {
                        if (!link.identityCertain() || !link.transport.isPresent()) {
                            error("BW16 USB session no longer matches the pinned watch")
                        }
                        link.transport.setLineCoding(baud)
                    }

                    override fun write(data: ByteArray) {
                        if (!link.transport.isPresent()) error("BW16 USB session was detached")
                        link.transport.writeFlashFrame(data)
                    }
                }
                verified = pair.run(session, adapter) {
                    if (!link.identityCertain() || !link.transport.isPresent()) {
                        error("BW16 USB session no longer matches the pinned watch")
                    }
                }
            }
        } catch (failure: Bw16Failure) {
            // A failed bridge exit does not invalidate an already verified
            // pair, nor does it make issuing the Flash commands again safe.
            val pairResult = verified ?: throw failure
            throw Bw16Failure(failure.code, failure.message, failure.outcomes, pairResult.outcomes)
        }
        return (if (fast) {
            Bw16PreflightResult(bridge.target, bridge.outcomes, bridge.loader, BW16_FAST_BAUD)
        } else {
            bridge
        }) to checkNotNull(verified)
    }

    private fun runSession(
        probeHighSpeed: Boolean = false,
        expectedTarget: Bw16Target? = null,
        afterLoader: ((Bw16Link) -> Unit)? = null,
    ): Bw16PreflightResult {
        check(!used) { "Bw16Preflight is one-shot" }
        used = true
        validateLoader()
        try {
            precondition()
        } catch (failure: Bw16Failure) {
            throw failure
        } catch (error: Exception) {
            fail("precondition_failed", error.message ?: "预检前置条件失败")
        }

        val link = try {
            linkFactory()
        } catch (failure: Bw16Failure) {
            throw failure
        } catch (error: Exception) {
            fail("open_failed", error.message ?: "无法打开手表 USB")
        }

        var primary: Bw16Failure? = null
        var pairStarted = false
        try {
            if (expectedTarget != null && link.target != expectedTarget) {
                fail("probe_target_changed", "手表与通过 921600 预检的目标不一致；未请求进桥")
            }
            link.transport.setLineCoding(BAUD)
            proveNormalMode(link.transport)
            stopBleForFlash(link.transport)
            proveNormalMode(link.transport)
            try {
                enterBridge(link.transport)
            } catch (failure: Bw16Failure) {
                primary = failure
            }
            if (primary == null) {
                try {
                    ramPreflight(link.transport)
                    if (probeHighSpeed) {
                        send(link.transport, BW16_FAST_BAUD_COMMAND, ACK_TIMEOUT_MS)
                        control("line_coding_failed") {
                            link.transport.setLineCoding(BW16_FAST_BAUD)
                        }
                        handshake(link.transport)
                    }
                    outcomes.ram = "pass"
                    if (afterLoader != null) {
                        pairStarted = true
                        afterLoader(link)
                    }
                } catch (failure: Bw16PairFailure) {
                    primary = Bw16Failure(failure.code, failure.message, outcomes.snapshot(), failure.outcomes)
                } catch (failure: Bw16Failure) {
                    if (!pairStarted) outcomes.ram = "failed"
                    primary = Bw16Failure(
                        failure.code,
                        failure.message,
                        outcomes.snapshot(),
                    )
                } catch (error: Exception) {
                    if (!pairStarted) outcomes.ram = "failed"
                    primary = Bw16Failure(
                        exceptionCode(error),
                        error.message ?: "USB 操作中断",
                        outcomes.snapshot(),
                    )
                }
            }
        } catch (failure: Bw16Failure) {
            primary = failure
        } catch (error: Exception) {
            primary = Bw16Failure(
                exceptionCode(error),
                error.message ?: "USB 操作失败",
                outcomes.snapshot(),
            )
        }

        val wasInterrupted = Thread.interrupted()
        try {
            if (outcomes.bridgeEnter == "ready" && pairStarted && primary != null) {
                // The result may have been lost after a frame reached Flash.
                // Close the host handle only; do not toggle BREAK or control lines.
                outcomes.bridgeExit = "not_confirmed"
                primary = Bw16Failure(primary.code, primary.message, outcomes.snapshot(), primary.pairOutcomes)
            } else if (outcomes.bridgeEnter == "ready") {
                // Activity shutdown interrupts the worker. A confirmed READY
                // bridge still gets exactly one bounded cleanup attempt: the
                // link must still be present and the same serial pinned.
                primary = try {
                    exitBridge(link, primary)
                } catch (error: Exception) {
                    outcomes.bridgeExit = "not_confirmed"
                    Bw16Failure(
                        primary?.code ?: "bridge_exit_unconfirmed",
                        (primary?.message ?: "桥退出清理未完成")
                            + "；桥接状态不确定，未确认退出",
                        outcomes.snapshot(),
                    )
                }
            }
        } finally {
            runCatching { link.close() }
            if (wasInterrupted) Thread.currentThread().interrupt()
        }

        if (primary != null) throw primary
        if (outcomes.bridgeExit != "exited") {
            fail("bridge_exit_failed", "桥退出未确认；不要自动重试")
        }
        return Bw16PreflightResult(
            link.target,
            outcomes.snapshot(),
            loaderSpec,
            if (probeHighSpeed) BW16_FAST_BAUD else BW16_DEFAULT_BAUD,
        )
    }

    private fun validateLoader() {
        if (loaderBytes.size != loaderSpec.length) {
            fail("loader_length_mismatch", "本地加载器长度与固定 RAM 范围不一致")
        }
        val actual = bw16Sha256(loaderBytes)
        if (actual != loaderSpec.sha256) {
            fail("loader_hash_mismatch", "本地加载器 SHA-256 与批准值不一致")
        }
        if (loaderSpec.address <= 0 || loaderSpec.address + loaderSpec.length > 0x10000000) {
            fail("loader_range_mismatch", "加载器 RAM 地址超出固定范围")
        }
    }

    private fun proveNormalMode(transport: Bw16Transport) {
        control("control_lines_failed") { transport.setControlLines(true, true) }
        reset(transport)
        val result = try {
            control("break_failed") { transport.setBreak(true) }
            waitFor(
                mapOf("CONTROL" to CONTROL_LINE),
                PROOF_TIMEOUT_MS,
                transport,
            )
        } finally {
            control("break_clear_failed") { transport.setBreak(false) }
        }
        if (result != "CONTROL") {
            fail("proof_failed", "手表未回应正常模式 CDC BREAK 探测")
        }
    }

    private fun stopBleForFlash(transport: Bw16Transport) {
        val deadline = clock() + BLE_STOP_TIMEOUT_MS
        var last = "none"
        while (clock() < deadline) {
            val nonce = nonceFactory()
            reset(transport)
            write(
                transport,
                BLE_STOP_PREFIX + nonce.toByteArray(Charsets.US_ASCII) + '\n'.code.toByte(),
            )
            val status = waitFor(
                mapOf(
                    "OFF" to bleReply(nonce, "OFF"),
                    "BUSY" to bleReply(nonce, "BUSY"),
                    "REFUSED" to bleReply(nonce, "REFUSED"),
                ),
                minOf(BLE_REPLY_TIMEOUT_MS, deadline - clock()),
                transport,
            )
            when (status) {
                "OFF" -> return
                "REFUSED" -> fail(
                    "ble_refused",
                    "固件拒绝托管蓝牙停止；未发送桥接进入命令",
                )
                "BUSY" -> {
                    last = "BUSY"
                    pause(BLE_RETRY_MS)
                }
                else -> {
                    last = "none"
                    pause(BLE_RETRY_MS)
                }
            }
        }
        fail(
            "ble_timeout",
            if (last == "BUSY") "蓝牙停止始终返回 BUSY，未发送桥接进入命令"
            else "没有收到蓝牙 OFF 确认，未发送桥接进入命令",
        )
    }

    private fun enterBridge(transport: Bw16Transport) {
        val nonce = nonceFactory()
        sessionNonce = nonce
        val enterLine = bridgeLine("ENTER", nonce)
        outcomes.bridgeEnter = "unconfirmed"
        write(transport, enterLine)
        val result = waitFor(
            mapOf(
                "READY" to bridgeLine("READY", nonce),
                "BUSY" to bridgeLine("BUSY", nonce),
                "FAILED" to bridgeLine("FAILED", nonce),
            ),
            BRIDGE_ENTER_TIMEOUT_MS,
            transport,
        )
        when (result) {
            "READY" -> {
                outcomes.bridgeEnter = "ready"
                control("line_coding_failed") { transport.setLineCoding(BAUD) }
            }
            "BUSY" -> {
                outcomes.bridgeEnter = "failed"
                fail("bridge_busy", "桥接 BUSY：另有会话占用")
            }
            "FAILED" -> {
                outcomes.bridgeEnter = "failed"
                fail("bridge_failed", "桥接报告 FAILED")
            }
            else -> fail(
                "bridge_enter_unconfirmed",
                "发送 ENTER 后未在限定时间内收到 READY；桥接状态不确定，不自动重试或退出",
            )
        }
    }

    private fun ramPreflight(transport: Bw16Transport) {
        if (!waitSync(2, SYNC_TIMEOUT_MS, transport)) {
            fail("ram_sync_timeout", "未收到下载模式同步；RAM 预检未写入")
        }
        handshake(transport)
        writeBlock(transport, loaderBytes)
        execute(transport)
        if (!waitSync(2, SYNC_TIMEOUT_MS, transport)) {
            fail("ram_start_timeout", "执行 RAM 加载器后未收到同步")
        }
    }

    private fun handshake(transport: Bw16Transport) {
        send(transport, byteArrayOf(HANDSHAKE.toByte()), ACK_TIMEOUT_MS)
        if (!waitSync(1, SYNC_TIMEOUT_MS, transport)) {
            fail("handshake_timeout", "握手后未收到同步")
        }
    }

    private fun writeBlock(transport: Bw16Transport, data: ByteArray) {
        val chunks = (data.size + CHUNK_SIZE - 1) / CHUNK_SIZE
        if (!waitSync(1, SYNC_TIMEOUT_MS, transport)) {
            fail("ram_sync_timeout", "写入加载器前未收到同步")
        }
        var seq = 1
        for (index in 0 until chunks) {
            val packet = ByteArray(PACKET_SIZE)
            packet[0] = BLOCK.toByte()
            packet[1] = (seq and 0xFF).toByte()
            packet[2] = (seq.inv() and 0xFF).toByte()
            putLe32(packet, 3, loaderSpec.address + index * CHUNK_SIZE)
            val start = index * CHUNK_SIZE
            val end = minOf(start + CHUNK_SIZE, data.size)
            data.copyInto(packet, 7, start, end)
            for (padding in 7 + (end - start) until PACKET_SIZE - 1) {
                packet[padding] = 0xFF.toByte()
            }
            packet[PACKET_SIZE - 1] = uint8Checksum(packet).toByte()
            write(transport, packet)
            if (!waitAck(ACK_TIMEOUT_MS, transport)) {
                fail("ram_ack_timeout", "写入加载器块 ${index + 1}/$chunks 时未收到 ACK")
            }
            seq = (seq + 1) and 0xFF
        }
    }

    private fun execute(transport: Bw16Transport) {
        send(transport, byteArrayOf(EXECUTE.toByte()), ACK_TIMEOUT_MS)
    }

    private fun send(transport: Bw16Transport, data: ByteArray, ackTimeoutMs: Long) {
        if ((data[0].toInt() and 0xFF) != HANDSHAKE &&
            !waitSync(1, SYNC_TIMEOUT_MS, transport)
        ) {
            fail("sync_timeout", "发送命令前未收到同步")
        }
        write(transport, data)
        if (!waitAck(ackTimeoutMs, transport)) {
            fail("ack_timeout", "发送命令后未收到 ACK")
        }
    }

    private fun exitBridge(link: Bw16Link, primary: Bw16Failure?): Bw16Failure? {
        // Never send a bridge exit unless the same watch identity is pinned
        // and the CDC link used for READY is still physically present.
        val identityCertain = try {
            link.identityCertain()
        } catch (_: Exception) {
            false
        }
        val linkPresent = try {
            link.transport.isPresent()
        } catch (_: Exception) {
            false
        }
        if (!identityCertain || !linkPresent) {
            outcomes.bridgeExit = "not_confirmed"
            val reason = primary?.message ?: "无法确认同一手表身份或 USB 链路"
            return Bw16Failure(
                primary?.code ?: "bridge_exit_unconfirmed",
                "$reason；未发送桥退出，桥接状态不确定",
                outcomes.snapshot(),
            )
        }
        var exitFailure: Bw16Failure? = null
        try {
            link.transport.setControlLines(true, false)
            link.transport.setBreak(true)
            val result = waitFor(
                mapOf(
                    "EXITED" to bridgeLine("EXITED", requiredSessionNonce()),
                    "FAILED" to bridgeLine("FAILED", requiredSessionNonce()),
                ),
                BRIDGE_EXIT_TIMEOUT_MS,
                link.transport,
            )
            if (result == "EXITED") {
                outcomes.bridgeExit = "exited"
            } else {
                outcomes.bridgeExit = "failed"
                exitFailure = Bw16Failure(
                    "bridge_exit_failed",
                    if (result == "FAILED") "桥退出报告 FAILED"
                    else "桥退出未在限定时间内确认",
                    outcomes.snapshot(),
                )
            }
        } catch (failure: Bw16Failure) {
            outcomes.bridgeExit = "failed"
            exitFailure = Bw16Failure(
                "bridge_exit_failed",
                failure.message,
                outcomes.snapshot(),
            )
        } catch (error: Exception) {
            outcomes.bridgeExit = "failed"
            exitFailure = Bw16Failure(
                "bridge_exit_failed",
                error.message ?: "桥退出 USB 操作失败",
                outcomes.snapshot(),
            )
        } finally {
            var cleanupFailed = false
            try {
                link.transport.setBreak(false)
            } catch (_: Exception) {
                cleanupFailed = true
            }
            try {
                link.transport.setControlLines(true, true)
            } catch (_: Exception) {
                cleanupFailed = true
            }
            if (cleanupFailed) {
                outcomes.bridgeExit = "failed"
                if (exitFailure == null) {
                    exitFailure = Bw16Failure(
                        "bridge_exit_failed",
                        "桥退出后未能恢复 BREAK/控制线状态",
                        outcomes.snapshot(),
                    )
                }
            }
        }
        if (primary != null) {
            if (exitFailure != null) {
                return Bw16Failure(
                    primary.code,
                    primary.message + "；桥退出也未确认",
                    outcomes.snapshot(),
                )
            }
            return Bw16Failure(primary.code, primary.message, outcomes.snapshot())
        }
        return exitFailure
    }

    private fun requiredSessionNonce(): String =
        sessionNonce ?: throw IllegalStateException("Bridge exit requires a confirmed READY session")

    private fun waitSync(count: Int, timeoutMs: Long, transport: Bw16Transport): Boolean {
        val deadline = clock() + timeoutMs
        var remaining = count
        while (clock() < deadline) {
            val byte = read(transport)
            if (byte < 0) {
                pause(READ_SLICE_MS)
                continue
            }
            if (byte == SYNC) {
                remaining -= 1
                if (remaining == 0) return true
            } else if (byte >= 0) {
                remaining = count
            }
        }
        return false
    }

    private fun waitAck(timeoutMs: Long, transport: Bw16Transport): Boolean {
        val deadline = clock() + timeoutMs
        while (clock() < deadline) {
            val byte = read(transport)
            if (byte == ACK) return true
            if (byte < 0) {
                pause(READ_SLICE_MS)
                continue
            }
            if (byte != SYNC) {
                fail("unexpected_response", "收到意外响应 0x%02X".format(byte))
            }
        }
        return false
    }

    private fun waitFor(
        tokens: Map<String, ByteArray>,
        timeoutMs: Long,
        transport: Bw16Transport,
    ): String? {
        val limit = tokens.values.maxOf { it.size }
        val window = ArrayList<Byte>(limit)
        val deadline = clock() + timeoutMs
        while (clock() < deadline) {
            val byte = read(transport)
            if (byte < 0) {
                pause(READ_SLICE_MS)
                continue
            }
            window.add(byte.toByte())
            if (window.size > limit) window.removeAt(0)
            for ((kind, token) in tokens) {
                if (endsWith(window, token)) return kind
            }
        }
        return null
    }

    private fun read(transport: Bw16Transport): Int {
        val byte = try {
            transport.readByte(READ_SLICE_MS.toInt())
        } catch (error: Exception) {
            if (!present(transport)) fail("device_missing", "手表已断开")
            fail("read_failed", error.message ?: "读取手表数据失败")
        }
        if (byte < 0) checkPresence(transport)
        return byte
    }

    private fun checkPresence(transport: Bw16Transport) {
        val now = clock()
        if (now - lastPresenceCheck < PRESENCE_CHECK_MS) return
        lastPresenceCheck = now
        if (!present(transport)) fail("device_missing", "手表已断开")
    }

    private fun present(transport: Bw16Transport): Boolean =
        try {
            transport.isPresent()
        } catch (_: Exception) {
            false
        }

    private fun write(transport: Bw16Transport, data: ByteArray) {
        try {
            transport.write(data)
        } catch (error: Exception) {
            if (!present(transport)) fail("device_missing", "手表已断开")
            fail("write_failed", error.message ?: "写入手表失败")
        }
    }

    private fun reset(transport: Bw16Transport) {
        try {
            transport.resetInput()
        } catch (error: Exception) {
            if (!present(transport)) fail("device_missing", "手表已断开")
            fail("reset_failed", error.message ?: "无法清理手表输入缓冲")
        }
    }

    private fun control(code: String, action: () -> Unit) {
        try {
            action()
        } catch (error: Exception) {
            fail(code, error.message ?: "USB 控制请求失败")
        }
    }

    private fun fail(code: String, message: String): Nothing {
        throw Bw16Failure(code, message, outcomes.snapshot())
    }

    private fun exceptionCode(error: Exception): String =
        if (error is InterruptedException || Thread.currentThread().isInterrupted) {
            "cancelled"
        } else {
            "usb_error"
        }

    private fun endsWith(window: List<Byte>, token: ByteArray): Boolean {
        if (window.size < token.size) return false
        val offset = window.size - token.size
        for (index in token.indices) {
            if (window[offset + index] != token[index]) return false
        }
        return true
    }

    private fun uint8Checksum(packet: ByteArray): Int {
        var sum = 0xFF
        for (index in 0 until PACKET_SIZE - 1) {
            sum += packet[index].toInt() and 0xFF
        }
        return sum and 0xFF
    }

    private fun putLe32(target: ByteArray, offset: Int, value: Int) {
        target[offset] = (value and 0xFF).toByte()
        target[offset + 1] = ((value ushr 8) and 0xFF).toByte()
        target[offset + 2] = ((value ushr 16) and 0xFF).toByte()
        target[offset + 3] = ((value ushr 24) and 0xFF).toByte()
    }

    private companion object {
        const val BAUD = BW16_DEFAULT_BAUD
        const val SYNC = 0x15
        const val ACK = 0x06
        const val HANDSHAKE = 0x07
        const val BLOCK = 0x02
        const val EXECUTE = 0x04
        const val CHUNK_SIZE = 1024
        const val PACKET_SIZE = 1032
        const val READ_SLICE_MS = 50L
        const val PRESENCE_CHECK_MS = 250L
        const val PROOF_TIMEOUT_MS = 2_000L
        const val BLE_STOP_TIMEOUT_MS = 12_000L
        const val BLE_REPLY_TIMEOUT_MS = 2_000L
        const val BLE_RETRY_MS = 250L
        const val BRIDGE_ENTER_TIMEOUT_MS = 9_000L
        const val BRIDGE_EXIT_TIMEOUT_MS = 8_000L
        const val SYNC_TIMEOUT_MS = 10_000L
        const val ACK_TIMEOUT_MS = 10_000L
        val CONTROL_LINE = "CRABIT:BW16:CONTROL 1\n".toByteArray(Charsets.US_ASCII)
        val BLE_STOP_PREFIX = "CRABIT:PREFLASH:BLE ".toByteArray(Charsets.US_ASCII)
        fun bridgeLine(kind: String, nonce: String): ByteArray =
            "CRABIT:BW16:$kind $nonce\n".toByteArray(Charsets.US_ASCII)

        fun bleReply(nonce: String, status: String): ByteArray =
            "CRABIT:PREFLASH:BLE $nonce $status\n".toByteArray(Charsets.US_ASCII)
    }
}

internal fun bw16Sha256(data: ByteArray): String {
    val digest = MessageDigest.getInstance("SHA-256").digest(data)
    val text = StringBuilder(digest.size * 2)
    for (byte in digest) {
        val value = byte.toInt() and 0xFF
        text.append(HEX[value ushr 4]).append(HEX[value and 0x0F])
    }
    return text.toString()
}

internal fun bw16LoaderMatches(data: ByteArray, spec: Bw16LoaderSpec = PINNED_BW16_LOADER): Boolean =
    data.size == spec.length && bw16Sha256(data) == spec.sha256

private val HEX = "0123456789abcdef".toCharArray()
private val RANDOM = SecureRandom()

private fun bw16Nonce(): String {
    val bytes = ByteArray(4)
    RANDOM.nextBytes(bytes)
    val text = StringBuilder(8)
    for (byte in bytes) {
        val value = byte.toInt() and 0xFF
        text.append(HEX[value ushr 4]).append(HEX[value and 0x0F])
    }
    return text.toString()
}

package com.example.crabit_watch_app

/**
 * The only control-request surface used for the fixed no-write return.
 *
 * [WorkshopUsbDfu] adapts an Android UsbDeviceConnection; tests use a fake.
 */
internal interface DfuControlTransport {
    fun controlTransfer(
        requestType: Int,
        request: Int,
        value: Int,
        index: Int,
        buffer: ByteArray?,
        length: Int,
        timeoutMs: Int,
    ): Int
}

internal class DfuFailure(val code: String, override val message: String) :
    Exception(message)

internal object DfuProtocol {
    const val BM_CLASS_IN = 0xA1
    const val BM_CLASS_OUT = 0x21
    const val DFU_DNLOAD = 0x01
    const val DFU_GETSTATUS = 0x03
    const val DFU_GETSTATE = 0x05

    const val DFU_COMMAND_BLOCK = 0
    const val DFU_LEAVE_BLOCK = 2
    const val DFU_SET_ADDRESS = 0x21
    const val RESIDENT_ADDRESS = 0x08000000

    const val DFU_IDLE = 2
    const val DFU_DNLOAD_SYNC = 3
    const val DFU_DNBUSY = 4
    const val DFU_DNLOAD_IDLE = 5
    const val DFU_MANIFEST_SYNC = 6
    const val DFU_MANIFEST = 7
    const val DFU_MANIFEST_WAIT_RESET = 8
    const val DFU_ERROR = 10

    const val CONTROL_TIMEOUT_MS = 1_000
    const val STATUS_RETRY_MS = 20L
    const val ADDRESS_BUDGET_MS = 1_500L
    const val MANIFEST_BUDGET_MS = 2_500L
}

internal fun requireDfuIdle(
    transport: DfuControlTransport,
    interfaceId: Int,
    observeError: Boolean,
    acceptErrorStatus: ((ByteArray) -> Boolean)? = null,
) {
    fun read(request: Int, length: Int): ByteArray? {
        val buffer = ByteArray(length)
        val size = transport.controlTransfer(
            DfuProtocol.BM_CLASS_IN, request, 0, interfaceId,
            buffer, length, DfuProtocol.CONTROL_TIMEOUT_MS,
        )
        return buffer.takeIf { size == length }
    }

    val state = read(DfuProtocol.DFU_GETSTATE, 1)?.single()?.toInt()?.and(0xFF)
        ?: throw DfuFailure("dfu_state", "无法读取 ROM DFU 状态")
    if (state == DfuProtocol.DFU_IDLE) return
    // GETSTATUS can advance other states. In dfuERROR it only reports the
    // failure. The default observer never clears it. Only the owned-entry
    // preparation may supply the one-shot, profile-qualified callback.
    val detail = if (observeError && state == DfuProtocol.DFU_ERROR) {
        val status = read(DfuProtocol.DFU_GETSTATUS, 6)
        if (status != null && acceptErrorStatus?.invoke(status) == true) return
        if (status == null) "，错误详情未完整返回"
        else "，GETSTATUS=${status.joinToString("") { "%02x".format(it.toInt() and 0xFF) }}"
    } else ""
    throw DfuFailure("dfu_state", "ROM DFU 状态为 $state$detail，不是 dfuIDLE，未发送返回请求")
}

/**
 * Sends the fixed DfuSe leave sequence exactly once:
 *
 * 1. Set Address Pointer (block 0, command 0x21) to the resident boot vector
 *    at 0x08000000. STM32 AN3156 Rev 11 section 5.5: Leave DFU jumps to
 *    `[address pointer + 4]`; the pointer must be set before leaving, and the
 *    ROM otherwise defaults to 0x08000000.
 * 2. Zero-length DFU_DNLOAD block 2.
 *
 * It never erases, downloads or writes Flash, never resends either dispatch,
 * and only re-reads GETSTATUS (a read-only request) when polling. The
 * `bwPollTimeout` returned by GETSTATUS is honoured inside a bounded budget.
 *
 * [leaveIssued] becomes true synchronously just before the leave request is
 * submitted, not when it is acknowledged, because a negative Android transfer
 * cannot prove the ROM did not receive it. [onLeaveDispatched] runs at the
 * same point so the caller can latch its session state before any USB result
 * or exception exists. Once latched it stays true; the caller must stop
 * offering another leave and rely on a read-only identity check instead.
 */
internal class DfuLeave(
    private val transport: DfuControlTransport,
    private val interfaceId: Int,
    private val clock: () -> Long = { System.nanoTime() / 1_000_000L },
    private val pause: (Long) -> Unit = { Thread.sleep(it) },
    private val onLeaveDispatched: () -> Unit = {},
) {
    var leaveIssued = false
        private set

    private var started = false

    fun execute() {
        // One-shot: neither the caller nor a retry loop can submit a second
        // leave through this object, even after an unexpected exception.
        check(!started) { "DfuLeave is one-shot" }
        started = true
        setAddress()
        // The leave is a single non-idempotent mode action. Android returns a
        // negative value both for a request the ROM rejected and for one that
        // was delivered just as the device detached; that distinction is not
        // observable here.
        //
        // Latch locally, then let the caller latch its session synchronously,
        // before the request reaches the USB stack. Every later failure path
        // (transfer, cleanup, re-enumeration, unexpected RuntimeException)
        // therefore observes an already-issued session and cannot re-open the
        // return action. Failures before this point (address, profile, claim,
        // dfuIDLE) stay retryable.
        leaveIssued = true
        onLeaveDispatched()
        val sent = transport.controlTransfer(
            DfuProtocol.BM_CLASS_OUT,
            DfuProtocol.DFU_DNLOAD,
            DfuProtocol.DFU_LEAVE_BLOCK,
            interfaceId,
            ByteArray(0),
            0,
            DfuProtocol.CONTROL_TIMEOUT_MS,
        )
        if (sent < 0) {
            throw DfuFailure("leave_failed", "正常启动交接请求未获确认，已停止重试")
        }
        awaitManifest()
    }

    private fun setAddress() {
        val command = byteArrayOf(
            DfuProtocol.DFU_SET_ADDRESS.toByte(),
            (DfuProtocol.RESIDENT_ADDRESS and 0xFF).toByte(),
            ((DfuProtocol.RESIDENT_ADDRESS ushr 8) and 0xFF).toByte(),
            ((DfuProtocol.RESIDENT_ADDRESS ushr 16) and 0xFF).toByte(),
            ((DfuProtocol.RESIDENT_ADDRESS ushr 24) and 0xFF).toByte(),
        )
        val sent = transport.controlTransfer(
            DfuProtocol.BM_CLASS_OUT,
            DfuProtocol.DFU_DNLOAD,
            DfuProtocol.DFU_COMMAND_BLOCK,
            interfaceId,
            command,
            command.size,
            DfuProtocol.CONTROL_TIMEOUT_MS,
        )
        if (sent != command.size) {
            throw DfuFailure("leave_failed", "固定跳转地址未被 ROM DFU 接受")
        }
        val deadline = clock() + DfuProtocol.ADDRESS_BUDGET_MS
        while (true) {
            val observation = statusWithin(deadline)
                ?: throw DfuFailure("dfu_state", "ROM DFU 在设置跳转地址时没有状态")
            if (observation.status != 0) {
                throw DfuFailure("dfu_state", "ROM DFU 拒绝固定的正常启动地址")
            }
            when (observation.state) {
                DfuProtocol.DFU_DNLOAD_IDLE -> return
                DfuProtocol.DFU_DNBUSY -> {
                    if (!waitForPoll(observation.pollMs, deadline)) {
                        throw DfuFailure("dfu_state", "ROM DFU 地址指针未在限定时间内就绪")
                    }
                }
                else -> throw DfuFailure("dfu_state", "ROM DFU 地址指针状态不符合预期")
            }
        }
    }

    private fun awaitManifest() {
        val deadline = clock() + DfuProtocol.MANIFEST_BUDGET_MS
        while (true) {
            // A negative transfer does not prove a stall or a disconnect: it
            // is retried as a read-only GETSTATUS until the budget expires.
            // The caller then relies on the same-serial CDC identity check.
            val observation = statusWithin(deadline) ?: return
            if (observation.status != 0) {
                throw DfuFailure("dfu_state", "ROM DFU 未确认固定的正常启动交接")
            }
            when (observation.state) {
                DfuProtocol.DFU_MANIFEST,
                DfuProtocol.DFU_MANIFEST_SYNC,
                DfuProtocol.DFU_MANIFEST_WAIT_RESET,
                -> return
                DfuProtocol.DFU_DNBUSY,
                DfuProtocol.DFU_DNLOAD_SYNC,
                DfuProtocol.DFU_DNLOAD_IDLE,
                -> {
                    if (!waitForPoll(observation.pollMs, deadline)) return
                }
                else -> throw DfuFailure("dfu_state", "ROM DFU 未确认固定的正常启动交接")
            }
        }
    }

    private fun statusWithin(deadline: Long): Status? {
        while (true) {
            val observation = readStatus()
            if (observation != null) return observation
            val remaining = deadline - clock()
            if (remaining <= 0) return null
            pause(minOf(DfuProtocol.STATUS_RETRY_MS, remaining))
        }
    }

    private fun readStatus(): Status? {
        val buffer = ByteArray(6)
        val read = transport.controlTransfer(
            DfuProtocol.BM_CLASS_IN,
            DfuProtocol.DFU_GETSTATUS,
            0,
            interfaceId,
            buffer,
            buffer.size,
            DfuProtocol.CONTROL_TIMEOUT_MS,
        )
        if (read < 0) return null
        if (read != 6) {
            throw DfuFailure("dfu_state", "无法读取 ROM DFU 状态")
        }
        val pollMs = (buffer[1].toInt() and 0xFF) or
            ((buffer[2].toInt() and 0xFF) shl 8) or
            ((buffer[3].toInt() and 0xFF) shl 16)
        return Status(
            status = buffer[0].toInt() and 0xFF,
            pollMs = pollMs,
            state = buffer[4].toInt() and 0xFF,
        )
    }

    private fun waitForPoll(pollMs: Int, deadline: Long): Boolean {
        val remaining = deadline - clock()
        if (remaining <= 0) return false
        // Honour the ROM's requested dwell instead of truncating it. A zero
        // request gets a 1 ms floor only to avoid a busy spin.
        pause(pollMs.toLong().coerceAtLeast(1L).coerceAtMost(remaining))
        return clock() < deadline
    }

    private data class Status(
        val status: Int,
        val pollMs: Int,
        val state: Int,
    )
}

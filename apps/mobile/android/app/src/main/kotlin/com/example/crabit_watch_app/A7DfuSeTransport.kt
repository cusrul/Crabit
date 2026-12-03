package com.example.crabit_watch_app

/**
 * Bounded DfuSe Flash requests for one already-claimed STM32L432 ROM session.
 * The caller must authenticate the A7 CDC handoff and validate the full ROM
 * profile and active alt 0; [requireSession] must reject a lost or changed
 * session before and after each request. Use a new instance for each authorized
 * transaction. This class never opens or claims USB itself.
 *
 * Each public operation starts and ends at dfuIDLE. Any failure poisons the
 * transport; no recovery request, implicit retry, GO, or mass erase is sent.
 */
internal class A7DfuSeTransport(
    private val usb: DfuControlTransport,
    private val interfaceId: Int,
    transferBytes: Int,
    private val requireSession: () -> Unit,
    private val nowMs: () -> Long,
    private val pauseMs: (Long) -> Unit,
    private val trace: (String) -> Unit = {},
    private val eraseBusyFloorMs: Long = 0,
) : A7Transport {
    init {
        require(interfaceId == 0 && transferBytes == A7Layout.PAGE_BYTES) {
            "A7 requires the verified internal Flash DFU interface and transfer size"
        }
        require(eraseBusyFloorMs in 0..50)
    }

    private val erased = mutableSetOf<Int>()
    private val programmed = mutableSetOf<Int>()
    private var poisoned = false
    private var sequence = 0

    fun proveSession() = requireSession()

    override fun read(start: Int, length: Int): ByteArray = operation {
        checkRange(start, length)
        trace("read start=0x%08X length=%d".format(start, length))
        checkIdle()
        val data = ByteArray(length)
        for (offset in 0 until length step A7Layout.PAGE_BYTES) {
            val chunk = ByteArray(minOf(A7Layout.PAGE_BYTES, length - offset))
            pointAt(start + offset)
            abortToIdle()
            transfer(DfuProtocol.BM_CLASS_IN, UPLOAD, DATA_BLOCK, chunk, UPLOAD_TIMEOUT_MS)
            abortToIdle()
            trace("upload address=0x%08X len=%d sha256=%s".format(start + offset, chunk.size, a7Sha256(chunk)))
            chunk.copyInto(data, offset)
        }
        data
    }

    /** Diagnostic cross-check: encode the address in wValue rather than SET_ADDRESS. */
    fun readPageFromBase(page: Int): ByteArray = operation {
        require(page in 0 until (A7Layout.FLASH_END - A7Layout.BASE) / A7Layout.PAGE_BYTES)
        val data = ByteArray(A7Layout.PAGE_BYTES)
        checkIdle()
        pointAt(A7Layout.BASE)
        abortToIdle()
        transfer(DfuProtocol.BM_CLASS_IN, UPLOAD, DATA_BLOCK + page, data, UPLOAD_TIMEOUT_MS)
        abortToIdle()
        data
    }

    override fun erase(page: Int) = operation {
        require(page in A7Layout.COMMIT_PAGE..A7Layout.LAST_APP_PAGE)
        require(erased.add(page)) { "A7 page erase may only be dispatched once" }
        trace("erase page=$page address=0x%08X".format(A7Layout.BASE + page * A7Layout.PAGE_BYTES))
        checkIdle()
        command(ERASE_PAGE, A7Layout.BASE + page * A7Layout.PAGE_BYTES, eraseBusyFloorMs)
        abortToIdle()
    }

    override fun program(start: Int, data: ByteArray) = operation {
        checkRange(start, data.size)
        trace("program start=0x%08X length=%d".format(start, data.size))
        require(
            (start == A7Layout.COMMIT && data.size == A7Layout.PAGE_BYTES) ||
                (start == A7Layout.APP && data.size <= A7Layout.APP_CAPACITY),
        ) { "A7 programming is limited to the App and commit record" }
        val first = pageOf(start)
        val last = pageOf(start + data.size - 1)
        require((first..last).all { it in erased && it !in programmed }) {
            "A7 program target is not a freshly erased page"
        }
        val source = data.copyOf()
        if (start == A7Layout.COMMIT) {
            require((A7Layout.COMMIT_RECORD_BYTES until source.size).all { source[it] == 0xff.toByte() }) {
                "A7 commit page has unexpected data beyond the record"
            }
        }
        checkIdle()
        for (offset in source.indices step A7Layout.PAGE_BYTES) {
            val address = start + offset
            programmed.add(pageOf(address))
            pointAt(address)
            val end = minOf(offset + A7Layout.PAGE_BYTES, source.size)
            download(DATA_BLOCK, source.copyOfRange(offset, end))
            abortToIdle()
        }
    }

    private fun checkRange(start: Int, length: Int) {
        require(
            start in A7Layout.BASE until A7Layout.FLASH_END &&
                length in 8..(A7Layout.FLASH_END - start) &&
                start % 8 == 0 && length % 8 == 0,
        ) { "A7 request is outside the aligned internal Flash window" }
    }

    private fun pageOf(address: Int) = (address - A7Layout.BASE) / A7Layout.PAGE_BYTES

    private fun pointAt(address: Int) = command(DfuProtocol.DFU_SET_ADDRESS, address)

    private fun command(opcode: Int, address: Int, busyFloorMs: Long = 0) = download(
        DfuProtocol.DFU_COMMAND_BLOCK,
        byteArrayOf(
            opcode.toByte(), address.toByte(), (address ushr 8).toByte(),
            (address ushr 16).toByte(), (address ushr 24).toByte(),
        ),
        busyFloorMs,
    )

    private fun download(block: Int, payload: ByteArray, busyFloorMs: Long = 0) {
        val deadline = nowMs() + COMMAND_BUDGET_MS
        trace(
            "download block=$block len=${payload.size}" +
                (if (block == DfuProtocol.DFU_COMMAND_BLOCK && payload.size == 5) " opcode=0x%02X address=0x%08X".format(
                    payload[0].toInt() and 0xff,
                    (0..3).sumOf { (payload.getOrElse(it + 1) { 0 }.toInt() and 0xff) shl (it * 8) },
                ) else ""),
        )
        transfer(DfuProtocol.BM_CLASS_OUT, DfuProtocol.DFU_DNLOAD, block, payload)
        repeat(MAX_STATUS) {
            val remaining = deadline - nowMs()
            if (remaining <= 0) fail("DFU command did not finish within its time budget")
            val status = ByteArray(6)
            val actual = attempt(DfuProtocol.BM_CLASS_IN, DfuProtocol.DFU_GETSTATUS, 0, status, remaining)
            if (actual != status.size) {
                // Android usbfs reports a device STALL as EPIPE (-32, native) or
                // -1 (Java). The command was already accepted; GETSTATUS itself
                // is read-only, so recover by reading the state instead of
                // re-sending the download. A lost completion after a short read
                // keeps the strict no-retry path.
                val recoverable = actual == JAVA_ERROR || actual == EPIPE
                if (!recoverable) {
                    fail("DFU request ${DfuProtocol.DFU_GETSTATUS} block 0 returned $actual of ${status.size} bytes")
                }
                val state = observeState()
                trace("status read failed result=$actual recovery_state=$state")
                if (state == DfuProtocol.DFU_DNLOAD_IDLE) {
                    pauseMs(STATUS_RECOVERY_WAIT_MS)
                    return
                }
                if (state != DfuProtocol.DFU_DNBUSY) {
                    fail("DFU status read failed and ROM state is $state")
                }
                pauseMs(STATUS_RECOVERY_WAIT_MS)
                return@repeat
            }
            val code = status[0].toInt() and 0xff
            val state = status[4].toInt() and 0xff
            val dwell = (status[1].toInt() and 0xff) or
                ((status[2].toInt() and 0xff) shl 8) or
                ((status[3].toInt() and 0xff) shl 16)
            trace(
                "status block=$block raw=${status.joinToString("") { "%02x".format(it) }}" +
                    " code=$code state=$state dwell=$dwell remaining=$remaining",
            )
            if (code != 0 || (state != DfuProtocol.DFU_DNBUSY && state != DfuProtocol.DFU_DNLOAD_IDLE)) {
                fail("DFU command reported status $code, state $state")
            }
            // STM32 ROM 2.2 reports a nonzero poll while already in
            // dfuDNLOAD-IDLE. One GETSTATUS with state 5 is the completion
            // signal; polling again stalls the control endpoint.
            if (state == DfuProtocol.DFU_DNLOAD_IDLE) {
                val delay = dwell.toLong()
                if (delay > 0) {
                    if (delay >= deadline - nowMs()) fail("DFU poll dwell exceeds the remaining budget")
                    pauseMs(delay)
                }
                return
            }
            val delay = maxOf(dwell.toLong(), busyFloorMs, 1L)
            if (delay >= deadline - nowMs()) fail("DFU poll dwell exceeds the remaining budget")
            trace("busy wait requested_ms=$delay rom_ms=$dwell")
            val started = nowMs()
            pauseMs(delay)
            trace("busy wait actual_ms=${nowMs() - started}")
        }
        fail("DFU command did not settle within $MAX_STATUS status observations")
    }

    private fun abortToIdle() {
        transfer(DfuProtocol.BM_CLASS_OUT, ABORT, 0, ByteArray(0))
        checkIdle()
    }

    private fun checkIdle() {
        val state = ByteArray(1)
        transfer(DfuProtocol.BM_CLASS_IN, DfuProtocol.DFU_GETSTATE, 0, state)
        if (state[0].toInt() != DfuProtocol.DFU_IDLE) fail("A7 ROM is not in dfuIDLE")
    }

    /** Read the current DFU state without sending a download or clearing status. */
    private fun observeState(): Int {
        val state = ByteArray(1)
        val actual = attempt(DfuProtocol.BM_CLASS_IN, DfuProtocol.DFU_GETSTATE, 0, state)
        if (actual != state.size) {
            fail("DFU state request returned $actual of ${state.size} bytes")
        }
        return state[0].toInt() and 0xff
    }

    private fun transfer(
        type: Int,
        request: Int,
        value: Int,
        payload: ByteArray,
        budgetMs: Long = DfuProtocol.CONTROL_TIMEOUT_MS.toLong(),
    ) {
        val actual = attempt(type, request, value, payload, budgetMs)
        if (actual != payload.size) {
            fail("DFU request $request block $value returned $actual of ${payload.size} bytes")
        }
    }

    private fun attempt(
        type: Int,
        request: Int,
        value: Int,
        payload: ByteArray,
        budgetMs: Long = DfuProtocol.CONTROL_TIMEOUT_MS.toLong(),
    ): Int {
        requireSession()
        require(budgetMs in 1..MAX_TRANSFER_TIMEOUT_MS.toLong()) {
            "A7 transfer timeout is outside the bounded window"
        }
        val timeout = budgetMs.toInt()
        sequence += 1
        val id = sequence
        trace(
            "seq=$id type=0x%02X req=0x%02X value=%d len=%d timeout=%d"
                .format(type, request, value, payload.size, timeout),
        )
        val started = nowMs()
        val actual = usb.controlTransfer(type, request, value, interfaceId, payload, payload.size, timeout)
        trace("seq=$id result=$actual elapsed_ms=${nowMs() - started}")
        requireSession()
        return actual
    }

    private inline fun <T> operation(block: () -> T): T {
        check(!poisoned) { "A7 ROM transport is no longer usable" }
        try {
            // Validate the live session before I/O in transfer(), not by
            // discovering or clearing a device here.
            return block()
        } catch (failure: Exception) {
            poisoned = true
            throw failure
        }
    }

    private fun fail(message: String): Nothing = throw DfuFailure("a7_dfuse", message)

    private companion object {
        const val DATA_BLOCK = 2
        const val ERASE_PAGE = 0x41
        const val UPLOAD = 0x02
        const val ABORT = 0x06
        const val MAX_STATUS = 16
        const val COMMAND_BUDGET_MS = 5_000L
        const val MAX_TRANSFER_TIMEOUT_MS = 5_000
        const val UPLOAD_TIMEOUT_MS = 2_000L
        const val JAVA_ERROR = -1
        const val EPIPE = -32
        const val STATUS_RECOVERY_WAIT_MS = 50L
    }
}

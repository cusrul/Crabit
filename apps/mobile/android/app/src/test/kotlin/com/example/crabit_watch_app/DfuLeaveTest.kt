package com.example.crabit_watch_app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Fake-transport checks for the fixed, no-write return sequence.
 *
 * These run without a device: the transport records every control request and
 * replays scripted GETSTATUS replies. No test opens USB, sleeps for real, or
 * performs a USB transfer.
 */
class DfuLeaveTest {

    private class Call(
        val requestType: Int,
        val request: Int,
        val value: Int,
        val index: Int,
        val payload: ByteArray?,
        val length: Int,
        val timeoutMs: Int,
    )

    private class FakeTransport : DfuControlTransport {
        val calls = mutableListOf<Call>()
        val statuses = ArrayDeque<ByteArray?>()

        /** Ordered trace of submitted requests and caller-visible latches. */
        val events = mutableListOf<String>()

        var onDnload: ((Int) -> Int)? = null
        var stateReply: Byte? = null
        var statusCalls = 0
        var failStatusCall: Int? = null

        override fun controlTransfer(
            requestType: Int,
            request: Int,
            value: Int,
            index: Int,
            buffer: ByteArray?,
            length: Int,
            timeoutMs: Int,
        ): Int {
            calls.add(Call(requestType, request, value, index, buffer?.copyOf(), length, timeoutMs))
            if (request == DfuProtocol.DFU_GETSTATE) {
                buffer!![0] = stateReply ?: return -1
                return 1
            }
            if (request == DfuProtocol.DFU_GETSTATUS) {
                statusCalls += 1
                if (failStatusCall == statusCalls) {
                    events += "status:$statusCalls:throw"
                    throw IllegalStateException("unexpected status failure")
                }
                val next = statuses.removeFirstOrNull() ?: return -1
                check(buffer != null && buffer.size >= next.size)
                next.copyInto(buffer)
                return next.size
            }
            events += "dnload:$value"
            return onDnload?.invoke(value) ?: length
        }

        fun dnloads(): List<Call> = calls.filter { it.request == DfuProtocol.DFU_DNLOAD }

        fun statusReads(): List<Call> =
            calls.filter { it.request == DfuProtocol.DFU_GETSTATUS }
    }

    @Test
    fun observesErrorOnceAndStillRefusesLeave() {
        val transport = FakeTransport().apply {
            stateReply = 10
            statuses.add(byteArrayOf(10, 0, 0, 0, 10, 0))
        }
        val error = assertThrows(DfuFailure::class.java) {
            requireDfuIdle(transport, 0, observeError = true)
        }
        assertTrue(error.message.contains("GETSTATUS=0a0000000a00"))
        assertEquals(listOf(5, 3), transport.calls.map { it.request })
        assertTrue(transport.calls.all { it.requestType == 0xa1 && it.value == 0 && it.index == 0 })
    }

    @Test
    fun doesNotObserveStatesThatCanAdvanceOrObserveDuringLeaveGate() {
        for ((state, observe) in listOf(3 to true, 10 to false, 2 to true)) {
            val transport = FakeTransport().apply { stateReply = state.toByte() }
            if (state == 2) {
                requireDfuIdle(transport, 0, observeError = observe)
            } else {
                assertThrows(DfuFailure::class.java) {
                    requireDfuIdle(transport, 0, observeError = observe)
                }
            }
            assertEquals(listOf(5), transport.calls.map { it.request })
        }
    }

    private class FakeClock {
        var now = 0L
        val sleeps = mutableListOf<Long>()

        fun advance(ms: Long) {
            if (ms <= 0) return
            sleeps += ms
            now += ms
        }
    }

    private class Harness(interfaceId: Int = 0) {
        val transport = FakeTransport()
        val clock = FakeClock()
        val leave = DfuLeave(
            transport,
            interfaceId,
            clock = { clock.now },
            pause = clock::advance,
        )
    }

    private fun status(
        status: Int = 0,
        pollMs: Int = 0,
        state: Int,
    ): ByteArray = byteArrayOf(
        status.toByte(),
        (pollMs and 0xFF).toByte(),
        ((pollMs ushr 8) and 0xFF).toByte(),
        ((pollMs ushr 16) and 0xFF).toByte(),
        state.toByte(),
        0,
    )

    @Test
    fun `leave sends the fixed address then one zero-length block two`() {
        val harness = Harness(interfaceId = 2)
        harness.transport.statuses.add(status(state = DfuProtocol.DFU_DNLOAD_IDLE))
        harness.transport.statuses.add(status(state = DfuProtocol.DFU_MANIFEST))

        harness.leave.execute()

        val dnloads = harness.transport.dnloads()
        assertEquals(2, dnloads.size)

        val address = dnloads[0]
        assertEquals(DfuProtocol.BM_CLASS_OUT, address.requestType)
        assertEquals(DfuProtocol.DFU_COMMAND_BLOCK, address.value)
        assertEquals(2, address.index)
        assertEquals(5, address.length)
        assertEquals(
            listOf<Byte>(0x21, 0x00, 0x00, 0x00, 0x08),
            address.payload!!.toList(),
        )

        val leave = dnloads[1]
        assertEquals(DfuProtocol.BM_CLASS_OUT, leave.requestType)
        assertEquals(DfuProtocol.DFU_LEAVE_BLOCK, leave.value)
        assertEquals(2, leave.index)
        assertEquals(0, leave.length)
        assertEquals(0, leave.payload!!.size)
        assertTrue(harness.leave.leaveIssued)

        // Only read-only GETSTATUS requests may follow the two DNLOADs.
        assertTrue(
            harness.transport.calls.drop(3).all {
                it.request == DfuProtocol.DFU_GETSTATUS
            },
        )
    }

    @Test
    fun `address rejection stops before the leave and stays retryable`() {
        val harness = Harness()
        harness.transport.onDnload = { value ->
            if (value == DfuProtocol.DFU_COMMAND_BLOCK) -1 else 0
        }

        val failure = assertThrows(DfuFailure::class.java) { harness.leave.execute() }

        assertEquals("leave_failed", failure.code)
        assertFalse(harness.leave.leaveIssued)
        assertEquals(1, harness.transport.dnloads().size)
        assertTrue(harness.transport.statusReads().isEmpty())
    }

    @Test
    fun `unexpected address state aborts before the leave`() {
        val harness = Harness()
        harness.transport.statuses.add(status(status = 10, state = DfuProtocol.DFU_MANIFEST))

        val failure = assertThrows(DfuFailure::class.java) { harness.leave.execute() }

        assertEquals("dfu_state", failure.code)
        assertFalse(harness.leave.leaveIssued)
        assertEquals(1, harness.transport.dnloads().size)
    }

    @Test
    fun `a negative leave transfer is still treated as issued`() {
        val harness = Harness()
        harness.transport.statuses.add(status(state = DfuProtocol.DFU_DNLOAD_IDLE))
        harness.transport.onDnload = { value ->
            if (value == DfuProtocol.DFU_LEAVE_BLOCK) -1 else 5
        }

        val failure = assertThrows(DfuFailure::class.java) { harness.leave.execute() }

        assertEquals("leave_failed", failure.code)
        assertTrue(harness.leave.leaveIssued)
        assertEquals(2, harness.transport.dnloads().size)
    }

    @Test
    fun `the session latch runs before the leave reaches the transport`() {
        val harness = Harness()
        harness.transport.statuses.add(status(state = DfuProtocol.DFU_DNLOAD_IDLE))
        val latched = mutableListOf<Boolean>()
        val leave = DfuLeave(
            harness.transport,
            0,
            clock = { harness.clock.now },
            pause = harness.clock::advance,
            onLeaveDispatched = {
                latched += true
                harness.transport.events += "latch"
            },
        )
        harness.transport.onDnload = { value ->
            if (value == DfuProtocol.DFU_LEAVE_BLOCK) {
                throw IllegalStateException("submission failed")
            }
            5
        }

        val thrown = assertThrows(IllegalStateException::class.java) { leave.execute() }

        assertEquals("submission failed", thrown.message)
        assertTrue(leave.leaveIssued)
        assertEquals(listOf(true), latched)
        // The latch must be observed before the leave DNLOAD is submitted.
        assertEquals(listOf("latch", "dnload:2"), harness.transport.events.takeLast(2))
        // Two DNLOADs total (address + the single leave), and the one-shot
        // guard refuses a replay without touching the transport again.
        assertEquals(2, harness.transport.dnloads().size)
        assertThrows(IllegalStateException::class.java) { leave.execute() }
        assertEquals(2, harness.transport.dnloads().size)
    }

    @Test
    fun `an exception after submission keeps the latch and never redispatches`() {
        val harness = Harness()
        harness.transport.statuses.add(status(state = DfuProtocol.DFU_DNLOAD_IDLE))
        // The address status read succeeds; the following status read, after
        // the leave has already been submitted, throws an unexpected error.
        harness.transport.failStatusCall = 2
        val latched = mutableListOf<Boolean>()
        val leave = DfuLeave(
            harness.transport,
            0,
            clock = { harness.clock.now },
            pause = harness.clock::advance,
            onLeaveDispatched = { latched += true },
        )

        val thrown = assertThrows(IllegalStateException::class.java) { leave.execute() }

        assertEquals("unexpected status failure", thrown.message)
        assertTrue(leave.leaveIssued)
        assertEquals(listOf(true), latched)
        assertEquals(2, harness.transport.dnloads().size)
        assertThrows(IllegalStateException::class.java) { leave.execute() }
        assertEquals(2, harness.transport.dnloads().size)
    }

    @Test
    fun `leave status polling honours the requested bwPollTimeout`() {
        val harness = Harness()
        harness.transport.statuses.add(status(state = DfuProtocol.DFU_DNLOAD_IDLE))
        harness.transport.statuses.add(status(pollMs = 120, state = DfuProtocol.DFU_DNBUSY))
        harness.transport.statuses.add(status(pollMs = 120, state = DfuProtocol.DFU_MANIFEST_SYNC))

        harness.leave.execute()

        // The 120 ms dwell requested by the ROM must not be truncated to the
        // old 10 ms cap or to the 20 ms negative-transfer retry gap.
        assertEquals(listOf(120L), harness.clock.sleeps)
        assertEquals(120L, harness.clock.now)
        assertTrue(harness.leave.leaveIssued)
    }

    @Test
    fun `a negative status transfer is retried read-only without resending dnload`() {
        val harness = Harness()
        harness.transport.statuses.add(status(state = DfuProtocol.DFU_DNLOAD_IDLE))
        harness.transport.statuses.add(null)
        harness.transport.statuses.add(status(state = DfuProtocol.DFU_MANIFEST))

        harness.leave.execute()

        // Exactly two DNLOAD requests total: the address and one leave.
        assertEquals(2, harness.transport.dnloads().size)
        // address status, failed status, successful status.
        assertEquals(3, harness.transport.statusReads().size)
        assertEquals(listOf(DfuProtocol.STATUS_RETRY_MS), harness.clock.sleeps)
        assertTrue(harness.leave.leaveIssued)
    }

    @Test
    fun `manifest confirmation is bounded by the budget and never resends`() {
        val harness = Harness()
        harness.transport.statuses.add(status(state = DfuProtocol.DFU_DNLOAD_IDLE))
        repeat(64) {
            harness.transport.statuses.add(
                status(pollMs = 500, state = DfuProtocol.DFU_DNBUSY),
            )
        }

        harness.leave.execute()

        assertEquals(2, harness.transport.dnloads().size)
        assertEquals(
            DfuProtocol.MANIFEST_BUDGET_MS,
            harness.clock.sleeps.sum(),
        )
        assertTrue(harness.clock.sleeps.all { it == 500L })
        assertTrue(harness.leave.leaveIssued)
    }

    @Test
    fun `only a debuggable build reports the DFU handler as enabled`() {
        assertTrue(workshopDfuDebugBuild(0x2))
        assertTrue(workshopDfuDebugBuild(0x2 or 0x100))
        assertFalse(workshopDfuDebugBuild(0x100))
        assertFalse(workshopDfuDebugBuild(0))
    }
}

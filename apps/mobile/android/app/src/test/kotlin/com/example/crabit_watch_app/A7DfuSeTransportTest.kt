package com.example.crabit_watch_app

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class A7DfuSeTransportTest {
    private class Rom : DfuControlTransport {
        val frames = mutableListOf<String>()
        val flash = ByteArray(0x40000) { 0x55 }
        val erases = mutableListOf<Int>()
        val programs = mutableListOf<Pair<Int, Int>>()
        private var address = 0x0800_0000
        private var onComplete: () -> Unit = {}
        var state = 2
        var statusError = 0
        var shortUpload = false
        var connected = true
        var time = 0L
        var busyDwell = 3
        var idleDwell = 0
        var detachAfterRequest = 0
        var loseCompletionStatus = false
        var stallCompletion = 0
        var stallResult = -32
        var stallKeepsBusy = false
        val statusTimeouts = mutableListOf<Int>()

        fun transport(eraseBusyFloorMs: Long = 0) = A7DfuSeTransport(
            usb = this,
            interfaceId = 0,
            transferBytes = 2048,
            requireSession = { check(connected) },
            nowMs = { time },
            pauseMs = { time += it },
            eraseBusyFloorMs = eraseBusyFloorMs,
        )

        override fun controlTransfer(
            requestType: Int, request: Int, value: Int, index: Int,
            buffer: ByteArray?, length: Int, timeoutMs: Int,
        ): Int {
            assertEquals(0, index)
            assertTrue(timeoutMs in 1..5000)
            val bytes = requireNotNull(buffer)
            assertEquals(bytes.size, length)
            val result = when (requestType to request) {
                0x21 to 1 -> {
                    check(if (value == 0) state == 2 else state == 5)
                    state = 3
                    frames += "download:$value:${bytes.hex()}"
                    val source = bytes.copyOf()
                    onComplete = {
                        if (value == 0) {
                            check(source.size == 5)
                            val target = (0..3).sumOf { (source[it + 1].toInt() and 0xff) shl (it * 8) }
                            val offset = target - 0x0800_0000
                            when (source[0].toInt()) {
                                0x21 -> address = target
                                0x41 -> {
                                    check(offset % 2048 == 0)
                                    erases += target
                                    flash.fill(0xff.toByte(), offset, offset + 2048)
                                }
                                else -> error("Unexpected DfuSe command")
                            }
                        } else {
                            check(value == 2 && source.size in 8..2048)
                            programs += address to source.size
                            val offset = address - 0x0800_0000
                            check(source.indices.all { flash[offset + it] == 0xff.toByte() })
                            source.copyInto(flash, offset)
                        }
                    }
                    length
                }
                0xa1 to 3 -> {
                    assertEquals(6, length)
                    assertEquals(0, value)
                    statusTimeouts += timeoutMs
                    frames += "status"
                    if (state == 3) {
                        state = 4
                        bytes[0] = statusError.toByte()
                        bytes[1] = busyDwell.toByte()
                        bytes[2] = (busyDwell ushr 8).toByte()
                        bytes[4] = state.toByte()
                        length
                    } else {
                        check(state == 4)
                        if (stallCompletion > 0) {
                            stallCompletion--
                            if (!stallKeepsBusy) {
                                state = 5
                                if (statusError == 0) onComplete()
                            }
                            return stallResult
                        }
                        state = 5
                        bytes[0] = statusError.toByte()
                        bytes[1] = idleDwell.toByte()
                        bytes[2] = (idleDwell ushr 8).toByte()
                        bytes[3] = (idleDwell ushr 16).toByte()
                        bytes[4] = state.toByte()
                        if (statusError == 0) onComplete()
                        if (loseCompletionStatus) return -71
                        length
                    }
                }
                0x21 to 6 -> {
                    check(state == 5 || state == 9)
                    assertEquals(0, length)
                    assertEquals(0, value)
                    state = 2
                    frames += "abort"
                    length
                }
                0xa1 to 5 -> {
                    assertEquals(1, length)
                    frames += "state"
                    bytes[0] = state.toByte()
                    length
                }
                0xa1 to 2 -> {
                    check(state == 2)
                    assertEquals(2, value)
                    state = 9
                    frames += "upload:$length"
                    val offset = address - 0x0800_0000
                    flash.copyInto(bytes, startIndex = offset, endIndex = offset + length)
                    if (shortUpload) length - 1 else length
                }
                else -> error("Unexpected request $requestType/$request")
            }
            if (frames.size == detachAfterRequest) connected = false
            return result
        }
    }

    @Test
    fun `read uses a fresh address and abort before each upload`() {
        val rom = Rom()
        val bytes = rom.transport().read(0x0803_F000, 2056)
        assertArrayEquals(ByteArray(2056) { 0x55 }, bytes)
        assertEquals(
            listOf("state", "download:0:2100f00308", "status", "status", "abort", "state",
                "upload:2048", "abort", "state", "download:0:2100f80308", "status", "status",
                "abort", "state", "upload:8", "abort", "state"),
            rom.frames,
        )
        assertEquals(6L, rom.time)
    }

    @Test
    fun `timing profiles send identical frames and guard only erase busy dwell`() {
        val standard = Rom().apply { busyDwell = 10 }
        val guarded = Rom().apply { busyDwell = 10 }
        standard.transport().erase(10)
        guarded.transport(50).erase(10)
        assertEquals(standard.frames, guarded.frames)
        assertEquals(10L, standard.time)
        assertEquals(50L, guarded.time)
        val read = Rom().apply { busyDwell = 10 }
        read.transport(50).read(0x08005000, 2048)
        assertEquals(10L, read.time)
    }

    @Test
    fun `lost completion after physical erase never retries or aborts`() {
        val rom = Rom().apply { loseCompletionStatus = true }
        val transport = rom.transport(50)
        assertThrows(DfuFailure::class.java) { transport.erase(10) }
        assertEquals(listOf("state", "download:0:4100500008", "status", "status"), rom.frames)
        assertEquals(listOf(0x08005000), rom.erases)
        assertThrows(IllegalStateException::class.java) { transport.read(0x08005000, 2048) }
        assertEquals(4, rom.frames.size)
    }

    @Test
    fun `stalled completion recovers from read-only state without resending erase`() {
        for (result in listOf(-32, -1)) {
            val rom = Rom().apply { stallCompletion = 1; stallResult = result }
            rom.transport().erase(10)
            assertEquals(listOf(0x08005000), rom.erases)
            assertEquals(
                listOf("state", "download:0:4100500008", "status", "status", "state", "abort", "state"),
                rom.frames,
            )
            assertEquals(2, rom.state)
        }
    }

    @Test
    fun `stalled status while busy rereads only the status`() {
        val rom = Rom().apply { stallCompletion = 1; stallKeepsBusy = true }
        rom.transport().erase(10)
        assertEquals(listOf(0x08005000), rom.erases)
        assertEquals(
            listOf("state", "download:0:4100500008", "status", "status", "state", "status", "abort", "state"),
            rom.frames,
        )
        assertEquals(2, rom.state)
    }

    @Test
    fun `persistent status stall fails once and never resends the erase`() {
        val rom = Rom().apply { stallCompletion = 100; stallKeepsBusy = true }
        val transport = rom.transport()
        assertThrows(DfuFailure::class.java) { transport.erase(10) }
        assertEquals(1, rom.frames.count { it == "download:0:4100500008" })
        assertTrue("abort" !in rom.frames)
        assertThrows(IllegalStateException::class.java) { transport.read(0x08005000, 2048) }
    }

    @Test
    fun `dnload idle completes on the first status even with a nonzero poll`() {
        val rom = Rom().apply { idleDwell = 120 }
        rom.transport().erase(8)
        assertEquals(
            listOf("state", "download:0:4100400008", "status", "status", "abort", "state"),
            rom.frames,
        )
        assertEquals(2, rom.state)
        assertEquals(123L, rom.time)
        assertTrue(rom.statusTimeouts.all { it > 1000 })
    }

    @Test
    fun `erase and program encode only page erase and addressed nonempty data`() {
        val rom = Rom()
        val transport = rom.transport()
        transport.erase(8)
        transport.erase(116)
        transport.program(0x0800_4000, ByteArray(2048) { if (it < 32) 0x12 else 0xff.toByte() })
        assertEquals(
            listOf("download:0:4100400008", "download:0:4100a00308",
                "download:0:2100400008", "download:2:${"12".repeat(32)}${"ff".repeat(2016)}"),
            rom.frames.filter { it.startsWith("download") },
        )
    }

    @Test
    fun `invalid range or missing erase is rejected before USB`() {
        val denied: List<(A7DfuSeTransport) -> Unit> = listOf(
            { it.erase(7) }, { it.erase(117) }, { it.erase(127) },
            { it.program(0x0800_4800, ByteArray(8)) },
            { it.program(0x0803_A800, ByteArray(8)) },
            { it.program(0x0800_4000, ByteArray(32)) },
            { it.read(0x0803_F800, Int.MAX_VALUE) },
        )
        for (action in denied) {
            val rom = Rom()
            val transport = rom.transport()
            assertThrows(IllegalArgumentException::class.java) { action(transport) }
            assertThrows(IllegalStateException::class.java) { transport.erase(8) }
            assertTrue(rom.frames.isEmpty())
        }
    }

    @Test
    fun `complete A7 transaction over wire simulator preserves protected bytes and commits full page`() {
        val rom = Rom()
        val before = rom.flash.copyOf()
        val payload = ByteArray(3000) { (it * 37 + 11).toByte() }
        byteArrayOf(0x00, 0x00, 0x01, 0x20, 0x09, 0x48, 0x00, 0x08).copyInto(payload)
        val digest = a7Sha256(payload)
        val result = A7AppTransaction(payload, A7AppPin(digest), rom.transport()) {
            check(rom.connected && rom.frames.isEmpty())
        }.run()

        assertEquals(digest, result.appSha256)
        assertEquals(listOf(0x0800_4000, 0x0800_4800, 0x0800_5000), rom.erases)
        assertEquals(listOf(0x0800_4800 to 2048, 0x0800_5000 to 952, 0x0800_4000 to 2048), rom.programs)
        assertArrayEquals(payload, rom.flash.copyOfRange(0x4800, 0x4800 + payload.size))
        assertTrue(rom.flash.copyOfRange(0x4800 + payload.size, 0x5800).all { it == 0xff.toByte() })
        assertArrayEquals(before.copyOfRange(0, 0x4000), rom.flash.copyOfRange(0, 0x4000))
        assertArrayEquals(before.copyOfRange(0x5800, 0x40000), rom.flash.copyOfRange(0x5800, 0x40000))
        assertEquals(result.commitPageSha256, a7Sha256(rom.flash.copyOfRange(0x4000, 0x4800)))
        assertEquals(2, rom.state)
    }

    @Test
    fun `short upload and status errors stop without cleanup or retry`() {
        val short = Rom().apply { shortUpload = true }
        val reader = short.transport()
        assertThrows(DfuFailure::class.java) { reader.read(0x0803_F800, 8) }
        assertEquals("upload:8", short.frames.last())
        assertThrows(IllegalStateException::class.java) { reader.read(0x0803_F800, 8) }
        assertEquals("upload:8", short.frames.last())

        for (rom in listOf(
            Rom().apply { statusError = 10 },
            Rom().apply { busyDwell = 6000 },
        )) {
            val writer = rom.transport()
            assertThrows(DfuFailure::class.java) { writer.erase(8) }
            assertThrows(IllegalStateException::class.java) { writer.erase(8) }
            assertEquals(listOf("state", "download:0:4100400008", "status"), rom.frames)
        }

        val idle = Rom().apply { idleDwell = 6000 }
        val writer = idle.transport()
        assertThrows(DfuFailure::class.java) { writer.erase(8) }
        assertThrows(IllegalStateException::class.java) { writer.erase(8) }
        assertEquals(listOf("state", "download:0:4100400008", "status", "status"), idle.frames)
    }

    @Test
    fun `non-idle or lost session prevents erase dispatch`() {
        val busy = Rom().apply { state = 10 }
        assertThrows(DfuFailure::class.java) { busy.transport().erase(8) }
        assertEquals(listOf("state"), busy.frames)
        val detached = Rom().apply { connected = false }
        assertThrows(IllegalStateException::class.java) { detached.transport().erase(8) }
        assertTrue(detached.frames.isEmpty())
    }

    @Test
    fun `session lost in a request stops before the next request`() {
        val rom = Rom().apply { detachAfterRequest = 2 }
        val transport = rom.transport()
        assertThrows(IllegalStateException::class.java) { transport.erase(8) }
        assertThrows(IllegalStateException::class.java) { transport.erase(8) }
        assertEquals(listOf("state", "download:0:4100400008"), rom.frames)
    }

    private companion object {
        fun ByteArray.hex() = joinToString("") { "%02x".format(it.toInt() and 0xff) }
    }
}

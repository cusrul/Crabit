package com.example.crabit_watch_app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class DfuRomPrepareTest {
    private class Usb(
        val status: ByteArray = byteArrayOf(10, 0, 0, 0, 10, 0),
        val initial: Byte = 10,
        val after: Byte = 2,
        val alternate: Byte = 0,
        val clearResult: Int = 0,
    ) : DfuControlTransport {
        val requests = mutableListOf<Pair<Int, Int>>()
        private var stateReads = 0

        override fun controlTransfer(
            requestType: Int, request: Int, value: Int, index: Int,
            buffer: ByteArray?, length: Int, timeoutMs: Int,
        ): Int {
            requests += requestType to request
            assertEquals(0, index)
            assertEquals(0, value)
            return when (requestType to request) {
                0xa1 to 5 -> {
                    assertEquals(1, length)
                    buffer!![0] = if (stateReads++ == 0) initial else after
                    length
                }
                0xa1 to 3 -> {
                    assertEquals(6, length)
                    status.copyInto(buffer!!)
                    status.size
                }
                0x81 to 0x0a -> {
                    assertEquals(1, length)
                    buffer!![0] = alternate
                    length
                }
                0x21 to 4 -> {
                    assertEquals(0, length)
                    clearResult
                }
                else -> error("Unexpected control request")
            }
        }
    }

    @Test
    fun clearsOnceAndRequiresAnIdleReadback() {
        val usb = Usb()
        val prepare = DfuRomPrepare(usb) { assertEquals(2, usb.requests.size) }
        assertTrue(prepare.execute())
        assertThrows(IllegalStateException::class.java) { prepare.execute() }
        assertEquals(listOf(0xa1 to 5, 0xa1 to 3, 0x81 to 10, 0x21 to 4, 0xa1 to 5), usb.requests)
    }

    @Test
    fun rejectsUnknownStatusBadProfileAndWrongAlternateBeforeClear() {
        for (usb in listOf(Usb(status = byteArrayOf(1, 0, 0, 0, 10, 0)), Usb(alternate = 1), Usb())) {
            assertThrows(DfuFailure::class.java) {
                DfuRomPrepare(usb) {
                    if (usb.alternate == 0.toByte()) throw DfuFailure("dfu_profile", "wrong profile")
                }.execute()
            }
            assertFalse(usb.requests.any { it.first == 0x21 })
        }
    }

    @Test
    fun stopsAfterAmbiguousClearOrNonIdleReadback() {
        for (usb in listOf(Usb(after = 10), Usb(clearResult = -1))) {
            val prepare = DfuRomPrepare(usb) {}
            assertThrows(DfuFailure::class.java) { prepare.execute() }
            assertThrows(IllegalStateException::class.java) { prepare.execute() }
            assertEquals(1, usb.requests.count { it == 0x21 to 4 })
            assertEquals(1, usb.requests.count { it == 0xa1 to 3 })
        }
    }

    @Test
    fun idleAndOtherStatesNeverClear() {
        for (state in listOf(2, 3)) {
            val usb = Usb(initial = state.toByte())
            val prepare = DfuRomPrepare(usb) { error("No clear should be attempted") }
            if (state == 2) assertFalse(prepare.execute())
            else assertThrows(DfuFailure::class.java) { prepare.execute() }
            assertEquals(listOf(0xa1 to 5), usb.requests)
        }
    }

    @Test
    fun exactGeometryIsRequiredAndTruncatedDescriptorsAreRejected() {
        val raw = """
            12 01 00 02 00 00 00 40 83 04 11 df 00 22 01 02 03 01
            09 02 36 00 01 01 00 c0 32
            09 04 00 00 00 fe 01 02 04
            09 04 00 01 00 fe 01 02 05
            09 04 00 02 00 fe 01 02 06
            09 04 00 03 00 fe 01 02 07
            09 21 0b ff 00 00 08 1a 01
        """.trim().split(Regex("\\s+")).map { it.toInt(16).toByte() }.toByteArray()
        assertTrue(isStatusClearRomProfile(raw))
        for (index in listOf(7, 13, 22, 23, 33, 65, 66, 69, 70)) {
            val mutated = raw.copyOf().also { it[index] = 0 }
            assertFalse("index $index", isStatusClearRomProfile(mutated))
        }
        assertFalse(isStatusClearRomProfile(raw.copyOf(raw.size - 1)))
    }
}

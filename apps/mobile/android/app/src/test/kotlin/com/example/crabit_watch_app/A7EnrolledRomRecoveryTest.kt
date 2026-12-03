package com.example.crabit_watch_app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test

class A7EnrolledRomRecoveryTest {
    private val enrollment = A7EnrolledRomRecovery

    @Test
    fun `wrong serial tag or manifest fails before Flash access`() {
        val exact = listOf(enrollment.SERIAL, enrollment.TAG, enrollment.MANIFEST)
        for (changed in exact.indices) {
            val inputs = exact.mapIndexed { i, value -> if (i == changed) "wrong" else value }
            val failure = assertThrows(DfuFailure::class.java) {
                enrollment.prove(inputs[0], inputs[1], inputs[2]) { _, _ ->
                    error("Unexpected Flash access")
                }
            }
            assertEquals("rom_not_enrolled", failure.code)
        }
    }

    @Test
    fun `unknown resident stops before reading identity`() {
        val reads = mutableListOf<Pair<Int, Int>>()
        val failure = assertThrows(DfuFailure::class.java) {
            enrollment.prove(enrollment.SERIAL, enrollment.TAG, enrollment.MANIFEST) { address, bytes ->
                reads += address to bytes
                ByteArray(bytes)
            }
        }
        assertEquals("rom_layout_mismatch", failure.code)
        assertEquals(listOf(A7Layout.BASE to 8 * A7Layout.PAGE_BYTES), reads)
    }

    @Test
    fun `only state five dispatches one abort and requires idle afterward`() {
        for ((before, after, expected) in listOf(
            Triple(5, 2, listOf(5, 6, 5)),
            Triple(5, 5, listOf(5, 6, 5)),
            Triple(10, 2, listOf(5)),
            Triple(2, 2, listOf(5)),
        )) {
            val requests = mutableListOf<Int>()
            var latched = false
            val wire = object : DfuControlTransport {
                override fun controlTransfer(
                    requestType: Int, request: Int, value: Int, index: Int,
                    buffer: ByteArray?, length: Int, timeoutMs: Int,
                ): Int {
                    requests += request
                    if (request == 6) {
                        check(latched)
                        assertEquals(0x21, requestType)
                        assertEquals(0, length)
                        return 0
                    }
                    buffer!![0] = (if (requests.size == 1) before else after).toByte()
                    return 1
                }
            }
            val run = { abortEnrolledRomDownload(wire, 0, {}) { latched = true } }
            if (before == 5 && after == 2) run() else assertThrows(DfuFailure::class.java) { run() }
            assertEquals(expected, requests)
        }
    }
}

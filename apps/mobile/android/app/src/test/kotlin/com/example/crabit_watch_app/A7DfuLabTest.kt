package com.example.crabit_watch_app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class A7DfuLabTest {
    private val sha = "a".repeat(64)
    private val serial = "111122223333"

    @Test fun `fixture only permits an exact disposable App page and complete digest`() {
        val fixture = A7LabFixture.parse("$serial 10 $sha\n")
        fixture.requireTarget(serial, 10, sha, sha)
        assertThrows(DfuFailure::class.java) { fixture.requireTarget(serial, 11, sha, sha) }
        assertThrows(DfuFailure::class.java) { fixture.requireTarget(serial, 10, sha, "b".repeat(64)) }
        assertThrows(DfuFailure::class.java) { fixture.requireTarget(serial, 10, "b".repeat(64), sha) }
        assertThrows(DfuFailure::class.java) { fixture.requireTarget("111122223334", 10, sha, sha) }
        for (page in listOf(0, 8, 9, 117, 119, 120, 127, 128)) {
            assertThrows(DfuFailure::class.java) { A7LabFixture.parse("$serial $page $sha") }
        }
        assertThrows(DfuFailure::class.java) { A7LabFixture.parse("208F398D4834 10 $sha") }
    }

    @Test fun `full snapshots locate App and protected page changes`() {
        val bytes = ByteArray(0x40000)
        val before = A7LabSnapshot.from(bytes)
        bytes[10 * 2048] = 1
        bytes[127 * 2048 + 2047] = 2
        assertEquals(listOf(10, 127), before.changedPages(A7LabSnapshot.from(bytes)))
        assertEquals(128, before.pages.size)
    }

    @Test fun `bounded report makes dropped timeline events explicit`() {
        val trace = A7LabTrace({ 7L }, maxChars = 24)
        trace.add("first event")
        trace.add("second event")
        assertTrue(trace.render().startsWith("older_events_dropped=1\n"))
        assertTrue(trace.render().endsWith("7ms second event\n"))
    }
}

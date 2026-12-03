package com.example.crabit_watch_app

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Fake-transport pins for the offline A7 App/commit transaction.
 *
 * Every expected digest, record byte and range comes from the Python oracle
 * (tools/crabit_stm32_a7_cube.py, tools/crabit_boot_record.py and
 * tools/crabit_stm32_layout_gate.py). No test opens USB, touches a device,
 * waits for real time, calls Gradle/Flutter or sends GO.
 */
class A7AppTransactionTest {

    private val smallAppSha256 =
        "a757e499617438964bbe5edbff4959e08c9530ecd5b65d764faf86c195adcfc5"
    private val smallRecordHex =
        "5243423101000000b80b000098510dbe000001200948000801000000e51f931d"
    private val smallCommitPageSha256 =
        "0c2e7f8e6cae9cd94796677f9cb04bf71e98d27eeedb8d5c68d40100b31e8b0d"

    private val maxAppSha256 =
        "dc78e6d1af58e6de0c58e9727b9f23afdffccfb24b5a2c7a9b893b0dc15ebd52"
    private val maxRecordHex =
        "524342310100000000600300f7069dcd00000120094800080100000072a772dd"
    private val maxCommitPageSha256 =
        "cfe385bba53ce4380b9a470fccf4db2ea9bbe5e98983ee88a92f2c0872f978d6"

    private val storeSha256 =
        "97e37d82f37335ab3fe0128526b932bf05d6aa659d6447d8d6ca665de69aa2fc"
    private val settingsSha256 =
        "dfff795a6b8cdf421e2e0815987ba9eed246a3474ee26aeff7e70f0f2e5cc16b"

    private class Program(val start: Int, val data: ByteArray)

    private class FakeTransport : A7Transport {
        val flash: ByteArray = freshFlash()
        val events = mutableListOf<String>()
        val erases = mutableListOf<Int>()
        val programs = mutableListOf<Program>()
        private val readCounts = HashMap<String, Int>()

        var readHook: ((Int, Int, ByteArray) -> ByteArray)? = null
        var eraseHook: ((Int) -> Unit)? = null
        var programHook: ((Int, ByteArray) -> Unit)? = null

        override fun read(start: Int, length: Int): ByteArray {
            val end = start + length
            if (length <= 0 || start < A7Layout.BASE || end > A7Layout.FLASH_END) {
                throw AssertionError("out-of-bounds read 0x%08x..0x%08x".format(start, end))
            }
            val label = label(start, end)
            val count = (readCounts[label] ?: 0) + 1
            readCounts[label] = count
            events += "read:$label:$count"
            var data = flash.copyOfRange(
                start - A7Layout.BASE,
                end - A7Layout.BASE,
            )
            readHook?.let { data = it(start, length, data) }
            return data
        }

        override fun erase(page: Int) {
            if (page != A7Layout.COMMIT_PAGE &&
                page !in A7Layout.FIRST_APP_PAGE..A7Layout.LAST_APP_PAGE
            ) {
                throw AssertionError("unexpected erase page $page")
            }
            events += "erase:$page"
            erases += page
            eraseHook?.invoke(page)
            val offset = page * A7Layout.PAGE_BYTES
            flash.fill(0xFF.toByte(), offset, offset + A7Layout.PAGE_BYTES)
        }

        override fun program(start: Int, data: ByteArray) {
            val end = start + data.size
            if (start < A7Layout.BASE || end > A7Layout.IDENTITY) {
                throw AssertionError("out-of-bounds program 0x%08x..0x%08x".format(start, end))
            }
            val offset = start - A7Layout.BASE
            for (index in data.indices) {
                if (flash[offset + index] != 0xFF.toByte()) {
                    throw AssertionError(
                        "program into non-erased byte 0x%08x".format(start + index),
                    )
                }
            }
            val label = when (start) {
                A7Layout.APP -> "app"
                A7Layout.COMMIT -> "commit"
                else -> throw AssertionError("unexpected program start 0x%08x".format(start))
            }
            events += "program:$label"
            programs += Program(start, data.copyOf())
            programHook?.invoke(start, data)
            data.copyInto(flash, offset)
        }

        private fun label(start: Int, end: Int): String = when {
            start == A7Layout.STORE && end == A7Layout.SETTINGS -> "store"
            start == A7Layout.SETTINGS && end == A7Layout.FLASH_END -> "settings"
            start == A7Layout.COMMIT && end == A7Layout.APP -> "commit"
            start == A7Layout.APP && end <= A7Layout.IDENTITY -> "app"
            else -> throw AssertionError(
                "unexpected read 0x%08x..0x%08x".format(start, end),
            )
        }
    }

    private fun payload(size: Int): ByteArray {
        val data = ByteArray(size)
        if (size >= 4) putLe32(data, 0, 0x2001_0000)
        if (size >= 8) putLe32(data, 4, A7Layout.APP + 9)
        for (index in 8 until size) {
            data[index] = ((index * 37 + 11) and 0xFF).toByte()
        }
        return data
    }

    private fun transaction(
        payload: ByteArray,
        transport: A7Transport,
        pin: A7AppPin = A7AppPin(a7Sha256(payload)),
        precondition: () -> Unit = {},
    ) = A7AppTransaction(payload, pin, transport, precondition)

    private fun expectedEvents(): List<String> = listOf(
        "read:store:1",
        "read:settings:1",
        "erase:8",
        "read:commit:1",
        "erase:9",
        "erase:10",
        "program:app",
        "read:app:1",
        "read:store:2",
        "read:settings:2",
        "program:commit",
        "read:commit:2",
        "read:store:3",
        "read:settings:3",
    )

    @Test
    fun `layout constants match the absolute A7 flash map`() {
        assertEquals(0x0800_0000, A7Layout.BASE)
        assertEquals(0x800, A7Layout.PAGE_BYTES)
        assertEquals(0x0800_4000, A7Layout.COMMIT)
        assertEquals(0x0800_4800, A7Layout.APP)
        assertEquals(0x0803_A800, A7Layout.IDENTITY)
        assertEquals(0x0803_C000, A7Layout.STORE)
        assertEquals(0x0803_F800, A7Layout.SETTINGS)
        assertEquals(0x0804_0000, A7Layout.FLASH_END)
    }

    @Test
    fun `short read fails before commit invalidation`() {
        val transport = FakeTransport().apply {
            readHook = { _, length, data -> data.copyOf(length - 1) }
        }
        val runner = transaction(payload(3000), transport)
        assertEquals("short_read", assertThrows(A7TransactionFailure::class.java) {
            runner.run()
        }.code)
        assertEquals(listOf("read:store:1"), transport.events)
    }

    @Test
    fun `failure at any transfer stops the transaction without retry`() {
        val expected = expectedEvents()
        val image = payload(3000)
        for (position in 1..expected.size) {
            val transport = FakeTransport()
            fun checkTransfer() {
                if (transport.events.size == position) error("injected transfer failure")
            }
            transport.readHook = { _, _, data -> checkTransfer(); data }
            transport.eraseHook = { checkTransfer() }
            transport.programHook = { _, _ -> checkTransfer() }
            val runner = transaction(image, transport)
            assertThrows(A7TransactionFailure::class.java) { runner.run() }
            assertThrows(IllegalStateException::class.java) { runner.run() }
            assertEquals(expected.take(position), transport.events)
        }
    }

    @Test
    fun `commit record and page match the Python oracle`() {
        assertEquals(
            0x0376_E6E7,
            A7BootRecord.stm32Crc32("123456789".toByteArray(Charsets.US_ASCII)),
        )

        val image = payload(3000)
        assertEquals(smallAppSha256, a7Sha256(image))
        val page = A7BootRecord.deriveCommitPage(image)
        assertEquals(A7Layout.PAGE_BYTES, page.size)
        assertEquals(smallRecordHex, page.copyOfRange(0, 32).hex())
        assertEquals(smallCommitPageSha256, a7Sha256(page))
        assertTrue(page.copyOfRange(32, page.size).all { it == 0xFF.toByte() })

        assertEquals(storeSha256, a7Sha256(storeBytes()))
        assertEquals(settingsSha256, a7Sha256(settingsBytes()))
    }

    @Test
    fun `runs the exact bounded sequence once and returns the pinned hashes`() {
        val image = payload(3000)
        val transport = FakeTransport()
        val before = transport.flash.copyOf()
        val runner = transaction(image, transport, A7AppPin(smallAppSha256))

        val result = runner.run()

        assertEquals(smallAppSha256, result.appSha256)
        assertEquals(smallCommitPageSha256, result.commitPageSha256)
        assertEquals(storeSha256, result.storeSha256)
        assertEquals(settingsSha256, result.settingsSha256)
        assertEquals(listOf(8, 9, 10), transport.erases)
        assertEquals(2, transport.programs.size)

        assertEquals(A7Layout.APP, transport.programs[0].start)
        assertArrayEquals(image, transport.programs[0].data)
        assertEquals(A7Layout.COMMIT, transport.programs[1].start)
        assertEquals(A7Layout.PAGE_BYTES, transport.programs[1].data.size)
        assertEquals(
            smallRecordHex,
            transport.programs[1].data.copyOfRange(0, 32).hex(),
        )
        assertEquals(smallCommitPageSha256, a7Sha256(transport.programs[1].data))
        assertTrue(
            transport.programs[1].data.copyOfRange(32, A7Layout.PAGE_BYTES)
                .all { it == 0xFF.toByte() },
        )

        assertEquals(expectedEvents(), transport.events)
        assertTrue(transport.events.none { it.startsWith("go") })

        // Resident pages 0-7, identity/KV pages 117-119 and Store/Settings
        // were never written. Only page 8 and pages 9-10 changed.
        assertArrayEquals(
            before.copyOfRange(0, A7Layout.COMMIT - A7Layout.BASE),
            transport.flash.copyOfRange(0, A7Layout.COMMIT - A7Layout.BASE),
        )
        assertArrayEquals(
            before.copyOfRange(
                A7Layout.IDENTITY - A7Layout.BASE,
                before.size,
            ),
            transport.flash.copyOfRange(
                A7Layout.IDENTITY - A7Layout.BASE,
                transport.flash.size,
            ),
        )

        val events = transport.events.toList()
        assertThrows(IllegalStateException::class.java) { runner.run() }
        assertEquals(events, transport.events)
    }

    @Test
    fun `the exact App capacity ends at page 116 and never touches page 117`() {
        val image = payload(A7Layout.APP_CAPACITY)
        val transport = FakeTransport()
        val before = transport.flash.copyOf()

        val result = transaction(image, transport, A7AppPin(maxAppSha256)).run()

        assertEquals(maxAppSha256, result.appSha256)
        assertEquals(maxCommitPageSha256, result.commitPageSha256)
        assertEquals(listOf(8) + (9..116).toList(), transport.erases)
        assertEquals(116, transport.erases.last())
        assertTrue(transport.erases.none { it >= 117 })
        assertEquals(2, transport.programs.size)
        assertEquals(A7Layout.APP, transport.programs[0].start)
        assertArrayEquals(image, transport.programs[0].data)
        assertEquals(
            maxRecordHex,
            transport.programs[1].data.copyOfRange(0, 32).hex(),
        )
        assertEquals(maxCommitPageSha256, a7Sha256(transport.programs[1].data))
        assertArrayEquals(
            before.copyOfRange(
                A7Layout.IDENTITY - A7Layout.BASE,
                before.size,
            ),
            transport.flash.copyOfRange(
                A7Layout.IDENTITY - A7Layout.BASE,
                transport.flash.size,
            ),
        )
    }

    @Test
    fun `pin mismatch stops before the first transport call`() {
        val transport = FakeTransport()
        val failure = assertThrows(A7TransactionFailure::class.java) {
            transaction(
                payload(3000),
                transport,
                A7AppPin("0".repeat(64)),
            ).run()
        }

        assertEquals("pin_mismatch", failure.code)
        assertTrue(transport.events.isEmpty())
        assertTrue(transport.erases.isEmpty())
        assertTrue(transport.programs.isEmpty())
    }

    @Test
    fun `geometry and vector failures stop before the first transport call`() {
        val invalidMsp = payload(16).also { putLe32(it, 0, 0x2000_0004) }
        val invalidReset = payload(16).also { putLe32(it, 4, A7Layout.APP + 8) }
        val cases = listOf(
            "too short" to (payload(7) to "payload_geometry"),
            "unaligned" to (payload(3001) to "payload_geometry"),
            "over capacity" to (payload(A7Layout.APP_CAPACITY + 8) to "payload_geometry"),
            "bad MSP" to (invalidMsp to "payload_vector"),
            "bad reset" to (invalidReset to "payload_vector"),
        )

        for ((label, case) in cases) {
            val (image, code) = case
            val transport = FakeTransport()
            val runner = transaction(image, transport)
            val failure = assertThrows(A7TransactionFailure::class.java) {
                runner.run()
            }
            assertEquals(label, code, failure.code)
            assertTrue(label, transport.events.isEmpty())
            assertThrows(IllegalStateException::class.java) { runner.run() }
            assertTrue(label, transport.events.isEmpty())
        }
    }

    @Test
    fun `payload is copied before transport and source mutation is ignored`() {
        val original = payload(3000)
        val source = original.copyOf()
        val transport = FakeTransport()
        transport.readHook = { start, _, data ->
            if (start == A7Layout.STORE) source.fill(0xAA.toByte())
            data
        }

        val result = transaction(source, transport, A7AppPin(smallAppSha256)).run()

        assertEquals(smallCommitPageSha256, result.commitPageSha256)
        assertArrayEquals(
            original,
            transport.programs.first { it.start == A7Layout.APP }.data,
        )
        assertTrue(source.all { it == 0xAA.toByte() })
    }

    @Test
    fun `a wrong erased commit page stops before app erase or program`() {
        val transport = FakeTransport()
        var commitReads = 0
        transport.readHook = { start, _, data ->
            if (start == A7Layout.COMMIT && ++commitReads == 1) {
                data[0] = 0
            }
            data
        }

        val failure = assertThrows(A7TransactionFailure::class.java) {
            transaction(payload(3000), transport).run()
        }

        assertEquals("commit_invalidate_failed", failure.code)
        assertEquals(listOf(8), transport.erases)
        assertTrue(transport.programs.isEmpty())
        assertEquals(
            listOf(
                "read:store:1",
                "read:settings:1",
                "erase:8",
                "read:commit:1",
            ),
            transport.events,
        )
    }

    @Test
    fun `an App body or erased-tail mismatch prevents the commit write`() {
        for (tail in listOf(false, true)) {
            val transport = FakeTransport()
            var appReads = 0
            transport.readHook = { start, _, data ->
                if (start == A7Layout.APP && ++appReads == 1) {
                    val index = if (tail) data.size - 1 else 0
                    data[index] = (data[index].toInt() xor 1).toByte()
                }
                data
            }

            val failure = assertThrows(A7TransactionFailure::class.java) {
                transaction(payload(3000), transport).run()
            }

            assertEquals("app_readback_mismatch", failure.code)
            assertEquals(listOf(8, 9, 10), transport.erases)
            assertEquals(1, transport.programs.size)
            assertEquals(A7Layout.APP, transport.programs[0].start)
            assertTrue(transport.programs.none { it.start == A7Layout.COMMIT })
            assertEquals("read:app:1", transport.events.last())
        }
    }

    @Test
    fun `a protected change before commit prevents the commit write`() {
        for (changed in listOf("store", "settings")) {
            val transport = FakeTransport()
            var storeReads = 0
            var settingsReads = 0
            transport.readHook = { start, _, data ->
                if (changed == "store" && start == A7Layout.STORE &&
                    ++storeReads == 2
                ) {
                    data[0] = (data[0].toInt() xor 1).toByte()
                }
                if (changed == "settings" && start == A7Layout.SETTINGS &&
                    ++settingsReads == 2
                ) {
                    data[0] = (data[0].toInt() xor 1).toByte()
                }
                data
            }

            val failure = assertThrows(A7TransactionFailure::class.java) {
                transaction(payload(3000), transport).run()
            }

            assertEquals("protected_changed", failure.code)
            assertEquals(1, transport.programs.size)
            assertEquals(A7Layout.APP, transport.programs[0].start)
            assertTrue(transport.programs.none { it.start == A7Layout.COMMIT })
            assertEquals("read:settings:2", transport.events.last())
        }
    }

    @Test
    fun `a wrong commit readback stops without another write`() {
        val transport = FakeTransport()
        var commitReads = 0
        transport.readHook = { start, _, data ->
            if (start == A7Layout.COMMIT && ++commitReads == 2) {
                data[31] = (data[31].toInt() xor 1).toByte()
            }
            data
        }

        val failure = assertThrows(A7TransactionFailure::class.java) {
            transaction(payload(3000), transport).run()
        }

        assertEquals("commit_readback_mismatch", failure.code)
        assertEquals(2, transport.programs.size)
        assertEquals(A7Layout.APP, transport.programs[0].start)
        assertEquals(A7Layout.COMMIT, transport.programs[1].start)
        assertEquals("read:commit:2", transport.events.last())
    }

    @Test
    fun `a protected change after commit fails without rewriting it`() {
        for (changed in listOf("store", "settings")) {
            val transport = FakeTransport()
            var storeReads = 0
            var settingsReads = 0
            transport.readHook = { start, _, data ->
                if (changed == "store" && start == A7Layout.STORE &&
                    ++storeReads == 3
                ) {
                    data[0] = (data[0].toInt() xor 1).toByte()
                }
                if (changed == "settings" && start == A7Layout.SETTINGS &&
                    ++settingsReads == 3
                ) {
                    data[0] = (data[0].toInt() xor 1).toByte()
                }
                data
            }

            val failure = assertThrows(A7TransactionFailure::class.java) {
                transaction(payload(3000), transport).run()
            }

            assertEquals("protected_changed", failure.code)
            assertEquals(2, transport.programs.size)
            assertEquals("read:settings:3", transport.events.last())
        }
    }

    @Test
    fun `a transport exception is not retried and the transaction stays one-shot`() {
        val transport = FakeTransport()
        var appProgramAttempts = 0
        transport.programHook = { start, _ ->
            if (start == A7Layout.APP) {
                appProgramAttempts += 1
                throw IllegalStateException("injected program failure")
            }
        }
        val runner = transaction(payload(3000), transport)

        val failure = assertThrows(A7TransactionFailure::class.java) {
            runner.run()
        }

        assertEquals("program_failed", failure.code)
        assertEquals(1, appProgramAttempts)
        assertEquals(listOf(8, 9, 10), transport.erases)
        assertEquals(1, transport.programs.count { it.start == A7Layout.APP })
        assertTrue(transport.programs.none { it.start == A7Layout.COMMIT })

        val events = transport.events.toList()
        assertThrows(IllegalStateException::class.java) { runner.run() }
        assertEquals(events, transport.events)
        assertEquals(1, appProgramAttempts)
    }

    @Test
    fun `an erase exception is not retried`() {
        val transport = FakeTransport()
        var appEraseAttempts = 0
        transport.eraseHook = { page ->
            if (page == 9) {
                appEraseAttempts += 1
                throw IllegalStateException("injected erase failure")
            }
        }
        val runner = transaction(payload(3000), transport)

        val failure = assertThrows(A7TransactionFailure::class.java) {
            runner.run()
        }

        assertEquals("erase_failed", failure.code)
        assertEquals(1, appEraseAttempts)
        assertEquals(listOf(8, 9), transport.erases)
        assertTrue(transport.programs.isEmpty())

        assertThrows(IllegalStateException::class.java) { runner.run() }
        assertEquals(1, appEraseAttempts)
        assertEquals(listOf(8, 9), transport.erases)
    }

    @Test
    fun `a precondition failure is the last step before any transport call`() {
        val transport = FakeTransport()
        val failure = assertThrows(A7TransactionFailure::class.java) {
            transaction(payload(3000), transport) {
                throw A7TransactionFailure("attestation_missing", "no protocol 1 proof")
            }.run()
        }

        assertEquals("attestation_missing", failure.code)
        assertTrue(transport.events.isEmpty())
        assertTrue(transport.erases.isEmpty())
        assertTrue(transport.programs.isEmpty())
    }
}

private fun freshFlash(): ByteArray {
    val flash = ByteArray(A7Layout.FLASH_END - A7Layout.BASE) { 0x5A.toByte() }
    storeBytes().copyInto(flash, A7Layout.STORE - A7Layout.BASE)
    settingsBytes().copyInto(flash, A7Layout.SETTINGS - A7Layout.BASE)
    return flash
}

private fun storeBytes(): ByteArray =
    ByteArray(7 * A7Layout.PAGE_BYTES) { ((it * 13 + 5) and 0xFF).toByte() }

private fun settingsBytes(): ByteArray =
    ByteArray(A7Layout.PAGE_BYTES) { ((it * 7 + 3) and 0xFF).toByte() }

private fun putLe32(target: ByteArray, offset: Int, value: Int) {
    target[offset] = (value and 0xFF).toByte()
    target[offset + 1] = ((value ushr 8) and 0xFF).toByte()
    target[offset + 2] = ((value ushr 16) and 0xFF).toByte()
    target[offset + 3] = ((value ushr 24) and 0xFF).toByte()
}

private fun ByteArray.hex(): String =
    joinToString("") { "%02x".format(it.toInt() and 0xFF) }

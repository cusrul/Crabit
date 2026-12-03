package com.example.crabit_watch_app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Fake-transport pins for the RAM-only BW16 preflight.
 *
 * The expected bytes follow tools/flash_bw16.py: 0x15 sync, 0x06 ACK, a 0x07
 * handshake, 1024-byte 0x02 blocks with a little-endian address and a
 * (0xFF + sum(bytes)) checksum, then the 0x04 execute command. No test opens
 * USB, waits for real time, or contains the vendor flashloader.
 */
class Bw16PreflightTest {

    private class FakeClock {
        var now = 0L
        val sleeps = mutableListOf<Long>()

        fun advance(ms: Long) {
            if (ms <= 0) return
            sleeps += ms
            now += ms
        }
    }

    private class FakeTransport : Bw16Transport {
        val input = ArrayDeque<Int>()
        val writes = mutableListOf<ByteArray>()
        val events = mutableListOf<String>()
        var present = true
        var exitReplies = true
        var readyReplies = true
        var initialSyncAfterReady = true
        var failAfterHandshake = false
        var bridgeNonce: String? = null
        var exitNonce: String? = null
        var exitAttempts = 0
        var lineCodings = mutableListOf<Int>()
        var streamSync = false
        private var exitArmed = false

        override fun readByte(timeoutMs: Int): Int = when {
            input.isNotEmpty() -> input.removeFirst()
            streamSync -> 0x15
            else -> -1
        }

        override fun write(data: ByteArray) {
            if (!present) throw IllegalStateException("disconnected")
            val copy = data.copyOf()
            writes += copy
            events += "write:" + describe(copy)
            if (copy[0] == 0x02.toByte()) {
                val sequence = copy[1].toInt() and 0xFF
                input.add(0x06)
                if (sequence == 5) input.add(0x15)
                if (failAfterHandshake && sequence == 1) present = false
                return
            }
            if (copy[0] == 0x05.toByte()) {
                input.add(0x06)
                return
            }
            if (copy[0] == 0x07.toByte()) {
                input.add(0x06)
                input.add(0x15)
                input.add(0x15)
                return
            }
            if (copy[0] == 0x04.toByte()) {
                input.add(0x06)
                input.add(0x15)
                input.add(0x15)
                return
            }
            val text = String(copy, Charsets.US_ASCII)
            when {
                text.startsWith("CRABIT:PREFLASH:BLE ") -> {
                    val nonce = text.trim().split(' ')[1]
                    feed("CRABIT:PREFLASH:BLE $nonce OFF\n")
                }
                text.startsWith("CRABIT:BW16:ENTER ") -> {
                    bridgeNonce = text.trim().split(' ').last()
                    if (readyReplies) {
                        feed("CRABIT:BW16:READY $bridgeNonce\n")
                        if (initialSyncAfterReady) {
                            input.add(0x15)
                            input.add(0x15)
                        }
                    }
                }
                else -> Unit
            }
        }

        override fun resetInput() {
            input.clear()
            events += "reset"
        }

        override fun setLineCoding(baud: Int) {
            lineCodings += baud
            events += "baud:$baud"
        }

        override fun setControlLines(dtr: Boolean, rts: Boolean) {
            events += "lines:$dtr:$rts"
            exitArmed = dtr && !rts
        }

        override fun setBreak(asserted: Boolean) {
            events += "break:$asserted"
            if (!asserted) return
            if (exitArmed) {
                exitAttempts += 1
                exitNonce = bridgeNonce
                if (exitReplies) feed("CRABIT:BW16:EXITED $bridgeNonce\n")
            } else {
                feed("CRABIT:BW16:CONTROL 1\n")
            }
        }

        override fun isPresent(): Boolean = present

        fun feed(text: String) {
            for (character in text) input.add(character.code)
        }
    }

    private class Harness {
        val clock = FakeClock()
        val transport = FakeTransport()
        var linkOpened = 0
        var closed = 0
        var identity = true
        val target = Bw16Target("0123456789AB", "a7", 3, "a".repeat(32))
        lateinit var preflight: Bw16Preflight

        fun build(
            loader: ByteArray,
            spec: Bw16LoaderSpec,
            precondition: () -> Unit = {},
            clockOverride: (() -> Long)? = null,
        ): Harness {
            var nonce = 0
            preflight = Bw16Preflight(
                loaderBytes = loader,
                linkFactory = {
                    linkOpened += 1
                    Bw16Link(
                        target,
                        transport,
                        identityCertain = { identity && transport.present },
                        close = { closed += 1 },
                    )
                },
                precondition = precondition,
                loaderSpec = spec,
                clock = clockOverride ?: { clock.now },
                pause = clock::advance,
                nonceFactory = {
                    nonce += 1
                    nonce.toString(16).padStart(8, '0')
                },
            )
            return this
        }
    }

    private val loader = ByteArray(PINNED_BW16_LOADER.length) { index ->
        ((index * 31) + 7).toByte()
    }
    private val loaderSpec = Bw16LoaderSpec(
        sha256 = bw16Sha256(loader),
        address = PINNED_BW16_LOADER.address,
        length = loader.size,
    )

    @Test
    fun `pinned loader metadata matches the approved host artifact`() {
        assertEquals(
            "9307121385cb390dfd2da64da2c6c515f17b5a9556b3d04021487c9b9f220b55",
            PINNED_BW16_LOADER.sha256,
        )
        assertEquals(0x082000, PINNED_BW16_LOADER.address)
        assertEquals(4688, PINNED_BW16_LOADER.length)
        assertEquals(0x083250, PINNED_BW16_LOADER.address + PINNED_BW16_LOADER.length)
    }

    @Test
    fun `high speed preflight switches to 921600 only after the loader ACK`() {
        val harness = Harness().build(loader, loaderSpec)
        harness.transport.streamSync = true

        val result = harness.preflight.run(highSpeed = true)

        assertEquals(BW16_FAST_BAUD, result.baud)
        assertEquals("exited", result.outcomes.bridgeExit)
        assertEquals(listOf(115200, 115200, 921600), harness.transport.lineCodings)
        assertArrayEquals(
            byteArrayOf(0x05, 0x14),
            harness.transport.writes.single { it[0] == 0x05.toByte() },
        )
        val writes = harness.transport.writes
        assertTrue(writes.none { it[0] == 0x26.toByte() || it[0] == 0x17.toByte() || it[0] == 0x27.toByte() })
        val events = harness.transport.events
        assertTrue(events.indexOf("write:baud-change") > events.indexOf("write:block:1"))
        assertTrue(events.indexOf("baud:921600") > events.indexOf("write:baud-change"))
    }

    @Test
    fun `fast pair never erases when its 921600 probe fails`() {
        val harness = Harness().build(loader, loaderSpec)
        harness.transport.readyReplies = false

        val failure = assertThrows(Bw16Failure::class.java) {
            harness.preflight.runPair(createPair(baud = BW16_FAST_BAUD))
        }

        assertEquals("bridge_enter_unconfirmed", failure.code)
        assertEquals(1, harness.linkOpened)
        assertTrue(harness.transport.writes.none { it[0] == 0x26.toByte() || it[0] == 0x17.toByte() })
    }

    @Test
    fun `bad paired artifact fails before bridge open or RAM traffic`() {
        val harness = Harness().build(loader, loaderSpec)
        val invalid = createPair(mainSha = "0".repeat(64))
        assertEquals("main_pin_mismatch", assertThrows(Bw16PairFailure::class.java) {
            harness.preflight.runPair(invalid)
        }.code)
        assertEquals(0, harness.linkOpened)
        assertTrue(harness.transport.events.isEmpty())
    }

    @Test
    fun `non pinned loader cannot cross from READY into SPI and does not exit after pair refusal`() {
        val harness = Harness().build(loader, loaderSpec)
        val failure = assertThrows(Bw16Failure::class.java) {
            harness.preflight.runPair(createPair())
        }
        assertEquals("session_loader", failure.code)
        assertEquals("pass", failure.outcomes.ram)
        assertEquals("not_confirmed", failure.outcomes.bridgeExit)
        assertFalse(failure.retrySafe)
        assertEquals(0, harness.transport.exitAttempts)
        assertEquals(1, harness.closed)
        assertTrue(harness.transport.writes.none { it[0] == 0x26.toByte() || it[0] == 0x17.toByte() })
    }

    private fun createPair(mainSha: String? = null, baud: Int = BW16_DEFAULT_BAUD): Bw16PairTransaction {
        val main = byteArrayOf(1, 2, 3, 4)
        val extension = byteArrayOf(5, 6, 7, 8)
        val pin = Bw16PairPin(mainSha ?: bw16Sha256(main), bw16Sha256(extension))
        return Bw16PairTransaction(
            main, extension, pin, Bw16PairEvidence(
                "PASS", 4, 4, bw16Sha256(main), pin.extensionSha256,
                "0x6004", "0x107000", "0x107004",
            ),
            baud = baud,
        )
    }

    @Test
    fun `success sends only the fixed RAM loader, start and bridge exit`() {
        val harness = Harness().build(loader, loaderSpec)

        val result = harness.preflight.run()

        assertEquals("pass", result.outcomes.ram)
        assertEquals("ready", result.outcomes.bridgeEnter)
        assertEquals("exited", result.outcomes.bridgeExit)
        assertEquals(1, harness.linkOpened)
        assertEquals(1, harness.closed)
        assertEquals(listOf(115200, 115200), harness.transport.lineCodings)

        val blocks = harness.transport.writes.filter { it[0] == 0x02.toByte() }
        assertEquals(5, blocks.size)
        assertEquals(1032, blocks[0].size)
        assertEquals(
            listOf(0x02.toByte(), 1.toByte(), 0xFE.toByte()),
            blocks[0].take(3),
        )
        assertEquals(
            listOf<Byte>(0x00, 0x20, 0x08, 0x00),
            blocks[0].drop(3).take(4),
        )
        assertEquals(
            loader.take(1024),
            blocks[0].drop(7).take(1024),
        )
        assertEquals(
            (0xFF + blocks[0].take(1031).sumOf { it.toInt() and 0xFF }) and 0xFF,
            blocks[0][1031].toInt() and 0xFF,
        )

        val last = blocks.last()
        assertEquals(5, last[1].toInt() and 0xFF)
        assertEquals(
            listOf<Byte>(0x00, 0x30, 0x08, 0x00),
            last.drop(3).take(4),
        )
        assertEquals(loader.copyOfRange(4096, 4688).toList(), last.drop(7).take(592))
        assertTrue(last.drop(7 + 592).take(432).all { it == 0xFF.toByte() })

        val commands = harness.transport.writes.map { it[0].toInt() and 0xFF }
        assertEquals(1, commands.count { it == 0x07 })
        assertEquals(1, commands.count { it == 0x04 })
        assertFalse(commands.any { it == 0x17 || it == 0x27 || it == 0x26 || it == 0x11 })
        assertFalse(commands.any { it == 0x03 || it == 0x05 || it == 0x0B })
        assertEquals(
            1,
            harness.transport.writes.count {
                String(it, Charsets.US_ASCII).startsWith("CRABIT:BW16:ENTER ")
            },
        )
        assertEquals(
            1,
            harness.transport.events.count { it == "lines:true:false" },
        )
        assertNotNull(harness.transport.bridgeNonce)
        assertEquals(harness.transport.bridgeNonce, harness.transport.exitNonce)
    }

    @Test
    fun `a wrong loader hash never opens USB or writes a byte`() {
        val tampered = loader.copyOf().also { it[0] = (it[0] + 1).toByte() }
        val harness = Harness().build(tampered, loaderSpec)

        val failure = assertThrows(Bw16Failure::class.java) { harness.preflight.run() }

        assertEquals("loader_hash_mismatch", failure.code)
        assertEquals(0, harness.linkOpened)
        assertTrue(harness.transport.writes.isEmpty())
        assertTrue(harness.transport.events.isEmpty())
    }

    @Test
    fun `a wrong loader length is rejected before USB`() {
        val short = loader.copyOf(loader.size - 1)
        val harness = Harness().build(short, loaderSpec)

        val failure = assertThrows(Bw16Failure::class.java) { harness.preflight.run() }

        assertEquals("loader_length_mismatch", failure.code)
        assertEquals(0, harness.linkOpened)
        assertTrue(harness.transport.writes.isEmpty())
    }

    @Test
    fun `missing bridge READY sends no RAM command and no exit`() {
        val harness = Harness().build(loader, loaderSpec)
        harness.transport.readyReplies = false

        val failure = assertThrows(Bw16Failure::class.java) { harness.preflight.run() }

        assertEquals("bridge_enter_unconfirmed", failure.code)
        assertEquals("not_started", failure.outcomes.ram)
        assertEquals("unconfirmed", failure.outcomes.bridgeEnter)
        assertEquals("not_attempted", failure.outcomes.bridgeExit)
        assertFalse(failure.retrySafe)
        assertTrue(harness.transport.writes.none { it[0] == 0x02.toByte() })
        assertTrue(harness.transport.writes.none { it[0] == 0x04.toByte() })
        assertFalse(harness.transport.events.contains("lines:true:false"))
    }

    @Test
    fun `ambiguous devices fail before opening the transport`() {
        val failure = assertThrows(Bw16Failure::class.java) {
            Bw16UsbSelection.select(
                listOf(
                    Bw16UsbIdentity("usb1", "0123456789AB"),
                    Bw16UsbIdentity("usb2", "0123456789AC"),
                ),
                dfuPresent = false,
            )
        }

        assertEquals("ambiguous_device", failure.code)
        assertTrue(failure.retrySafe)
    }

    @Test
    fun `a DFU session blocks the RAM preflight before USB`() {
        var opened = 0
        val harness = Harness().build(loader, loaderSpec)
        harness.preflight = Bw16Preflight(
            loaderBytes = loader,
            linkFactory = {
                opened += 1
                throw IllegalStateException("must not open")
            },
            precondition = { throw Bw16Failure("dfu_active", "DFU active", Bw16Outcomes()) },
            loaderSpec = loaderSpec,
            clock = { harness.clock.now },
            pause = harness.clock::advance,
        )

        val failure = assertThrows(Bw16Failure::class.java) { harness.preflight.run() }

        assertEquals("dfu_active", failure.code)
        assertEquals(0, opened)
        assertTrue(harness.transport.writes.isEmpty())
    }

    @Test
    fun `missing initial sync fails the RAM stage but still exits the confirmed bridge`() {
        val harness = Harness().build(loader, loaderSpec)
        harness.transport.initialSyncAfterReady = false

        val failure = assertThrows(Bw16Failure::class.java) { harness.preflight.run() }
        assertEquals("ram_sync_timeout", failure.code)
        assertEquals("failed", failure.outcomes.ram)
        assertEquals("ready", failure.outcomes.bridgeEnter)
        assertEquals("exited", failure.outcomes.bridgeExit)
        assertTrue(failure.retrySafe)
        assertTrue(harness.transport.writes.none { it[0] == 0x02.toByte() })
        assertTrue(harness.transport.writes.none { it[0] == 0x04.toByte() })
        assertEquals(1, harness.linkOpened)
        assertEquals(1, harness.transport.events.count { it == "lines:true:false" })
    }

    @Test
    fun `a disconnect during the RAM write stops without replay`() {
        val harness = Harness().build(loader, loaderSpec)
        harness.transport.failAfterHandshake = true

        val failure = assertThrows(Bw16Failure::class.java) { harness.preflight.run() }

        assertEquals("device_missing", failure.code)
        assertEquals("failed", failure.outcomes.ram)
        assertEquals("not_confirmed", failure.outcomes.bridgeExit)
        assertFalse(failure.retrySafe)
        assertEquals(1, harness.transport.writes.count { it[0] == 0x02.toByte() })
        assertEquals(0, harness.transport.writes.count { it[0] == 0x04.toByte() })
        assertEquals(1, harness.linkOpened)
    }

    @Test
    fun `an exit timeout reports RAM pass separately and never replays`() {
        val harness = Harness().build(loader, loaderSpec)
        harness.transport.exitReplies = false

        val failure = assertThrows(Bw16Failure::class.java) { harness.preflight.run() }

        assertEquals("bridge_exit_failed", failure.code)
        assertEquals("pass", failure.outcomes.ram)
        assertEquals("ready", failure.outcomes.bridgeEnter)
        assertEquals("failed", failure.outcomes.bridgeExit)
        assertFalse(failure.retrySafe)
        assertEquals(1, harness.transport.writes.count { it[0] == 0x04.toByte() })
        assertEquals(1, harness.transport.events.count { it == "lines:true:false" })
        assertNotNull(harness.transport.bridgeNonce)
        assertEquals(harness.transport.bridgeNonce, harness.transport.exitNonce)
        val before = harness.transport.writes.size

        assertThrows(IllegalStateException::class.java) { harness.preflight.run() }
        assertEquals(before, harness.transport.writes.size)
    }

    @Test
    fun `an unexpected exception after READY still performs exactly one exit`() {
        val harness = Harness()
        val transport = harness.transport
        var thrown = false
        harness.build(
            loader,
            loaderSpec,
            clockOverride = {
                if (!thrown && transport.lineCodings.size >= 2) {
                    thrown = true
                    throw IllegalStateException("unexpected host failure")
                }
                harness.clock.now
            },
        )

        val failure = assertThrows(Bw16Failure::class.java) { harness.preflight.run() }

        assertEquals("usb_error", failure.code)
        assertEquals("failed", failure.outcomes.ram)
        assertEquals("ready", failure.outcomes.bridgeEnter)
        assertEquals("exited", failure.outcomes.bridgeExit)
        assertTrue(failure.retrySafe)
        assertTrue(harness.transport.writes.none { it[0] == 0x02.toByte() })
        assertEquals(1, harness.transport.exitAttempts)
        assertNotNull(harness.transport.exitNonce)
        assertEquals(harness.transport.bridgeNonce, harness.transport.exitNonce)
        assertEquals(1, harness.linkOpened)
        assertEquals(1, harness.closed)
    }

    @Test
    fun `an interrupt after READY still performs one exit and restores the flag`() {
        val harness = Harness()
        val transport = harness.transport
        var interrupted = false
        harness.build(
            loader,
            loaderSpec,
            clockOverride = {
                if (!interrupted && transport.lineCodings.size >= 2) {
                    interrupted = true
                    Thread.currentThread().interrupt()
                    throw IllegalStateException("worker shutdown")
                }
                harness.clock.now
            },
        )

        try {
            val failure = assertThrows(Bw16Failure::class.java) {
                harness.preflight.run()
            }

            assertEquals("cancelled", failure.code)
            assertEquals("failed", failure.outcomes.ram)
            assertEquals("ready", failure.outcomes.bridgeEnter)
            assertEquals("exited", failure.outcomes.bridgeExit)
            assertEquals(1, harness.transport.exitAttempts)
            assertNotNull(harness.transport.exitNonce)
            assertEquals(1, harness.closed)
            assertTrue(Thread.currentThread().isInterrupted)

            val before = harness.transport.writes.size
            assertThrows(IllegalStateException::class.java) { harness.preflight.run() }
            assertEquals(before, harness.transport.writes.size)
            assertEquals(1, harness.transport.exitAttempts)
        } finally {
            Thread.interrupted()
        }
    }

    @Test
    fun `a lost identity after READY reports not confirmed and sends no exit`() {
        val harness = Harness()
        harness.build(
            loader,
            loaderSpec,
            clockOverride = {
                if (harness.transport.lineCodings.size >= 2) harness.identity = false
                harness.clock.now
            },
        )

        val failure = assertThrows(Bw16Failure::class.java) { harness.preflight.run() }

        assertEquals("bridge_exit_unconfirmed", failure.code)
        assertEquals("pass", failure.outcomes.ram)
        assertEquals("ready", failure.outcomes.bridgeEnter)
        assertEquals("not_confirmed", failure.outcomes.bridgeExit)
        assertFalse(failure.retrySafe)
        assertTrue(failure.message.contains("未发送桥退出"))
        assertEquals(0, harness.transport.exitAttempts)
        assertNull(harness.transport.exitNonce)
        assertEquals(1, harness.closed)
    }

    @Test
    fun `an identity loss preserves the primary failure and keeps the latch`() {
        val harness = Harness()
        harness.transport.initialSyncAfterReady = false
        harness.build(
            loader,
            loaderSpec,
            clockOverride = {
                if (harness.transport.lineCodings.size >= 2) harness.identity = false
                harness.clock.now
            },
        )

        val failure = assertThrows(Bw16Failure::class.java) { harness.preflight.run() }

        assertEquals("ram_sync_timeout", failure.code)
        assertEquals("failed", failure.outcomes.ram)
        assertEquals("ready", failure.outcomes.bridgeEnter)
        assertEquals("not_confirmed", failure.outcomes.bridgeExit)
        assertFalse(failure.retrySafe)
        assertTrue(failure.message.contains("未发送桥退出"))
        assertEquals(0, harness.transport.exitAttempts)
        assertNull(harness.transport.exitNonce)
    }

    @Test
    fun `bridge state uncertainty is never retry safe`() {
        val failure = Bw16Failure(
            "bridge_state_uncertain",
            "上一次桥接结果不确定",
            Bw16Outcomes(),
        )

        assertFalse(failure.retrySafe)
    }
}

private fun describe(data: ByteArray): String = when (data[0].toInt() and 0xFF) {
    0x02 -> "block:${data[1].toInt() and 0xFF}"
    0x07 -> "handshake"
    0x04 -> "execute"
    0x05 -> "baud-change"
    else -> String(data, Charsets.US_ASCII).trim()
}

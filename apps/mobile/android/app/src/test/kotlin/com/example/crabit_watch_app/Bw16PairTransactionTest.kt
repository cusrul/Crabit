package com.example.crabit_watch_app

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.security.MessageDigest

/**
 * Fake-transport pins for the offline BW16 paired Flash transaction.
 *
 * Every expected hash, command byte and block digest below came from the host
 * writer tools/flash_bw16.py (`ImagePair.validate`, `Protocol.erase_block`,
 * `write_block`, `verify` and the `execute` order) run on the deterministic
 * images in this file. No test opens USB, touches a device, waits in real time,
 * calls Gradle/Flutter, embeds the vendor flashloader or vendors a binary image.
 */
class Bw16PairTransactionTest {

    private val smallMainSha =
        "d3859081b6ebe8d1e0ff6387a734eeb63afe2142343e77be4f836b961e7b141f"
    private val smallExtensionSha =
        "b976d845f50730cd08afb5bad5ece62cb0a378a6c856f45d5c6d6c86c0a7512b"
    private val smallTranscriptSha =
        "91a70b2d2c12710cbf40039707778371f530617a8199981b497b8c4f3d688de6"
    private val smallCommands = listOf(
        "26010100",
        "170060100100",
        "170060000100",
        "170070100200",
        "07",
        "04",
        "27006000b80b00",
        "27007010881300",
    )
    private val smallFirstMainBlocks = listOf(
        "ace57c505bfaf3a21500373a91bde17baa4beb1ca5b7ba4baae41ab839e81b72",
        "976ca5e8b2112ee5fcc509b0b1dbb4dbc426fd69d8eb17dfd17e6731dccc5f8a",
    )
    private val smallBoundaryBlocks = listOf(
        "676983c849d2dfab7517e9092cdc221bde6232cce91c4c7e9da004273d990d29",
        "3d798d9aeb4db70790023fe028b7ba28f0798c75e5531909f270f83d9857f58d",
        "680c8c25ee8465b7e50d78a991d0d42b46b5b119bd97aaa0f2d4d0010adefb9a",
    )
    private val smallLastBlocks = listOf(
        "7e23d8657746ac5c16d802a13dacccda59795c1d940fdcaa68078337d6867c0c",
        "4c11553af8e4948de4a3b1e1c2f50c1754a82845b16ac8b8d01c008e904ade2c",
    )
    private val smallLastTailSha =
        "6339b8c14def4129e47e7397706fab54799312ae09837618154c520257f97dab"

    private val maxMainSha =
        "99215e32c4cd53e916e93a761167a614252216276171fe068433931e40263bb7"
    private val maxExtensionSha =
        "bba8346619975bd4df65d34e29ffcd25cf3e9f6fb6fcda8fe8421ef7dcac55fe"
    private val maxTranscriptSha =
        "f9c8856d2c358abbb3350928fa67dd2e2a5420b726b0bee933c085331143671d"
    private val maxCommands = listOf(
        "26010100",
        "170060100100",
        "17006000f400",
        "17007010f100",
        "07",
        "04",
        "2700600000400f",
        "2700701000100f",
    )
    private val maxBoundaryBlocks = listOf(
        "66bd6f5eb173f67cd321143a61ed7566da389b5de62976fa8ab1341913786dc4",
        "323d4d03f32464bcce877f1654fc913c70ce46aea61df5454c69eb79441e0932",
        "8d7d5dfe0c41b9bf5cbcb90550cd45d83fdf0a78ed52466381cd5e683275e108",
    )
    private val maxLastBlocks = listOf(
        "27461f8d5ad89eacbb8c9dfaaa8c11f497b41176c3d92e20f9205e49df518de3",
        "6e1b3680cc48bdf75681bb8e7d88a1f06bc1487811ae973543070abb2c0f8ff0",
    )
    private val maxLastTailSha =
        "26e83ea1de0b106dafba274deab2d44fb1293d933856084e178010501510ee2f"

    private data class EraseCase(
        val label: String,
        val address: Int,
        val writes: List<String>,
        val completed: Int,
    )

    private data class GeometryCase(
        val label: String,
        val main: ByteArray,
        val extension: ByteArray,
        val code: String,
    )

    @Test
    fun `layout and loader metadata match the host writer`() {
        assertEquals(0x0800_6000, Bw16PairLayout.MAIN_ADDR)
        assertEquals(0xF4000, Bw16PairLayout.MAIN_MAX)
        assertEquals(0x080F_A000, Bw16PairLayout.MAIN_END)
        assertEquals(Bw16PairLayout.MAIN_END, Bw16PairLayout.PROTECTED_START)
        assertEquals(0x0810_6000, Bw16PairLayout.OTA2_ADDR)
        assertEquals(0x1000, Bw16PairLayout.OTA2_SIZE)
        assertEquals(Bw16PairLayout.OTA2_ADDR, Bw16PairLayout.PROTECTED_END)
        assertEquals(Bw16PairLayout.OTA2_ADDR + Bw16PairLayout.OTA2_SIZE, Bw16PairLayout.EXT_ADDR)
        assertEquals(0xF1000, Bw16PairLayout.EXT_MAX)
        assertEquals(0x081F_8000, Bw16PairLayout.EXT_END)
        assertEquals(
            "9307121385cb390dfd2da64da2c6c515f17b5a9556b3d04021487c9b9f220b55",
            PINNED_BW16_LOADER.sha256,
        )
    }

    @Test
    fun `small pair matches the Python host transcript`() {
        val main = mainPattern(3000)
        val extension = extensionPattern(5000)
        val rig = Rig(main, extension)

        val result = rig.run()

        val writes = rig.transport.writes
        val blocks = writes.filter { it[0] == 0x02.toByte() }
        val mainBlocks = mainBlockCount(blocks)
        assertEquals(16, writes.size)
        assertEquals(8, blocks.size)
        assertEquals(3, mainBlocks)
        assertEquals(5, blocks.size - mainBlocks)
        assertEquals(smallCommands, nonBlockHex(writes))
        assertEquals(smallTranscriptSha, sha(concat(writes)))

        assertEquals(smallMainSha, result.mainSha256)
        assertEquals(smallExtensionSha, result.extensionSha256)
        assertEquals(0xBD53F516L, result.mainChecksum)
        assertEquals(0xEC1D4C16L, result.extensionChecksum)
        assertEquals(3072, result.mainProgramBytes)
        assertEquals(5120, result.extensionProgramBytes)
        assertEquals(1, result.mainEraseSectors)
        assertEquals(2, result.extensionEraseSectors)
        assertTrue(result.outcomes.spiInitialized)
        assertTrue(result.outcomes.eraseMayHaveStarted)
        assertEquals(3, result.outcomes.eraseStepsCompleted)
        assertTrue(result.outcomes.mainWritten)
        assertTrue(result.outcomes.extensionWritten)
        assertTrue(result.outcomes.checksumsVerified)
        assertEquals("complete", result.outcomes.phase)

        assertEquals(smallFirstMainBlocks, listOf(sha(blocks[0]), sha(blocks[1])))
        assertEquals(
            smallBoundaryBlocks,
            listOf(sha(blocks[2]), sha(blocks[3]), sha(blocks[4])),
        )
        assertEquals(smallLastBlocks, listOf(sha(blocks[6]), sha(blocks[7])))
        assertEquals("0201fe00600008", blocks[0].copyOfRange(0, 7).hex())
        assertEquals(0x68, blocks[0][1031].toInt() and 0xFF)
        assertEquals("0204fb00701008", blocks[3].copyOfRange(0, 7).hex())
        assertEquals(4, blocks[3][1].toInt() and 0xFF)
        assertEquals("0208f700801008", blocks[7].copyOfRange(0, 7).hex())
        assertEquals(8, blocks[7][1].toInt() and 0xFF)
        assertEquals(0x34, blocks[7][1031].toInt() and 0xFF)
        assertEquals(smallLastTailSha, sha(blocks[7].copyOfRange(7, 1031)))

        val lastPayload = blocks[7].copyOfRange(7, 1031)
        assertEquals(extension.copyOfRange(4096, 5000).toList(), lastPayload.take(904))
        assertTrue(lastPayload.drop(904).all { it == 0xFF.toByte() })

        assertOnlyAllowedRanges(writes)
        assertNoBridgeBytes(writes)

        val writesBeforeSecondRun = writes.size
        assertThrows(IllegalStateException::class.java) { rig.run() }
        assertEquals(writesBeforeSecondRun, writes.size)
    }

    @Test
    fun `921600 uses the Windows post-erase command sequence and restores 115200 before verify`() {
        val rig = Rig(mainPattern(3000), extensionPattern(5000), baud = BW16_FAST_BAUD)
        rig.transport.throwOnWrite = { command ->
            when (command[0].toInt() and 0xFF) {
                0x05 -> assertTrue(rig.transport.lineCodings.isEmpty())
                0x07, 0x02 -> assertEquals(listOf(BW16_FAST_BAUD), rig.transport.lineCodings)
                0x27 -> assertEquals(listOf(BW16_FAST_BAUD, BW16_DEFAULT_BAUD), rig.transport.lineCodings)
            }
        }

        val result = rig.run()

        assertEquals(BW16_FAST_BAUD, result.imageBaud)
        assertEquals(listOf(BW16_FAST_BAUD, BW16_DEFAULT_BAUD), rig.transport.lineCodings)
        assertEquals(
            listOf(
                "26010100",
                "170060100100",
                "170060000100",
                "170070100200",
                "0514",
                "07",
                "04",
                "27006000b80b00",
                "27007010881300",
            ),
            nonBlockHex(rig.transport.writes),
        )
        assertTrue(result.outcomes.checksumsVerified)
        assertEquals("complete", result.outcomes.phase)
        assertOnlyAllowedRanges(rig.transport.writes)
    }

    @Test
    fun `a missing switch command ACK stops before changing CDC line coding`() {
        val rig = Rig(mainPattern(3000), extensionPattern(5000), baud = BW16_FAST_BAUD)
        rig.transport.failCommand = { (it[0].toInt() and 0xFF) == 0x05 }

        val failure = assertThrows(Bw16PairFailure::class.java) { rig.run() }

        assertEquals("ack_timeout", failure.code)
        assertEquals("negotiate_fast", failure.outcomes.phase)
        assertFalse(failure.retrySafe)
        assertTrue(rig.transport.writes.none { it[0] == 0x02.toByte() })
        assertTrue(rig.transport.lineCodings.isEmpty())
    }

    @Test
    fun `a missing high-speed handshake ACK stops without sending an image or lowering the baud`() {
        val rig = Rig(mainPattern(3000), extensionPattern(5000), baud = BW16_FAST_BAUD)
        rig.transport.failCommand = { it[0] == 0x07.toByte() }

        val failure = assertThrows(Bw16PairFailure::class.java) { rig.run() }

        assertEquals("ack_timeout", failure.code)
        assertEquals("confirm_fast_handshake", failure.outcomes.phase)
        assertFalse(failure.retrySafe)
        assertEquals(listOf(BW16_FAST_BAUD), rig.transport.lineCodings)
        assertEquals("07", nonBlockHex(rig.transport.writes).last())
        assertTrue(rig.transport.writes.none { it[0] == 0x02.toByte() })
    }

    @Test
    fun `a failed 115200 restore stops before any verify`() {
        val rig = Rig(mainPattern(3000), extensionPattern(5000), baud = BW16_FAST_BAUD)
        rig.transport.failLineCoding = { baud ->
            if (baud == BW16_DEFAULT_BAUD) throw IllegalStateException("no 115200")
        }

        val failure = assertThrows(Bw16PairFailure::class.java) { rig.run() }

        assertEquals("line_coding_failed", failure.code)
        assertEquals("restore_default_baud", failure.outcomes.phase)
        assertFalse(failure.retrySafe)
        assertTrue(rig.transport.writes.none { it[0] == 0x27.toByte() })
    }

    @Test
    fun `maximum pair matches the Python host transcript at both boundaries`() {
        val main = mainPattern(Bw16PairLayout.MAIN_MAX)
        val extension = extensionPattern(Bw16PairLayout.EXT_MAX)
        val rig = Rig(main, extension)

        val result = rig.run()

        val writes = rig.transport.writes
        val blocks = writes.filter { it[0] == 0x02.toByte() }
        assertEquals(1948, writes.size)
        assertEquals(1940, blocks.size)
        assertEquals(maxCommands, nonBlockHex(writes))
        assertEquals(maxTranscriptSha, sha(concat(writes)))
        assertEquals(976, mainBlockCount(blocks))
        assertEquals(964, blocks.size - 976)

        assertEquals(maxMainSha, result.mainSha256)
        assertEquals(maxExtensionSha, result.extensionSha256)
        assertEquals(0x124BD000L, result.mainChecksum)
        assertEquals(0xA7DE3C00L, result.extensionChecksum)
        assertEquals(Bw16PairLayout.MAIN_MAX, result.mainProgramBytes)
        assertEquals(Bw16PairLayout.EXT_MAX, result.extensionProgramBytes)
        assertEquals(244, result.mainEraseSectors)
        assertEquals(241, result.extensionEraseSectors)
        assertTrue(result.outcomes.checksumsVerified)

        assertEquals(maxBoundaryBlocks, listOf(sha(blocks[975]), sha(blocks[976]), sha(blocks[977])))
        assertEquals(maxLastBlocks, listOf(sha(blocks[1938]), sha(blocks[1939])))
        assertEquals("02d12e00701008", blocks[976].copyOfRange(0, 7).hex())
        assertEquals(0xD1, blocks[976][1].toInt() and 0xFF)
        assertEquals("02946b007c1f08", blocks[1939].copyOfRange(0, 7).hex())
        assertEquals(0x94, blocks[1939][1].toInt() and 0xFF)
        assertEquals(0xA3, blocks[1939][1031].toInt() and 0xFF)
        assertEquals(0x081F_7C00, le32(blocks[1939], 3).toInt())
        assertEquals(maxLastTailSha, sha(blocks[1939].copyOfRange(7, 1031)))

        assertOnlyAllowedRanges(writes)
        assertNoBridgeBytes(writes)
    }

    @Test
    fun `release fixture geometry matches the recorded offline wire reference`() {
        // The 0.3.0-local.7adc603f release pair was 962560 B / 380016 B. A
        // one-off run of this transaction over that actual fixture (with a fake
        // transport) produced these commands, erase counts, padded ends and
        // sequence boundaries. The fixture bytes stay out of the test tree, so
        // this test uses same-size patterns and does not assert image checksums.
        val main = mainPattern(0xEB000)
        val extension = extensionPattern(0x5CC70)
        val rig = Rig(main, extension)

        val result = rig.run()

        val writes = rig.transport.writes
        val blocks = writes.filter { it[0] == 0x02.toByte() }
        assertEquals(1320, writes.size)
        assertEquals(1312, blocks.size)
        assertEquals(
            listOf(
                "26010100",
                "170060100100",
                "17006000eb00",
                "170070105d00",
                "07",
                "04",
                "2700600000b00e",
                "2700701070cc05",
            ),
            nonBlockHex(writes),
        )
        assertEquals(940, mainBlockCount(blocks))
        assertEquals(372, blocks.size - 940)
        assertEquals(0xAC, blocks[939][1].toInt() and 0xFF)
        assertEquals(0xAD, blocks[940][1].toInt() and 0xFF)
        assertEquals(0x20, blocks[1311][1].toInt() and 0xFF)
        assertEquals(0x080F_1000, le32(blocks[939], 3).toInt() + 1024)
        assertEquals(0x0816_4000, le32(blocks[1311], 3).toInt() + 1024)
        assertEquals(235, result.mainEraseSectors)
        assertEquals(93, result.extensionEraseSectors)
        assertEquals(962560, result.mainProgramBytes)
        assertEquals(380928, result.extensionProgramBytes)
        assertOnlyAllowedRanges(writes)
    }

    @Test
    fun `verify accepts the leading sync bytes allowed by the host parser`() {
        val rig = Rig(mainPattern(3000), extensionPattern(5000))
        rig.transport.leadingSyncVerify = 1

        val result = rig.run()

        assertEquals(smallMainSha, result.mainSha256)
        assertTrue(result.outcomes.checksumsVerified)
    }

    @Test
    fun `rounded program and erase bounds accept the last word and reject one word over`() {
        var preconditionReached = false
        val accepted = Rig(
            mainPattern(Bw16PairLayout.MAIN_MAX - 4),
            extensionPattern(Bw16PairLayout.EXT_MAX - 4),
            precondition = {
                preconditionReached = true
                throw Bw16PairFailure("accepted", "validation reached precondition", Bw16PairOutcomes())
            },
        )
        val acceptedFailure = assertThrows(Bw16PairFailure::class.java) { accepted.run() }
        assertEquals("accepted", acceptedFailure.code)
        assertTrue(preconditionReached)
        assertTrue(accepted.transport.writes.isEmpty())

        for ((mainSize, extensionSize, code) in listOf(
            Triple(Bw16PairLayout.MAIN_MAX + 4, Bw16PairLayout.EXT_MAX, "main_geometry"),
            Triple(Bw16PairLayout.MAIN_MAX, Bw16PairLayout.EXT_MAX + 4, "extension_geometry"),
        )) {
            var reached = false
            val rig = Rig(
                mainPattern(mainSize),
                extensionPattern(extensionSize),
                precondition = { reached = true },
            )
            val failure = assertThrows(Bw16PairFailure::class.java) { rig.run() }
            assertEquals(code, failure.code)
            assertFalse(reached)
            assertTrue(rig.transport.writes.isEmpty())
        }
    }

    @Test
    fun `invalid geometry and pins stop before the first transport byte`() {
        val geometryCases = listOf(
            GeometryCase("empty main", ByteArray(0), extensionPattern(5000), "main_geometry"),
            GeometryCase(
                "unaligned main",
                mainPattern(3001),
                extensionPattern(5000),
                "main_geometry",
            ),
            GeometryCase(
                "over main",
                mainPattern(Bw16PairLayout.MAIN_MAX + 4),
                extensionPattern(5000),
                "main_geometry",
            ),
            GeometryCase(
                "empty extension",
                mainPattern(3000),
                ByteArray(0),
                "extension_geometry",
            ),
            GeometryCase(
                "unaligned extension",
                mainPattern(3000),
                extensionPattern(5001),
                "extension_geometry",
            ),
            GeometryCase(
                "over extension",
                mainPattern(3000),
                extensionPattern(Bw16PairLayout.EXT_MAX + 4),
                "extension_geometry",
            ),
        )
        for ((label, main, extension, code) in geometryCases) {
            var preconditionCalled = false
            val rig = Rig(main, extension, precondition = { preconditionCalled = true })
            val failure = assertThrows(Bw16PairFailure::class.java) { rig.run() }
            assertEquals(label, code, failure.code)
            assertFalse(label, preconditionCalled)
            assertTrue(label, rig.transport.writes.isEmpty())
            assertTrue(label, failure.retrySafe)
        }

        val main = mainPattern(3000)
        val extension = extensionPattern(5000)
        val pinCases = listOf(
            Triple(
                "main pin",
                Bw16PairPin("0".repeat(64), sha(extension)),
                "main_pin_mismatch",
            ),
            Triple(
                "extension pin",
                Bw16PairPin(sha(main), "0".repeat(64)),
                "extension_pin_mismatch",
            ),
        )
        for ((label, pin, code) in pinCases) {
            var preconditionCalled = false
            val rig = Rig(main, extension, pin = pin, precondition = { preconditionCalled = true })
            val failure = assertThrows(Bw16PairFailure::class.java) { rig.run() }
            assertEquals(label, code, failure.code)
            assertFalse(label, preconditionCalled)
            assertTrue(label, rig.transport.writes.isEmpty())
        }
    }

    @Test
    fun `evidence mismatches stop before the first transport byte`() {
        val main = mainPattern(3000)
        val extension = extensionPattern(5000)
        val base = evidenceFor(main, extension)
        val cases = listOf(
            "status" to (base.copy(status = "FAIL") to "evidence_status"),
            "main bytes" to (base.copy(mainBytes = 3001L) to "evidence_main_bytes"),
            "extension bytes" to (base.copy(extensionBytes = 5001L) to "evidence_extension_bytes"),
            "main sha" to (base.copy(mainSha256 = "0".repeat(64)) to "evidence_main_sha"),
            "extension sha" to (base.copy(extensionSha256 = "0".repeat(64)) to "evidence_extension_sha"),
            "main end" to (base.copy(mainPhysicalEnd = "0x6BB9") to "evidence_main_end"),
            "extension offset" to (base.copy(extensionOffset = "0x106000") to "evidence_extension_offset"),
            "extension end" to (base.copy(extensionEnd = "0x108389") to "evidence_extension_end"),
            "malformed main end" to (base.copy(mainPhysicalEnd = "0xZZ") to "evidence_main_end"),
        )
        for ((label, case) in cases) {
            val (evidence, code) = case
            var preconditionCalled = false
            val rig = Rig(
                main,
                extension,
                evidence = evidence,
                precondition = { preconditionCalled = true },
            )
            val failure = assertThrows(Bw16PairFailure::class.java) { rig.run() }
            assertEquals(label, code, failure.code)
            assertFalse(label, preconditionCalled)
            assertTrue(label, rig.transport.writes.isEmpty())
        }
    }

    @Test
    fun `session ownership and loader pins are checked before IO`() {
        val main = mainPattern(3000)
        val extension = extensionPattern(5000)
        val cases = listOf(
            "loader" to (
                defaultSession(loader = PINNED_BW16_LOADER.copy(sha256 = "0".repeat(64))) to
                    "session_loader"
                ),
            "nonce" to (defaultSession(bridgeNonce = "0123ABCD") to "session_bridge"),
            "target" to (
                defaultSession(target = Bw16Target("", "a7", 3, "a".repeat(32))) to
                    "session_target"
                ),
        )
        for ((label, case) in cases) {
            val (session, code) = case
            var preconditionCalled = false
            val rig = Rig(
                main,
                extension,
                session = session,
                precondition = { preconditionCalled = true },
            )
            val failure = assertThrows(Bw16PairFailure::class.java) { rig.run() }
            assertEquals(label, code, failure.code)
            assertFalse(label, preconditionCalled)
            assertTrue(label, rig.transport.writes.isEmpty())
        }
    }

    @Test
    fun `precondition is the last validation step and failure sends no bytes`() {
        val main = mainPattern(3000)
        val extension = extensionPattern(5000)
        var calls = 0
        val rig = Rig(
            main,
            extension,
            precondition = {
                calls += 1
                throw Bw16PairFailure("loader_not_running", "loader proof missing", Bw16PairOutcomes())
            },
        )
        val failure = assertThrows(Bw16PairFailure::class.java) { rig.run() }
        assertEquals("loader_not_running", failure.code)
        assertEquals(1, calls)
        assertTrue(rig.transport.writes.isEmpty())
        assertTrue(failure.retrySafe)

        var genericCalls = 0
        val generic = Rig(
            main,
            extension,
            precondition = {
                genericCalls += 1
                throw IllegalStateException("no loader proof")
            },
        )
        val genericFailure = assertThrows(Bw16PairFailure::class.java) { generic.run() }
        assertEquals("precondition_failed", genericFailure.code)
        assertEquals(1, genericCalls)
        assertTrue(generic.transport.writes.isEmpty())

        var orderedCalls = 0
        val wrongPin = Rig(
            main,
            extension,
            pin = Bw16PairPin("0".repeat(64), sha(extension)),
            precondition = { orderedCalls += 1 },
        )
        assertThrows(Bw16PairFailure::class.java) { wrongPin.run() }
        assertEquals(0, orderedCalls)
        assertTrue(wrongPin.transport.writes.isEmpty())
    }

    @Test
    fun `a missing initial sync sends no bytes`() {
        val rig = Rig(mainPattern(3000), extensionPattern(5000))
        rig.transport.syncWhenEmpty = false

        val failure = assertThrows(Bw16PairFailure::class.java) { rig.run() }

        assertEquals("sync_timeout", failure.code)
        assertTrue(rig.transport.writes.isEmpty())
        assertFalse(failure.outcomes.spiInitialized)
        assertFalse(failure.outcomes.eraseMayHaveStarted)
        assertTrue(failure.retrySafe)
    }

    @Test
    fun `a missing SPI init ACK stops before any erase`() {
        val rig = Rig(mainPattern(3000), extensionPattern(5000))
        rig.transport.failCommand = { (it[0].toInt() and 0xFF) == 0x26 }

        val failure = assertThrows(Bw16PairFailure::class.java) { rig.run() }

        assertEquals("ack_timeout", failure.code)
        assertEquals(listOf("26010100"), rig.transport.writes.map { it.hex() })
        assertFalse(failure.outcomes.spiInitialized)
        assertFalse(failure.outcomes.eraseMayHaveStarted)
        assertTrue(failure.retrySafe)
        assertTrue(rig.transport.writes.none { (it[0].toInt() and 0xFF) == 0x17 })
    }

    @Test
    fun `a missing erase ACK stops the remaining erase and write steps`() {
        val cases = listOf(
            EraseCase(
                "ota2",
                Bw16PairLayout.OTA2_ADDR,
                listOf("26010100", "170060100100"),
                0,
            ),
            EraseCase(
                "main",
                Bw16PairLayout.MAIN_ADDR,
                listOf("26010100", "170060100100", "170060000100"),
                1,
            ),
            EraseCase(
                "extension",
                Bw16PairLayout.EXT_ADDR,
                listOf("26010100", "170060100100", "170060000100", "170070100200"),
                2,
            ),
        )
        for (case in cases) {
            val rig = Rig(mainPattern(3000), extensionPattern(5000))
            rig.transport.failCommand = { isEraseAt(it, case.address) }

            val failure = assertThrows(Bw16PairFailure::class.java) { rig.run() }

            assertEquals(case.label, "ack_timeout", failure.code)
            assertEquals(case.label, case.writes, rig.transport.writes.map { it.hex() })
            assertTrue(case.label, failure.outcomes.eraseMayHaveStarted)
            assertEquals(case.label, case.completed, failure.outcomes.eraseStepsCompleted)
            assertFalse(case.label, failure.retrySafe)
            assertTrue(
                case.label,
                rig.transport.writes.none {
                    (it[0].toInt() and 0xFF) in setOf(0x07, 0x02, 0x04, 0x27)
                },
            )
        }
    }

    @Test
    fun `a missing post-erase handshake ACK stops before programming`() {
        val rig = Rig(mainPattern(3000), extensionPattern(5000))
        rig.transport.failCommand = { (it[0].toInt() and 0xFF) == 0x07 }

        val failure = assertThrows(Bw16PairFailure::class.java) { rig.run() }

        assertEquals("ack_timeout", failure.code)
        assertEquals(5, rig.transport.writes.size)
        assertEquals("07", rig.transport.writes.last().hex())
        assertEquals(3, failure.outcomes.eraseStepsCompleted)
        assertFalse(failure.outcomes.mainWritten)
        assertTrue(rig.transport.writes.none { (it[0].toInt() and 0xFF) == 0x02 })
    }

    @Test
    fun `a missing post-erase sync stops before programming`() {
        val rig = Rig(mainPattern(3000), extensionPattern(5000))
        rig.transport.syncBudget = 5

        val failure = assertThrows(Bw16PairFailure::class.java) { rig.run() }

        assertEquals("sync_timeout", failure.code)
        assertEquals(5, rig.transport.writes.size)
        assertEquals("07", rig.transport.writes.last().hex())
        assertEquals(3, failure.outcomes.eraseStepsCompleted)
        assertFalse(failure.outcomes.mainWritten)
        assertTrue(rig.transport.writes.none { (it[0].toInt() and 0xFF) == 0x02 })
    }

    @Test
    fun `a missing block ACK stops the rest of the pair`() {
        val rig = Rig(mainPattern(3000), extensionPattern(5000))
        rig.transport.failCommand = {
            (it[0].toInt() and 0xFF) == 0x02 && (it[1].toInt() and 0xFF) == 2
        }

        val failure = assertThrows(Bw16PairFailure::class.java) { rig.run() }

        assertEquals("ack_timeout", failure.code)
        assertEquals(7, rig.transport.writes.size)
        assertEquals(2, rig.transport.writes.count { (it[0].toInt() and 0xFF) == 0x02 })
        assertEquals(3, failure.outcomes.eraseStepsCompleted)
        assertFalse(failure.outcomes.mainWritten)
        assertFalse(failure.outcomes.extensionWritten)
        assertFalse(failure.retrySafe)
        assertTrue(
            rig.transport.writes.none {
                (it[0].toInt() and 0xFF) in setOf(0x04, 0x27)
            },
        )
    }

    @Test
    fun `a transport write exception is not retried and leaves the latch closed`() {
        val rig = Rig(mainPattern(3000), extensionPattern(5000))
        var blockWrites = 0
        rig.transport.throwOnWrite = { write ->
            if ((write[0].toInt() and 0xFF) == 0x02) {
                blockWrites += 1
                if (blockWrites == 2) throw IllegalStateException("injected write failure")
            }
        }

        val failure = assertThrows(Bw16PairFailure::class.java) { rig.run() }

        assertEquals("write_failed", failure.code)
        assertEquals(2, blockWrites)
        assertEquals(2, rig.transport.writes.count { (it[0].toInt() and 0xFF) == 0x02 })
        assertFalse(failure.outcomes.mainWritten)
        assertTrue(failure.outcomes.eraseMayHaveStarted)
        assertFalse(failure.retrySafe)

        val writesBeforeSecondRun = rig.transport.writes.size
        assertThrows(IllegalStateException::class.java) { rig.run() }
        assertEquals(writesBeforeSecondRun, rig.transport.writes.size)
        assertEquals(2, blockWrites)
    }

    @Test
    fun `interrupted erase ACK wait preserves destructive uncertainty`() {
        val rig = Rig(
            mainPattern(3000), extensionPattern(5000),
            pauseOverride = { throw InterruptedException("injected cancellation") },
        )
        rig.transport.failCommand = { (it[0].toInt() and 0xFF) == 0x17 }
        try {
            val failure = assertThrows(Bw16PairFailure::class.java) { rig.run() }
            assertEquals("cancelled", failure.code)
            assertEquals("erase_ota2", failure.outcomes.phase)
            assertTrue(failure.outcomes.eraseMayHaveStarted)
            assertFalse(failure.retrySafe)
            assertTrue(Thread.currentThread().isInterrupted)
            assertEquals(2, rig.transport.writes.size)
        } finally {
            Thread.interrupted()
        }
    }

    @Test
    fun `cancellation during program is not a generic write failure`() {
        val rig = Rig(mainPattern(3000), extensionPattern(5000))
        rig.transport.throwOnWrite = {
            if ((it[0].toInt() and 0xFF) == 0x02) throw DfuFailure("cancelled", "operation closed")
        }
        val failure = assertThrows(Bw16PairFailure::class.java) { rig.run() }
        assertEquals("cancelled", failure.code)
        assertEquals("write_main", failure.outcomes.phase)
        assertTrue(failure.outcomes.eraseMayHaveStarted)
        assertFalse(failure.retrySafe)
        assertEquals(1, rig.transport.writes.count { (it[0].toInt() and 0xFF) == 0x02 })
    }

    @Test
    fun `a checksum mismatch stops before the second verify`() {
        for (verifyNumber in listOf(1, 2)) {
            val rig = Rig(mainPattern(3000), extensionPattern(5000))
            rig.transport.tamperVerify = verifyNumber

            val failure = assertThrows(Bw16PairFailure::class.java) { rig.run() }

            assertEquals("checksum_mismatch", failure.code)
            assertTrue(failure.outcomes.mainWritten)
            assertTrue(failure.outcomes.extensionWritten)
            assertFalse(failure.outcomes.checksumsVerified)
            assertFalse(failure.retrySafe)
            val verifyWrites = rig.transport.writes.filter {
                (it[0].toInt() and 0xFF) == 0x27
            }
            assertEquals(verifyNumber, verifyWrites.size)
            val expectedOffset = if (verifyNumber == 1) {
                Bw16PairLayout.MAIN_ADDR - Bw16PairLayout.FLASH_BASE
            } else {
                Bw16PairLayout.EXT_ADDR - Bw16PairLayout.FLASH_BASE
            }
            assertEquals(expectedOffset, le24(verifyWrites.last(), 1))
        }
    }

    @Test
    fun `verify timeouts and unexpected responses stop without a retry`() {
        for ((mode, code) in listOf(
            "short" to "verify_timeout",
            "unexpected" to "verify_unexpected_response",
        )) {
            val rig = Rig(mainPattern(3000), extensionPattern(5000))
            if (mode == "short") {
                rig.transport.shortVerify = 1
            } else {
                rig.transport.unexpectedVerify = 1
            }

            val failure = assertThrows(Bw16PairFailure::class.java) { rig.run() }

            assertEquals(mode, code, failure.code)
            assertEquals(mode, 1, rig.transport.writes.count { (it[0].toInt() and 0xFF) == 0x27 })
            assertFalse(mode, failure.outcomes.checksumsVerified)
            assertFalse(mode, failure.retrySafe)

            val writesBeforeSecondRun = rig.transport.writes.size
            assertThrows(IllegalStateException::class.java) { rig.run() }
            assertEquals(mode, writesBeforeSecondRun, rig.transport.writes.size)
        }
    }

    @Test
    fun `the pair is copied before the first transport call`() {
        val main = mainPattern(3000)
        val extension = extensionPattern(5000)
        val rig = Rig(main, extension)

        main.fill(0xAA.toByte())
        extension.fill(0x55.toByte())

        val result = rig.run()

        assertEquals(smallMainSha, result.mainSha256)
        assertEquals(smallExtensionSha, result.extensionSha256)
        assertEquals(smallTranscriptSha, sha(concat(rig.transport.writes)))
    }
}

private class FakeClock {
    var now = 0L

    fun advance(ms: Long) {
        now += ms
    }
}

private class FakeTransport(images: Map<Int, ByteArray>) : Bw16PairTransport {
    private val images = images.mapValues { it.value.copyOf() }
    private val input = ArrayDeque<Int>()
    val writes = mutableListOf<ByteArray>()
    var syncWhenEmpty = true
    var syncBudget = Int.MAX_VALUE
    var leadingSyncVerify = 0
    var tamperVerify = 0
    var shortVerify = 0
    var unexpectedVerify = 0
    var failCommand: ((ByteArray) -> Boolean)? = null
    var throwOnWrite: ((ByteArray) -> Unit)? = null
    var failLineCoding: ((Int) -> Unit)? = null
    val lineCodings = mutableListOf<Int>()
    private var verifyCount = 0

    override fun readByte(timeoutMs: Int): Int {
        if (input.isNotEmpty()) return input.removeFirst()
        if (syncWhenEmpty && syncBudget > 0) {
            syncBudget -= 1
            return SYNC
        }
        return -1
    }

    override fun write(data: ByteArray) {
        val copy = data.copyOf()
        writes += copy
        throwOnWrite?.invoke(copy)
        if (failCommand?.invoke(copy) == true) {
            syncWhenEmpty = false
            return
        }
        when (copy[0].toInt() and 0xFF) {
            0x02, 0x05, 0x07, 0x04, 0x26, 0x17 -> input.add(ACK)
            0x27 -> {
                verifyCount += 1
                respondVerify(copy)
            }
        }
    }

    override fun setLineCoding(baud: Int) {
        failLineCoding?.invoke(baud)
        lineCodings += baud
    }

    private fun respondVerify(command: ByteArray) {
        val address = Bw16PairLayout.FLASH_BASE + le24(command, 1)
        val length = le24(command, 4)
        val image = images[address] ?: throw AssertionError(
            "verify for unexpected address 0x%08X".format(address),
        )
        if (shortVerify == verifyCount) {
            input.add(0x27)
            input.add(0)
            input.add(0)
            syncWhenEmpty = false
            return
        }
        if (unexpectedVerify == verifyCount) {
            input.add(0x28)
            return
        }
        if (leadingSyncVerify == verifyCount) input.add(SYNC)
        input.add(0x27)
        val expected = wordChecksum(image.copyOfRange(0, length))
        input.addLe32(if (tamperVerify == verifyCount) expected xor 1L else expected)
    }
}

private class Rig(
    val main: ByteArray,
    val extension: ByteArray,
    pin: Bw16PairPin = pairPin(main, extension),
    evidence: Bw16PairEvidence = evidenceFor(main, extension),
    baud: Int = BW16_DEFAULT_BAUD,
    private val session: Bw16PairSession = defaultSession(baud = baud),
    private val precondition: () -> Unit = {},
    pauseOverride: ((Long) -> Unit)? = null,
) {
    val clock = FakeClock()
    val transport = FakeTransport(
        mapOf(
            Bw16PairLayout.MAIN_ADDR to main,
            Bw16PairLayout.EXT_ADDR to extension,
        ),
    )
    private val transaction = Bw16PairTransaction(
        mainBytes = main,
        extensionBytes = extension,
        pin = pin,
        evidence = evidence,
        clock = { clock.now },
        pause = pauseOverride ?: { clock.advance(1_000L) },
        baud = baud,
    )

    fun run(): Bw16PairResult = transaction.run(session, transport, precondition)
}

private fun defaultSession(
    target: Bw16Target = Bw16Target("0123456789AB", "a7", 3, "a".repeat(32)),
    loader: Bw16LoaderSpec = PINNED_BW16_LOADER,
    bridgeNonce: String = "0123abcd",
    baud: Int = BW16_DEFAULT_BAUD,
): Bw16PairSession = Bw16PairSession(target, loader, bridgeNonce, baud)

private fun pairPin(main: ByteArray, extension: ByteArray): Bw16PairPin =
    Bw16PairPin(sha(main), sha(extension))

private fun evidenceFor(main: ByteArray, extension: ByteArray): Bw16PairEvidence =
    Bw16PairEvidence(
        status = "PASS",
        mainBytes = main.size.toLong(),
        extensionBytes = extension.size.toLong(),
        mainSha256 = sha(main),
        extensionSha256 = sha(extension),
        mainPhysicalEnd = "0x%X".format(
            Bw16PairLayout.MAIN_ADDR - Bw16PairLayout.FLASH_BASE + main.size,
        ),
        extensionOffset = "0x%X".format(
            Bw16PairLayout.EXT_ADDR - Bw16PairLayout.FLASH_BASE,
        ),
        extensionEnd = "0x%X".format(
            Bw16PairLayout.EXT_ADDR - Bw16PairLayout.FLASH_BASE + extension.size,
        ),
    )

private fun mainPattern(size: Int): ByteArray =
    ByteArray(size) { index -> ((index * 37 + 11) and 0xFF).toByte() }

private fun extensionPattern(size: Int): ByteArray =
    ByteArray(size) { index -> ((index * 53 + 17) and 0xFF).toByte() }

private fun sha(data: ByteArray): String =
    MessageDigest.getInstance("SHA-256").digest(data)
        .joinToString("") { "%02x".format(it.toInt() and 0xFF) }

private fun concat(writes: List<ByteArray>): ByteArray {
    val output = ByteArray(writes.sumOf { it.size })
    var offset = 0
    for (write in writes) {
        write.copyInto(output, offset)
        offset += write.size
    }
    return output
}

private fun nonBlockHex(writes: List<ByteArray>): List<String> =
    writes.filter { (it[0].toInt() and 0xFF) != 0x02 }.map { it.hex() }

private fun mainBlockCount(blocks: List<ByteArray>): Int =
    blocks.takeWhile { le32(it, 3) < Bw16PairLayout.EXT_ADDR.toLong() }.size

private fun isEraseAt(write: ByteArray, address: Int): Boolean =
    (write[0].toInt() and 0xFF) == 0x17 &&
        Bw16PairLayout.FLASH_BASE + le24(write, 1) == address

private fun assertOnlyAllowedRanges(writes: List<ByteArray>) {
    for (write in writes) {
        when (write[0].toInt() and 0xFF) {
            0x02 -> {
                assertEquals(1032, write.size)
                val address = le32(write, 3).toInt()
                val inMain = address in Bw16PairLayout.MAIN_ADDR until Bw16PairLayout.MAIN_END
                val inExtension = address in Bw16PairLayout.EXT_ADDR until Bw16PairLayout.EXT_END
                assertTrue("block address 0x%08X".format(address), inMain || inExtension)
                val base = if (inMain) Bw16PairLayout.MAIN_ADDR else Bw16PairLayout.EXT_ADDR
                val end = if (inMain) Bw16PairLayout.MAIN_END else Bw16PairLayout.EXT_END
                assertEquals(0, (address - base) % Bw16PairLayout.PROGRAM_CHUNK)
                assertTrue(
                    "block end 0x%08X".format(address + Bw16PairLayout.PROGRAM_CHUNK),
                    address + Bw16PairLayout.PROGRAM_CHUNK <= end,
                )
            }
            0x17 -> {
                assertEquals(6, write.size)
                val address = Bw16PairLayout.FLASH_BASE + le24(write, 1)
                assertTrue(
                    "erase address 0x%08X".format(address),
                    address == Bw16PairLayout.OTA2_ADDR ||
                        address == Bw16PairLayout.MAIN_ADDR ||
                        address == Bw16PairLayout.EXT_ADDR,
                )
                val sectors = (write[4].toInt() and 0xFF) or
                    ((write[5].toInt() and 0xFF) shl 8)
                assertTrue(sectors > 0)
                val end = address + sectors * Bw16PairLayout.ERASE_SECTOR
                when (address) {
                    Bw16PairLayout.OTA2_ADDR -> {
                        assertEquals(1, sectors)
                        assertEquals(Bw16PairLayout.EXT_ADDR, end)
                    }
                    Bw16PairLayout.MAIN_ADDR -> assertTrue(end <= Bw16PairLayout.PROTECTED_START)
                    Bw16PairLayout.EXT_ADDR -> assertTrue(end <= Bw16PairLayout.EXT_END)
                }
            }
            0x27 -> {
                assertEquals(7, write.size)
                val address = Bw16PairLayout.FLASH_BASE + le24(write, 1)
                assertTrue(
                    "verify address 0x%08X".format(address),
                    address == Bw16PairLayout.MAIN_ADDR || address == Bw16PairLayout.EXT_ADDR,
                )
                val length = le24(write, 4)
                val capacity = if (address == Bw16PairLayout.MAIN_ADDR) {
                    Bw16PairLayout.MAIN_MAX
                } else {
                    Bw16PairLayout.EXT_MAX
                }
                assertTrue(length in 1..capacity)
            }
            0x26 -> assertArrayEquals(byteArrayOf(0x26, 0x01, 0x01, 0x00), write)
            0x05 -> assertArrayEquals(byteArrayOf(0x05, 0x14), write)
            0x07, 0x04 -> assertEquals(1, write.size)
            else -> throw AssertionError(
                "unexpected command 0x%02X".format(write[0].toInt() and 0xFF),
            )
        }
    }
}

private fun assertNoBridgeBytes(writes: List<ByteArray>) {
    assertTrue(writes.none { (it[0].toInt() and 0xFF) == 'C'.code })
    assertTrue(writes.none { it.isEmpty() })
}

private fun wordChecksum(data: ByteArray): Long {
    var sum = 0L
    var offset = 0
    while (offset < data.size) {
        val word = (data[offset].toLong() and 0xFF) or
            ((data[offset + 1].toLong() and 0xFF) shl 8) or
            ((data[offset + 2].toLong() and 0xFF) shl 16) or
            ((data[offset + 3].toLong() and 0xFF) shl 24)
        sum = (sum + word) and 0xFFFF_FFFFL
        offset += 4
    }
    return sum
}

private fun ByteArray.hex(): String =
    joinToString("") { "%02x".format(it.toInt() and 0xFF) }

private fun le24(source: ByteArray, offset: Int): Int =
    (source[offset].toInt() and 0xFF) or
        ((source[offset + 1].toInt() and 0xFF) shl 8) or
        ((source[offset + 2].toInt() and 0xFF) shl 16)

private fun le32(source: ByteArray, offset: Int): Long =
    (source[offset].toLong() and 0xFF) or
        ((source[offset + 1].toLong() and 0xFF) shl 8) or
        ((source[offset + 2].toLong() and 0xFF) shl 16) or
        ((source[offset + 3].toLong() and 0xFF) shl 24)

private fun ArrayDeque<Int>.addLe32(value: Long) {
    for (index in 0 until 4) {
        add(((value ushr (8 * index)) and 0xFF).toInt())
    }
}

private const val SYNC = 0x15
private const val ACK = 0x06

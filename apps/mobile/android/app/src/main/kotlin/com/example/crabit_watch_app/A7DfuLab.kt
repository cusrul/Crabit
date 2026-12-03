package com.example.crabit_watch_app

internal data class A7LabFixture(val serial: String, val page: Int, val sha256: String) {
    fun requireTarget(requestedSerial: String, requestedPage: Int, suppliedSha: String, observedSha: String) {
        if (serial != requestedSerial || page != requestedPage || sha256 != suppliedSha || sha256 != observedSha) {
            throw DfuFailure("lab_fixture_mismatch", "测试设备、页或基线摘要不匹配，未擦除")
        }
    }

    companion object {
        private val hex64 = Regex("[0-9a-f]{64}")

        fun parse(text: String): A7LabFixture {
            val fields = text.trim().split(Regex("\\s+"))
            val serial = fields.getOrNull(0).orEmpty()
            val page = fields.getOrNull(1)?.toIntOrNull()
            val digest = fields.getOrNull(2).orEmpty()
            if (fields.size != 3 || !Regex("[A-F0-9]{12}").matches(serial) ||
                serial == A7EnrolledRomRecovery.SERIAL ||
                page == null || page !in (A7Layout.FIRST_APP_PAGE + 1)..A7Layout.LAST_APP_PAGE ||
                !hex64.matches(digest)
            ) throw DfuFailure("lab_fixture_invalid", "未登记可牺牲测试表和单个 App 页，未擦除")
            return A7LabFixture(serial, page, digest)
        }
    }
}

internal data class A7LabSnapshot(val flashSha256: String, val pages: List<String>) {
    fun changedPages(other: A7LabSnapshot): List<Int> =
        pages.indices.filter { pages[it] != other.pages[it] }

    companion object {
        fun from(bytes: ByteArray): A7LabSnapshot {
            require(bytes.size == A7Layout.FLASH_END - A7Layout.BASE)
            val page = A7Layout.PAGE_BYTES
            return A7LabSnapshot(a7Sha256(bytes), (bytes.indices step page).map { start ->
                a7Sha256(bytes.copyOfRange(start, start + page))
            })
        }
    }
}

/** Bounded chronological text buffer. Summary and page comparison are stored separately. */
internal class A7LabTrace(private val nowMs: () -> Long, private val maxChars: Int = 280_000) {
    private val lines = ArrayDeque<String>()
    private var chars = 0
    private var dropped = 0

    fun add(message: String) {
        val line = "${nowMs()}ms $message\n".take(maxChars)
        while (chars + line.length > maxChars) {
            chars -= lines.removeFirst().length
            dropped++
        }
        lines.addLast(line)
        chars += line.length
    }

    fun render(): String = "older_events_dropped=$dropped\n" + lines.joinToString("")
}
